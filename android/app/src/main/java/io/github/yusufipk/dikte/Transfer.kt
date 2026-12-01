package io.github.yusufipk.dikte

import org.json.JSONException
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.net.URI
import java.util.Base64
import java.util.zip.Inflater

/**
 * Settings carried over from the desktop app, which `dikte phone` puts in a QR
 * code as dikte://import#z<base64url of zlib-compressed JSON>. Every field is
 * optional: what the desktop could not express for the phone (a local model, an agent CLI doing the cleanup) is simply left out, and
 * what the phone has stays as it was.
 */
data class Transfer(
    val transcribe: Endpoint?,
    val backupModel: String?,
    val cleanupEnabled: Boolean?,
    val cleanup: Endpoint?,
    val language: String?,
    val dictionary: String?,
) {
    fun applyTo(settings: Settings) {
        transcribe?.let { settings.store(Role.TRANSCRIBE, it) }
        backupModel?.let { settings.backupModel = it }
        cleanupEnabled?.let { settings.cleanupEnabled = it }
        cleanup?.let { settings.store(Role.CLEANUP, it) }
        language?.let { settings.language = it }
        dictionary?.let { settings.dictionary = it }
        settings.imports += 1
    }

    companion object {
        const val SCHEME = "dikte"
        const val HOST = "import"
        private val LANGUAGES = setOf("auto", "tr", "en")

        /** The settings in a link, or null when it is not one of ours. */
        fun parse(link: String): Transfer? {
            val prefix = "$SCHEME://$HOST#z"
            if (!link.startsWith(prefix)) return null
            return try {
                val packed = Base64.getUrlDecoder().decode(link.removePrefix(prefix).trimEnd('='))
                val json = JSONObject(String(inflate(packed), Charsets.UTF_8))
                if (json.optInt("v") != 1) return null
                Transfer(
                    transcribe = json.optJSONObject("t")?.let(::endpoint),
                    backupModel = json.optJSONObject("t")?.let { text(it, "b", 200) },
                    cleanupEnabled = if (json.has("ce")) json.optBoolean("ce") else null,
                    cleanup = json.optJSONObject("c")?.let(::endpoint),
                    language = text(json, "l", 8)?.takeIf { it in LANGUAGES },
                    dictionary = text(json, "d", 4000),
                )
            } catch (e: IllegalArgumentException) {
                null
            } catch (e: JSONException) {
                null
            } catch (e: java.util.zip.DataFormatException) {
                null
            }
        }

        /** zlib, with a ceiling so a crafted link cannot inflate without end. */
        private fun inflate(data: ByteArray): ByteArray {
            val inflater = Inflater()
            try {
                inflater.setInput(data)
                val out = ByteArrayOutputStream()
                val buffer = ByteArray(4096)
                while (!inflater.finished()) {
                    val n = inflater.inflate(buffer)
                    if (n == 0 && (inflater.needsInput() || inflater.needsDictionary())) {
                        throw java.util.zip.DataFormatException("truncated")
                    }
                    out.write(buffer, 0, n)
                    if (out.size() > 64 * 1024) throw java.util.zip.DataFormatException("too large")
                }
                return out.toByteArray()
            } finally {
                inflater.end()
            }
        }

        private fun endpoint(o: JSONObject): Endpoint? {
            val provider = Provider.entries.firstOrNull { it.name == text(o, "p", 20) } ?: return null
            val url = text(o, "u", 500) ?: provider.baseUrl
            if (host(url) == null) return null
            return Endpoint(provider, url, text(o, "k", 500).orEmpty(), text(o, "m", 200).orEmpty())
        }

        /**
         * The host of a plain web address, or null for anything that could
         * mislead the confirmation screen or the connection: another scheme
         * (a file), a user part ("https://openrouter.ai@elsewhere"), or
         * characters that are invisible or reorder the text around them.
         */
        fun host(url: String): String? {
            if (url.any { it.isISOControl() || Character.getType(it) == Character.FORMAT.toInt() }) {
                return null
            }
            val uri = try { URI(url) } catch (e: Exception) { return null }
            if (uri.scheme != "https" && uri.scheme != "http") return null
            if (uri.rawUserInfo != null) return null
            return uri.host?.takeIf { it.isNotEmpty() }
        }

        private fun text(o: JSONObject, key: String, limit: Int): String? =
            if (o.isNull(key)) null else (o.opt(key) as? String)?.trim()?.take(limit)
    }
}
