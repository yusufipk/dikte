package io.github.yusufipk.dikte

import android.Manifest
import android.content.Context
import android.graphics.Bitmap
import android.graphics.Canvas
import android.view.View
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.material3.MaterialTheme
import androidx.compose.ui.Modifier
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onRoot
import androidx.test.core.app.ApplicationProvider
import androidx.test.ext.junit.runners.AndroidJUnit4
import com.github.takahirom.roborazzi.ExperimentalRoborazziApi
import com.github.takahirom.roborazzi.captureRoboImage
import com.github.takahirom.roborazzi.captureScreenRoboImage
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import org.robolectric.shadows.ShadowSettings

/**
 * Renders the screens on the JVM so the look can be checked without a phone.
 * `./gradlew recordRoborazziDebug` writes the PNGs to app/build/outputs/roborazzi;
 * a plain test run draws them without saving. Every text shown is made up.
 */
@RunWith(AndroidJUnit4::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
// Robolectric needs JDK 21 for API 35; 34 draws the same on JDK 17.
@Config(sdk = [34])
class ScreenshotTest {
    @get:Rule
    val compose = createComposeRule()

    private val context: Context get() = ApplicationProvider.getApplicationContext()

    private fun seed(history: Boolean, permissions: Boolean) {
        val settings = Settings(context)
        settings.setApiKey(Role.TRANSCRIBE, Provider.OPENROUTER, "sk-or-demo-0000")
        settings.backupModel = "openai/whisper-large-v3"
        settings.dictionary = "Kubernetes, Grafana, Lumora"
        if (history) {
            val now = System.currentTimeMillis()
            val entries = JSONArray()
            listOf(
                2 * 60_000L to "Remind me to water the plants on the balcony before the weekend trip.",
                55 * 60_000L to "The draft looks good, but the second chart needs a clearer legend and the numbers in the summary should match the table below it.",
                26 * 3_600_000L to "Order two more cables for the studio desk.",
            ).forEach { (ago, text) -> entries.put(JSONObject().put("time", now - ago).put("text", text)) }
            context.getSharedPreferences("history", Context.MODE_PRIVATE).edit()
                .putString("entries", entries.toString()).commit()
        }
        if (permissions) {
            shadowOf(ApplicationProvider.getApplicationContext<android.app.Application>())
                .grantPermissions(Manifest.permission.RECORD_AUDIO, Manifest.permission.POST_NOTIFICATIONS)
            ShadowSettings.setCanDrawOverlays(true)
        }
    }

    private fun home(name: String, running: Boolean, visible: Boolean) {
        compose.setContent {
            DikteTheme {
                Box(Modifier.fillMaxSize().background(MaterialTheme.colorScheme.background)) {
                    Home(running, visible)
                }
            }
        }
        compose.onRoot().captureRoboImage("build/outputs/roborazzi/$name.png")
    }

    @Test
    @Config(qualifiers = "w411dp-h1500dp-xhdpi")
    fun phoneSetup() {
        seed(history = false, permissions = false)
        home("phone_setup", running = false, visible = false)
    }

    @Test
    @Config(qualifiers = "w411dp-h1700dp-xhdpi")
    fun phoneOn() {
        seed(history = true, permissions = true)
        home("phone_on", running = true, visible = true)
    }

    @Test
    @Config(qualifiers = "tr-w360dp-h1700dp-xhdpi")
    fun phoneTurkishNarrow() {
        seed(history = true, permissions = true)
        home("phone_tr_360", running = true, visible = false)
    }

    /** Both steps on the phone: the model rows, with their sizes and buttons. */
    @Test
    @Config(qualifiers = "tr-w360dp-h1700dp-xhdpi")
    fun phoneOnDevice() {
        seed(history = false, permissions = true)
        val settings = Settings(context)
        settings.setEngine(Role.TRANSCRIBE, Engine.PHONE)
        settings.setEngine(Role.CLEANUP, Engine.PHONE)
        home("phone_on_device_tr", running = true, visible = true)
    }

    @Test
    @Config(qualifiers = "w1000dp-h800dp-mdpi")
    fun wide() {
        seed(history = true, permissions = true)
        home("wide", running = true, visible = true)
    }

    @Test
    @Config(qualifiers = "w1280dp-h1200dp-mdpi")
    fun wideTall() {
        seed(history = true, permissions = false)
        home("wide_tall", running = false, visible = false)
    }

    @OptIn(ExperimentalRoborazziApi::class)
    @Test
    @Config(qualifiers = "w411dp-h900dp-xhdpi")
    fun importDialog() {
        seed(history = false, permissions = true)
        val transfer = Transfer(
            transcribe = Endpoint(Provider.OPENROUTER, Provider.OPENROUTER.baseUrl, "sk-or-new-0000",
                "openai/gpt-4o-transcribe"),
            backupModel = "openai/whisper-large-v3",
            cleanupEnabled = true,
            cleanup = Endpoint(Provider.OPENAI, "https://proxy.example.net/v1", "sk-demo", "gpt-4.1-mini"),
            language = "tr",
            dictionary = "Kubernetes, Grafana, Lumora",
        )
        compose.setContent {
            DikteTheme { ImportDialog(transfer, Settings(context), apply = {}, cancel = {}) }
        }
        // The dialog is a window of its own; capture the whole screen with it.
        captureScreenRoboImage("build/outputs/roborazzi/import_dialog.png")
    }

    /** Every bubble state over a light and a dark app, the way it floats on a phone. */
    @Test
    @Config(qualifiers = "xhdpi")
    fun bubbleStates() {
        val states = BubbleState.entries
        val views = states.map { state ->
            BubbleView(context).apply {
                this.state = state
                if (state == BubbleState.RECORDING) repeat(4) { setLevel(0.8f) }
                measure(View.MeasureSpec.UNSPECIFIED, View.MeasureSpec.UNSPECIFIED)
                layout(0, 0, measuredWidth, measuredHeight)
            }
        }
        val cell = views.first().measuredWidth + 32
        val bitmap = Bitmap.createBitmap(cell * states.size, cell * 2, Bitmap.Config.ARGB_8888)
        val canvas = Canvas(bitmap)
        listOf(0xFFF7F7F7.toInt(), 0xFF121212.toInt()).forEachIndexed { row, background ->
            canvas.save()
            canvas.clipRect(0, row * cell, bitmap.width, (row + 1) * cell)
            canvas.drawColor(background)
            canvas.restore()
            views.forEachIndexed { col, view ->
                canvas.save()
                canvas.translate(col * cell + 16f, row * cell + 16f)
                view.draw(canvas)
                canvas.restore()
            }
        }
        bitmap.captureRoboImage("build/outputs/roborazzi/bubble_states.png")
    }
}
