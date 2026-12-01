package io.github.yusufipk.dikte

import java.io.File
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.nio.FloatBuffer

/**
 * The recording as whisper.cpp wants it: 32-bit floats in -1..1. [Recorder]
 * already writes 16 kHz mono 16-bit little-endian PCM behind a 44-byte WAV
 * header, so only the sample format changes, not the rate or the channels.
 */
object Pcm {
    const val HEADER = 44

    /** Converts [bytes] bytes of 16-bit little-endian samples from [src] into [dst]. */
    fun toFloat(src: ByteArray, bytes: Int, dst: FloatBuffer) {
        var i = 0
        while (i + 1 < bytes) {
            val sample = (src[i].toInt() and 0xff) or (src[i + 1].toInt() shl 8)
            dst.put(sample.toShort() / 32768f)
            i += 2
        }
    }

    /**
     * The samples of one of the app's own WAV files, in a direct buffer the
     * native side reads without a copy, and how many there are.
     */
    fun read(wav: File): Pair<FloatBuffer, Int> {
        val count = ((wav.length() - HEADER).coerceAtLeast(0) / 2).toInt()
        val out = ByteBuffer.allocateDirect(count * 4).order(ByteOrder.nativeOrder()).asFloatBuffer()
        wav.inputStream().buffered().use { input ->
            var skip = HEADER.toLong()
            while (skip > 0) {
                val n = input.skip(skip)
                if (n <= 0) break
                skip -= n
            }
            val chunk = ByteArray(64 * 1024)
            var left = count * 2
            while (left > 0) {
                val n = input.read(chunk, 0, minOf(chunk.size, left))
                if (n <= 0) break
                // An odd read leaves half a sample; carry it into the next one.
                val even = n - n % 2
                toFloat(chunk, even, out)
                left -= even
                if (even != n) {
                    val next = input.read()
                    if (next < 0) break
                    toFloat(byteArrayOf(chunk[n - 1], next.toByte()), 2, out)
                    left -= 2
                }
            }
        }
        val got = out.position()
        out.rewind()
        return out to got
    }
}
