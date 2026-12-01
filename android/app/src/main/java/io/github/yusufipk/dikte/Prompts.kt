package io.github.yusufipk.dikte

import android.content.Context
import java.util.Locale

/**
 * The cleanup prompt, built the way the desktop builds it for a dictation: the
 * base in Turkish or English, then the personal dictionary as a glossary. The
 * texts in assets/prompts are copies of dikte/config.py, and a test on the
 * desktop side fails when the two drift apart.
 *
 * A model on the phone gets a much shorter prompt with the same rules, from
 * assets/prompts/ondevice: a small model follows a few plain lines better
 * than two pages, and Gemini Nano wants its instructions under about 150
 * words. Those files are the app's own and are not synced with the desktop.
 */
object Prompts {
    fun cleanup(context: Context, s: DictationSettings): String {
        val suffix = suffix(s.language, Locale.getDefault().language)
        return build(asset(context, "cleanup_$suffix.txt"),
            asset(context, "glossary_$suffix.txt"), s.dictionary)
    }

    fun compact(context: Context, s: DictationSettings): String {
        val suffix = suffix(s.language, Locale.getDefault().language)
        return buildCompact(asset(context, "ondevice/cleanup_$suffix.txt"),
            asset(context, "ondevice/glossary_$suffix.txt"), s.dictionary)
    }

    /** "tr" or "en": the language setting, or the phone's own when it is on auto. */
    fun suffix(language: String, phoneLanguage: String): String = when (language) {
        "tr" -> "tr"
        "auto" -> if (phoneLanguage == "tr") "tr" else "en"
        else -> "en"
    }

    fun build(base: String, glossaryRule: String, dictionary: String): String {
        val terms = Api.terms(dictionary)
        if (terms.isEmpty()) return base
        return base + glossaryRule.replace("{glossary}", terms.joinToString("\n"))
    }

    /** The glossary on one line, so the short prompt stays short. */
    fun buildCompact(base: String, glossaryRule: String, dictionary: String): String {
        val terms = Api.terms(dictionary)
        if (terms.isEmpty()) return base.trimEnd()
        return base.trimEnd() + "\n" + glossaryRule.replace("{glossary}", terms.joinToString(", "))
    }

    /**
     * The text without anything shaped like a chat control token
     * ("<|im_end|>" and the like). llama.cpp reads those in the prompt as the
     * real tokens, so one in a transcript could end the user's turn and
     * start a new system one. Nobody dictates them.
     */
    fun withoutControlTokens(text: String) = text.replace(Regex("<\\|[^|<>\\s]{1,40}\\|>"), "")

    /** What the model is handed: the transcript, marked off from any instruction. */
    fun wrap(text: String) = "<transcript>\n$text\n</transcript>"

    /**
     * A small model's reply without what is not the text: an empty or leftover
     * thinking block, or the transcript tags or the example label echoed back.
     */
    fun unwrap(reply: String): String = reply
        .replace(Regex("(?s)<think>.*?</think>"), "")
        .replace("<transcript>", "")
        .replace("</transcript>", "")
        .trim()
        // Small models sometimes echo the label of the prompt's example.
        // The Turkish letters are spelled out: Android's ICU regex does not fold ı and I.
        .replace(Regex("^(Example output|[Öö]rnek [Çç][ıIi]kt[ıIi])\\s*:\\s*", RegexOption.IGNORE_CASE), "")

    private fun asset(context: Context, name: String) =
        context.assets.open("prompts/$name").bufferedReader(Charsets.UTF_8).use { it.readText() }
}
