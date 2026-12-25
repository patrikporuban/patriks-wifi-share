package app.wifishare

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.toggleable
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import app.wifishare.engine.FastError
import app.wifishare.engine.Item
import app.wifishare.engine.Mode
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import java.text.DateFormat
import java.util.Date

/** Riadok v nastaveniach: vypínač, stav a tlačidlá. */
@Composable
fun BackupSection(b: BackupView, asks: Asks, open: () -> Unit) {
    val t = th
    val s = b.set
    Switch(tr("Zálohovať fotky"), tr("Nové fotky sa v domácej Wi-Fi samy skopírujú do tvojho počítača. V telefóne ani v počítači sa nič nemaže a neprepisuje."), s.on) { if (it) open() else Backups.turnOff() }
    if (!s.on) return
    Column(Modifier.fillMaxWidth().padding(top = 4.dp).background(t.part, RoundedCornerShape(10.dp)).padding(start = 16.dp, end = 16.dp, top = 12.dp, bottom = 6.dp)) {
        T("${s.share} / ${s.phone}", bold = true, lines = 2)
        if (b.run) {
            T(if (b.total == 0) tr("Hľadám nové fotky") else tr("Zálohujem, hotové {0} z {1}", b.at, b.total), size = 14, color = t.soft)
            Bar(b.percent, t.write, tr("Záloha"))
        } else {
            T(tr("Zálohované: {0}", b.done) + (b.waiting?.let { tr(", čaká: {0}", it) } ?: ""), size = 14, color = t.soft)
            if (b.why != null) T(b.why, Modifier.semantics { liveRegion = LiveRegionMode.Polite }, size = 14, color = if (s.reason in HELD || s.reason == "nospace" || s.reason == "unpaired") t.bad else t.soft)
        }
        T(if (s.last == 0L) tr("Zatiaľ žiadna dokončená záloha") else tr("Naposledy úspešne ") + DateFormat.getDateTimeInstance(DateFormat.MEDIUM, DateFormat.SHORT, LOC).format(Date(s.last)), size = 14, color = t.soft)
        if (b.access(s.videos) == Access.SOME) Chosen(s.videos, asks) {}
        FlowRow(Modifier.padding(top = 10.dp, bottom = 8.dp), Arrangement.spacedBy(8.dp), Arrangement.spacedBy(8.dp)) {
            if (b.run) Btn(tr("Zastaviť")) { Backups.stop() } else Btn(tr("Zálohovať teraz"), go = true) { Backups.now() }
            Btn(tr("Upraviť"), onClick = open)
        }
    }
}

/** Android 14 a novší: povolené sú len vybrané položky. */
@Composable
private fun Chosen(videos: Boolean, asks: Asks, changed: () -> Unit) {
    T(tr("Android dovolil len niektoré fotky, zálohujú sa iba tie. Nové sa nepridajú samy, kým nepovolíš všetky."), Modifier.padding(top = 8.dp), size = 14)
    FlowRow(Modifier.offset(x = (-6).dp), Arrangement.spacedBy(12.dp)) {
        Link(tr("Zmeniť výber")) { asks.photos(videos, changed) }
        Link(tr("Povoliť všetky v nastaveniach")) { asks.settings() }
    }
}

@Composable
private fun Check(text: String, sub: String, on: Boolean, change: (Boolean) -> Unit) {
    val t = th
    Row(Modifier.fillMaxWidth().heightIn(min = 52.dp).toggleable(on, role = Role.Checkbox, onValueChange = change).padding(vertical = 4.dp), verticalAlignment = Alignment.CenterVertically) {
        Box(Modifier.size(24.dp).background(if (on) t.read else t.well, RoundedCornerShape(6.dp)), Alignment.Center) { if (on) Glyph("check", t.onRead, Modifier.padding(2.dp)) }
        Column(Modifier.padding(start = 12.dp)) { T(text, lines = 2); T(sub, size = 14, color = t.soft) }
    }
}

/** Zapnutie a úprava. Kým sa nepotvrdí dole, nič sa nemení. */
@Composable
fun BackupPanel(ui: Ui, asks: Asks, close: () -> Unit, say: (String) -> Unit) {
    val t = th
    val ctx = LocalContext.current.applicationContext
    val old = remember { ui.backup.set }
    val computers = ui.devices.filter { it.fp != null && it.kind == "windows" }
    var fp by remember { mutableStateOf(old.fp.ifEmpty { computers.singleOrNull()?.fp ?: "" }) }
    var share by remember { mutableStateOf(old.share) }
    var videos by remember { mutableStateOf(old.videos) }
    var chosen by remember { mutableStateOf(old.albums.ifEmpty { setOf(CAMERA) }) }
    var charging by remember { mutableStateOf(old.charging) }
    var shares by remember { mutableStateOf<List<Item>?>(null) }
    var error by remember { mutableStateOf<String?>(null) }
    var found by remember { mutableStateOf<List<Album>?>(null) }
    var refused by remember { mutableStateOf(false) }
    var turn by remember { mutableIntStateOf(0) }
    var look by remember { mutableIntStateOf(0) }
    val access = ui.backup.access(videos)

    LaunchedEffect(fp, turn) {
        shares = null; error = null
        if (fp.isNotEmpty()) try { shares = withContext(Dispatchers.IO) { Core.node.list(fp, "") }.filter { it.mode != null && it.mode != Mode.READ } } catch (e: FastError) { error = e.code }
    }
    LaunchedEffect(access, look) { if (access == Access.ALL) found = withContext(Dispatchers.IO) { try { Media.albums(ctx) } catch (_: RuntimeException) { emptyList() } } }
    val known = shares?.any { it.name == share } ?: (error != null && fp == old.fp && share == old.share)
    val ready = computers.any { it.fp == fp } && share.isNotEmpty() && known && access != Access.NONE && chosen.isNotEmpty()

    Column(Modifier.fillMaxSize()) {
        Head(tr("Zálohovať fotky"), close)
        Column(Modifier.weight(1f).verticalScroll(rememberScrollState()).padding(horizontal = 20.dp)) {
            T(tr("Do ktorého počítača"), bold = true)
            if (computers.isEmpty()) T(tr("Najprv prepoj počítač na hlavnej obrazovke, potom sa sem vráť."), Modifier.padding(top = 6.dp), color = t.soft)
            computers.forEach { d -> Choice(d.name, fp == d.fp, t.write) { if (fp != d.fp) { fp = d.fp!!; share = if (fp == old.fp) old.share else "" } } }

            if (fp.isNotEmpty()) {
                Title(tr("Do ktorého priečinka"))
                val list = shares
                when {
                    error != null -> { T(why(error), color = t.soft); Link(tr("Skúsiť znova"), Modifier.offset(x = (-6).dp)) { turn++ } }
                    list == null -> T(tr("Načítavam"), color = t.soft)
                    else -> {
                        if (list.isEmpty()) T(tr("Počítač nezdieľa žiadny priečinok, do ktorého sa dá nahrávať. Nastav v ňom pri niektorom „{0}“.", tr(MODES.getValue(Mode.UPLOAD))), color = t.soft)
                        else if (share.isNotEmpty() && !known) T(tr("Priečinok {0} už nie je dostupný na nahrávanie.", share), color = t.bad)
                        list.forEach { i -> Choice(i.name, share == i.name, t.write) { share = i.name } }
                        if (list.isEmpty() || !known && share.isNotEmpty()) Link(tr("Skúsiť znova"), Modifier.offset(x = (-6).dp)) { turn++ }
                    }
                }
                if (share.isNotEmpty()) T(tr("Fotky budú v priečinku {0} / {1}, rozdelené podľa mesiacov.", share, if (old.fp == fp && old.share == share) old.phone else ui.name), Modifier.padding(top = 4.dp), size = 14, color = t.soft)
            }

            Title(tr("Čo zálohovať"))
            Choice(tr("Len fotky"), !videos, t.write) { videos = false }
            Choice(tr("Fotky a videá"), videos, t.write) { videos = true }

            Title(tr("Albumy"))
            when (access) {
                Access.NONE -> {
                    T(if (refused) tr("Bez povolenia na fotky sa zálohovať nedá. Zapneš ho v nastaveniach appky.") else
                        tr("Android sa teraz opýta na fotky. Appka ich len číta a kopíruje do tvojho počítača, miesto odfotenia potrebuje iba na to, aby v kópii ostalo."), Modifier.padding(bottom = 10.dp), color = t.soft)
                    Btn(if (refused) tr("Otvoriť nastavenia") else tr("Povoliť prístup k fotkám")) {
                        if (refused) asks.settings() else asks.photos(videos) { if (Media.access(ctx, videos) == Access.NONE && !asks.canAskPhotos()) refused = true }
                    }
                }
                Access.SOME -> Chosen(videos, asks) { look++ }
                Access.ALL -> {
                    val all = found
                    if (all == null) T(tr("Načítavam"), color = t.soft) else {
                        val list = remember(all, videos) { albums(all, videos, old.albums) }
                        list.forEach { a -> key(a.path) { Check(albumName(a.path, list), if (videos) tr("Fotky: {0}, videá: {1}", a.photos, a.videos) else tr("Fotky: {0}", a.photos), a.path in chosen) { chosen = if (it) chosen + a.path else chosen - a.path } } }
                    }
                }
            }

            Title(tr("Kedy"))
            T(tr("Samo, keď je telefón v rovnakej Wi-Fi ako počítač. Cez mobilné dáta ani VPN nikdy."), color = t.soft)
            Switch(tr("Len pri nabíjaní"), tr("Zálohovať teraz funguje aj bez nabíjačky"), charging) { charging = it }
            Spacer(Modifier.height(12.dp))
        }
        Btn(if (old.on) tr("Uložiť") else tr("Zapnúť zálohovanie"), Modifier.padding(horizontal = 20.dp, vertical = 12.dp).fillMaxWidth(), go = true, enabled = ready) {
            Backups.configure(fp, share, videos, chosen, charging)
            say(if (old.on) tr("Uložené") else if (charging) tr("Záloha začne pri nabíjaní") else tr("Zálohujem"))
            close()
        }
    }
}
