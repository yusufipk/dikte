package io.github.yusufipk.dikte

import android.content.Context
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import java.io.File
import java.io.IOException
import java.io.InputStream
import java.net.HttpURLConnection
import java.net.URL
import java.security.MessageDigest

/** Why a download did not end with a usable model. */
enum class DownloadFailure { NETWORK, NO_SPACE, CORRUPT, CANCELLED }

class DownloadException(val failure: DownloadFailure) : Exception(failure.name)

/** What the settings screen shows for one model. */
sealed interface DownloadState {
    data class Running(val done: Long, val total: Long) : DownloadState
    data class Failed(val failure: DownloadFailure) : DownloadState
}

/**
 * The downloaded models, in the app's private files directory: nothing else
 * on the phone can read them, and the backup rules keep them out of backups
 * and device transfers (they can be downloaded again).
 */
class ModelStore(val dir: File) {
    constructor(context: Context) : this(File(context.applicationContext.filesDir, "models"))

    fun file(m: LocalModel) = File(dir, m.fileName)

    /**
     * A file is only ever renamed into place after its hash matched, so the
     * size is enough to tell a finished download from a missing one here.
     */
    fun has(m: LocalModel) = file(m).length() == m.bytes

    fun delete(m: LocalModel) {
        file(m).delete()
        part(m).delete()
    }

    private fun part(m: LocalModel) = File(dir, m.fileName + ".part")

    /**
     * Fetches [m] into place, or throws [DownloadException] and leaves nothing
     * behind. [open] gives the response body and its length (-1 when unknown).
     */
    fun download(
        m: LocalModel,
        open: (String) -> Pair<InputStream, Long> = ::httpOpen,
        progress: (Long) -> Unit = {},
        cancelled: () -> Boolean = { false },
    ) {
        dir.mkdirs()
        val part = part(m)
        part.delete()
        // Room for the file and a little to spare, so a full phone is told
        // before the download rather than after most of it.
        if (dir.usableSpace in 0 until m.bytes + 64 * 1_000_000L) {
            throw DownloadException(DownloadFailure.NO_SPACE)
        }
        try {
            val (body, length) = try {
                open(m.url)
            } catch (e: IOException) {
                throw DownloadException(DownloadFailure.NETWORK)
            }
            if (length >= 0 && length != m.bytes) {
                body.close()
                throw DownloadException(DownloadFailure.CORRUPT)
            }
            val hash = body.use { input ->
                part.outputStream().use { out -> copyAndHash(input, out, m.bytes, progress, cancelled) }
            }
            if (part.length() != m.bytes || !hash.equals(m.sha256, ignoreCase = true)) {
                throw DownloadException(DownloadFailure.CORRUPT)
            }
            // A cancel (or a delete) that came in while the hash was checked wins.
            if (cancelled()) throw DownloadException(DownloadFailure.CANCELLED)
            if (!part.renameTo(file(m))) throw DownloadException(DownloadFailure.NO_SPACE)
        } catch (e: DownloadException) {
            part.delete()
            throw e
        } catch (e: IOException) {
            part.delete()
            throw DownloadException(DownloadFailure.NETWORK)
        }
    }

    companion object {
        private const val USER_AGENT = "dikte-android/1.0 (+https://github.com/yusufipk/dikte)"

        /**
         * Copies at most [limit] bytes and returns their SHA-256 in hex. A body
         * longer than the expected file is cut off there, which then fails the
         * size check instead of filling the phone.
         */
        fun copyAndHash(input: InputStream, out: java.io.OutputStream, limit: Long,
                        progress: (Long) -> Unit, cancelled: () -> Boolean): String {
            val digest = MessageDigest.getInstance("SHA-256")
            val buffer = ByteArray(64 * 1024)
            var done = 0L
            var reported = 0L
            while (true) {
                if (cancelled()) throw DownloadException(DownloadFailure.CANCELLED)
                val n = input.read(buffer)
                if (n < 0) break
                if (done + n > limit) throw DownloadException(DownloadFailure.CORRUPT)
                digest.update(buffer, 0, n)
                out.write(buffer, 0, n)
                done += n
                if (done - reported >= 1_000_000L) {
                    reported = done
                    progress(done)
                }
            }
            progress(done)
            return digest.digest().joinToString("") { "%02x".format(it) }
        }

        private fun httpOpen(url: String): Pair<InputStream, Long> {
            val conn = URL(url).openConnection() as HttpURLConnection
            conn.connectTimeout = 15_000
            conn.readTimeout = 60_000
            conn.instanceFollowRedirects = true
            conn.setRequestProperty("User-Agent", USER_AGENT)
            val code = conn.responseCode
            if (code != 200) {
                conn.disconnect()
                throw IOException("HTTP $code")
            }
            return conn.inputStream to conn.contentLengthLong
        }
    }
}

/**
 * Downloads that outlive the settings screen: leaving it and coming back shows
 * the same progress. One download per model at a time: a new one, or a
 * delete, waits for a cancelled one to have stopped, since both use the same
 * files.
 */
object Downloads {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val jobs = mutableMapOf<LocalModel, Job>()
    private val _state = MutableStateFlow<Map<LocalModel, DownloadState>>(emptyMap())
    val state: StateFlow<Map<LocalModel, DownloadState>> = _state

    /** Bumped when a model appears or goes, so the screen reads the files again. */
    private val _changes = MutableStateFlow(0)
    val changes: StateFlow<Int> = _changes

    @Synchronized
    fun start(context: Context, m: LocalModel) {
        val before = jobs[m]
        if (before != null && before.isActive && !before.isCancelled) return
        val store = ModelStore(context)
        _state.update { it + (m to DownloadState.Running(0, m.bytes)) }
        // Started only once it is in the map, so even an instant failure is
        // reported as this attempt's.
        val job = scope.launch(start = CoroutineStart.LAZY) {
            before?.join()
            val self = coroutineContext[Job]
            // Only the newest attempt may write the state a model shows.
            fun report(change: (Map<LocalModel, DownloadState>) -> Map<LocalModel, DownloadState>) {
                synchronized(this@Downloads) { if (jobs[m] === self) _state.update(change) }
            }
            try {
                store.download(m,
                    progress = { done -> report { it + (m to DownloadState.Running(done, m.bytes)) } },
                    cancelled = { !isActive })
                report { it - m }
            } catch (e: DownloadException) {
                report {
                    if (e.failure == DownloadFailure.CANCELLED) it - m
                    else it + (m to DownloadState.Failed(e.failure))
                }
            } finally {
                synchronized(this@Downloads) { if (jobs[m] === self) jobs.remove(m) }
                _changes.update { it + 1 }
            }
        }
        jobs[m] = job
        job.start()
    }

    @Synchronized
    fun cancel(m: LocalModel) {
        jobs[m]?.cancel()
        _state.update { it - m }
    }

    fun delete(context: Context, m: LocalModel) {
        val running = synchronized(this) {
            cancel(m)
            jobs[m]
        }
        scope.launch {
            running?.join()
            ModelStore(context).delete(m)
            _changes.update { it + 1 }
        }
    }

    /**
     * What a download killed with the app left behind, and the files of
     * models an update dropped from the catalogue.
     */
    fun sweep(context: Context) {
        scope.launch {
            val busy = synchronized(this@Downloads) { jobs.values.any { !it.isCompleted } }
            if (!busy) ModelStore(context).dir.listFiles { f -> stale(f.name) }?.forEach { it.delete() }
        }
    }

    fun stale(name: String) = name.endsWith(".part") || LocalModel.entries.none { it.fileName == name }
}
