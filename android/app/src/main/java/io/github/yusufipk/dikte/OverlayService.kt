package io.github.yusufipk.dikte

import android.annotation.SuppressLint
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.graphics.PixelFormat
import android.os.Build
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.view.Gravity
import android.view.MotionEvent
import android.view.ViewConfiguration
import android.view.WindowManager
import android.widget.Toast
import androidx.core.app.NotificationCompat
import androidx.core.app.ServiceCompat
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.io.File
import kotlin.math.abs

/**
 * Keeps the bubble on screen over every other app. A foreground service of the
 * microphone type, started while the app itself is on screen: that is what lets
 * a tap on the bubble open the microphone later, from behind another app.
 */
class OverlayService : Service() {
    companion object {
        // A channel's importance cannot be raised once it exists, so the
        // quieter first one is replaced rather than changed.
        private const val CHANNEL = "bubble_v2"
        private const val OLD_CHANNEL = "bubble"
        private const val NOTIFICATION = 1
        const val ACTION_CLOSE = "io.github.yusufipk.dikte.CLOSE"
        const val ACTION_SHOW = "io.github.yusufipk.dikte.SHOW"
        const val ACTION_HIDE = "io.github.yusufipk.dikte.HIDE"
        const val ACTION_TOGGLE = "io.github.yusufipk.dikte.TOGGLE"
        // A recording quieter than this all the way through had nobody talking
        // in it, and a speech model handed silence tends to invent a sentence.
        // About -51 dBFS of RMS, near the desktop's floor: the voice source has
        // no gain control, so quiet speech has to get through.
        private const val SPEECH_PEAK = 0.015f
        private const val MIN_SECONDS = 0.5

        private val _running = MutableStateFlow(false)
        val running: StateFlow<Boolean> = _running
        // Whether the bubble is on screen. A hidden bubble keeps the service,
        // and with it the microphone, so it can come back from the
        // notification or the quick settings tile without opening the app.
        private val _visible = MutableStateFlow(false)
        val visible: StateFlow<Boolean> = _visible

        fun start(context: Context) {
            context.startForegroundService(Intent(context, OverlayService::class.java))
        }

        /** Shows, hides or flips the bubble of a service that is running. */
        fun send(context: Context, action: String) {
            context.startService(Intent(context, OverlayService::class.java).setAction(action))
        }

        fun stop(context: Context) {
            context.stopService(Intent(context, OverlayService::class.java))
        }
    }

    private val main = Handler(Looper.getMainLooper())
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main)
    private lateinit var windows: WindowManager
    private lateinit var bubble: BubbleView
    private lateinit var params: WindowManager.LayoutParams
    private lateinit var settings: Settings
    private var recorder: Recorder? = null
    // Each dictation has a file of its own, so a request given up on and still
    // returning in the background can never touch the next recording.
    private var recording: File? = null
    // A recording whose request failed, kept until it is sent again or
    // discarded: a dropped connection should not cost the dictation.
    private var pending: File? = null
    private var work: Job? = null
    private var abort: Abort? = null
    @Volatile private var peak = 0f
    private var foreground = false

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        settings = Settings(this)
        // Whatever a killed process left behind.
        cacheDir.listFiles { f -> f.name.startsWith("dictation") }?.forEach { it.delete() }
        windows = getSystemService(WINDOW_SERVICE) as WindowManager
        val manager = getSystemService(NotificationManager::class.java)
        manager.deleteNotificationChannel(OLD_CHANNEL)
        manager.createNotificationChannel(NotificationChannel(CHANNEL,
            getString(R.string.channel_bubble), NotificationManager.IMPORTANCE_LOW))
        createBubble()
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        // Only start() (no action) may bring the service up. A notification
        // button or the tile reaching a service that has just stopped would
        // otherwise create it again from the background, where Android 14
        // refuses a microphone service and the app would crash.
        if (!foreground && intent?.action != null) {
            stopSelf()
            return START_NOT_STICKY
        }
        when (intent?.action) {
            null -> show()
            ACTION_CLOSE -> stopSelf()
            ACTION_SHOW -> show()
            ACTION_HIDE -> hide()
            ACTION_TOGGLE -> if (_visible.value) hide() else show()
        }
        // Not restarted by the system after it is killed: the microphone may
        // only be opened by a service the user started from the app.
        return START_NOT_STICKY
    }

    override fun onDestroy() {
        recorder?.stop()
        recorder = null
        abort?.abort()
        scope.cancel()
        main.removeCallbacksAndMessages(null)
        if (::bubble.isInitialized && bubble.isAttachedToWindow) windows.removeView(bubble)
        recording?.delete()
        pending?.delete()
        LocalWhisper.release()
        LocalLlm.release()
        _running.value = false
        _visible.value = false
        DikteTile.refresh(this)
        super.onDestroy()
    }

    /**
     * The notification the foreground service has to show anyway, put to use:
     * tapping it brings a hidden bubble back, and its buttons hide or close it.
     */
    private fun notification(): Notification {
        fun action(code: Int, action: String) = PendingIntent.getService(this, code,
            Intent(this, OverlayService::class.java).setAction(action), PendingIntent.FLAG_IMMUTABLE)
        val shown = _visible.value
        return NotificationCompat.Builder(this, CHANNEL)
            .setSmallIcon(R.drawable.ic_notification)
            .setContentTitle(getString(if (shown) R.string.notification_shown else R.string.notification_hidden))
            .setContentText(getString(if (shown) R.string.notification_shown_text else R.string.notification_hidden_text))
            .setContentIntent(action(0, ACTION_TOGGLE))
            .addAction(0, getString(if (shown) R.string.hide_bubble else R.string.show_bubble),
                action(1, if (shown) ACTION_HIDE else ACTION_SHOW))
            .addAction(0, getString(R.string.close_bubble), action(2, ACTION_CLOSE))
            .setOngoing(true)
            .setSilent(true)
            .setShowWhen(false)
            .build()
    }

    private fun publish() {
        if (foreground) {
            getSystemService(NotificationManager::class.java).notify(NOTIFICATION, notification())
        } else {
            val type = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R)
                ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE else 0
            try {
                ServiceCompat.startForeground(this, NOTIFICATION, notification(), type)
            } catch (e: RuntimeException) {
                // Refused (no microphone permission, or started from the
                // background after all): nothing to run without it.
                stopSelf()
                return
            }
            foreground = true
            _running.value = true
        }
        DikteTile.refresh(this)
    }

    private fun show() {
        if (!bubble.isAttachedToWindow) {
            // Overlay permission can be taken away while the service runs; the
            // service then stays, hidden, rather than crash.
            try {
                windows.addView(bubble, params)
            } catch (e: Exception) {
                _visible.value = false
                publish()
                toast(R.string.overlay_missing)
                return
            }
            // The screen may have turned while it was hidden.
            bubble.post { settle() }
        }
        _visible.value = true
        publish()
    }

    private fun hide() {
        // A recording or a request in flight is not hidden away from the
        // only control that can stop it.
        if (bubble.state == BubbleState.RECORDING || bubble.state == BubbleState.WORKING) {
            toast(R.string.busy_hint)
            return
        }
        if (bubble.isAttachedToWindow) windows.removeView(bubble)
        _visible.value = false
        publish()
    }

    private fun createBubble() {
        bubble = BubbleView(this)
        val metrics = resources.displayMetrics
        params = WindowManager.LayoutParams(
            WindowManager.LayoutParams.WRAP_CONTENT,
            WindowManager.LayoutParams.WRAP_CONTENT,
            WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY,
            // Never focusable: the keyboard and the text field underneath stay
            // where they were, which is the whole point of dictating into them.
            WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE,
            PixelFormat.TRANSLUCENT,
        ).apply {
            gravity = Gravity.TOP or Gravity.START
            x = settings.bubbleX.takeIf { it >= 0 } ?: (metrics.widthPixels - (72 * metrics.density).toInt())
            y = settings.bubbleY.takeIf { it >= 0 } ?: (metrics.heightPixels / 3)
        }
        bubble.setOnTouchListener(DragListener())
    }

    @SuppressLint("ClickableViewAccessibility")
    private inner class DragListener : android.view.View.OnTouchListener {
        private val slop = ViewConfiguration.get(this@OverlayService).scaledTouchSlop
        // Twice the system's long press: a slightly slow tap to stop should
        // send the recording, not throw it away.
        private val longPress = 2 * ViewConfiguration.getLongPressTimeout().toLong()
        private var downX = 0f
        private var downY = 0f
        private var startX = 0
        private var startY = 0
        private var dragging = false
        private var held = false
        private val onHold = Runnable {
            held = true
            bubble.performHapticFeedback(android.view.HapticFeedbackConstants.LONG_PRESS)
            hold()
        }

        override fun onTouch(v: android.view.View, e: MotionEvent): Boolean {
            when (e.actionMasked) {
                MotionEvent.ACTION_DOWN -> {
                    downX = e.rawX; downY = e.rawY
                    startX = params.x; startY = params.y
                    dragging = false; held = false
                    main.postDelayed(onHold, longPress)
                }
                MotionEvent.ACTION_MOVE -> {
                    val dx = e.rawX - downX
                    val dy = e.rawY - downY
                    if (!dragging && (abs(dx) > slop || abs(dy) > slop)) {
                        dragging = true
                        main.removeCallbacks(onHold)
                    }
                    if (dragging) {
                        params.x = startX + dx.toInt()
                        params.y = startY + dy.toInt()
                        windows.updateViewLayout(bubble, params)
                    }
                }
                MotionEvent.ACTION_UP -> {
                    main.removeCallbacks(onHold)
                    when {
                        dragging -> settle()
                        !held -> { v.performClick(); tap() }
                    }
                }
                MotionEvent.ACTION_CANCEL -> main.removeCallbacks(onHold)
            }
            return true
        }
    }

    /** Pushes the bubble to the nearer side so it covers as little as it can. */
    private fun settle() {
        // Posted work can land after a hide.
        if (!bubble.isAttachedToWindow) return
        val metrics = resources.displayMetrics
        val width = bubble.width
        params.x = if (params.x + width / 2 < metrics.widthPixels / 2) 0
                   else metrics.widthPixels - width
        params.y = params.y.coerceIn(0, maxOf(0, metrics.heightPixels - bubble.height))
        windows.updateViewLayout(bubble, params)
        settings.bubbleX = params.x
        settings.bubbleY = params.y
    }

    override fun onConfigurationChanged(newConfig: android.content.res.Configuration) {
        super.onConfigurationChanged(newConfig)
        // A turned screen has a different width; put the bubble back on an edge.
        if (::bubble.isInitialized && bubble.isAttachedToWindow) bubble.post { settle() }
    }

    private fun tap() {
        when (bubble.state) {
            BubbleState.RECORDING -> finish()
            BubbleState.WORKING -> Unit
            BubbleState.ERROR -> pending?.let { send(it) } ?: begin()
            else -> begin()
        }
    }

    /** A long press throws a recording away, or closes the bubble when idle. */
    private fun hold() {
        when (bubble.state) {
            BubbleState.RECORDING -> {
                recorder?.stop()
                recorder = null
                recording?.delete()
                recording = null
                bubble.state = BubbleState.IDLE
                toast(R.string.discarded)
            }
            BubbleState.WORKING -> {
                abort?.abort()
                work?.cancel()
                bubble.state = BubbleState.IDLE
                toast(R.string.discarded)
            }
            BubbleState.ERROR -> {
                pending?.delete()
                pending = null
                bubble.state = BubbleState.IDLE
                toast(R.string.discarded)
            }
            // Hidden rather than closed: the notification and the quick
            // settings tile bring it back in one tap.
            else -> {
                hide()
                toast(R.string.hidden_hint)
            }
        }
    }

    private fun begin() {
        pending?.delete()
        pending = null
        peak = 0f
        val file = try {
            File.createTempFile("dictation", ".wav", cacheDir)
        } catch (e: java.io.IOException) {
            fail(getString(R.string.error_storage))
            return
        }
        val rec = Recorder(file) { level ->
            if (level > peak) peak = level
            main.post { if (bubble.state == BubbleState.RECORDING) bubble.setLevel(level) }
        }
        // Both arrive on the recorder's own thread, which finish() joins.
        rec.onLimit = { main.post { if (recorder === rec) finish() } }
        rec.onError = { main.post { if (recorder === rec) finish() } }
        try {
            rec.start()
        } catch (e: Exception) {
            file.delete()
            fail(getString(R.string.error_microphone))
            return
        }
        recorder = rec
        recording = file
        bubble.state = BubbleState.RECORDING
    }

    private fun finish() {
        val rec = recorder ?: return
        val file = recording ?: return
        recorder = null
        recording = null
        bubble.state = BubbleState.WORKING
        work = scope.launch {
            withContext(Dispatchers.IO) { rec.stop() }
            if (rec.seconds < MIN_SECONDS || peak < SPEECH_PEAK) {
                file.delete()
                bubble.state = BubbleState.IDLE
                toast(R.string.no_speech)
                return@launch
            }
            send(file)
        }
    }

    /** Sends a finished recording; on failure it is kept for a retry tap. */
    private fun send(file: File) {
        pending = null
        val s = settings.snapshot()
        val call = Abort().also { abort = it }
        bubble.state = BubbleState.WORKING
        work = scope.launch {
            try {
                val (text, notice) = withContext(Dispatchers.IO) { dictate(s, file, call) }
                file.delete()
                copy(text)
                History(this@OverlayService).add(text)
                notice?.let { Toast.makeText(this@OverlayService, notice(it), Toast.LENGTH_LONG).show() }
                flash(BubbleState.DONE)
            } catch (e: CancellationException) {
                file.delete()
                throw e
            } catch (e: Exception) {
                if (call.aborted) {
                    file.delete()
                    return@launch
                }
                pending = file
                val reason = when (e) {
                    is ApiException -> describe(e)
                    is OnDeviceException -> getString(describe(e.failure))
                    else -> getString(R.string.error_server)
                }
                Toast.makeText(this@OverlayService, "$reason ${getString(R.string.retry_hint)}",
                    Toast.LENGTH_LONG).show()
                // Stays red until tapped (send again) or held (discard).
                bubble.state = BubbleState.ERROR
            } finally {
                if (abort === call) abort = null
            }
        }
    }

    /** Heard, then cleaned up; the raw transcript when the cleanup fails. */
    private suspend fun dictate(s: DictationSettings, file: File, call: Abort): Cleaned {
        val raw = if (s.transcribeEngine == Engine.PHONE) LocalWhisper.transcribe(this, s, file, call)
                  else Api.transcribe(s, file, call)
        val context = this
        val cleaners = object : Cleaners {
            override suspend fun cloud(e: Endpoint, raw: String) =
                Api.cleanup(e, raw, Prompts.cleanup(context, s), call)
            override suspend fun nano(raw: String) = Nano.cleanup(Prompts.compact(context, s), raw)
            override suspend fun phone(m: LocalModel, raw: String) =
                LocalLlm.cleanup(context, m, Prompts.compact(context, s), raw, call)
        }
        return clean(Cleanup.of(s), raw, cleaners) { call.aborted }
    }

    /** Says why an on-phone cleanup did not run; the text was copied as heard. */
    private fun notice(f: OnDeviceFailure) = getString(when (f) {
        OnDeviceFailure.FOREGROUND -> R.string.notice_foreground
        OnDeviceFailure.UNAVAILABLE, OnDeviceFailure.UNSUPPORTED -> R.string.notice_unavailable
        OnDeviceFailure.NO_MODEL -> R.string.notice_no_model
        OnDeviceFailure.LOW_MEMORY -> R.string.notice_memory
        OnDeviceFailure.FAILED -> R.string.notice_failed
    })

    private fun copy(text: String) {
        val clipboard = getSystemService(ClipboardManager::class.java)
        clipboard.setPrimaryClip(ClipData.newPlainText("Dikte", text))
        // Android 13 and later confirm a copy on their own.
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU) toast(R.string.copied)
    }

    private fun describe(e: ApiException): String {
        val base = getString(when (e.failure) {
            Failure.NO_KEY -> R.string.error_no_key
            Failure.NO_ADDRESS -> R.string.error_no_address
            Failure.BAD_KEY -> R.string.error_bad_key
            Failure.RATE_LIMITED -> R.string.error_rate_limited
            Failure.NETWORK -> R.string.error_network
            Failure.SERVER -> R.string.error_server
            Failure.EMPTY -> R.string.error_empty
        })
        return if (e.detail.isNotEmpty() && e.failure == Failure.SERVER) "$base ${e.detail}" else base
    }

    private fun describe(f: OnDeviceFailure) = when (f) {
        OnDeviceFailure.UNSUPPORTED -> R.string.error_local_unsupported
        OnDeviceFailure.NO_MODEL -> R.string.error_local_no_model
        OnDeviceFailure.LOW_MEMORY -> R.string.error_local_memory
        OnDeviceFailure.FOREGROUND, OnDeviceFailure.UNAVAILABLE, OnDeviceFailure.FAILED ->
            R.string.error_local_failed
    }

    // A model left in memory is the first thing to give back when the system asks.
    override fun onTrimMemory(level: Int) {
        super.onTrimMemory(level)
        LocalWhisper.release()
        LocalLlm.release()
    }

    private fun fail(message: String) {
        Toast.makeText(this, message, Toast.LENGTH_LONG).show()
        flash(BubbleState.ERROR)
    }

    private fun flash(state: BubbleState) {
        bubble.state = state
        main.postDelayed({ if (bubble.state == state) bubble.state = BubbleState.IDLE }, 1_200)
    }

    private fun toast(id: Int) = Toast.makeText(this, id, Toast.LENGTH_SHORT).show()
}
