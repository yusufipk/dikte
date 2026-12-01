package io.github.yusufipk.dikte

import org.json.JSONArray
import org.json.JSONException
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.io.File
import java.io.IOException
import java.io.OutputStream
import java.net.HttpURLConnection
import java.net.URL
import java.security.SecureRandom

/** Why a request failed, so the bubble can say it in the phone's language. */
enum class Failure { NO_KEY, NO_ADDRESS, BAD_KEY, RATE_LIMITED, NETWORK, SERVER, EMPTY }

class ApiException(val failure: Failure, val detail: String = "", val status: Int = 0) : Exception(detail)

/**
 * Lets a dictation that was given up on close its connection, so the request
 * stops instead of running to its timeout on the user's quota.
 */
class Abort {
    @Volatile private var conn: HttpURLConnection? = null
    @Volatile private var hook: (() -> Unit)? = null
    @Volatile var aborted = false
        private set

    fun attach(c: HttpURLConnection) {
        conn = c
        if (aborted) c.disconnect()
    }

    /** What stops an on-phone model mid-run; null once that run is over. */
    fun onAbort(block: (() -> Unit)?) {
        hook = block
        if (aborted) block?.invoke()
    }

    fun abort() {
        aborted = true
        conn?.disconnect()
        hook?.invoke()
    }
}

/**
 * The same two requests the desktop app makes: the recording to
 * /audio/transcriptions as multipart, then the transcript to /chat/completions
 * with the cleanup prompt. Stdlib HTTP only, as on the desktop.
 */
object Api {
    private const val APP_URL = "https://github.com/yusufipk/dikte"
    private const val USER_AGENT = "dikte-android/1.0 (+$APP_URL)"

    // The desktop's timeouts: twelve minutes of speech takes a while to hear.
    fun transcribe(s: DictationSettings, wav: File, abort: Abort? = null): String {
        try {
            return transcribe(s.transcribe, s.language, s.dictionary, wav, abort)
        } catch (e: ApiException) {
            // The desktop's backup: on OpenRouter every model sits behind the
            // same key, and a rate limit is usually one upstream's, so another
            // model can answer while the first cannot.
            val backup = s.backupModel
            // The desktop's list: a 400 or a 413 would fail the same way again,
            // after uploading the whole recording a second time.
            val busy = e.status == 408 || e.status == 429 || e.status in 500..504
            if (!busy || abort?.aborted == true || s.transcribe.provider != Provider.OPENROUTER ||
                backup.isBlank() || backup == s.transcribe.model) throw e
            return transcribe(s.transcribe.copy(model = backup), s.language, s.dictionary, wav, abort)
        }
    }

    fun transcribe(e: Endpoint, language: String, dictionary: String, wav: File,
                   abort: Abort? = null, timeoutMs: Int = 300_000): String {
        check(e)
        val fields = mutableListOf<Pair<String, String>>()
        if (e.model.isNotBlank()) fields += "model" to e.model
        fields += "response_format" to "json"
        if (language.isNotBlank() && language != "auto") fields += "language" to language
        // OpenRouter drops the hint, so it is only sent where it is read. The
        // same words still reach the cleanup model as a glossary.
        val hint = hint(dictionary)
        if (hint.isNotEmpty() && e.provider != Provider.OPENROUTER) fields += "prompt" to hint
        val boundary = "dikte" + SecureRandom().nextLong().toULong().toString(16)
        val head = multipartHead(boundary, fields, "file", wav.name)
        val tail = multipartTail(boundary)
        val reply = post(e, "/audio/transcriptions", "multipart/form-data; boundary=$boundary",
            head.size + wav.length() + tail.size, timeoutMs, abort) { out ->
            // Streamed from the file rather than read into memory: twelve
            // minutes of audio is 23 MB, and a copy or two of it is a lot of a
            // small phone's heap.
            out.write(head)
            wav.inputStream().use { it.copyTo(out) }
            out.write(tail)
        }
        val text = parse(reply) { string(it, "text") }.trim()
        if (text.isEmpty()) throw ApiException(Failure.EMPTY)
        return text
    }

    fun cleanup(e: Endpoint, text: String, systemPrompt: String,
                abort: Abort? = null, timeoutMs: Int = 180_000): String {
        check(e)
        val payload = JSONObject()
            .put("temperature", 0)
            .put("messages", JSONArray()
                .put(JSONObject().put("role", "system").put("content", systemPrompt))
                .put(JSONObject().put("role", "user")
                    .put("content", "<transcript>\n$text\n</transcript>")))
        if (e.model.isNotBlank()) payload.put("model", e.model)
        val body = payload.toString().toByteArray()
        val reply = post(e, "/chat/completions", "application/json", body.size.toLong(),
            timeoutMs, abort) { it.write(body) }
        return parseChat(reply)
    }

    /** The cleaned text, or an error when the reply holds none of it. */
    fun parseChat(reply: String): String = parse(reply) { json ->
        val choices = json.optJSONArray("choices")
        if (choices == null || choices.length() == 0) throw ApiException(Failure.EMPTY)
        val first = choices.optJSONObject(0) ?: throw ApiException(Failure.EMPTY)
        val content = first.optJSONObject("message")?.let { string(it, "content") }?.trim().orEmpty()
        // A reply cut off at a length limit stops mid-word; the raw transcript
        // is the better of the two, which is what the caller falls back to.
        if (content.isEmpty() || string(first, "finish_reason") == "length") {
            throw ApiException(Failure.EMPTY)
        }
        content
    }

    /**
     * A JSON reply, or a SERVER failure when it is not one: a wrong address
     * answers with a web page, a captive portal with a login form.
     */
    private fun <T> parse(reply: String, read: (JSONObject) -> T): T = try {
        read(JSONObject(reply))
    } catch (e: JSONException) {
        throw ApiException(Failure.SERVER, reply.take(120))
    }

    /**
     * A string field, "" when it is missing or null. Android's optString
     * returns the word "null" for a JSON null, which would otherwise end up on
     * the clipboard.
     */
    fun string(json: JSONObject, key: String): String =
        if (json.isNull(key)) "" else (json.opt(key) as? String).orEmpty()

    /** The dictionary as the transcription model is told it: one line of names. */
    fun hint(dictionary: String): String = terms(dictionary).joinToString(", ")

    fun terms(dictionary: String): List<String> =
        dictionary.split('\n', ',').map { it.trim() }.filter { it.isNotEmpty() }.distinct()

    fun endpoint(baseUrl: String, path: String): String = baseUrl.trimEnd('/') + path

    fun multipart(boundary: String, fields: List<Pair<String, String>>,
                  fileField: String, fileName: String, data: ByteArray): ByteArray =
        multipartHead(boundary, fields, fileField, fileName) + data + multipartTail(boundary)

    /** Everything that goes before the file's bytes. */
    fun multipartHead(boundary: String, fields: List<Pair<String, String>>,
                      fileField: String, fileName: String): ByteArray {
        val out = ByteArrayOutputStream()
        fun line(text: String) = out.write((text + "\r\n").toByteArray())
        for ((name, value) in fields) {
            line("--$boundary")
            line("Content-Disposition: form-data; name=\"$name\"")
            line("")
            line(value)
        }
        line("--$boundary")
        line("Content-Disposition: form-data; name=\"$fileField\"; filename=\"$fileName\"")
        line("Content-Type: audio/wav")
        line("")
        return out.toByteArray()
    }

    fun multipartTail(boundary: String) = "\r\n--$boundary--\r\n".toByteArray()

    private fun check(s: Endpoint) {
        if (s.baseUrl.isBlank()) throw ApiException(Failure.NO_ADDRESS)
        if (s.apiKey.isBlank() && !s.provider.keyOptional) throw ApiException(Failure.NO_KEY)
    }

    private fun post(s: Endpoint, path: String, contentType: String, length: Long,
                     timeoutMs: Int, abort: Abort?, write: (OutputStream) -> Unit): String {
        val conn = try {
            URL(endpoint(s.baseUrl, path)).openConnection() as HttpURLConnection
        } catch (e: Exception) {
            throw ApiException(Failure.NO_ADDRESS, e.message.orEmpty())
        }
        try {
            conn.requestMethod = "POST"
            conn.doOutput = true
            conn.connectTimeout = 15_000
            conn.readTimeout = timeoutMs
            conn.setFixedLengthStreamingMode(length)
            conn.setRequestProperty("Content-Type", contentType)
            conn.setRequestProperty("User-Agent", USER_AGENT)
            if (s.apiKey.isNotBlank()) conn.setRequestProperty("Authorization", "Bearer ${s.apiKey}")
            if (s.provider == Provider.OPENROUTER) {
                // What OpenRouter attributes the calls to, as on the desktop.
                conn.setRequestProperty("HTTP-Referer", APP_URL)
                conn.setRequestProperty("X-Title", "Dikte")
            }
            abort?.attach(conn)
            conn.outputStream.use(write)
            val code = conn.responseCode
            val stream = if (code in 200..299) conn.inputStream else conn.errorStream
            val text = stream?.bufferedReader()?.use { it.readText() }.orEmpty()
            if (code in 200..299) return text
            throw ApiException(failureFor(code), errorMessage(text).ifEmpty { "HTTP $code" }, code)
        } catch (e: IOException) {
            throw ApiException(Failure.NETWORK, e.message.orEmpty())
        } finally {
            conn.disconnect()
        }
    }

    fun failureFor(code: Int) = when (code) {
        401, 403 -> Failure.BAD_KEY
        429 -> Failure.RATE_LIMITED
        else -> Failure.SERVER
    }

    /** The message a provider put in its error body, if it put one there. */
    fun errorMessage(body: String): String = try {
        val json = JSONObject(body)
        when (val error = json.opt("error")) {
            is JSONObject -> string(error, "message")
            is String -> error
            else -> string(json, "message")
        }.take(300)
    } catch (e: Exception) {
        body.take(300)
    }
}
