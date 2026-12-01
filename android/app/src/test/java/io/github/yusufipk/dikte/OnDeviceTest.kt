package io.github.yusufipk.dikte

import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.ByteArrayInputStream
import java.io.IOException
import java.io.InputStream
import java.nio.FloatBuffer
import java.security.MessageDigest

/** The parts of the on-phone steps that run without a phone or a model. */
class OnDeviceTest {
    @get:Rule val tmp = TemporaryFolder()

    @Test fun pcmBecomesFloatsInRange() {
        val bytes = byteArrayOf(0, 0, 0xff.toByte(), 0x7f, 0, 0x80.toByte(), 0x00, 0x40)
        val out = FloatBuffer.allocate(4)
        Pcm.toFloat(bytes, bytes.size, out)
        assertArrayEquals(floatArrayOf(0f, 32767f / 32768f, -1f, 0.5f), out.array(), 1e-6f)
    }

    @Test fun wavIsReadPastItsHeader() {
        val wav = tmp.newFile("a.wav")
        val samples = ShortArray(100_000) { (it % 2000 - 1000).toShort() }
        val data = java.nio.ByteBuffer.allocate(samples.size * 2).order(java.nio.ByteOrder.LITTLE_ENDIAN)
        samples.forEach { data.putShort(it) }
        wav.writeBytes(header(data.capacity().toLong()) + data.array())
        val (buffer, count) = Pcm.read(wav)
        assertEquals(samples.size, count)
        assertTrue(buffer.isDirect)
        for (i in listOf(0, 1, 999, 1000, 99_999)) assertEquals(samples[i] / 32768f, buffer.get(i), 1e-6f)
    }

    @Test fun cpuNeedsDotProductAndHalfFloatsOnEveryCore() {
        val modern = "processor: 0\nFeatures\t: fp asimd evtstrm aes crc32 atomics fphp asimdhp asimddp\n" +
            "processor: 1\nFeatures\t: fp asimd fphp asimdhp asimddp lrcpc\n"
        assertTrue(Device.cpuSupports(modern))
        // A big.LITTLE phone whose small cores lack dot product.
        assertFalse(Device.cpuSupports(modern + "processor: 2\nFeatures\t: fp asimd evtstrm aes\n"))
        assertFalse(Device.cpuSupports("processor: 0\nFeatures\t: fp asimd evtstrm aes crc32\n"))
        assertFalse(Device.cpuSupports("processor: 0\nFeatures\t: fp asimd asimdhp asimddp\n"))
        // x86 lists "flags", not "Features".
        assertFalse(Device.cpuSupports("flags\t\t: fpu vme sse sse2 avx2\n"))
        assertFalse(Device.cpuSupports(""))
    }

    @Test fun memoryGuardRefusesWhatClearlyDoesNotFit() {
        val m = LocalModel.WHISPER_SMALL
        assertTrue(MemoryGuard.enough(MemoryGuard.need(m), low = false, model = m))
        assertFalse(MemoryGuard.enough(MemoryGuard.need(m) - 1, low = false, model = m))
        assertFalse(MemoryGuard.enough(Long.MAX_VALUE, low = true, model = m))
        // The 2B cleanup model wants a couple of gigabytes free; a phone with one is refused.
        assertFalse(MemoryGuard.enough(1_000_000_000L, low = false, model = LocalModel.QWEN35_2B))
        assertTrue(MemoryGuard.enough(3_000_000_000L, low = false, model = LocalModel.QWEN35_2B))
    }

    @Test fun everyModelHasAPinnedRevisionAndHash() {
        for (m in LocalModel.entries) {
            assertTrue(m.name, Regex("[0-9a-f]{64}").matches(m.sha256))
            assertTrue(m.name, m.url.startsWith("https://huggingface.co/"))
            assertTrue(m.name, Regex("/resolve/[0-9a-f]{40}/").containsMatchIn(m.url))
            assertTrue(m.name, m.url.endsWith("/" + m.fileName))
            assertTrue(m.name, m.bytes > 0)
        }
        assertEquals(LocalModel.WHISPER_BASE, LocalModel.of(null, ModelKind.WHISPER))
        assertEquals(LocalModel.WHISPER_BASE, LocalModel.of("NOT_A_MODEL", ModelKind.WHISPER))
        assertEquals(LocalModel.QWEN35_2B, LocalModel.of(null, ModelKind.LLM))
        // A stored name of the wrong kind is not taken.
        assertEquals(LocalModel.QWEN35_2B, LocalModel.of("WHISPER_TINY", ModelKind.LLM))
        assertEquals(listOf(LocalModel.QWEN35_2B, LocalModel.QWEN35_08B), LocalModel.of(ModelKind.LLM))
        // Without a stored choice, a model already downloaded beats the default.
        assertEquals(LocalModel.QWEN35_08B, LocalModel.of(null, ModelKind.LLM) { it == LocalModel.QWEN35_08B })
        assertEquals(LocalModel.QWEN35_2B, LocalModel.of("QWEN35_2B", ModelKind.LLM) { it == LocalModel.QWEN35_08B })
        assertEquals(LocalModel.WHISPER_BASE, LocalModel.of(null, ModelKind.WHISPER) {
            it == LocalModel.WHISPER_TINY || it == LocalModel.WHISPER_BASE })
        // A dropped model maps to the nearest one still offered.
        assertEquals(LocalModel.QWEN35_2B, LocalModel.of("QWEN35_4B", ModelKind.LLM))
        // A model dropped from the catalogue leaves no file behind.
        assertTrue(Downloads.stale("Qwen3.5-4B-Q4_K_M.gguf"))
        assertTrue(Downloads.stale(LocalModel.QWEN35_2B.fileName + ".part"))
        assertFalse(Downloads.stale(LocalModel.QWEN35_08B.fileName))
    }

    @Test fun hashIsTheFilesSha256() {
        val good = ByteArray(1000) { it.toByte() }
        val sha = MessageDigest.getInstance("SHA-256").digest(good).joinToString("") { "%02x".format(it) }
        val out = java.io.ByteArrayOutputStream()
        assertEquals(sha, ModelStore.copyAndHash(ByteArrayInputStream(good), out, 1000, {}, { false }))
        assertArrayEquals(good, out.toByteArray())
    }

    @Test fun wrongSizeFromTheServerIsRefusedBeforeWriting() {
        val store = ModelStore(tmp.newFolder())
        val m = LocalModel.WHISPER_TINY
        expect(DownloadFailure.CORRUPT) { store.download(m, { ByteArrayInputStream(ByteArray(1000)) to 1000L }) }
        assertFalse(store.has(m))
        assertTrue(store.dir.listFiles().orEmpty().isEmpty())
    }

    @Test fun downloadRefusesWrongBytesAndCleansUp() {
        val store = ModelStore(tmp.newFolder())
        val m = LocalModel.WHISPER_TINY
        // The right length, unknown to the server, but not the right bytes.
        val open: (String) -> Pair<InputStream, Long> = {
            object : InputStream() {
                var left = m.bytes
                override fun read(): Int = if (left-- > 0) 7 else -1
                override fun read(b: ByteArray, off: Int, len: Int): Int {
                    if (left <= 0) return -1
                    val n = minOf(len.toLong(), left).toInt()
                    java.util.Arrays.fill(b, off, off + n, 7)
                    left -= n
                    return n
                }
            } to -1L
        }
        expect(DownloadFailure.CORRUPT) { store.download(m, open) }
        assertFalse(store.has(m))
        assertTrue(store.dir.listFiles().orEmpty().isEmpty())
    }

    @Test fun downloadStopsAtTheExpectedSize() {
        val out = java.io.ByteArrayOutputStream()
        try {
            ModelStore.copyAndHash(ByteArrayInputStream(ByteArray(2000)), out, 1000, {}, { false })
            fail("a body longer than the model was accepted")
        } catch (e: DownloadException) {
            assertEquals(DownloadFailure.CORRUPT, e.failure)
        }
        assertTrue(out.size() <= 1000)
    }

    @Test fun downloadCanBeCancelledAndNetworkErrorsAreReported() {
        val store = ModelStore(tmp.newFolder())
        val m = LocalModel.WHISPER_TINY
        expect(DownloadFailure.CANCELLED) {
            store.download(m, { ByteArrayInputStream(ByteArray(10)) to -1L }, cancelled = { true })
        }
        expect(DownloadFailure.NETWORK) { store.download(m, { throw IOException("offline") }) }
        assertTrue(store.dir.listFiles().orEmpty().isEmpty())
    }

    private fun expect(failure: DownloadFailure, block: () -> Unit) {
        try {
            block()
            fail("expected $failure")
        } catch (e: DownloadException) {
            assertEquals(failure, e.failure)
        }
    }
}
