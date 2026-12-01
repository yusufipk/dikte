package io.github.yusufipk.dikte

import android.content.Context
import android.content.SharedPreferences

/**
 * The services the phone can talk to. All of them speak OpenAI's API, so one
 * client serves every one and only the address, the key and the model names
 * change. The defaults match the desktop app's OpenRouter defaults.
 */
enum class Provider(
    val label: String,
    val baseUrl: String,
    val transcribeModel: String,
    val cleanupModel: String,
    val keyOptional: Boolean = false,
) {
    OPENROUTER("OpenRouter", "https://openrouter.ai/api/v1",
        "openai/gpt-4o-transcribe", "google/gemini-3.5-flash-lite"),
    OPENAI("OpenAI", "https://api.openai.com/v1", "gpt-4o-transcribe", ""),
    GROQ("Groq", "https://api.groq.com/openai/v1", "whisper-large-v3-turbo", ""),
    // A server of the user's own. Its address is typed in, a server on the
    // same network often wants no key, and an empty model name lets a server
    // with one model loaded answer with it.
    CUSTOM("Custom server", "", "", "", keyOptional = true);

    companion object {
        fun of(name: String?) = entries.firstOrNull { it.name == name } ?: OPENROUTER
    }
}

/**
 * Where a step runs: a service (with a [Provider]), Gemini Nano through
 * Android's own model, or a model Dikte downloaded and runs itself.
 * Transcription has no Nano option.
 */
enum class Engine {
    CLOUD, NANO, PHONE;

    companion object {
        fun of(name: String?) = entries.firstOrNull { it.name == name } ?: CLOUD
    }
}

/** The two steps of a dictation, each of which may go to a different service. */
enum class Role(val key: String) { TRANSCRIBE("transcribe"), CLEANUP("cleanup") }

/** Where one step's request goes. */
data class Endpoint(
    val provider: Provider,
    val baseUrl: String,
    val apiKey: String,
    val model: String,
)

/** What one dictation needs to know, read once when it starts. */
data class DictationSettings(
    val transcribeEngine: Engine,
    val whisperModel: LocalModel,
    val transcribe: Endpoint,
    val backupModel: String,
    val cleanupEnabled: Boolean,
    val cleanupEngine: Engine,
    val llmModel: LocalModel,
    val cleanup: Endpoint,
    val language: String,
    val dictionary: String,
)

/**
 * Plain private preferences. The file lives in the app's own data directory and
 * is kept out of cloud backups by the manifest, so the key never leaves the
 * phone through a backup.
 *
 * Every value is stored per step and per provider, so the transcription and the
 * cleanup can use two different servers (as the desktop allows), and switching
 * a provider back and forth does not lose what was typed for the other one.
 */
class Settings(context: Context) {
    private val models = ModelStore(context)
    private val prefs: SharedPreferences =
        context.applicationContext.getSharedPreferences("dikte", Context.MODE_PRIVATE)

    private fun name(r: Role, p: Provider, field: String) = "${r.key}_${p.name}_$field"

    fun provider(r: Role) = Provider.of(prefs.getString("${r.key}_provider", null))
    fun setProvider(r: Role, p: Provider) = prefs.edit().putString("${r.key}_provider", p.name).apply()

    fun apiKey(r: Role, p: Provider) = prefs.getString(name(r, p, "key"), "") ?: ""
    fun setApiKey(r: Role, p: Provider, value: String) =
        prefs.edit().putString(name(r, p, "key"), value.trim()).apply()

    fun baseUrl(r: Role, p: Provider) = prefs.getString(name(r, p, "base_url"), null) ?: p.baseUrl
    fun setBaseUrl(r: Role, p: Provider, value: String) =
        prefs.edit().putString(name(r, p, "base_url"), value.trim()).apply()

    fun model(r: Role, p: Provider) = prefs.getString(name(r, p, "model"), null)
        ?: if (r == Role.TRANSCRIBE) p.transcribeModel else p.cleanupModel
    fun setModel(r: Role, p: Provider, value: String) =
        prefs.edit().putString(name(r, p, "model"), value.trim()).apply()

    /** Cloud unless the user picked otherwise, so an update changes nothing by itself. */
    fun engine(r: Role) = Engine.of(prefs.getString("${r.key}_engine", null))
    fun setEngine(r: Role, e: Engine) = prefs.edit().putString("${r.key}_engine", e.name).apply()

    /**
     * The downloaded model a step uses when it runs on the phone. One found on
     * the phone in place of a missing choice is stored, so a later download
     * does not switch the step to another model behind the user's back.
     */
    fun localModel(kind: ModelKind): LocalModel {
        val stored = prefs.getString("${kind.key}_model", null)
        val m = LocalModel.of(stored, kind, models::has)
        if (m.name != stored && models.has(m)) setLocalModel(m)
        return m
    }
    fun setLocalModel(m: LocalModel) = prefs.edit().putString("${m.kind.key}_model", m.name).apply()

    /** Asked on OpenRouter when the main model is rate limited or down. */
    var backupModel: String
        get() = prefs.getString("backup_model", "") ?: ""
        set(value) = prefs.edit().putString("backup_model", value.trim()).apply()

    var cleanupEnabled: Boolean
        get() = prefs.getBoolean("cleanup_enabled", true)
        set(value) = prefs.edit().putBoolean("cleanup_enabled", value).apply()

    /** "auto", or a two-letter code. */
    var language: String
        get() = prefs.getString("language", "auto") ?: "auto"
        set(value) = prefs.edit().putString("language", value).apply()

    /** Names and terms, one per line or comma separated, as on the desktop. */
    var dictionary: String
        get() = prefs.getString("dictionary", "") ?: ""
        set(value) = prefs.edit().putString("dictionary", value).apply()

    /** Where the bubble was left, so it comes back to the same spot. */
    var bubbleX: Int
        get() = prefs.getInt("bubble_x", -1)
        set(value) = prefs.edit().putInt("bubble_x", value).apply()
    var bubbleY: Int
        get() = prefs.getInt("bubble_y", -1)
        set(value) = prefs.edit().putInt("bubble_y", value).apply()

    fun endpoint(r: Role): Endpoint {
        val p = provider(r)
        return Endpoint(p, baseUrl(r, p), apiKey(r, p), model(r, p))
    }

    /** An endpoint brought over from the desktop, which also moves the step back to it. */
    fun store(r: Role, e: Endpoint) {
        setEngine(r, Engine.CLOUD)
        setProvider(r, e.provider)
        setBaseUrl(r, e.provider, e.baseUrl)
        setApiKey(r, e.provider, e.apiKey)
        setModel(r, e.provider, e.model)
    }

    /** Counts imports, so the settings screen knows to read itself again. */
    var imports: Int
        get() = prefs.getInt("imports", 0)
        set(value) = prefs.edit().putInt("imports", value).apply()

    fun snapshot() = DictationSettings(
        transcribeEngine = if (engine(Role.TRANSCRIBE) == Engine.PHONE) Engine.PHONE else Engine.CLOUD,
        whisperModel = localModel(ModelKind.WHISPER),
        transcribe = endpoint(Role.TRANSCRIBE),
        backupModel = backupModel,
        cleanupEnabled = cleanupEnabled,
        cleanupEngine = engine(Role.CLEANUP),
        llmModel = localModel(ModelKind.LLM),
        cleanup = endpoint(Role.CLEANUP),
        language = language,
        dictionary = dictionary,
    )
}
