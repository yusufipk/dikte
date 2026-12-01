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

    // Instruction models for the cleanup, Q4_K_M GGUF from Unsloth's
    // conversions: Qwen3.5 4B (revision e87f1764) by default, the 2B
    // (revision f6d5376b) for phones short on memory. The 0.8B is not
    // offered: on Turkish dictation it rarely produced a usable cleanup.
    QWEN35_4B(ModelKind.LLM, "Qwen3.5 4B", "Qwen3.5-4B-Q4_K_M.gguf",
        "https://huggingface.co/unsloth/Qwen3.5-4B-GGUF/resolve/e87f176479d0855a907a41277aca2f8ee7a09523/Qwen3.5-4B-Q4_K_M.gguf",
        2_740_937_888, "00fe7986ff5f6b463e62455821146049db6f9313603938a70800d1fb69ef11a4", 900 * MB),
    QWEN35_2B(ModelKind.LLM, "Qwen3.5 2B", "Qwen3.5-2B-Q4_K_M.gguf",
        "https://huggingface.co/unsloth/Qwen3.5-2B-GGUF/resolve/f6d5376be1edb4d416d56da11e5397a961aca8ae/Qwen3.5-2B-Q4_K_M.gguf",
        1_280_835_840, "aaf42c8b7c3cab2bf3d69c355048d4a0ee9973d48f16c731c0520ee914699223", 600 * MB),
    ;

    companion object {
        fun of(kind: ModelKind) = entries.filter { it.kind == kind }

        /** Entries an update dropped, mapped to the closest one still offered. */
        private val replaced = mapOf("QWEN35_08B" to "QWEN35_2B")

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
