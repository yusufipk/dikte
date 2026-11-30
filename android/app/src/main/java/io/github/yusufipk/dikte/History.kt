package io.github.yusufipk.dikte

import android.content.Context
import org.json.JSONArray
import org.json.JSONObject

data class Entry(val time: Long, val text: String)

/**
 * The last dictations, kept so one is not lost when the clipboard is
 * overwritten before it was pasted. Only the text is kept, never the audio.
 */
class History(context: Context) {
    companion object {
        const val LIMIT = 30
    }

    private val prefs = context.applicationContext.getSharedPreferences("history", Context.MODE_PRIVATE)

    fun all(): List<Entry> {
        val array = try {
            JSONArray(prefs.getString("entries", "[]"))
        } catch (e: Exception) {
            JSONArray()
        }
        return (0 until array.length()).map {
            val o = array.getJSONObject(it)
            Entry(o.optLong("time"), o.optString("text"))
        }
    }

    fun add(text: String) {
        val entries = listOf(Entry(System.currentTimeMillis(), text)) + all()
        save(entries.take(LIMIT))
    }

    fun clear() = save(emptyList())

    private fun save(entries: List<Entry>) {
        val array = JSONArray()
        entries.forEach { array.put(JSONObject().put("time", it.time).put("text", it.text)) }
        prefs.edit().putString("entries", array.toString()).apply()
    }
}
