package io.github.yusufipk.dikte

import android.content.Context
import java.util.Locale

/**
 * The cleanup prompt, built the way the desktop builds it for a dictation: the
 * base in Turkish or English, then the personal dictionary as a glossary. The
 * texts in assets/prompts are copies of dikte/config.py, and a test on the
 * desktop side fails when the two drift apart.
 */
object Prompts {
    fun cleanup(context: Context, s: DictationSettings): String {
        val turkish = when (s.language) {
            "tr" -> true
            "auto" -> Locale.getDefault().language == "tr"
            else -> false
        }
        val suffix = if (turkish) "tr" else "en"
        return build(asset(context, "cleanup_$suffix.txt"),
            asset(context, "glossary_$suffix.txt"), s.dictionary)
    }

    fun build(base: String, glossaryRule: String, dictionary: String): String {
        val terms = Api.terms(dictionary)
        if (terms.isEmpty()) return base
        return base + glossaryRule.replace("{glossary}", terms.joinToString("\n"))
    }

    private fun asset(context: Context, name: String) =
        context.assets.open("prompts/$name").bufferedReader(Charsets.UTF_8).use { it.readText() }
}
