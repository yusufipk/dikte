package io.github.yusufipk.dikte

import android.content.Context
import android.os.Handler
import android.os.Looper
import io.github.yusufipk.dikte.llama.LlamaLib
import io.github.yusufipk.dikte.whisper.WhisperLib
import java.io.File
import java.util.concurrent.locks.ReentrantLock
import kotlin.concurrent.withLock

/** Why a step that runs on the phone could not. */
enum class OnDeviceFailure { UNSUPPORTED, NO_MODEL, LOW_MEMORY, FOREGROUND, UNAVAILABLE, FAILED }

class OnDeviceException(val failure: OnDeviceFailure, detail: String = "") : Exception(detail)

/**
 * A native model kept loaded between dictations that come close together, and
 * freed once it has sat unused for [idleMs]: a model in memory is memory the
 * rest of the phone does not have.
 *
 * One run at a time: a second one while the first is still going (a run the
 * user gave up on keeps going until the abort reaches it) is refused rather
 * than allowed onto the same native context. Loading, freeing and aborting
 * share one lock, so a model is never freed while it runs and an abort never
 * reaches a freed handle. The calls from the main thread (the idle timer,
 * the system asking for memory, an abort) only try the lock, so a model
 * being loaded never holds the main thread up; an abort that misses is
 * caught by the run's own check of [Abort.aborted].
 */
class Resident(
    private val idleMs: Long,
    private val load: (File) -> Long,
    private val free: (Long) -> Unit,
    private val reset: (Long) -> Unit,
) {
    private val lock = ReentrantLock()
    private val timer = Handler(Looper.getMainLooper())
    private var file: File? = null
    private var handle = 0L
    private var busy = false
    private val idle = Runnable { release() }

    /** Whether [f] is the model in memory right now, so no memory check is needed. */
    fun holds(f: File) = lock.withLock { handle != 0L && file == f }

    fun <R> use(f: File, block: (Long) -> R): R {
        val h = lock.withLock {
            if (busy) throw OnDeviceException(OnDeviceFailure.FAILED, "busy")
            timer.removeCallbacks(idle)
            if (handle == 0L || file != f) {
                drop()
                val loaded = load(f)
                if (loaded == 0L) throw OnDeviceException(OnDeviceFailure.FAILED, "load")
                handle = loaded
                file = f
            }
            reset(handle)
            busy = true
            handle
        }
        try {
            return block(h)
        } finally {
            lock.withLock {
                busy = false
                timer.postDelayed(idle, idleMs)
            }
        }
    }

    /** Runs [action] on [h] only while that handle is loaded and in use. */
    fun whileRunning(h: Long, action: (Long) -> Unit) {
        if (!lock.tryLock()) return
        try {
            if (handle == h && busy) action(h)
        } finally {
            lock.unlock()
        }
    }

    /** Frees the model now, unless a run is using it or it is being loaded. */
    fun release() {
        if (!lock.tryLock()) return
        try {
            if (!busy) drop()
        } finally {
            lock.unlock()
        }
    }

    private fun drop() {
        if (handle != 0L) free(handle)
        handle = 0L
        file = null
    }
}

/** Transcription with whisper.cpp and a downloaded model. */
object LocalWhisper {
    private val resident = Resident(60_000, { WhisperLib.init(it.path) }, { WhisperLib.free(it) }, { WhisperLib.reset(it) })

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
    private val resident = Resident(30_000, { LlamaLib.load(it.path) }, { LlamaLib.free(it) }, { LlamaLib.reset(it) })

    fun release() = resident.release()

    fun cleanup(context: Context, model: LocalModel, system: String, text: String, abort: Abort): String {
        if (!Device.nativeSupported || !LlamaLib.loaded) throw OnDeviceException(OnDeviceFailure.UNSUPPORTED)
        val store = ModelStore(context)
        val file = store.file(model)
        if (!store.has(model)) throw OnDeviceException(OnDeviceFailure.NO_MODEL)
        if (!resident.holds(file)) {
            // The transcription is done by now; its model gives way to this one.
            LocalWhisper.release()
            val (available, low) = Device.memory(context)
            if (!MemoryGuard.enough(available, low, model)) throw OnDeviceException(OnDeviceFailure.LOW_MEMORY)
        }
        val reply = resident.use(file) { h ->
            abort.onAbort { resident.whileRunning(h) { LlamaLib.abort(it) } }
            try {
                if (abort.aborted) throw OnDeviceException(OnDeviceFailure.FAILED, "aborted")
                LlamaLib.generate(h, system.toByteArray(Charsets.UTF_8),
                    Prompts.wrap(Prompts.withoutControlTokens(text)).toByteArray(Charsets.UTF_8), Device.threads)
            } catch (e: IllegalStateException) {
                throw OnDeviceException(OnDeviceFailure.FAILED, e.message.orEmpty())
            } finally {
                abort.onAbort(null)
            }
        }
        return Prompts.unwrap(String(reply, Charsets.UTF_8))
    }
}
