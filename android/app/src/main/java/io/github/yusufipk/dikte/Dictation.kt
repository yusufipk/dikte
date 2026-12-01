package io.github.yusufipk.dikte

import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.isActive

/** How the text of one dictation gets cleaned up. */
sealed interface Cleanup {
    data object Off : Cleanup
    data class Cloud(val endpoint: Endpoint) : Cleanup
    data object Nano : Cleanup
    data class Phone(val model: LocalModel) : Cleanup

    companion object {
        fun of(s: DictationSettings): Cleanup = when {
            !s.cleanupEnabled -> Off
            s.cleanupEngine == Engine.NANO -> Nano
            s.cleanupEngine == Engine.PHONE -> Phone(s.llmModel)
            // A hosted service with no model named has nothing to ask.
            s.cleanup.model.isBlank() && s.cleanup.provider != Provider.CUSTOM -> Off
            else -> Cloud(s.cleanup)
        }
    }
}

/** The ways a transcript can be cleaned up, split out so the fallbacks can be tested. */
interface Cleaners {
    suspend fun cloud(e: Endpoint, raw: String): String
    suspend fun nano(raw: String): String
    suspend fun phone(m: LocalModel, raw: String): String
}

/** The text to copy, and why it is the raw transcript when an on-phone cleanup did not run. */
data class Cleaned(val text: String, val notice: OnDeviceFailure? = null)

/**
 * Cleans [raw] up, and never loses it: when the cleanup fails the raw
 * transcript is what the dictation ends with. A failed cloud cleanup does that
 * quietly, as on the desktop; an on-phone one says why, since the user chose
 * it and may not know it could not run. Only a cancel by the user gets through.
 */
suspend fun clean(route: Cleanup, raw: String, cleaners: Cleaners, aborted: () -> Boolean): Cleaned {
    return try {
        when (route) {
            Cleanup.Off -> Cleaned(raw)
            is Cleanup.Cloud -> Cleaned(cleaners.cloud(route.endpoint, raw))
            Cleanup.Nano -> Cleaned(cleaners.nano(raw).ifBlank { throw OnDeviceException(OnDeviceFailure.FAILED) })
            is Cleanup.Phone ->
                Cleaned(cleaners.phone(route.model, raw).ifBlank { throw OnDeviceException(OnDeviceFailure.FAILED) })
        }
    } catch (e: Exception) {
        // A cancel of this dictation gets through. A CancellationException
        // from inside a library (AICore cancelling its own task) does not:
        // it is a failed cleanup, and the transcript is already there.
        if (aborted() || e is CancellationException && !currentCoroutineContext().isActive) throw e
        when {
            route is Cleanup.Cloud -> Cleaned(raw)
            e is OnDeviceException -> Cleaned(raw, e.failure)
            else -> Cleaned(raw, OnDeviceFailure.FAILED)
        }
    }
}
