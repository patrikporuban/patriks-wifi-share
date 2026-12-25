package app.wifishare

import android.content.ClipData
import android.content.ClipDescription
import android.content.ClipboardManager
import android.content.Context
import android.os.Build
import android.os.PersistableBundle
import androidx.activity.compose.BackHandler
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.TextRange
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.input.KeyboardCapitalization
import androidx.compose.ui.text.input.TextFieldValue
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import app.wifishare.engine.FastError
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

val TOO_LONG get() = tr("Text je pridlhý, naraz sa dá poslať najviac 64 kB")
/** Dlhší text by na obrazovke zdržiaval; kopíruje sa vždy celý. */
private const val SHOWN = 4000

/** Písanie textu. Bez [fp] sa najprv vyberá zariadenie, napríklad keď text prišiel z inej appky. */
@Composable
fun TextPanel(ui: Ui, fp: String?, first: String, close: () -> Unit, say: (String) -> Unit) {
    val t = th
    val ctx = LocalContext.current
    val focus = LocalFocusManager.current
    val scope = rememberCoroutineScope()
    var text by remember(first) { mutableStateOf(TextFieldValue(first, TextRange(first.length))) }
    var to by remember { mutableStateOf(fp) }
    var sending by remember { mutableStateOf(false) }
    val paired = ui.devices.filter { it.fp != null }
    val name = paired.firstOrNull { it.fp == to }?.name
    val long = remember(text.text) { !fits(text.text) }

    fun insert(s: String) {
        if (text.text.length - text.selection.length + s.length > TEXT_MAX) return say(TOO_LONG)
        val from = text.selection.min
        text = TextFieldValue(text.text.replaceRange(from, text.selection.max, s), TextRange(from + s.length))
    }
    fun send() {
        val who = to ?: return
        sending = true
        focus.clearFocus()
        scope.launch {
            val error = withContext(Dispatchers.IO) { try { Core.sendText(who, text.text); null } catch (e: FastError) { e.code } }
            sending = false
            if (error == null) { say(tr("Text je na zariadení {0}", name ?: "").trim()); close() } else say(why(error))
        }
    }
    Column(Modifier.fillMaxSize()) {
        Head(if (fp != null && name != null) tr("Text pre {0}", name) else tr("Poslať text"), close)
        Column(Modifier.weight(1f).verticalScroll(rememberScrollState()).padding(horizontal = 20.dp), Arrangement.spacedBy(10.dp)) {
            if (fp == null) {
                T(if (paired.isEmpty()) tr("Najprv prepoj druhé zariadenie na hlavnej obrazovke, potom skús poslať znova.") else tr("Vyber zariadenie"), color = t.soft)
                Column(Modifier.selectableGroup(), Arrangement.spacedBy(10.dp)) {
                    paired.forEach { d ->
                        val on = d.fp == to
                        Row(Modifier.fillMaxWidth().clip(RoundedCornerShape(5.dp, 16.dp, 16.dp, 5.dp)).background(if (on) t.partHi else if (d.online) t.part else t.dim)
                            .selectable(on, role = Role.RadioButton) { to = d.fp }.heightIn(min = 60.dp).padding(horizontal = 16.dp, vertical = 9.dp), verticalAlignment = Alignment.CenterVertically) {
                            Column(Modifier.weight(1f)) { T(d.name, bold = true, lines = 1); T(d.sub, size = 14, color = t.soft, lines = 1) }
                            if (on) Glyph("check", t.link)
                        }
                    }
                }
            }
            BasicTextField(text, { if (it.text.length <= TEXT_MAX) text = it else say(TOO_LONG) },
                Modifier.fillMaxWidth().heightIn(min = 120.dp).background(t.well, RoundedCornerShape(8.dp)).semantics { contentDescription = tr("Text alebo odkaz") },
                enabled = !sending, textStyle = TextStyle(color = t.text, fontSize = 16.sp, lineHeight = 22.sp), cursorBrush = SolidColor(t.link),
                keyboardOptions = KeyboardOptions(capitalization = KeyboardCapitalization.Sentences),
                decorationBox = { inner -> Box(Modifier.padding(horizontal = 14.dp, vertical = 12.dp)) { if (text.text.isEmpty()) T(tr("Text alebo odkaz"), color = t.soft.copy(alpha = .7f)); inner() } })
            if (long) T(TOO_LONG, size = 14, color = t.bad)
            Link(tr("Vložiť zo schránky"), Modifier.offset(x = (-6).dp)) { pasted(ctx)?.let(::insert) ?: say(tr("V schránke nie je text")) }
        }
        Btn(if (sending) tr("Posielam") else tr("Poslať"), Modifier.fillMaxWidth().padding(horizontal = 20.dp, vertical = 12.dp), go = true,
            enabled = !sending && to != null && text.text.isNotBlank() && !long) { send() }
    }
}

/** Schránka sa číta len tu, po ťuknutí na tlačidlo. */
private fun pasted(c: Context): String? = try {
    c.getSystemService(ClipboardManager::class.java).primaryClip?.takeIf { it.itemCount > 0 }?.getItemAt(0)?.text?.toString()?.ifEmpty { null }
} catch (_: RuntimeException) { null }

/** Citlivý obsah systém neukáže v náhľade schránky. */
private fun copy(c: Context, text: String): Boolean = try {
    val clip = ClipData.newPlainText("Text", text)
    clip.description.extras = PersistableBundle().apply { putBoolean(if (Build.VERSION.SDK_INT >= 33) ClipDescription.EXTRA_IS_SENSITIVE else "android.content.extra.IS_SENSITIVE", true) }
    c.getSystemService(ClipboardManager::class.java).setPrimaryClip(clip)
    true
} catch (_: RuntimeException) { false }

/** Prijatý text. Nič sa nekopíruje ani neotvára samo. */
@Composable
fun NoteCard(n: Note, more: Int, say: (String) -> Unit) {
    val t = th
    val ctx = LocalContext.current
    val focus = LocalFocusManager.current
    // Karta mohla vyskočiť práve pod prstom.
    var ready by remember(n.id) { mutableStateOf(false) }
    LaunchedEffect(n.id) { focus.clearFocus(); delay(700); ready = true }
    Sheet({ Core.closeNotes(false) }) {
        T(n.who, size = 20, bold = true, lines = 2)
        T(tr("Text z tohto zariadenia"), Modifier.padding(top = 2.dp), size = 14, color = t.soft)
        val whole = n.links.singleOrNull() == n.text.trim()
        if (!whole) Column(Modifier.padding(top = 14.dp).fillMaxWidth().heightIn(max = 260.dp).background(t.well, RoundedCornerShape(12.dp)).verticalScroll(rememberScrollState()).padding(14.dp)) {
            T(remember(n.id) { shorten(n.text) })
        }
        if (!whole && n.text.length > SHOWN) T(tr("Toto je začiatok textu. Kopírovať skopíruje celý."), Modifier.padding(top = 6.dp), size = 14, color = t.soft)
        n.links.forEach { url ->
            Column(Modifier.padding(top = 14.dp).fillMaxWidth().background(t.part, RoundedCornerShape(12.dp)).padding(start = 14.dp, end = 14.dp, top = 12.dp, bottom = 10.dp)) {
                T(url, color = t.link)
                Btn(tr("Otvoriť"), Modifier.padding(top = 10.dp).semantics { contentDescription = tr("Otvoriť {0}", url) }, enabled = ready) { if (!browse(ctx, url)) say(tr("Odkaz nemá čo otvoriť")) }
            }
        }
        FlowRow(Modifier.fillMaxWidth().padding(top = 20.dp), Arrangement.spacedBy(8.dp), Arrangement.spacedBy(8.dp)) {
            Btn(tr("Kopírovať"), go = true, enabled = ready) { if (!copy(ctx, n.text)) say(tr("Text sa nedá skopírovať")) else if (Build.VERSION.SDK_INT < 33) say(tr("Skopírované")) }
            Btn(tr("Zavrieť"), enabled = ready) { Core.closeNotes(false) }
            if (more > 0) Btn(tr("Zavrieť všetky ({0})", more + 1), enabled = ready) { Core.closeNotes(true) }
        }
    }
}

private fun shorten(s: String): String {
    if (s.length <= SHOWN) return s
    return s.take(if (s[SHOWN - 1].isHighSurrogate()) SHOWN - 1 else SHOWN)
}