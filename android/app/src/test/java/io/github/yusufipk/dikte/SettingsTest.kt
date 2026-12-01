package io.github.yusufipk.dikte

import android.content.Context
import androidx.test.core.app.ApplicationProvider
import androidx.test.ext.junit.runners.AndroidJUnit4
import org.junit.Assert.assertEquals
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.annotation.Config

@RunWith(AndroidJUnit4::class)
@Config(sdk = [34])
class SettingsTest {
    private val settings get() = Settings(ApplicationProvider.getApplicationContext<Context>())

    @Test fun anExistingUserStaysOnTheCloud() {
        val s = settings.snapshot()
        assertEquals(Engine.CLOUD, s.transcribeEngine)
        assertEquals(LocalModel.WHISPER_BASE, s.whisperModel)
    }

    @Test fun thePhoneIsUsedOnceChosen() {
        val settings = settings
        settings.setEngine(Role.TRANSCRIBE, Engine.PHONE)
        settings.setLocalModel(LocalModel.WHISPER_SMALL)
        val s = settings.snapshot()
        assertEquals(Engine.PHONE, s.transcribeEngine)
        assertEquals(LocalModel.WHISPER_SMALL, s.whisperModel)
    }

    @Test fun transcriptionHasNoNanoOption() {
        val settings = settings
        settings.setEngine(Role.TRANSCRIBE, Engine.NANO)
        assertEquals(Engine.CLOUD, settings.snapshot().transcribeEngine)
    }

    @Test fun anImportedServiceIsUsedAgain() {
        val settings = settings
        settings.setEngine(Role.TRANSCRIBE, Engine.PHONE)
        settings.store(Role.TRANSCRIBE, Endpoint(Provider.GROQ, Provider.GROQ.baseUrl, "k", "m"))
        assertEquals(Engine.CLOUD, settings.snapshot().transcribeEngine)
    }
}
