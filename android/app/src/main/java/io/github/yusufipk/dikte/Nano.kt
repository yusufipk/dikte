package io.github.yusufipk.dikte

import com.google.mlkit.genai.common.DownloadStatus
import com.google.mlkit.genai.common.FeatureStatus
import com.google.mlkit.genai.common.GenAiException
import com.google.mlkit.genai.prompt.Candidate
import com.google.mlkit.genai.prompt.Generation
import com.google.mlkit.genai.prompt.SystemInstruction
import com.google.mlkit.genai.prompt.TextPart
import com.google.mlkit.genai.prompt.generateContentRequest
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.flow.StateFlow

/** Gemini Nano as the phone reports it. */
enum class NanoStatus { UNAVAILABLE, DOWNLOADABLE, DOWNLOADING, AVAILABLE }

/**
 * Cleanup with Gemini Nano through ML Kit's Prompt API, which runs Android's
 * own on-device model (AICore). Nothing is downloaded by the app: the model
 * belongs to the system, and only phones on Google's list have it.
 *
 * AICore runs a request only while the app is the one on screen. A dictation
 * made through the bubble over another app is refused with
 * BACKGROUND_USE_BLOCKED, and the dictation then keeps the raw transcript.
 */
object Nano {
    private val _status = MutableStateFlow<NanoStatus?>(null)
    /** Null until the first check; the settings screen keeps the option off meanwhile. */
    val status: StateFlow<NanoStatus?> = _status

    private fun client() = Generation.getClient()

    /** Asks the system; anything going wrong on the way counts as unavailable. */
    suspend fun refresh(): NanoStatus {
        val status = try {
            val model = client()
            try {
                when (model.checkStatus()) {
                    FeatureStatus.AVAILABLE -> NanoStatus.AVAILABLE
                    FeatureStatus.DOWNLOADABLE -> NanoStatus.DOWNLOADABLE
                    FeatureStatus.DOWNLOADING -> NanoStatus.DOWNLOADING
                    else -> NanoStatus.UNAVAILABLE
                }
            } finally {
                model.close()
            }
        } catch (e: CancellationException) {
            throw e
        } catch (e: Throwable) {
            // No AICore, no Play services, or an ML Kit that cannot start on
            // this phone (or in a test): all of it means "not here".
            NanoStatus.UNAVAILABLE
        }
        _status.value = status
        return status
    }

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)

    /** Has the system fetch the model, on past the settings screen being left. */
    fun startDownload() {
        scope.launch { download() }
    }

    /** Has the system fetch the model, then reads the status again. */
    private suspend fun download() {
        _status.value = NanoStatus.DOWNLOADING
        try {
            val model = client()
            try {
                model.download().collect { s ->
                    if (s is DownloadStatus.DownloadFailed) throw s.e
                }
            } finally {
                model.close()
            }
        } catch (e: CancellationException) {
            throw e
        } catch (e: Throwable) {
            // Read below; the status says what is left.
        }
        refresh()
    }

    suspend fun cleanup(system: String, text: String): String {
        val model = try {
            client()
        } catch (e: Throwable) {
            throw OnDeviceException(OnDeviceFailure.UNAVAILABLE, e.message.orEmpty())
        }
        try {
            if (model.checkStatus() != FeatureStatus.AVAILABLE) {
                throw OnDeviceException(OnDeviceFailure.UNAVAILABLE)
            }
            // Gemini Nano 2 phones have no system instructions; there the
            // rules go in front of the text instead.
            val separate = try { model.isSystemPromptAvailable() } catch (e: GenAiException) { false }
            val request = if (separate) {
                generateContentRequest(SystemInstruction(system), TextPart(Prompts.wrap(text))) { tune() }
            } else {
                generateContentRequest(TextPart(system + "\n\n" + Prompts.wrap(text))) { tune() }
            }
            val candidate = model.generateContent(request).candidates.firstOrNull()
            val out = Prompts.unwrap(candidate?.text.orEmpty())
            // Cut off at the output limit: the raw transcript is the better of the two.
            if (out.isEmpty() || candidate?.finishReason == Candidate.FinishReason.MAX_TOKENS) {
                throw OnDeviceException(OnDeviceFailure.FAILED, "empty")
            }
            return out
        } catch (e: GenAiException) {
            throw OnDeviceException(failure(e.errorCode), e.message.orEmpty())
        } finally {
            model.close()
        }
    }

    private fun com.google.mlkit.genai.prompt.GenerateContentRequest.Builder.tune() {
        temperature = 0f
        topK = 1
        maxOutputTokens = 4000
    }

    fun failure(code: Int): OnDeviceFailure = when (code) {
        GenAiException.ErrorCode.BACKGROUND_USE_BLOCKED -> OnDeviceFailure.FOREGROUND
        GenAiException.ErrorCode.NOT_AVAILABLE, GenAiException.ErrorCode.NOT_SUPPORTED,
        GenAiException.ErrorCode.AICORE_INCOMPATIBLE, GenAiException.ErrorCode.NEEDS_SYSTEM_UPDATE ->
            OnDeviceFailure.UNAVAILABLE
        else -> OnDeviceFailure.FAILED
    }
}
