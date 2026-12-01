package io.github.yusufipk.dikte

import android.Manifest
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Bundle
import android.provider.Settings as AndroidSettings
import androidx.activity.ComponentActivity
import androidx.core.content.ContextCompat

/**
 * Starts the bubble and gets out of the way, with nothing drawn. Being an
 * activity on screen for that moment is what lets the service claim the
 * microphone. Without the permissions it needs, the app opens instead so they
 * can be granted.
 */
class StartActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val mic = ContextCompat.checkSelfPermission(this, Manifest.permission.RECORD_AUDIO) ==
            PackageManager.PERMISSION_GRANTED
        if (mic && AndroidSettings.canDrawOverlays(this)) {
            OverlayService.start(this)
        } else {
            startActivity(Intent(this, MainActivity::class.java)
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP))
        }
        finish()
    }
}
