package io.github.yusufipk.dikte

import android.content.Context
import android.os.Handler
import android.os.Looper
import io.github.yusufipk.dikte.llama.LlamaLib
import io.github.yusufipk.dikte.whisper.WhisperLib
import java.io.File

/** Why a step that runs on the phone could not. */
enum class OnDeviceFailure { UNSUPPORTED, NO_MODEL, LOW_MEMORY, FOREGROUND, UNAVAILABLE, FAILED }

class OnDeviceException(val failure: OnDeviceFailure, detail: String = "") : Exception(detail)

/**
 * A native model kept loaded between dictations that come close together, and
 * freed once it has sat unused for [idleMs]: a model in memory is memory the
 * rest of the phone does not have.
 *
 * Loading, freeing and aborting all take the same lock, so a model is never
 * freed while it runs and an abort never reaches a freed handle.
 */
class Resident(
    private val idleMs: Long,
    private val load: (File) -> Long,
    private val free: (Long) -> Unit,
) {
    private val timer = Handler(Looper.getMainLooper())
    private var file: File? = null
    private var handle = 0L
    private var users = 0
    private val idle = Runnable { release() }

    /** Whether [f] is the model in memory right now, so no memory check is needed. */
    @Synchronized
    fun holds(f: File) = handle != 0L && file == f

    fun <R> use(f: File, block: (Long) -> R): R {
        val h = synchronized(this) {
            timer.removeCallbacks(idle)
            if (handle == 0L || file != f) {
                if (users > 0) throw OnDeviceException(OnDeviceFailure.FAILED, "busy")
                drop()
                val loaded = load(f)
                if (loaded == 0L) throw OnDeviceException(OnDeviceFailure.FAILED, "load")
                handle = loaded
                file = f
            }
            users++
            handle
        }
        try {
            return block(h)
        } finally {
            synchronized(this) {
                users--
                if (users == 0) timer.postDelayed(idle, idleMs)
            }
        }
    }

    /** Runs [action] on [h] only while that handle is loaded and in use. */
    @Synchronized
    fun whileRunning(h: Long, action: (Long) -> Unit) {
        if (handle == h && users > 0) action(h)
    }

    /** Frees the model now, unless a run is using it. */
    @Synchronized
    fun release() {
        if (users == 0) drop()
    }

    private fun drop() {
        if (handle != 0L) free(handle)
        handle = 0L
        file = null
    }
}

/** Transcription with whisper.cpp and a downloaded model. */
object LocalWhisper {
    private val resident = Resident(60_000, { WhisperLib.init(it.path) }, { WhisperLib.free(it) })

    fun release() = resident.release()

    fun transcribe(context: Context, s: DictationSettings, wav: File, abort: Abort): String {
        val model = s.whisperModel
        if (!Device.nativeSupported || !WhisperLib.loaded) throw OnDeviceException(OnDeviceFailure.UNSUPPORTED)
        val store = ModelStore(context)
        val file = store.file(model)
        if (!store.has(model)) throw OnDeviceException(OnDeviceFailure.NO_MODEL)
        if (!resident.holds(file)) {
            val (available, low) = Device.memory(context)
            if (!MemoryGuard.enough(available, low, model)) throw OnDeviceException(OnDeviceFailure.LOW_MEMORY)
        }
        val (samples, count) = Pcm.read(wav)
        val language = if (s.language == "tr" || s.language == "en") s.language else "auto"
        val text = resident.use(file) { h ->
            abort.onAbort { resident.whileRunning(h) { WhisperLib.abort(it) } }
            try {
                if (abort.aborted) throw OnDeviceException(OnDeviceFailure.FAILED, "aborted")
                WhisperLib.transcribe(h, samples, count, language, Api.hint(s.dictionary), Device.threads)
            } catch (e: IllegalStateException) {
                throw OnDeviceException(OnDeviceFailure.FAILED, e.message.orEmpty())
            } finally {
                abort.onAbort(null)
            }
        }
        return String(text, Charsets.UTF_8).trim().ifEmpty { throw OnDeviceException(OnDeviceFailure.FAILED, "empty") }
    }
}

/**
 * Cleanup with llama.cpp and a downloaded instruction model. The model holds
 * a gigabyte or more, so it is freed half a minute after its last use.
 */
object LocalLlm {
    private val resident = Resident(30_000, { LlamaLib.load(it.path) }, { LlamaLib.free(it) })

    fun release() = resident.release()

    fun cleanup(context: Context, model: LocalModel, system: String, text: String, abort: Abort): String {
        if (!Device.nativeSupported || !LlamaLib.loaded) throw OnDeviceException(OnDeviceFailure.UNSUPPORTED)
        val store = ModelStore(context)
        val file = store.file(model)
        if (!store.has(model)) throw OnDeviceException(OnDeviceFailure.NO_MODEL)
        if (!resident.holds(file)) {
            val (available, low) = Device.memory(context)
            if (!MemoryGuard.enough(available, low, model)) throw OnDeviceException(OnDeviceFailure.LOW_MEMORY)
        }
        val reply = resident.use(file) { h ->
            abort.onAbort { resident.whileRunning(h) { LlamaLib.abort(it) } }
            try {
                if (abort.aborted) throw OnDeviceException(OnDeviceFailure.FAILED, "aborted")
                LlamaLib.generate(h, system.toByteArray(Charsets.UTF_8),
                    Prompts.wrap(text).toByteArray(Charsets.UTF_8), Device.threads)
            } catch (e: IllegalStateException) {
                throw OnDeviceException(OnDeviceFailure.FAILED, e.message.orEmpty())
            } finally {
                abort.onAbort(null)
            }
        }
        return Prompts.unwrap(String(reply, Charsets.UTF_8))
    }
}
