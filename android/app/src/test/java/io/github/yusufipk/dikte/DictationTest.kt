package io.github.yusufipk.dikte

import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.fail
import org.junit.Test

/** Which cleanup a dictation gets, and that a failed one never costs the text. */
class DictationTest {
    private val cloud = Endpoint(Provider.OPENROUTER, Provider.OPENROUTER.baseUrl, "k", "m")

    private fun settings(enabled: Boolean = true, engine: Engine = Engine.CLOUD, endpoint: Endpoint = cloud) =
        DictationSettings(
            transcribeEngine = Engine.CLOUD,
            whisperModel = LocalModel.WHISPER_BASE,
            transcribe = cloud,
            backupModel = "",
            cleanupEnabled = enabled,
            cleanupEngine = engine,
            llmModel = LocalModel.QWEN35_2B,
            cleanup = endpoint,
            language = "auto",
            dictionary = "",
        )

    @Test fun routeFollowsTheSettings() {
        assertEquals(Cleanup.Cloud(cloud), Cleanup.of(settings()))
        assertEquals(Cleanup.Off, Cleanup.of(settings(enabled = false, engine = Engine.NANO)))
        assertEquals(Cleanup.Nano, Cleanup.of(settings(engine = Engine.NANO)))
        assertEquals(Cleanup.Phone(LocalModel.QWEN35_2B), Cleanup.of(settings(engine = Engine.PHONE)))
        // A hosted service with no model is skipped, as before; a custom server may answer without one.
        assertEquals(Cleanup.Off, Cleanup.of(settings(endpoint = cloud.copy(model = ""))))
        val custom = Endpoint(Provider.CUSTOM, "http://box:8080/v1", "", "")
        assertEquals(Cleanup.Cloud(custom), Cleanup.of(settings(endpoint = custom)))
    }

    private class Fake(
        val cloud: () -> String = { "cloud" },
        val nano: () -> String = { "nano" },
        val phone: () -> String = { "phone" },
    ) : Cleaners {
        override suspend fun cloud(e: Endpoint, raw: String) = cloud()
        override suspend fun nano(raw: String) = nano()
        override suspend fun phone(m: LocalModel, raw: String) = phone()
    }

    @Test fun cleanedTextIsUsedWhenThereIsOne() = runBlocking {
        assertEquals(Cleaned("cloud"), clean(Cleanup.Cloud(cloud), "raw", Fake()) { false })
        assertEquals(Cleaned("nano"), clean(Cleanup.Nano, "raw", Fake()) { false })
        assertEquals(Cleaned("raw"), clean(Cleanup.Off, "raw", Fake()) { false })
        assertEquals(Cleaned("phone"), clean(Cleanup.Phone(LocalModel.QWEN35_08B), "raw", Fake()) { false })
    }

    @Test fun failedCloudCleanupKeepsTheRawTextQuietly() = runBlocking {
        val out = clean(Cleanup.Cloud(cloud), "raw", Fake(cloud = { throw ApiException(Failure.NETWORK) })) { false }
        assertEquals("raw", out.text)
        assertNull(out.notice)
    }

    @Test fun failedOnPhoneCleanupKeepsTheRawTextAndSaysWhy() = runBlocking {
        val blocked = Fake(nano = { throw OnDeviceException(OnDeviceFailure.FOREGROUND) })
        assertEquals(Cleaned("raw", OnDeviceFailure.FOREGROUND), clean(Cleanup.Nano, "raw", blocked) { false })
        val crashed = Fake(nano = { throw IllegalStateException("boom") })
        assertEquals(Cleaned("raw", OnDeviceFailure.FAILED), clean(Cleanup.Nano, "raw", crashed) { false })
        val empty = Fake(nano = { "  " })
        assertEquals(Cleaned("raw", OnDeviceFailure.FAILED), clean(Cleanup.Nano, "raw", empty) { false })
        val phone = Cleanup.Phone(LocalModel.QWEN35_2B)
        for (failure in listOf(OnDeviceFailure.NO_MODEL, OnDeviceFailure.LOW_MEMORY, OnDeviceFailure.UNSUPPORTED)) {
            val f = Fake(phone = { throw OnDeviceException(failure) })
            assertEquals(Cleaned("raw", failure), clean(phone, "raw", f) { false })
        }
    }

    @Test fun aLibrarysOwnCancelIsAFailedCleanup() = runBlocking {
        val f = Fake(nano = { throw kotlinx.coroutines.CancellationException("AICore task cancelled") })
        assertEquals(Cleaned("raw", OnDeviceFailure.FAILED), clean(Cleanup.Nano, "raw", f) { false })
    }

    @Test fun aCancelGetsThrough() = runBlocking {
        try {
            clean(Cleanup.Nano, "raw", Fake(nano = { throw OnDeviceException(OnDeviceFailure.FAILED) })) { true }
            fail("a cancelled dictation was copied")
        } catch (e: OnDeviceException) {
            // expected
        }
    }

    @Test fun nanoErrorsMapToWhatTheUserIsTold() {
        assertEquals(OnDeviceFailure.FOREGROUND, Nano.failure(30))
        assertEquals(OnDeviceFailure.UNAVAILABLE, Nano.failure(8))
        assertEquals(OnDeviceFailure.FAILED, Nano.failure(9))
    }
}
