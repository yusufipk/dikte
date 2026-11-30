package io.github.yusufipk.dikte

import android.Manifest
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.provider.Settings as AndroidSettings
import android.text.format.DateUtils
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawingPadding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.AutoFixHigh
import androidx.compose.material.icons.outlined.CheckCircle
import androidx.compose.material.icons.outlined.ContentCopy
import androidx.compose.material.icons.outlined.DesktopWindows
import androidx.compose.material.icons.outlined.GraphicEq
import androidx.compose.material.icons.outlined.History
import androidx.compose.material.icons.outlined.Layers
import androidx.compose.material.icons.outlined.Mic
import androidx.compose.material.icons.outlined.MicOff
import androidx.compose.material.icons.outlined.Notifications
import androidx.compose.material.icons.outlined.QrCodeScanner
import androidx.compose.material.icons.outlined.Translate
import androidx.compose.material.icons.outlined.Visibility
import androidx.compose.material.icons.outlined.VisibilityOff
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.FilledTonalIconButton
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.OutlinedTextFieldDefaults
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TextFieldColors
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.layout.Layout
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.semantics.Role as SemanticsRole
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.input.VisualTransformation
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Constraints
import androidx.compose.ui.unit.dp
import androidx.core.content.ContextCompat
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.compose.LocalLifecycleOwner
import com.google.mlkit.vision.codescanner.GmsBarcodeScanning

/** The desktop app's "Classic dark" theme (dikte/theme.py). */
private object Classic {
    val base = Color(0xFF101010)
    val surface = Color(0xFF202020)
    val border = Color(0xFF474747)
    val text = Color(0xFFF5F5F5)
    val muted = Color(0xFFBBBBBB)
    val accent = Color(0xFFDDDDDD)
    val accentText = Color(0xFF101010)
    val hover = Color(0xFF303030)
    val outline = Color(0xFF777777)
    val danger = Color(0xFFFF8A8A)
    val warn = Color(0xFFE8C170)
}

internal val ClassicDark = darkColorScheme(
    primary = Classic.accent,
    onPrimary = Classic.accentText,
    primaryContainer = Classic.hover,
    onPrimaryContainer = Classic.text,
    secondary = Classic.muted,
    onSecondary = Classic.accentText,
    secondaryContainer = Classic.hover,
    onSecondaryContainer = Classic.text,
    tertiary = Classic.warn,
    onTertiary = Classic.accentText,
    background = Classic.base,
    onBackground = Classic.text,
    surface = Classic.base,
    onSurface = Classic.text,
    surfaceVariant = Classic.surface,
    onSurfaceVariant = Classic.muted,
    surfaceContainerLowest = Classic.base,
    surfaceContainerLow = Classic.surface,
    surfaceContainer = Classic.surface,
    surfaceContainerHigh = Classic.surface,
    surfaceContainerHighest = Classic.hover,
    surfaceBright = Classic.hover,
    surfaceDim = Classic.base,
    outline = Classic.outline,
    outlineVariant = Classic.border,
    error = Classic.danger,
    onError = Classic.accentText,
    inverseSurface = Classic.text,
    inverseOnSurface = Classic.base,
    inversePrimary = Classic.base,
)

@Composable
internal fun DikteTheme(content: @Composable () -> Unit) =
    MaterialTheme(colorScheme = ClassicDark, content = content)

class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        setContent {
            DikteTheme {
                Box(Modifier.fillMaxSize().background(MaterialTheme.colorScheme.background)) {
                    val running by OverlayService.running.collectAsState()
                    val visible by OverlayService.visible.collectAsState()
                    Home(running, visible)
                }
            }
        }
    }
}

/** Re-reads what can change while the app is in the background: permissions. */
@Composable
private fun OnResume(block: () -> Unit) {
    val owner = LocalLifecycleOwner.current
    DisposableEffect(owner) {
        val observer = LifecycleEventObserver { _, event ->
            if (event == Lifecycle.Event.ON_RESUME) block()
        }
        owner.lifecycle.addObserver(observer)
        onDispose { owner.lifecycle.removeObserver(observer) }
    }
}

/** The bubble's state comes in as parameters so screenshot tests can set it. */
@Composable
internal fun Home(running: Boolean, visible: Boolean) {
    // Changed by an import, which happens in a screen of its own; the fields
    // are read again only then, so a trip to a password manager does not
    // reset the one being typed in.
    val context = LocalContext.current
    val settings = remember { Settings(context) }
    var reload by remember { mutableIntStateOf(settings.imports) }
    OnResume { reload = settings.imports }
    BoxWithConstraints(Modifier.fillMaxSize().safeDrawingPadding()) {
        // A tablet or a phone on its side gets two columns rather than a
        // narrow one with half the screen empty.
        if (maxWidth >= 720.dp) {
            Row(Modifier.fillMaxSize().padding(16.dp), horizontalArrangement = Arrangement.spacedBy(16.dp)) {
                // No stretching of the last card to meet the history's bottom
                // edge: on a phone on its side the settings are taller than
                // the screen, and a weighted card there is squeezed to nothing.
                Column(Modifier.weight(1f).fillMaxHeight().verticalScroll(rememberScrollState()),
                    verticalArrangement = Arrangement.spacedBy(16.dp)) {
                    BubbleCard(running, visible)
                    key(reload) { SettingsCards() }
                }
                HistoryCard(Modifier.weight(1f).fillMaxHeight(), scrolls = true)
            }
        } else {
            Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(16.dp),
                verticalArrangement = Arrangement.spacedBy(16.dp)) {
                BubbleCard(running, visible)
                key(reload) { SettingsCards() }
                HistoryCard()
            }
        }
    }
}

@Composable
private fun SettingsCards() {
    val context = LocalContext.current
    val settings = remember { Settings(context) }
    ImportCard()
    StepCard(settings, Role.TRANSCRIBE)
    StepCard(settings, Role.CLEANUP)
    LanguageCard(settings, Modifier)
}

@Composable
private fun Section(modifier: Modifier = Modifier, content: @Composable ColumnScope.() -> Unit) {
    Card(
        modifier.fillMaxWidth(),
        shape = RoundedCornerShape(16.dp),
        colors = CardDefaults.cardColors(containerColor = Classic.surface, contentColor = Classic.text),
        border = BorderStroke(1.dp, Classic.hover),
    ) {
        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(12.dp), content = content)
    }
}

/** A card's heading: an icon badge, the title, and an optional control at the end. */
@Composable
private fun Heading(icon: ImageVector, title: String, end: @Composable () -> Unit = {}) {
    Row(Modifier.fillMaxWidth().heightIn(min = 40.dp), verticalAlignment = Alignment.CenterVertically) {
        Badge(icon)
        Spacer(Modifier.width(12.dp))
        Text(title, Modifier.weight(1f), style = MaterialTheme.typography.titleMedium,
            fontWeight = FontWeight.SemiBold, maxLines = 1, overflow = TextOverflow.Ellipsis)
        end()
    }
}

@Composable
private fun BubbleCard(running: Boolean, visible: Boolean) {
    val context = LocalContext.current
    var mic by remember { mutableStateOf(false) }
    var overlay by remember { mutableStateOf(false) }
    var notify by remember { mutableStateOf(false) }
    fun refresh() {
        mic = ContextCompat.checkSelfPermission(context, Manifest.permission.RECORD_AUDIO) ==
            PackageManager.PERMISSION_GRANTED
        overlay = AndroidSettings.canDrawOverlays(context)
        notify = Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU ||
            ContextCompat.checkSelfPermission(context, Manifest.permission.POST_NOTIFICATIONS) ==
            PackageManager.PERMISSION_GRANTED
    }
    OnResume { refresh() }
    val askMic = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { refresh() }
    val askNotify = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { refresh() }

    Section {
        Row(verticalAlignment = Alignment.CenterVertically) {
            BubblePreview(running, visible)
            Spacer(Modifier.width(16.dp))
            // The hint runs under the switch too, so it keeps to two lines on a phone.
            Column(Modifier.weight(1f)) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text(stringResource(when {
                            running && visible -> R.string.bubble_on
                            running -> R.string.bubble_hidden
                            else -> R.string.bubble_off
                        }),
                        Modifier.weight(1f),
                        style = MaterialTheme.typography.titleLarge, fontWeight = FontWeight.SemiBold)
                    // On means on screen: a hidden bubble reads as off, and
                    // switching it on brings it back.
                    Switch(
                        checked = running && visible,
                        // Always able to turn off, even after a permission was taken away.
                        enabled = running || (mic && overlay),
                        onCheckedChange = { on ->
                            if (on) OverlayService.start(context) else OverlayService.stop(context)
                        },
                    )
                }
                Text(stringResource(R.string.bubble_hint),
                    style = MaterialTheme.typography.bodyMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
        }
        if (!mic) {
            Permission(Icons.Outlined.Mic, R.string.perm_mic) {
                askMic.launch(Manifest.permission.RECORD_AUDIO)
            }
        }
        if (!overlay) {
            Permission(Icons.Outlined.Layers, R.string.perm_overlay) {
                context.startActivity(Intent(AndroidSettings.ACTION_MANAGE_OVERLAY_PERMISSION,
                    Uri.parse("package:${context.packageName}")))
            }
        }
        if (!notify && Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            Permission(Icons.Outlined.Notifications, R.string.perm_notify) {
                askNotify.launch(Manifest.permission.POST_NOTIFICATIONS)
            }
        }
    }
}

/** A small copy of the floating bubble, so the card shows what to look for on screen. */
@Composable
private fun BubblePreview(running: Boolean, visible: Boolean) {
    val on = running && visible
    Box(
        Modifier.size(52.dp).clip(CircleShape)
            .background(if (on) Color(0xFF181818) else Classic.hover)
            .border(3.dp, if (on) Classic.accent else Classic.border, CircleShape),
        contentAlignment = Alignment.Center,
    ) {
        Icon(
            when {
                on -> Icons.Outlined.Mic
                running -> Icons.Outlined.VisibilityOff
                else -> Icons.Outlined.MicOff
            },
            null,
            tint = if (on) Classic.text else Classic.outline,
            modifier = Modifier.size(24.dp),
        )
    }
}

@Composable
private fun Permission(icon: ImageVector, label: Int, grant: () -> Unit) {
    Row(
        Modifier.fillMaxWidth().clip(RoundedCornerShape(12.dp)).background(Classic.base)
            .padding(start = 12.dp, end = 8.dp, top = 8.dp, bottom = 8.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        // Amber, so a missing permission reads as the thing to fix first.
        Badge(icon, tint = Classic.warn)
        Spacer(Modifier.width(12.dp))
        Text(stringResource(label), Modifier.weight(1f), style = MaterialTheme.typography.bodyLarge)
        Spacer(Modifier.width(8.dp))
        OutlinedButton(onClick = grant, border = BorderStroke(1.dp, Classic.border)) {
            Text(stringResource(R.string.grant), maxLines = 1)
        }
    }
}

@Composable
private fun Badge(icon: ImageVector, tint: Color = Classic.accent) {
    Box(
        Modifier.size(36.dp).clip(CircleShape).background(tint.copy(alpha = 0.14f)),
        contentAlignment = Alignment.Center,
    ) {
        Icon(icon, null, tint = tint, modifier = Modifier.size(20.dp))
    }
}

@Composable
private fun ImportCard() {
    val context = LocalContext.current
    val scan = {
        // Google Play services draws the scanner, so the app needs no
        // camera permission of its own.
        GmsBarcodeScanning.getClient(context).startScan()
            .addOnSuccessListener { code ->
                val link = code.rawValue.orEmpty()
                if (Transfer.parse(link) == null) {
                    Toast.makeText(context, R.string.import_invalid, Toast.LENGTH_LONG).show()
                } else {
                    context.startActivity(Intent(context, ImportActivity::class.java)
                        .setAction(Intent.ACTION_VIEW).setData(Uri.parse(link)))
                }
            }
            .addOnFailureListener {
                Toast.makeText(context, R.string.scanner_missing, Toast.LENGTH_LONG).show()
            }
        Unit
    }
    // The whole row opens the scanner; the QR button at the end says what
    // the row does without a label that would push the title onto two lines.
    Card(
        onClick = scan,
        modifier = Modifier.fillMaxWidth(),
        shape = RoundedCornerShape(16.dp),
        colors = CardDefaults.cardColors(containerColor = Classic.surface, contentColor = Classic.text),
        border = BorderStroke(1.dp, Classic.hover),
    ) {
        Row(Modifier.padding(horizontal = 16.dp, vertical = 12.dp), verticalAlignment = Alignment.CenterVertically) {
            Badge(Icons.Outlined.DesktopWindows)
            Spacer(Modifier.width(12.dp))
            Text(stringResource(R.string.import_title), Modifier.weight(1f),
                style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.SemiBold,
                maxLines = 1, overflow = TextOverflow.Ellipsis)
            Spacer(Modifier.width(8.dp))
            FilledTonalIconButton(onClick = scan) {
                Icon(Icons.Outlined.QrCodeScanner, stringResource(R.string.scan))
            }
        }
    }
}

@Composable
private fun StepCard(settings: Settings, role: Role) {
    var provider by remember { mutableStateOf(settings.provider(role)) }
    var enabled by remember { mutableStateOf(role == Role.TRANSCRIBE || settings.cleanupEnabled) }

    Section {
        Heading(
            if (role == Role.TRANSCRIBE) Icons.Outlined.GraphicEq else Icons.Outlined.AutoFixHigh,
            stringResource(if (role == Role.TRANSCRIBE) R.string.step_transcribe else R.string.cleanup),
        ) {
            if (role == Role.CLEANUP) {
                Switch(enabled, { enabled = it; settings.cleanupEnabled = it })
            }
        }
        if (!enabled) return@Section
        val custom = stringResource(R.string.custom)
        Segmented(Provider.entries, provider, { if (it == Provider.CUSTOM) custom else it.label }) {
            settings.setProvider(role, it); provider = it
        }
        // Keyed on the provider so the fields re-read that provider's values.
        key(provider) {
            if (provider == Provider.CUSTOM) {
                Field(R.string.base_url, settings.baseUrl(role, provider), KeyboardType.Uri) {
                    settings.setBaseUrl(role, provider, it)
                }
            }
            SecretField(settings.apiKey(role, provider)) { settings.setApiKey(role, provider, it) }
            Field(R.string.model, settings.model(role, provider)) { settings.setModel(role, provider, it) }
            if (role == Role.TRANSCRIBE && provider == Provider.OPENROUTER) {
                Field(R.string.backup_model, settings.backupModel) { settings.backupModel = it }
            }
        }
    }
}

/**
 * A one-of-N picker that shows the choice by fill alone. Material's segmented
 * button adds a check mark and fixed padding that cut "OpenRouter" short on a
 * phone; here every segment gets its text's width first and the spare room is
 * shared out evenly, so the labels stay whole.
 */
@Composable
private fun <T> Segmented(options: List<T>, selected: T, label: (T) -> String, select: (T) -> Unit) {
    val pill = RoundedCornerShape(50)
    Layout(
        modifier = Modifier.fillMaxWidth().clip(pill).background(Classic.base)
            .border(1.dp, Classic.border, pill).padding(3.dp).selectableGroup(),
        content = {
            options.forEach { option ->
                val on = option == selected
                Box(
                    Modifier.clip(pill)
                        .background(if (on) Classic.accent else Color.Transparent)
                        .selectable(on, role = SemanticsRole.RadioButton) { select(option) }
                        .padding(horizontal = 8.dp, vertical = 9.dp),
                    contentAlignment = Alignment.Center,
                ) {
                    Text(label(option), maxLines = 1, softWrap = false, overflow = TextOverflow.Ellipsis,
                        style = MaterialTheme.typography.labelLarge,
                        fontWeight = if (on) FontWeight.SemiBold else FontWeight.Medium,
                        color = if (on) Classic.accentText else Classic.muted)
                }
            }
        },
    ) { measurables, constraints ->
        val total = constraints.maxWidth
        val natural = measurables.map { it.maxIntrinsicWidth(Constraints.Infinity) }
        val sum = natural.sum()
        val even = total / measurables.size
        val widths = when {
            natural.all { it <= even } -> List(measurables.size) { even }
            sum <= total -> natural.map { it + (total - sum) / measurables.size }
            else -> natural.map { it * total / sum }
        }
        val height = measurables.indices.maxOf { measurables[it].minIntrinsicHeight(widths[it]) }
        val placeables = measurables.indices.map {
            measurables[it].measure(Constraints.fixed(widths[it], height))
        }
        layout(total, height) {
            var x = 0
            placeables.forEach { it.placeRelative(x, 0); x += it.width }
        }
    }
}

@Composable
private fun LanguageCard(settings: Settings, modifier: Modifier) {
    Section(modifier) {
        var language by remember { mutableStateOf(settings.language) }
        val labels = mapOf(
            "auto" to stringResource(R.string.lang_auto),
            "tr" to stringResource(R.string.lang_tr),
            "en" to stringResource(R.string.lang_en),
        )
        Heading(Icons.Outlined.Translate, stringResource(R.string.language))
        Segmented(labels.keys.toList(), language, { labels.getValue(it) }) {
            language = it; settings.language = it
        }
        var words by remember { mutableStateOf(settings.dictionary) }
        OutlinedTextField(
            value = words,
            onValueChange = { words = it; settings.dictionary = it },
            label = { Text(stringResource(R.string.dictionary)) },
            placeholder = { Text("Kubernetes, Grafana, PyQt") },
            minLines = 2,
            maxLines = 6,
            colors = fieldColors(),
            modifier = Modifier.fillMaxWidth(),
        )
    }
}

@Composable
private fun fieldColors(): TextFieldColors = OutlinedTextFieldDefaults.colors(
    unfocusedBorderColor = Classic.border,
    focusedBorderColor = Classic.accent,
    focusedLabelColor = Classic.accent,
    cursorColor = Classic.accent,
    unfocusedContainerColor = Classic.base,
    focusedContainerColor = Classic.base,
)

@Composable
private fun Field(label: Int, initial: String, type: KeyboardType = KeyboardType.Text,
                  save: (String) -> Unit) {
    var value by remember { mutableStateOf(initial) }
    OutlinedTextField(
        value = value,
        onValueChange = { value = it; save(it) },
        label = { Text(stringResource(label)) },
        singleLine = true,
        keyboardOptions = KeyboardOptions(keyboardType = type, autoCorrectEnabled = false),
        colors = fieldColors(),
        modifier = Modifier.fillMaxWidth(),
    )
}

@Composable
private fun SecretField(initial: String, save: (String) -> Unit) {
    var value by remember { mutableStateOf(initial) }
    var shown by remember { mutableStateOf(false) }
    OutlinedTextField(
        value = value,
        onValueChange = { value = it; save(it) },
        label = { Text(stringResource(R.string.api_key)) },
        singleLine = true,
        visualTransformation = if (shown) VisualTransformation.None else PasswordVisualTransformation(),
        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password, autoCorrectEnabled = false),
        trailingIcon = {
            IconButton({ shown = !shown }) {
                Icon(if (shown) Icons.Outlined.VisibilityOff else Icons.Outlined.Visibility, null)
            }
        },
        colors = fieldColors(),
        modifier = Modifier.fillMaxWidth(),
    )
}

@Composable
private fun HistoryCard(modifier: Modifier = Modifier, scrolls: Boolean = false) {
    val context = LocalContext.current
    val history = remember { History(context) }
    var entries by remember { mutableStateOf(history.all()) }
    OnResume { entries = history.all() }
    var copied by remember { mutableStateOf(0L) }

    Section(modifier) {
        Heading(
            Icons.Outlined.History,
            if (entries.isEmpty()) stringResource(R.string.history_empty)
            else stringResource(R.string.history_count, entries.size),
        ) {
            if (entries.isNotEmpty()) {
                TextButton({ history.clear(); entries = emptyList() }) {
                    Text(stringResource(R.string.clear))
                }
            }
        }
        // Beside the settings the card keeps its height and scrolls inside;
        // in the single column the page scrolls instead.
        Column(
            if (scrolls) Modifier.weight(1f).verticalScroll(rememberScrollState()) else Modifier,
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            entries.forEach { entry ->
                Row(
                    Modifier.fillMaxWidth().clip(RoundedCornerShape(12.dp))
                        .background(Classic.base)
                        .clickable {
                            context.getSystemService(ClipboardManager::class.java)
                                .setPrimaryClip(ClipData.newPlainText("Dikte", entry.text))
                            copied = entry.time
                        }
                        .padding(start = 14.dp, end = 12.dp, top = 12.dp, bottom = 12.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                        Text(entry.text, maxLines = 4, overflow = TextOverflow.Ellipsis,
                            style = MaterialTheme.typography.bodyMedium)
                        Text(DateUtils.getRelativeTimeSpanString(entry.time).toString(),
                            style = MaterialTheme.typography.labelSmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant)
                    }
                    Spacer(Modifier.width(12.dp))
                    Icon(if (copied == entry.time) Icons.Outlined.CheckCircle else Icons.Outlined.ContentCopy, null,
                        tint = if (copied == entry.time) Classic.accent else Classic.outline,
                        modifier = Modifier.size(20.dp))
                }
            }
        }
    }
}
