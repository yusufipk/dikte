package io.github.yusufipk.dikte.llama

/**
 * llama.cpp, built for arm64 phones with ARMv8.2 dot product and half floats.
 * Only the JNI calls live here; the app decides when a model is loaded, used
 * and freed. A handle is never used from two threads at once, except for
 * [abort], which only sets a flag the running call reads.
 */
object LlamaLib {
    /** False on a phone the library was not built for, instead of a crash. */
    val loaded: Boolean by lazy {
        try {
            System.loadLibrary("dikte_llama")
            true
        } catch (e: UnsatisfiedLinkError) {
            false
        }
    }

    /** A handle for [generate], or 0 when the file is not a model llama.cpp can read. */
    external fun load(path: String): Long

    /**
     * The model's answer to [system] and [user] (both UTF-8), as UTF-8, decoded
     * greedily. Throws IllegalStateException when it fails, runs past a length
     * cap or is aborted.
     */
    external fun generate(handle: Long, system: ByteArray, user: ByteArray, threads: Int): ByteArray

    /** Clears an earlier abort; called before every run. */
    external fun reset(handle: Long)

    external fun abort(handle: Long)

    external fun free(handle: Long)
}
