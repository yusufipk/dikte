// The JNI side of WhisperLib: load a ggml model, run one recording through it,
// and let another thread stop a run that is no longer wanted.

#include <jni.h>
#include <android/log.h>

#include <atomic>
#include <string>

#include "whisper.h"

#define TAG "dikte-whisper"

namespace {

struct Handle {
    whisper_context * ctx = nullptr;
    std::atomic<bool> abort{false};
};

void quiet_log(ggml_log_level level, const char * text, void *) {
    if (level == GGML_LOG_LEVEL_ERROR) __android_log_write(ANDROID_LOG_ERROR, TAG, text);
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

} // namespace

extern "C" JNIEXPORT jlong JNICALL
Java_io_github_yusufipk_dikte_whisper_WhisperLib_init(JNIEnv * env, jobject, jstring path) {
    whisper_log_set(quiet_log, nullptr);
    std::string model = string_of(env, path);
    whisper_context_params params = whisper_context_default_params();
    params.use_gpu = false;
    whisper_context * ctx = whisper_init_from_file_with_params(model.c_str(), params);
    if (ctx == nullptr) return 0;
    auto * h = new Handle();
    h->ctx = ctx;
    return reinterpret_cast<jlong>(h);
}

// UTF-8 bytes rather than a jstring: NewStringUTF wants modified UTF-8 and
// would mangle anything outside the basic plane.
extern "C" JNIEXPORT jbyteArray JNICALL
Java_io_github_yusufipk_dikte_whisper_WhisperLib_transcribe(
        JNIEnv * env, jobject, jlong handle, jobject samples, jint count,
        jstring language, jstring prompt, jint threads) {
    auto * h = reinterpret_cast<Handle *>(handle);
    if (h == nullptr || h->ctx == nullptr) {
        fail(env, "no model");
        return nullptr;
    }
    // A direct buffer, so twelve minutes of audio is not copied once more.
    auto * pcm = static_cast<const float *>(env->GetDirectBufferAddress(samples));
    if (pcm == nullptr || count <= 0 || env->GetDirectBufferCapacity(samples) < count) {
        fail(env, "no audio");
        return nullptr;
    }
    std::string lang = string_of(env, language);
    std::string hint = string_of(env, prompt);

    whisper_full_params params = whisper_full_default_params(WHISPER_SAMPLING_GREEDY);
    params.n_threads = threads > 0 ? threads : 4;
    params.translate = false;
    // Timestamps stay on: with them whisper.cpp moves on from each 30 s
    // window at the last word it heard rather than at the window's edge, so a
    // word across the edge is neither cut nor heard twice. Only the text is read.
    params.no_timestamps = false;
    params.print_progress = false;
    params.print_realtime = false;
    params.print_special = false;
    params.print_timestamps = false;
    params.suppress_nst = true;
    params.language = lang.empty() ? "auto" : lang.c_str();
    params.detect_language = false;
    params.initial_prompt = hint.empty() ? nullptr : hint.c_str();
    params.abort_callback = [](void * data) {
        return static_cast<Handle *>(data)->abort.load();
    };
    params.abort_callback_user_data = h;

    int rc = whisper_full(h->ctx, params, pcm, count);
    if (h->abort.load()) {
        fail(env, "aborted");
        return nullptr;
    }
    if (rc != 0) {
        fail(env, "whisper_full failed");
        return nullptr;
    }
    std::string text;
    const int n = whisper_full_n_segments(h->ctx);
    for (int i = 0; i < n; i++) {
        const char * segment = whisper_full_get_segment_text(h->ctx, i);
        if (segment != nullptr) text += segment;
    }
    jbyteArray out = env->NewByteArray(static_cast<jsize>(text.size()));
    if (out != nullptr) {
        env->SetByteArrayRegion(out, 0, static_cast<jsize>(text.size()),
                                reinterpret_cast<const jbyte *>(text.data()));
    }
    return out;
}

// Clears an abort left over from an earlier run; called before each run
// starts, so an abort that arrives while it starts up is not lost.
extern "C" JNIEXPORT void JNICALL
Java_io_github_yusufipk_dikte_whisper_WhisperLib_reset(JNIEnv *, jobject, jlong handle) {
    auto * h = reinterpret_cast<Handle *>(handle);
    if (h != nullptr) h->abort.store(false);
}

extern "C" JNIEXPORT void JNICALL
Java_io_github_yusufipk_dikte_whisper_WhisperLib_abort(JNIEnv *, jobject, jlong handle) {
    auto * h = reinterpret_cast<Handle *>(handle);
    if (h != nullptr) h->abort.store(true);
}

extern "C" JNIEXPORT void JNICALL
Java_io_github_yusufipk_dikte_whisper_WhisperLib_free(JNIEnv *, jobject, jlong handle) {
    auto * h = reinterpret_cast<Handle *>(handle);
    if (h == nullptr) return;
    if (h->ctx != nullptr) whisper_free(h->ctx);
    delete h;
}
