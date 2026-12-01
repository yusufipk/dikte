package io.github.yusufipk.dikte

import android.app.ActivityManager
import android.content.Context
import android.os.Build
import java.io.File

/** What the phone can run, asked before a native library or a model is loaded. */
object Device {
    /**
     * The native libraries are built for arm64 with ARMv8.2 dot product and
     * half-float arithmetic; on a CPU without them they would die on the
     * first instruction they lack. /proc/cpuinfo lists them as "asimddp" and
     * "asimdhp" (or "fphp") on every core.
     */
    fun cpuSupports(cpuinfo: String): Boolean {
        val lines = cpuinfo.lineSequence().filter { it.trimStart().startsWith("Features") }.toList()
        if (lines.isEmpty()) return false
        return lines.all { line ->
            val flags = line.substringAfter(':').trim().split(Regex("\\s+")).toSet()
            "asimddp" in flags && ("asimdhp" in flags || "fphp" in flags)
        }
    }

    /** Whether the on-phone engines can run here at all. */
    val nativeSupported: Boolean by lazy {
        "arm64-v8a" in Build.SUPPORTED_ABIS && try {
            cpuSupports(File("/proc/cpuinfo").readText())
        } catch (e: Exception) {
            false
        }
    }

    /**
     * Threads for inference: the big cores of a typical phone. More than four
     * puts work on the small cores, which then hold the big ones back.
     */
    val threads: Int get() = Runtime.getRuntime().availableProcessors().coerceIn(1, 4)

    /** Free memory as Android counts it, and whether it already calls the phone low on it. */
    fun memory(context: Context): Pair<Long, Boolean> {
        val info = ActivityManager.MemoryInfo()
        context.getSystemService(ActivityManager::class.java).getMemoryInfo(info)
        return info.availMem to info.lowMemory
    }
}

/**
 * Refuses a model the phone has clearly no room for. Loading it anyway gets
 * the app, or whatever the user was typing into, killed by the system; the
 * dictation is better off without the on-phone step.
 */
object MemoryGuard {
    /** Kept free for the system and the app in front, beyond the model's own needs. */
    const val HEADROOM = 400_000_000L

    fun enough(available: Long, low: Boolean, model: LocalModel): Boolean =
        !low && available >= model.bytes + model.workBytes + HEADROOM

    /** What the phone should have free, for the tooltip. */
    fun need(model: LocalModel): Long = model.bytes + model.workBytes + HEADROOM
}
