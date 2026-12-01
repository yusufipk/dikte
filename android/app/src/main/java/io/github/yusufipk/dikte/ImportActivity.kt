package io.github.yusufipk.dikte

import android.os.Build
import android.os.Bundle
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.AutoFixHigh
import androidx.compose.material.icons.outlined.DesktopWindows
import androidx.compose.material.icons.outlined.GraphicEq
import androidx.compose.material.icons.outlined.Spellcheck
import androidx.compose.material.icons.outlined.Translate
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp

/**
 * Opened by a dikte://import link, from the app's own QR scanner or from
 * anywhere else that hands one over. Nothing is written until the user has
 * seen where the dictations would go and agreed: a link from somewhere else
 * could otherwise quietly send every recording to a stranger's server.
 */
class ImportActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        // Another app's overlay must not be able to sit over the dialog and
        // collect the tap on Import.
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) window.setHideOverlayWindows(true)
        window.decorView.filterTouchesWhenObscured = true
        val transfer = intent?.dataString?.let(Transfer::parse)
        if (transfer == null) {
            Toast.makeText(this, R.string.import_invalid, Toast.LENGTH_LONG).show()
            finish()
            return
        }
        val settings = Settings(this)
        setContent {
            DikteTheme {
                ImportDialog(transfer, settings, apply = {
                    transfer.applyTo(settings)
                    Toast.makeText(this, R.string.import_done, Toast.LENGTH_SHORT).show()
                    finish()
                }, cancel = { finish() })
            }
        }
    }
}

/** Split from the activity so a screenshot test can show it with made-up settings. */
@Composable
internal fun ImportDialog(transfer: Transfer, settings: Settings, apply: () -> Unit, cancel: () -> Unit) {
    AlertDialog(
        onDismissRequest = cancel,
        icon = { Icon(Icons.Outlined.DesktopWindows, null) },
        title = { Text(stringResource(R.string.import_title)) },
        text = { Summary(transfer, settings) },
        confirmButton = {
            Button(apply) { Text(stringResource(R.string.import_apply)) }
        },
        dismissButton = {
            TextButton(cancel) { Text(stringResource(R.string.cancel)) }
        },
    )
}

@Composable
private fun Summary(t: Transfer, settings: Settings) {
    Column(verticalArrangement = Arrangement.spacedBy(16.dp)) {
        t.transcribe?.let { Step(Icons.Outlined.GraphicEq, R.string.step_transcribe, it, Role.TRANSCRIBE, settings, t.backupModel) }
        t.cleanup?.let { Step(Icons.Outlined.AutoFixHigh, R.string.cleanup, it, Role.CLEANUP, settings, null) }
        if (t.cleanupEnabled == false) {
            Line(Icons.Outlined.AutoFixHigh, R.string.cleanup) { Muted(stringResource(R.string.off)) }
        }
        t.language?.let {
            Line(Icons.Outlined.Translate, R.string.language) {
                Muted(stringResource(when (it) {
                    "tr" -> R.string.lang_tr
                    "en" -> R.string.lang_en
                    else -> R.string.lang_auto
                }))
            }
        }
        t.dictionary?.let {
            Line(Icons.Outlined.Spellcheck, R.string.dictionary) { Muted(Api.terms(it).size.toString()) }
        }
    }
}

/**
 * One step: the service, the host its audio or text goes to (always, and
 * flagged when it is not the service's own), the model, and whether the key
 * changes. The key itself is never shown.
 */
@Composable
private fun Step(icon: ImageVector, label: Int, e: Endpoint, role: Role, settings: Settings, backup: String?) {
    val name = if (e.provider == Provider.CUSTOM) stringResource(R.string.custom) else e.provider.label
    val host = Transfer.host(e.baseUrl).orEmpty()
    val own = e.provider != Provider.CUSTOM && host == Transfer.host(e.provider.baseUrl)
    Line(icon, label) {
        Text("$name, $host", color = if (own) MaterialTheme.colorScheme.onSurfaceVariant
                                     else MaterialTheme.colorScheme.error)
        if (!own && e.provider != Provider.CUSTOM) {
            Text(stringResource(R.string.import_other_host), color = MaterialTheme.colorScheme.error,
                style = MaterialTheme.typography.bodySmall)
        }
        listOfNotNull(e.model.ifBlank { null }, backup?.ifBlank { null }).forEach { Muted(it) }
        if (e.apiKey != settings.apiKey(role, e.provider)) {
            Muted(stringResource(R.string.import_new_key))
        }
    }
}

@Composable
private fun Muted(text: String) = Text(text, color = MaterialTheme.colorScheme.onSurfaceVariant)

/** A labelled block with its icon beside it, the way the settings screen shows each card. */
@Composable
private fun Line(icon: ImageVector, label: Int, body: @Composable () -> Unit) {
    Row {
        Icon(icon, null, tint = MaterialTheme.colorScheme.onSurfaceVariant,
            modifier = Modifier.padding(top = 2.dp).size(20.dp))
        Spacer(Modifier.width(12.dp))
        Column {
            Text(stringResource(label), fontWeight = FontWeight.SemiBold,
                color = MaterialTheme.colorScheme.onSurface)
            body()
        }
    }
}
