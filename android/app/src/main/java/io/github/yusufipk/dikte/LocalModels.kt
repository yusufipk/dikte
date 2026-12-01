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
    ;

    companion object {
        fun of(kind: ModelKind) = entries.filter { it.kind == kind }

        /** The stored choice, or the default for that kind when there is none. */
        fun of(name: String?, kind: ModelKind): LocalModel =
            entries.firstOrNull { it.name == name && it.kind == kind } ?: default(kind)

        fun default(kind: ModelKind): LocalModel = when (kind) {
            ModelKind.WHISPER -> WHISPER_BASE
            ModelKind.LLM -> of(kind).first()
        }
    }
}

private const val WHISPER_REPO =
    "https://huggingface.co/ggerganov/whisper.cpp/resolve/5359861c739e955e79d9a303bcbc70fb988958b1"
