package io.github.yusufipk.dikte

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test
import java.nio.ByteBuffer
import java.nio.ByteOrder

class ApiTest {
    @Test fun endpointJoinsWithOneSlash() {
        assertEquals("https://x/v1/chat/completions", Api.endpoint("https://x/v1/", "/chat/completions"))
        assertEquals("https://x/v1/chat/completions", Api.endpoint("https://x/v1", "/chat/completions"))
    }

    @Test fun multipartCarriesFieldsAndFile() {
        val body = String(Api.multipart("B", listOf("model" to "m", "language" to "tr"),
            "file", "a.wav", byteArrayOf(1, 2)), Charsets.ISO_8859_1)
        assertTrue(body.contains("--B\r\nContent-Disposition: form-data; name=\"model\"\r\n\r\nm\r\n"))
        assertTrue(body.contains("name=\"file\"; filename=\"a.wav\"\r\nContent-Type: audio/wav\r\n\r\n\u0001\u0002\r\n"))
        assertTrue(body.endsWith("--B--\r\n"))
    }

    @Test fun chatReplyIsTrimmed() {
        val reply = """{"choices":[{"message":{"content":"  Merhaba.  "},"finish_reason":"stop"}]}"""
        assertEquals("Merhaba.", Api.parseChat(reply))
    }

    @Test fun cutOffOrEmptyReplyIsRefused() {
        for (reply in listOf(
            """{"choices":[{"message":{"content":"Yarım cüm"},"finish_reason":"length"}]}""",
            """{"choices":[{"message":{"content":""}}]}""",
            """{"choices":[]}""",
        )) {
            try {
                Api.parseChat(reply)
                fail(reply)
            } catch (e: ApiException) {
                assertEquals(Failure.EMPTY, e.failure)
            }
        }
    }

    @Test fun nullContentAndNonJsonAreFailuresNotText() {
        for ((reply, failure) in listOf(
            """{"choices":[{"message":{"content":null},"finish_reason":"stop"}]}""" to Failure.EMPTY,
            "<html>login</html>" to Failure.SERVER,
        )) {
            try {
                Api.parseChat(reply)
                fail(reply)
            } catch (e: ApiException) {
                assertEquals(failure, e.failure)
            }
        }
    }

    @Test fun streamedPartsMakeTheSameBody() {
        val fields = listOf("model" to "m")
        val whole = Api.multipart("B", fields, "file", "a.wav", byteArrayOf(7))
        val parts = Api.multipartHead("B", fields, "file", "a.wav") + byteArrayOf(7) + Api.multipartTail("B")
        assertTrue(whole.contentEquals(parts))
    }

    @Test fun errorBodiesAreRead() {
        assertEquals("bad", Api.errorMessage("""{"error":{"message":"bad"}}"""))
        assertEquals("bad", Api.errorMessage("""{"error":"bad"}"""))
        assertEquals("not json", Api.errorMessage("not json"))
        assertEquals(Failure.BAD_KEY, Api.failureFor(401))
        assertEquals(Failure.RATE_LIMITED, Api.failureFor(429))
        assertEquals(Failure.SERVER, Api.failureFor(500))
    }

    @Test fun dictionaryTakesLinesAndCommas() {
        assertEquals(listOf("Kubernetes", "Grafana", "PyQt"),
            Api.terms("Kubernetes, Grafana\n\nPyQt\nGrafana"))
        assertEquals("Kubernetes, Grafana", Api.hint(" Kubernetes ,Grafana "))
    }

    @Test fun glossaryIsAddedOnlyWhenThereAreTerms() {
        assertEquals("base", Prompts.build("base", "\n{glossary}!", " "))
        assertEquals("base\nA\nB!", Prompts.build("base", "\n{glossary}!", "A, B"))
    }

    @Test fun missingKeyFailsBeforeAnyRequest() {
        val e = Endpoint(Provider.OPENROUTER, Provider.OPENROUTER.baseUrl, "", "c")
        try {
            Api.cleanup(e, "x", "p")
            fail()
        } catch (ex: ApiException) {
            assertEquals(Failure.NO_KEY, ex.failure)
        }
    }

    @Test fun wavHeaderDescribesTheData() {
        val h = ByteBuffer.wrap(header(32_000)).order(ByteOrder.LITTLE_ENDIAN)
        assertEquals(36 + 32_000, h.getInt(4))
        assertEquals(16_000, h.getInt(24))
        assertEquals(32_000, h.getInt(28))
        assertEquals(32_000, h.getInt(40))
    }
}
