package io.github.yusufipk.dikte

import android.app.PendingIntent
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.os.Build
import android.service.quicksettings.Tile
import android.service.quicksettings.TileService
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.launch

/**
 * A quick settings tile: pull the shade down, tap Dikte, and the bubble is
 * there. Tapped again it hides. With the service not running yet, the tap goes
 * through StartActivity, because the microphone may only be claimed by a
 * service started while something of the app is on screen.
 */
class DikteTile : TileService() {
    companion object {
        fun refresh(context: Context) {
            requestListeningState(context, ComponentName(context, DikteTile::class.java))
        }
    }

    private var listening: CoroutineScope? = null

    // Followed for as long as the shade is open, so a tap here or on the
    // notification shows at once rather than the next time it is pulled down.
    override fun onStartListening() {
        super.onStartListening()
        listening?.cancel()
        listening = CoroutineScope(SupervisorJob() + Dispatchers.Main).also { scope ->
            scope.launch {
                combine(OverlayService.running, OverlayService.visible) { r, v -> r && v }
                    .collect { on -> draw(on) }
            }
        }
    }

    override fun onStopListening() {
        listening?.cancel()
        listening = null
        super.onStopListening()
    }

    private fun draw(on: Boolean) {
        val tile = qsTile ?: return
        tile.state = if (on) Tile.STATE_ACTIVE else Tile.STATE_INACTIVE
        tile.label = getString(R.string.app_name)
        tile.updateTile()
    }

    override fun onClick() {
        super.onClick()
        if (OverlayService.running.value) {
            OverlayService.send(this, OverlayService.ACTION_TOGGLE)
            return
        }
        val intent = Intent(this, StartActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
            startActivityAndCollapse(PendingIntent.getActivity(this, 0, intent, PendingIntent.FLAG_IMMUTABLE))
        } else {
            // The only form below Android 14, where the PendingIntent one is missing.
            @Suppress("DEPRECATION")
            @android.annotation.SuppressLint("StartActivityAndCollapseDeprecated")
            startActivityAndCollapse(intent)
        }
    }
}
