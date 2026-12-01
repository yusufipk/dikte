// The JNI side of LlamaLib: load a GGUF model, answer one system prompt plus
// one user message with greedy decoding, and let another thread stop it.

#include <jni.h>
#include <android/log.h>

#include <atomic>
#include <cstring>
#include <mutex>
#include <string>
#include <vector>

#include "llama.h"

#define TAG "dikte-llama"

namespace {

// The longest context a cleanup gets. Twelve minutes of speech is well under
// it; anything longer is refused and the dictation keeps the raw transcript.
constexpr int MAX_CONTEXT = 8192;

struct Handle {
    llama_model * model = nullptr;
    std::atomic<bool> abort{false};
};

void quiet_log(ggml_log_level level, const char * text, void *) {
    if (level == GGML_LOG_LEVEL_ERROR) __android_log_write(ANDROID_LOG_ERROR, TAG, text);
}

void init_backend() {
    static std::once_flag once;
    std::call_once(once, [] {
        llama_log_set(quiet_log, nullptr);
        llama_backend_init();
    });
}

void fail(JNIEnv * env, const char * message) {
    jclass cls = env->FindClass("java/lang/IllegalStateException");
    if (cls != nullptr) env->ThrowNew(cls, message);
}

std::string string_of(JNIEnv * env, jstring s) {
    if (s == nullptr) return {};
    const char * chars = env->GetStringUTFChars(s, nullptr);
    std::string out = chars != nullptr ? chars : "";
    if (chars != nullptr) env->ReleaseStringUTFChars(s, chars);
    return out;
}

// Java hands strings over as modified UTF-8, which is plain UTF-8 for
// everything a transcript holds except characters outside the basic plane.
// Taking the bytes from String.getBytes(UTF_8) avoids even that.
std::string bytes_of(JNIEnv * env, jbyteArray a) {
    if (a == nullptr) return {};
    jsize n = env->GetArrayLength(a);
    std::string out(static_cast<size_t>(n), '\0');
    env->GetByteArrayRegion(a, 0, n, reinterpret_cast<jbyte *>(out.data()));
    return out;
}

std::vector<llama_token> tokenize(const llama_vocab * vocab, const std::string & text, bool special) {
    int n = -llama_tokenize(vocab, text.data(), static_cast<int32_t>(text.size()), nullptr, 0, special, true);
    if (n <= 0) return {};
    std::vector<llama_token> tokens(static_cast<size_t>(n));
    if (llama_tokenize(vocab, text.data(), static_cast<int32_t>(text.size()), tokens.data(), n, special, true) < 0) {
        return {};
    }
    return tokens;
}

// The model's own chat template; ChatML when it has none llama.cpp knows.
// A template that thinks (Qwen3 and later) gets an empty thinking block, which
// is how those models are told to answer straight away.
std::string format(const llama_model * model, const std::string & system, const std::string & user) {
    const char * tmpl = llama_model_chat_template(model, nullptr);
    llama_chat_message messages[2] = {{"system", system.c_str()}, {"user", user.c_str()}};
    std::vector<char> buf(2 * (system.size() + user.size()) + 256);
    const char * used = tmpl;
    int n = llama_chat_apply_template(used, messages, 2, true, buf.data(), static_cast<int32_t>(buf.size()));
    if (n < 0) {
        used = "chatml";
        n = llama_chat_apply_template(used, messages, 2, true, buf.data(), static_cast<int32_t>(buf.size()));
    }
    if (n < 0) return {};
    if (n > static_cast<int>(buf.size())) {
        buf.resize(static_cast<size_t>(n));
        n = llama_chat_apply_template(used, messages, 2, true, buf.data(), static_cast<int32_t>(buf.size()));
        if (n < 0) return {};
    }
    std::string prompt(buf.data(), static_cast<size_t>(n));
    if (tmpl != nullptr && std::strstr(tmpl, "<think>") != nullptr) prompt += "<think>\n\n</think>\n\n";
    return prompt;
}

// Frees what one generation allocated, whichever way it ends.
struct Run {
    llama_context * ctx = nullptr;
    llama_sampler * sampler = nullptr;
    llama_batch_ext * batch = nullptr;
    ~Run() {
        if (batch != nullptr) llama_batch_ext_free(batch);
        if (sampler != nullptr) llama_sampler_free(sampler);
        if (ctx != nullptr) llama_free(ctx);
    }
};

} // namespace

extern "C" JNIEXPORT jlong JNICALL
Java_io_github_yusufipk_dikte_llama_LlamaLib_load(JNIEnv * env, jobject, jstring path) {
    init_backend();
    std::string file = string_of(env, path);
    llama_model_params params = llama_model_default_params();
    params.n_gpu_layers = 0;
    llama_model * model = llama_model_load_from_file(file.c_str(), params);
    if (model == nullptr) return 0;
    auto * h = new Handle();
    h->model = model;
    return reinterpret_cast<jlong>(h);
}

extern "C" JNIEXPORT jbyteArray JNICALL
Java_io_github_yusufipk_dikte_llama_LlamaLib_generate(
        JNIEnv * env, jobject, jlong handle, jbyteArray jsystem, jbyteArray juser, jint threads) {
    auto * h = reinterpret_cast<Handle *>(handle);
    if (h == nullptr || h->model == nullptr) {
        fail(env, "no model");
        return nullptr;
    }
    const llama_vocab * vocab = llama_model_get_vocab(h->model);
    std::string user = bytes_of(env, juser);
    std::string prompt = format(h->model, bytes_of(env, jsystem), user);
    if (prompt.empty()) {
        fail(env, "chat template");
        return nullptr;
    }
    std::vector<llama_token> tokens = tokenize(vocab, prompt, true);
    if (tokens.empty()) {
        fail(env, "tokenize");
        return nullptr;
    }
    // The cleaned text is about as long as the transcript; half again plus a
    // little is room enough, and a reply that needs more has gone wrong.
    const int n_user = static_cast<int>(tokenize(vocab, user, false).size());
    const int max_new = n_user + n_user / 2 + 64;
    const int n_ctx = static_cast<int>(tokens.size()) + max_new;
    if (n_ctx > MAX_CONTEXT) {
        fail(env, "too long");
        return nullptr;
    }

    Run run;
    llama_context_params cp = llama_context_default_params();
    cp.n_ctx = static_cast<uint32_t>(n_ctx);
    cp.n_batch = static_cast<uint32_t>(n_ctx < 512 ? n_ctx : 512);
    cp.n_ubatch = cp.n_batch;
    cp.n_threads = threads > 0 ? threads : 4;
    cp.n_threads_batch = cp.n_threads;
    cp.no_perf = true;
    cp.abort_callback = [](void * data) { return static_cast<Handle *>(data)->abort.load(); };
    cp.abort_callback_data = h;
    run.ctx = llama_init_from_model(h->model, cp);
    if (run.ctx == nullptr) {
        fail(env, "context");
        return nullptr;
    }
    run.sampler = llama_sampler_chain_init(llama_sampler_chain_default_params());
    llama_sampler_chain_add(run.sampler, llama_sampler_init_greedy());
    run.batch = llama_batch_ext_init(run.ctx);
    if (run.batch == nullptr) {
        fail(env, "batch");
        return nullptr;
    }

    // The prompt, in batches the context accepts, logits for its last token only.
    llama_pos pos = 0;
    const size_t step = llama_n_batch(run.ctx);
    for (size_t i = 0; i < tokens.size(); i += step) {
        llama_batch_ext_clear(run.batch);
        const size_t end = i + step < tokens.size() ? i + step : tokens.size();
        for (size_t j = i; j < end; j++) {
            int32_t idx = llama_batch_ext_add_token(run.batch, 0, tokens[j]);
            if (idx < 0) {
                fail(env, "batch full");
                return nullptr;
            }
            llama_batch_ext_set_pos(run.batch, idx, &pos);
            pos++;
            if (j == tokens.size() - 1) llama_batch_ext_set_output_logits(run.batch, idx, true);
        }
        if (llama_process(run.ctx, LLAMA_PROCESS_TYPE_DECODE, run.batch) != 0) {
            fail(env, h->abort.load() ? "aborted" : "decode");
            return nullptr;
        }
    }

    std::string out;
    char piece[256];
    bool ended = false;
    for (int i = 0; i < max_new; i++) {
        if (h->abort.load()) {
            fail(env, "aborted");
            return nullptr;
        }
        llama_token token = llama_sampler_sample(run.sampler, run.ctx, -1);
        if (llama_vocab_is_eog(vocab, token)) {
            ended = true;
            break;
        }
        int n = llama_token_to_piece(vocab, token, piece, sizeof(piece), 0, false);
        if (n > 0) out.append(piece, static_cast<size_t>(n));
        llama_batch_ext_clear(run.batch);
        int32_t idx = llama_batch_ext_add_token(run.batch, 0, token);
        llama_batch_ext_set_pos(run.batch, idx, &pos);
        llama_batch_ext_set_output_logits(run.batch, idx, true);
        pos++;
        if (llama_process(run.ctx, LLAMA_PROCESS_TYPE_DECODE, run.batch) != 0) {
            fail(env, h->abort.load() ? "aborted" : "decode");
            return nullptr;
        }
    }
    // Stopped by the length cap rather than by the model: likely a loop, and
    // the raw transcript is the better of the two.
    if (!ended) {
        fail(env, "length");
        return nullptr;
    }
    jbyteArray result = env->NewByteArray(static_cast<jsize>(out.size()));
    if (result != nullptr) {
        env->SetByteArrayRegion(result, 0, static_cast<jsize>(out.size()),
                                reinterpret_cast<const jbyte *>(out.data()));
    }
    return result;
}

// Clears an abort left over from an earlier run; called before each run
// starts, so an abort that arrives while it starts up is not lost.
extern "C" JNIEXPORT void JNICALL
Java_io_github_yusufipk_dikte_llama_LlamaLib_reset(JNIEnv *, jobject, jlong handle) {
    auto * h = reinterpret_cast<Handle *>(handle);
    if (h != nullptr) h->abort.store(false);
}

extern "C" JNIEXPORT void JNICALL
Java_io_github_yusufipk_dikte_llama_LlamaLib_abort(JNIEnv *, jobject, jlong handle) {
    auto * h = reinterpret_cast<Handle *>(handle);
    if (h != nullptr) h->abort.store(true);
}

extern "C" JNIEXPORT void JNICALL
Java_io_github_yusufipk_dikte_llama_LlamaLib_free(JNIEnv *, jobject, jlong handle) {
    auto * h = reinterpret_cast<Handle *>(handle);
    if (h == nullptr) return;
    if (h->model != nullptr) llama_model_free(h->model);
    delete h;
}
