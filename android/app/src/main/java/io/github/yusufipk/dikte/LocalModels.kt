package io.github.yusufipk.dikte

/** What a downloaded model is for. */
enum class ModelKind(val key: String) { WHISPER("whisper"), LLM("llm") }

private const val MB = 1_000_000L

/**
 * The models the app can download. None ships in the APK. Each one is fetched
 * from a fixed revision of its Hugging Face repository and kept only when its
 * size and SHA-256 match the ones written here, which are the hashes the
 * repository itself lists for those files.
 *
 * [workBytes] is a rough figure for the memory a run needs beyond the file
 * itself, used to refuse a load on a phone that is clearly short of it.
 */
enum class LocalModel(
    val kind: ModelKind,
    val label: String,
    val fileName: String,
    val url: String,
    val bytes: Long,
    val sha256: String,
    val workBytes: Long,
) {
    // Multilingual whisper models (not the .en ones), quantised to q5_1, from
    // the whisper.cpp project's own repository at revision 5359861c.
    WHISPER_TINY(ModelKind.WHISPER, "Tiny", "ggml-tiny-q5_1.bin",
        "$WHISPER_REPO/ggml-tiny-q5_1.bin", 32_152_673,
        "818710568da3ca15689e31a743197b520007872ff9576237bda97bd1b469c3d7", 150 * MB),
    WHISPER_BASE(ModelKind.WHISPER, "Base", "ggml-base-q5_1.bin",
        "$WHISPER_REPO/ggml-base-q5_1.bin", 59_707_625,
        "422f1ae452ade6f30a004d7e5c6a43195e4433bc370bf23fac9cc591f01a8898", 250 * MB),
    WHISPER_SMALL(ModelKind.WHISPER, "Small", "ggml-small-q5_1.bin",
        "$WHISPER_REPO/ggml-small-q5_1.bin", 190_085_487,
        "ae85e4a935d7a567bd102fe55afc16bb595bdb618e11b2fc7591bc08120411bb", 500 * MB),

    // Instruction models for the cleanup. Qwen3.5 2B from Unsloth's
    // conversion at revision f6d5376b; the 0.8B for phones short on memory
    // from llama.cpp's own ggml-org conversion at revision 1c0b5292. The 4B
    // cleaned Turkish dictation only a little better and far slower.
    QWEN35_2B(ModelKind.LLM, "Qwen3.5 2B", "Qwen3.5-2B-Q4_K_M.gguf",
        "https://huggingface.co/unsloth/Qwen3.5-2B-GGUF/resolve/f6d5376be1edb4d416d56da11e5397a961aca8ae/Qwen3.5-2B-Q4_K_M.gguf",
        1_280_835_840, "aaf42c8b7c3cab2bf3d69c355048d4a0ee9973d48f16c731c0520ee914699223", 600 * MB),
    QWEN35_08B(ModelKind.LLM, "Qwen3.5 0.8B", "Qwen3.5-0.8B-Q4_0.gguf",
        "https://huggingface.co/ggml-org/Qwen3.5-0.8B-GGUF/resolve/1c0b5292de5ccd62235595d1557c0d70d46c3d9d/Qwen3.5-0.8B-Q4_0.gguf",
        563_036_064, "57d1997790d1744fba5b40a7317df71ea5e2acee28c47e78f0cce39c0703f8cf", 400 * MB),
    ;

    companion object {
        fun of(kind: ModelKind) = entries.filter { it.kind == kind }

        /** Entries an update dropped, mapped to the closest one still offered. */
        private val replaced = mapOf("QWEN35_4B" to "QWEN35_2B")

        /**
         * The stored choice. Without one, a model of that kind already on the
         * phone, so changing the default does not leave an update without a
         * cleanup model; failing that, the default.
         */
        fun of(name: String?, kind: ModelKind, downloaded: (LocalModel) -> Boolean = { false }): LocalModel {
            val stored = replaced[name] ?: name
            return entries.firstOrNull { it.name == stored && it.kind == kind }
                ?: default(kind).takeIf(downloaded)
                ?: of(kind).firstOrNull(downloaded)
                ?: default(kind)
        }

        fun default(kind: ModelKind): LocalModel = when (kind) {
            ModelKind.WHISPER -> WHISPER_BASE
            ModelKind.LLM -> of(kind).first()
        }
    }
}

private const val WHISPER_REPO =
    "https://huggingface.co/ggerganov/whisper.cpp/resolve/5359861c739e955e79d9a303bcbc70fb988958b1"
