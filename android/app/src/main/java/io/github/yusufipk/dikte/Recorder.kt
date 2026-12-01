package io.github.yusufipk.dikte

import android.annotation.SuppressLint
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.MediaRecorder
import java.io.File
import java.io.RandomAccessFile
import kotlin.math.sqrt

/**
 * 16 kHz mono 16-bit PCM straight into a WAV file: what every transcription
 * endpoint takes, and small enough that twelve minutes stays under the 25 MB
 * OpenAI and Groq accept.
 */
class Recorder(private val file: File, private val onLevel: (Float) -> Unit) {
    companion object {
        const val RATE = 16_000
        const val MAX_SECONDS = 12 * 60
        private const val HEADER = 44
    }

    @Volatile private var running = false
    private var thread: Thread? = null
    private var record: AudioRecord? = null
    var bytes = 0L
        private set

    val seconds get() = bytes / 2.0 / RATE

    /** Called when the length cap is reached, so the caller can stop and send. */
    var onLimit: (() -> Unit)? = null

    /** Called when the microphone or the file gives out mid-recording. */
    var onError: (() -> Unit)? = null

    @SuppressLint("MissingPermission") // checked before the bubble is shown
    fun start() {
        val min = AudioRecord.getMinBufferSize(RATE, AudioFormat.CHANNEL_IN_MONO,
            AudioFormat.ENCODING_PCM_16BIT)
        val size = maxOf(min, RATE) // half a second
        val rec = AudioRecord(MediaRecorder.AudioSource.VOICE_RECOGNITION, RATE,
            AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT, size)
        if (rec.state != AudioRecord.STATE_INITIALIZED) {
            rec.release()
            throw IllegalStateException("microphone unavailable")
        }
        try {
            rec.startRecording()
        } catch (e: IllegalStateException) {
            rec.release()
            throw e
        }
        // Older Android hands a busy microphone over as silence rather than
        // an error; this is where that shows.
        if (rec.recordingState != AudioRecord.RECORDSTATE_RECORDING) {
            rec.release()
            throw IllegalStateException("microphone busy")
        }
        record = rec
        bytes = 0
        running = true
        thread = Thread({ loop(rec, size) }, "dikte-recorder").also { it.start() }
    }

    private fun loop(rec: AudioRecord, size: Int) {
        try {
            write(rec, size)
        } catch (e: java.io.IOException) {
            running = false
            onError?.invoke()
        }
    }

    private fun write(rec: AudioRecord, size: Int) {
        val buffer = ShortArray(size / 4)
        val raw = ByteArray(buffer.size * 2)
        RandomAccessFile(file, "rw").use { out ->
            out.setLength(0)
            out.write(ByteArray(HEADER))
            while (running) {
                val n = rec.read(buffer, 0, buffer.size)
                if (n == 0) continue
                if (n < 0) {
                    // The microphone went away (another app took it, or the
                    // audio server restarted). What was heard so far is kept.
                    running = false
                    onError?.invoke()
                    break
                }
                var sum = 0.0
                for (i in 0 until n) {
                    val v = buffer[i].toInt()
                    raw[2 * i] = (v and 0xff).toByte()
                    raw[2 * i + 1] = (v shr 8 and 0xff).toByte()
                    sum += v.toDouble() * v
                }
                out.write(raw, 0, n * 2)
                bytes += n * 2
                onLevel((sqrt(sum / n) / 6000.0).toFloat().coerceIn(0f, 1f))
                if (seconds >= MAX_SECONDS) {
                    running = false
                    onLimit?.invoke()
                }
            }
            out.seek(0)
            out.write(header(bytes))
        }
    }

    /** Stops and waits for the file to be finished. */
    fun stop() {
        running = false
        thread?.join(2_000)
        thread = null
        record?.let {
            try { it.stop() } catch (_: IllegalStateException) {}
            it.release()
        }
        record = null
    }
}

fun header(dataBytes: Long): ByteArray {
    val rate = Recorder.RATE
    val b = java.nio.ByteBuffer.allocate(44).order(java.nio.ByteOrder.LITTLE_ENDIAN)
    b.put("RIFF".toByteArray()).putInt((36 + dataBytes).toInt())
    b.put("WAVE".toByteArray()).put("fmt ".toByteArray())
    b.putInt(16).putShort(1).putShort(1).putInt(rate).putInt(rate * 2)
    b.putShort(2).putShort(16)
    b.put("data".toByteArray()).putInt(dataBytes.toInt())
    return b.array()
}
