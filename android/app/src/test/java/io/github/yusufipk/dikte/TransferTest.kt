package io.github.yusufipk.dikte

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test
import java.util.Base64
import java.util.zip.Deflater

class TransferTest {
    private fun link(json: String): String {
        val d = Deflater(9)
        d.setInput(json.toByteArray())
        d.finish()
        val buf = ByteArray(8192)
        val packed = buf.copyOf(d.deflate(buf))
        return "dikte://import#z" + Base64.getUrlEncoder().withoutPadding().encodeToString(packed)
    }

    @Test fun readsBothStepsAndTheRest() {
        val t = Transfer.parse(link("""{"v":1,
            "t":{"p":"OPENROUTER","u":"https://openrouter.ai/api/v1","k":"k1","m":"a/b","b":"c/d"},
            "c":{"p":"CUSTOM","u":"http://ev:8317/v1","k":"k2","m":"luna"},
            "ce":true,"l":"tr","d":"Grafana, PyQt"}"""))!!
        assertEquals(Endpoint(Provider.OPENROUTER, "https://openrouter.ai/api/v1", "k1", "a/b"), t.transcribe)
        assertEquals("c/d", t.backupModel)
        assertEquals(Endpoint(Provider.CUSTOM, "http://ev:8317/v1", "k2", "luna"), t.cleanup)
        assertEquals(true, t.cleanupEnabled)
        assertEquals("tr", t.language)
        assertEquals("Grafana, PyQt", t.dictionary)
    }

    // Made by dikte/phone.py's encode(); if this stops parsing, the two sides
    // no longer speak the same format.
    @Test fun readsWhatTheDesktopWrites() {
        val t = Transfer.parse("dikte://import#zeNpNjk1uwkAMha-CvM4wCkhtNVuEumqD-DmAkw4wIsmMPHZYoJ6Fi7BDvReORCV2T8-fn74LDODKAhoPjkl8AQzuAgkcVKvl97rabZdrKEC0ODKn7KyNyfcUhT1NMVhMwQ6lIidFTmPoNHShoZjjnm2HwTBhnxsKtTczBWoFxhH9Ph9DTp5Mi3TwZpgbFqoj_KrRv8dit9lWXy8OquAHk6WXRrK4j3n5_mIwexocEps300qP41qrDQpHPf5oXCHh3_V-42LySbjHEXoAE5xTZw")!!
        assertEquals(Endpoint(Provider.CUSTOM, "http://ev-sunucusu:8317/v1", "k2", "gpt-6-luna"), t.cleanup)
        assertEquals("openai/whisper-large-v3-turbo", t.backupModel)
        assertEquals("Paraşüt, Grafana", t.dictionary)
    }

    @Test fun missingPartsStayMissing() {
        val t = Transfer.parse(link("""{"v":1,"l":"auto"}"""))!!
        assertNull(t.transcribe)
        assertNull(t.cleanup)
        assertNull(t.cleanupEnabled)
        assertNull(t.dictionary)
    }

    @Test fun refusesWhatIsNotOurs() {
        assertNull(Transfer.parse("https://example.com"))
        assertNull(Transfer.parse("dikte://import#znot-base64!!"))
        assertNull(Transfer.parse("dikte://import#zAAAA"))
        assertNull(Transfer.parse(link("""{"v":2}""")))
        // Only a web address is taken as a server.
        val t = Transfer.parse(link("""{"v":1,"t":{"p":"CUSTOM","u":"file:///etc/x"}}"""))!!
        assertNull(t.transcribe)
        assertNull(Transfer.parse(link("""{"v":1,"l":"de"}"""))!!.language)
    }

    @Test fun refusesAddressesThatHideTheirHost() {
        assertNull(Transfer.host("https://openrouter.ai@evil.example/api/v1"))
        assertNull(Transfer.host("https://evil.example/\u202Eai.retuorn"))
        assertNull(Transfer.host("ftp://x/"))
        assertEquals("ev-sunucusu", Transfer.host("http://ev-sunucusu:8317/v1"))
    }
}
