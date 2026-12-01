package io.github.yusufipk.dikte.whisper

import java.nio.FloatBuffer

/**
 * whisper.cpp, built for arm64 phones with ARMv8.2 dot product and half
 * floats. Only the JNI calls live here; the app decides when a model is
 * loaded, used and freed. A handle is never used from two threads at once,
 * except for [abort], which only sets a flag the running call reads.
 */
object WhisperLib {
    /** False on a phone the library was not built for, instead of a crash. */
    val loaded: Boolean by lazy {
        try {
            System.loadLibrary("dikte_whisper")
            true
        } catch (e: UnsatisfiedLinkError) {
            false
        }
    }

    /** A handle for [transcribe], or 0 when the file is not a model whisper.cpp can read. */
    external fun init(path: String): Long

    /**
     * The text of [count] samples of 16 kHz mono audio in a direct buffer, as
     * UTF-8. [language] is a two-letter code or "auto"; [prompt] steers the
     * spelling of names. Throws IllegalStateException when it fails or is
     * aborted.
     */
    external fun transcribe(handle: Long, samples: FloatBuffer, count: Int, language: String,
                            prompt: String, threads: Int): ByteArray

    /** Clears an earlier abort; called before every run. */
    external fun reset(handle: Long)

    external fun abort(handle: Long)

    external fun free(handle: Long)
}
