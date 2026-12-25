package app.wifishare

import android.net.Uri
import androidx.activity.compose.BackHandler
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.toggleable
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.foundation.Image
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import app.wifishare.engine.FastError
import app.wifishare.engine.Item
import app.wifishare.engine.Mode
import app.wifishare.engine.PairStage
import app.wifishare.engine.PairView
import app.wifishare.engine.TState
import app.wifishare.engine.TransferView
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.text.DateFormat
import java.util.Date

@Composable
fun Head(title: String, back: () -> Unit) = Row(Modifier.fillMaxWidth().padding(end = 20.dp, top = 6.dp, bottom = 6.dp), verticalAlignment = Alignment.CenterVertically) {
    Box(Modifier.padding(horizontal = 4.dp).size(48.dp).clip(RoundedCornerShape(24.dp)).clickable(onClickLabel = "Späť", role = Role.Button, onClick = back).semantics { contentDescription = "Späť" }, Alignment.Center) { Glyph("back", th.text) }
    T(title, Modifier.semantics { heading() }, size = 21, bold = true, lines = 1)
}

@Composable
fun Title(text: String) = T(text, Modifier.padding(top = 26.dp, bottom = 6.dp).semantics { heading() }, size = 17, bold = true)

/* ---------- súbory na druhom zariadení ---------- */

/** Hľadanie v [base]. [got] null = ešte beží. */
private class Hunt(val base: String, val text: String, val got: List<Item>? = null, val cut: Boolean = false)

private fun order() = compareBy<Item> { !it.dir }.thenBy(java.text.Collator.getInstance(SK)) { it.name }

/** [pick] = výber miesta, kam poslať súbory; vtedy sú vidieť len priečinky. */
@Composable
fun BrowsePanel(ui: Ui, fp: String, pick: ((String) -> Unit)?, asks: Asks, close: () -> Unit, history: () -> Unit, say: (String) -> Unit) {
    val t = th
    val scope = rememberCoroutineScope()
    val name = ui.devices.firstOrNull { it.fp == fp }?.name ?: "Zariadenie"
    var path by remember { mutableStateOf("") }
    var modes by remember { mutableStateOf<Map<String, Mode>>(emptyMap()) }
    var items by remember { mutableStateOf<List<Item>?>(null) }
    var error by remember { mutableStateOf<String?>(null) }
    var turn by remember { mutableIntStateOf(0) }
    var chosen by remember { mutableStateOf(emptySet<String>()) }
    var dialog by remember { mutableStateOf<String?>(null) }
    var movesOpen by remember { mutableStateOf(false) }
    val mode = modes[path.substringBefore('/')]
    var can by remember { mutableStateOf(emptySet<String>()) }
    var typed by remember { mutableStateOf("") }
    var hunt by remember { mutableStateOf<Hunt?>(null) }
    var showing by remember { mutableStateOf(false) }
    /** Priečinok otvorený z výsledkov hľadania, krok späť z neho vedie k nim. */
    var jump by remember { mutableStateOf<String?>(null) }
    var writing by remember { mutableStateOf(false) }

    LaunchedEffect(path, turn) {
        items = null; error = null; chosen = emptySet()
        try {
            val got = withContext(Dispatchers.IO) { Core.node.list(fp, path).filterNot { it.name.equals(".wfs-sync", true) } }        // staršie verzie zo synchronizácie počítačov
            can = Core.node.can(fp)
            if (path.isEmpty()) modes = got.mapNotNull { i -> i.mode?.let { i.name to it } }.toMap()
            items = got.filter { pick == null || it.dir }.sortedWith(order())
        } catch (e: FastError) { error = e.code }
    }
    LaunchedEffect(hunt) {
        val h = hunt ?: return@LaunchedEffect
        if (h.got != null) return@LaunchedEffect
        try {
            val f = withContext(Dispatchers.IO) { Core.node.find(fp, h.base, h.text) }
            hunt = Hunt(h.base, h.text, f.items.filterNot { i -> i.name.split('/').any { it.equals(".wfs-sync", true) } }.distinctBy { it.name }.sortedWith(order()), f.cut)
        } catch (e: FastError) {
            if (e.code == "cancelled") return@LaunchedEffect          // nahradilo ho novšie hľadanie
            showing = false; hunt = null
            say(why(e.code))
        }
    }
    fun up() { path = path.substringBeforeLast('/', "") }
    fun full(n: String) = if (path.isEmpty()) n else "$path/$n"
    fun remote(done: String, f: () -> Unit) = scope.launch {
        try { withContext(Dispatchers.IO) { f() }; say(done) } catch (e: FastError) { say(why(e.code)) }
        turn++
    }
    fun search() {
        val text = typed.trim()
        if (text.isEmpty()) return
        chosen = emptySet(); jump = null; showing = true
        hunt = Hunt(path, text)
    }
    fun leave() {
        chosen = emptySet()
        when {
            showing -> { showing = false; hunt = null; typed = "" }
            jump != null && jump == path -> { path = hunt?.base ?: ""; jump = null; showing = hunt != null; typed = hunt?.text ?: "" }
            path.isEmpty() -> close()
            else -> up()
        }
    }
    fun flip(p: String) { chosen = if (p in chosen) chosen - p else chosen + p }
    BackHandler((path.isNotEmpty() || showing || jump != null || chosen.isNotEmpty()) && dialog == null && !writing) { if (chosen.isNotEmpty()) chosen = emptySet() else leave() }

    if (writing) {
        BackHandler { writing = false }
        TextPanel(ui, fp, "", { writing = false }, say)
        return
    }
    val seeks = pick == null && error == null && "find" in can
    val pictures = pick == null && "thumb" in can

    Column(Modifier.fillMaxSize()) {
        Head(if (path.isEmpty()) name else path.substringAfterLast('/'), ::leave)
        T(if (path.isEmpty()) (if (pick != null) "Kam to poslať?" else "Čo ti zdieľa") else "$name, ${path.replace("/", " / ")}", Modifier.padding(start = 20.dp, end = 20.dp, bottom = 8.dp), size = 14, color = t.soft, lines = 2)
        if (seeks) Row(Modifier.fillMaxWidth().padding(start = 20.dp, end = 20.dp, bottom = 8.dp), Arrangement.spacedBy(8.dp), Alignment.CenterVertically) {
            Field(typed, "Hľadať podľa názvu", Modifier.weight(1f), hint = "Hľadať podľa názvu", max = 100, live = true, search = ::search) { typed = it }
            if (typed.isNotBlank()) Btn("Hľadať", go = true, onClick = ::search)
        }
        Box(Modifier.weight(1f).fillMaxWidth()) {
            val list = items
            val h = hunt
            when {
                showing && h != null -> Results(fp, h, pictures, chosen, ::flip) { i ->
                    val p = if (h.base.isEmpty()) i.name else "${h.base}/${i.name}"
                    val to = if (i.dir) p else p.substringBeforeLast('/', "")
                    chosen = emptySet(); showing = false; typed = ""; jump = to; path = to
                }
                error != null -> Column(Modifier.padding(20.dp)) {
                    T(why(error))
                    FlowRow(Modifier.padding(top = 14.dp), Arrangement.spacedBy(8.dp), Arrangement.spacedBy(8.dp)) {
                        Btn("Skúsiť znova", go = true) { turn++ }
                        if (error == "unpaired" || error == "mismatch") Btn("Zrušiť prepojenie") { Core.act { it.unpair(fp) }; close() }
                    }
                }
                list == null -> T("Načítavam", Modifier.padding(20.dp), color = t.soft)
                list.isEmpty() -> T(if (path.isEmpty()) "Zatiaľ nezdieľa žiadny priečinok" else if (pick != null) "Žiadne ďalšie priečinky" else "Priečinok je prázdny", Modifier.padding(20.dp), color = t.soft)
                else -> {
                    val wide = pictures && remember(list) { list.any { !it.dir && picture(it.name) } }
                    LazyColumn(Modifier.fillMaxSize()) {
                        items(list, key = { it.name }) { i ->
                            val p = full(i.name)
                            Row_(i, p in chosen, pick == null && path.isNotEmpty(), wide, { Thumb(fp, p, i) }, null, { flip(p) }) { if (i.dir) path = p else flip(p) }
                        }
                    }
                }
            }
        }
        if (ui.moves.isEmpty()) movesOpen = false else Moves(ui.moves, movesOpen, 300.dp, Modifier.padding(horizontal = 12.dp), { movesOpen = !movesOpen }, t.part, history)
        val canPut = !showing && path.isNotEmpty() && mode != null && mode >= Mode.UPLOAD && error == null
        FlowRow(Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 12.dp), Arrangement.spacedBy(8.dp), Arrangement.spacedBy(8.dp)) {
            if (pick != null) { if (path.isNotEmpty()) Btn(if (canPut) "Poslať sem" else "Sem sa nahrávať nedá", go = canPut, enabled = canPut) { pick(path) } }
            else if (chosen.isNotEmpty()) {
                Btn("Stiahnuť vybrané (${chosen.size})", go = true) {
                    Core.download(fp, outermost(chosen)); say("Sťahujem do Stiahnuté / WiFi Share"); chosen = emptySet()
                }
                if (mode == Mode.FULL && !showing) {
                    if (chosen.size == 1) Btn("Premenovať") { dialog = "rename" }
                    Btn("Vymazať", bad = true) { dialog = "delete" }
                }
            } else if (canPut) {
                Btn("Poslať súbory", go = true) { asks.files { Core.upload(fp, path, it); say("Posielam") } }
                Btn("Poslať priečinok") { asks.tree { Core.upload(fp, path, emptyList(), it); say("Posielam") } }
                Btn("Nový priečinok") { dialog = "mkdir" }
            } else if (path.isEmpty() && !showing && error == null && "note" in can) Btn("Poslať text") { writing = true }
        }
    }
    when (dialog) {
        "mkdir" -> Ask("Nový priečinok", "", "Vytvoriť", { dialog = null }) { n -> val p = full(n); remote("Priečinok vytvorený") { Core.node.mkdir(fp, p) } }
        "rename" -> chosen.firstOrNull()?.let { p ->
            Ask("Premenovať", p.substringAfterLast('/'), "Premenovať", { dialog = null }) { n -> val to = full(n); remote("Premenované") { Core.node.rename(fp, p, to) } }
        }
        "delete" -> {
            val all = chosen.toList()
            Sheet({ dialog = null }) {
                T(if (all.size == 1) "Vymazať ${all[0].substringAfterLast('/')}?" else "Vymazať vybrané (${all.size})?", size = 20, bold = true)
                T("Zmizne zo zariadenia $name. Vrátiť sa to nedá.", Modifier.padding(top = 6.dp), color = t.soft)
                Buttons { Btn("Vymazať", bad = true) { dialog = null; remote("Vymazané") { all.forEach { Core.node.delete(fp, it) } } }; Btn("Späť") { dialog = null } }
            }
        }
    }
}

@Composable
private fun Results(fp: String, h: Hunt, pictures: Boolean, chosen: Set<String>, flip: (String) -> Unit, open: (Item) -> Unit) {
    val t = th
    val list = h.got
    when {
        list == null -> T("Hľadám „${h.text}“", Modifier.padding(20.dp).semantics { liveRegion = LiveRegionMode.Polite }, color = t.soft)
        list.isEmpty() -> T(if (h.cut) "Za desať sekúnd sa nič nenašlo a neprešlo sa všetko. Skús hľadať v konkrétnom priečinku." else "Nič s názvom „${h.text}“ sa nenašlo", Modifier.padding(20.dp).semantics { liveRegion = LiveRegionMode.Polite }, color = t.soft)
        else -> LazyColumn(Modifier.fillMaxSize()) {
            item { T("Výsledky: ${list.size}" + if (h.cut) ". Nie sú tu všetky, skús presnejší názov alebo konkrétny priečinok." else "", Modifier.padding(horizontal = 20.dp, vertical = 8.dp).semantics { liveRegion = LiveRegionMode.Polite }, size = 14, color = t.soft) }
            items(list, key = { it.name }) { i ->
                val p = if (h.base.isEmpty()) i.name else "${h.base}/${i.name}"
                val shown = remember(i) { Item(base(i.name), i.dir, i.size, i.mtime) }
                val dir = p.substringBeforeLast('/', "")
                Row_(shown, p in chosen, dir.isNotEmpty(), pictures, { Thumb(fp, p, i) }, if (dir.isEmpty()) "Zdieľaný priečinok" else "V priečinku " + dir.replace("/", " / "), { flip(p) }) { open(i) }
            }
        }
    }
}

/** Náhľad obrázka, kým nepríde alebo keď sa nedá, tak značka súboru. */
@Composable
private fun Thumb(fp: String, path: String, i: Item) {
    var img by remember(fp, path, i.size, i.mtime) { mutableStateOf(Thumbs.ready(fp, path, i)) }
    LaunchedEffect(fp, path, i.size, i.mtime) { if (img == null) img = Thumbs.load(fp, path, i) }
    val b = img
    if (b == null) Glyph("file", th.soft) else Image(b, null, Modifier.size(44.dp).clip(RoundedCornerShape(6.dp)).background(th.well), contentScale = ContentScale.Crop)
}

/** [wide] = v zozname sú náhľady, značky majú rovnaké miesto. [place] je priečinok výsledku hľadania. */
@Composable
private fun Row_(i: Item, on: Boolean, box: Boolean, wide: Boolean, thumb: @Composable () -> Unit, place: String?, choose: () -> Unit, open: () -> Unit) {
    val t = th
    Row(Modifier.fillMaxWidth().heightIn(min = 60.dp).background(if (on) t.part else Color.Transparent), verticalAlignment = Alignment.CenterVertically) {
        Row(Modifier.weight(1f).clickable(role = Role.Button, onClick = open).padding(start = 20.dp, top = 8.dp, bottom = 8.dp), verticalAlignment = Alignment.CenterVertically) {
            Box(Modifier.size(if (wide) 44.dp else 24.dp), Alignment.Center) {
                if (wide && !i.dir && picture(i.name)) thumb() else Glyph(if (i.dir) "dir" else "file", if (i.mode != null && i.mode != Mode.READ) t.write else if (i.dir) t.read else t.soft)
            }
            Column(Modifier.padding(start = 14.dp, end = 8.dp)) {
                T(i.name, lines = 2)
                if (place != null) T(place, size = 14, color = t.soft, lines = 2)
                val sub = if (i.mode != null) MODES[i.mode] else if (i.dir) null else size(i.size) + ", " + DateFormat.getDateInstance(DateFormat.MEDIUM, SK).format(Date(i.mtime * 1000))
                if (sub != null) T(sub, size = 14, color = t.soft)
            }
        }
        if (box) Box(Modifier.size(56.dp).toggleable(on, role = Role.Checkbox, onValueChange = { choose() }).semantics { contentDescription = "Vybrať ${i.name}" }, Alignment.Center) {
            Box(Modifier.size(24.dp).background(if (on) t.read else t.well, RoundedCornerShape(6.dp)), Alignment.Center) { if (on) Glyph("check", t.onRead, Modifier.padding(2.dp)) }
        }
    }
}

/* ---------- poslať z inej appky ---------- */

@Composable
fun SendPanel(ui: Ui, list: List<Uri>, asks: Asks, close: () -> Unit, history: () -> Unit, say: (String) -> Unit) {
    val t = th
    var fp by remember { mutableStateOf<String?>(null) }
    val to = fp
    if (to != null) {
        BackHandler { fp = null }
        BrowsePanel(ui, to, { dir -> Core.upload(to, dir, list); say("Posielam"); close() }, asks, { fp = null }, history, say)
        return
    }
    Column(Modifier.fillMaxSize()) {
        Head("Poslať ${files(list.size)}", close)
        val paired = ui.devices.filter { it.fp != null }
        Column(Modifier.verticalScroll(rememberScrollState()).padding(horizontal = 20.dp), Arrangement.spacedBy(10.dp)) {
            T(if (paired.isEmpty()) "Najprv prepoj druhé zariadenie na hlavnej obrazovke, potom skús poslať znova." else "Vyber zariadenie", color = t.soft)
            paired.forEach { d ->
                Column(Modifier.fillMaxWidth().clip(RoundedCornerShape(5.dp, 16.dp, 16.dp, 5.dp)).background(if (d.online) t.part else t.dim).clickable(role = Role.Button) { fp = d.fp }
                    .heightIn(min = 60.dp).padding(horizontal = 16.dp, vertical = 9.dp), Arrangement.Center) { T(d.name, bold = true, lines = 1); T(d.sub, size = 14, color = t.soft, lines = 1) }
            }
        }
    }
}

/* ---------- prenosy ---------- */

@Composable
fun TransfersPanel(ui: Ui, close: () -> Unit) {
    val t = th
    Column(Modifier.fillMaxSize()) {
        Head("Prenosy", close)
        LazyColumn(Modifier.fillMaxSize(), contentPadding = PaddingValues(start = 20.dp, end = 20.dp, bottom = 20.dp)) {
            if (ui.transfers.isEmpty()) item { T("Keď niečo pošleš alebo stiahneš, uvidíš to tu. Prerušený prenos môže pokračovať, kde skončil.", color = t.soft) }
            items(ui.transfers, key = { it.id }) { TransferRow(it, ui.devices.firstOrNull { d -> d.fp == it.fp }?.name ?: "zariadenie") }
            if (ui.log.isNotEmpty()) item { Title("Aktivita") }
            items(ui.log) { l ->
                Row(Modifier.padding(vertical = 5.dp)) {
                    T(DateFormat.getTimeInstance(DateFormat.SHORT, SK).format(Date(l.time)), Modifier.widthIn(min = 56.dp), size = 14, color = Color(0xffa6a8ad))
                    T(l.text, Modifier.weight(1f), size = 14, color = if (l.kind == "blocked") t.bad else Color(0xffd5d6d9))
                }
            }
        }
    }
}

@Composable
private fun TransferRow(v: TransferView, who: String) {
    val t = th
    Column(Modifier.fillMaxWidth().padding(bottom = 12.dp).background(t.part, RoundedCornerShape(10.dp)).padding(start = 16.dp, end = 16.dp, top = 12.dp, bottom = 6.dp)) {
        T((if (v.up) "Do: " else "Z: ") + who, bold = true, lines = 1)
        T(when (v.state) {
            TState.RUNNING -> base(v.name).ifEmpty { "Pripravujem" }
            TState.DONE -> result(v)
            TState.FAILED -> result(v) + (v.errors.firstOrNull()?.takeIf { it.first.isEmpty() }?.let { ". " + why(it.second) } ?: "")
            TState.CANCELLED -> "Zastavené, môžeš pokračovať, kde sa skončilo"
        }, size = 14, color = if (v.state == TState.FAILED) t.bad else t.soft, lines = 2)
        if (v.state == TState.RUNNING || v.state != TState.DONE && v.files > 0) Bar(percentOf(v), if (v.up) t.write else t.read, if (v.up) "Posielanie" else "Sťahovanie")
        val count = if (v.files == 1) "" else "${v.filesDone} z ${v.files}, "
        if (v.state == TState.RUNNING || v.files > 0) T(count + (if (v.state == TState.RUNNING) "${size(v.bytesDone)} z ${size(v.bytes)}" + (if (v.rate > 0) ", ${size(v.rate)}/s" else "") else size(v.bytesDone)) + if (v.skipped > 0) ", preskočené: ${v.skipped}" else "", size = 14, color = t.soft)
        val shown = v.errors.filter { it.first.isNotEmpty() }
        shown.take(4).forEach { (p, c) -> T("${p.substringAfterLast('/')}: ${why(c)}", size = 14, color = t.bad, lines = 2) }
        if (shown.size > 4) T("a ďalšie: ${shown.size - 4}", size = 14, color = t.bad)
        Row(Modifier.offset(x = (-6).dp), Arrangement.spacedBy(12.dp)) {
            if (v.state == TState.RUNNING) Link("Zastaviť") { Core.act { it.cancel(v.id) } } else {
                again(v)?.let { Link(it) { Core.retry(v.id) } }
                Link("Skryť") { Core.act { it.clear(v.id) } }
            }
        }
    }
}

/* ---------- priečinky ---------- */

@Composable
fun FoldersPanel(ui: Ui, first: String?, asks: Asks, close: () -> Unit, say: (String) -> Unit) {
    val t = th
    var open by remember { mutableStateOf(first) }
    Column(Modifier.fillMaxSize()) {
        Head("Priečinky", close)
        Column(Modifier.weight(1f).verticalScroll(rememberScrollState()).padding(horizontal = 20.dp), Arrangement.spacedBy(12.dp)) {
            T("Prepojené zariadenia vidia len to, čo je tu.", color = t.soft)
            ui.folders.forEach { f ->
                key(f.id) {
                    Column(Modifier.fillMaxWidth().clip(RoundedCornerShape(16.dp, 5.dp, 5.dp, 16.dp)).background(if (open == f.id) t.partHi else if (f.on) t.part else t.dim)) {
                        Column(Modifier.fillMaxWidth().clickable(role = Role.Button, onClickLabel = if (open == f.id) "Zbaliť" else "Upraviť") { open = if (open == f.id) null else f.id }.heightIn(min = 60.dp).padding(horizontal = 16.dp, vertical = 9.dp), Arrangement.Center) {
                            T(f.name, bold = true, lines = 1); T(if (f.on) MODES.getValue(f.mode) else "Vypnutý", size = 14, color = t.soft)
                        }
                        if (open == f.id) Column(Modifier.padding(start = 16.dp, end = 16.dp, bottom = 6.dp)) {
                            Field(f.name, "Názov pre druhé zariadenie", max = 40) { Core.changeFolder(f.id, name = it) }
                            T(if (f.tree == null) "Stiahnuté / WiFi Share. Sem sa ukladá všetko prijaté." else where(f.tree), Modifier.padding(vertical = 8.dp), size = 14, color = t.soft)
                            MODES.forEach { (m, l) -> Choice(l, f.mode == m, if (m == Mode.READ) t.read else t.write) { Core.changeFolder(f.id, mode = m) } }
                            Row(Modifier.fillMaxWidth().offset(x = (-6).dp), Arrangement.spacedBy(12.dp)) {
                                Link(if (f.on) "Vypnúť" else "Zapnúť") { Core.changeFolder(f.id, on = !f.on) }
                                if (f.tree != null) Link("Odobrať", bad = true) { Core.removeFolder(f.id); say("${f.name} už nezdieľaš, súbory ostali v telefóne") }
                            }
                        }
                    }
                }
            }
            T("Android ukladá do vybraných priečinkov pomalšie než do Prijatých a nedovolí vybrať celé úložisko ani priečinok Stiahnuté. V Prijatých appka vidí svoje súbory a médiá, nie dokumenty z iných appiek.", size = 14, color = t.soft)
            Spacer(Modifier.height(8.dp))
        }
        Btn("Pridať priečinok", Modifier.padding(horizontal = 20.dp, vertical = 12.dp).fillMaxWidth(), go = true) { asks.tree { Core.addFolder(it) } }
    }
}

private fun where(tree: String?): String {
    val id = try { android.provider.DocumentsContract.getTreeDocumentId(Uri.parse(tree)) } catch (_: IllegalArgumentException) { return "" }
    return (if (id.startsWith("primary:")) "Úložisko telefónu / " else "") + id.substringAfter(':').replace("/", " / ")
}

/* ---------- nastavenia ---------- */

@Composable
fun SettingsPanel(ui: Ui, asks: Asks, withLan: (() -> Unit) -> Unit, close: () -> Unit, say: (String) -> Unit) {
    val t = th
    val scroll = rememberScrollState()
    var backup by remember { mutableStateOf(false) }
    if (backup) {
        BackHandler { backup = false }
        BackupPanel(ui, asks, { backup = false }, say)
        return
    }
    Column(Modifier.fillMaxSize()) {
        Head("Nastavenia", close)
        Column(Modifier.verticalScroll(scroll).padding(start = 20.dp, end = 20.dp, bottom = 24.dp)) {
            T("Názov telefónu", Modifier.padding(bottom = 6.dp), size = 14, color = t.soft)
            Field(ui.name, "Názov telefónu", max = 40) { if (it.isNotBlank()) Core.setName(it) }
            T("Takto ťa vidia ostatné zariadenia" + (ui.address?.let { ". Adresa je $it" } ?: ""), Modifier.padding(top = 6.dp, bottom = 8.dp), size = 14, color = t.soft)
            Switch("3D pohľad", "Ťahaním ho otočíš, dvoma prstami priblížiš, dvojitým ťuknutím vrátiš späť", ui.view3d) { Core.setView3d(it) }
            Switch("Zvuky", "Spojenie, nové zariadenie, hotový prenos", ui.look.sounds) { on -> Core.changeLook { it.copy(sounds = on) } }
            Switch("Rovnaký vzhľad na prepojených zariadeniach", "Farby, pozadie a zvuky zmeníš na jednom, prevezmú ich všetky", ui.shareLook) { Core.setShareLook(it) }

            Title("Fotky")
            BackupSection(ui.backup, asks) { withLan { backup = true } }

            Title("Farby")
            THEMES.entries.chunked(3).forEach { row ->
                Row(Modifier.fillMaxWidth().padding(bottom = 8.dp), Arrangement.spacedBy(8.dp)) {
                    row.forEach { (id, c) ->
                        val on = ui.look.theme == id
                        Column(Modifier.weight(1f).clip(RoundedCornerShape(10.dp)).background(c.bg).border(2.dp, if (on) t.text else Color.Transparent, RoundedCornerShape(10.dp))
                            .selectable(on, role = Role.RadioButton) { Core.changeLook { it.copy(theme = id) } }.padding(vertical = 12.dp, horizontal = 2.dp), horizontalAlignment = Alignment.CenterHorizontally) {
                            Plug(42.dp, c); T(c.name, size = 14, align = TextAlign.Center)
                        }
                    }
                }
            }
            Title("Pozadie")
            FlowRow(Modifier.fillMaxWidth(), Arrangement.spacedBy(8.dp), Arrangement.spacedBy(8.dp), maxItemsInEachRow = 4) {
                BACKGROUNDS.forEach { (id, l) ->
                    val on = ui.look.background == id
                    Box(Modifier.weight(1f).heightIn(min = 48.dp).clip(RoundedCornerShape(8.dp)).background(t.part).border(2.dp, if (on) t.text else Color.Transparent, RoundedCornerShape(8.dp))
                        .selectable(on, role = Role.RadioButton) { Core.changeLook { it.copy(background = id) } }.padding(4.dp), Alignment.Center) { T(l, size = 14, align = TextAlign.Center) }
                }
            }

            Title("Siete")
            Switch("Vyhľadávanie v sieti", "Zariadenia s appkou sa nájdu samy cez mDNS. Keď ho vypneš, nebudeš v sieti vidno ani ty a adresu treba zadať ručne.", ui.find) { Core.setFind(it) }
            Switch("Pamätať si siete podľa názvu", "Bez toho sa pri každom pripojení opýtam, či je sieť tvoja. Android dá názov siete len appke s prístupom k polohe, na nič iné ho nepoužívam.", ui.byName) { on ->
                if (!on) Core.setByName(false) else asks.location { ok -> if (ok) Core.setByName(true) else say("Bez povolenia sa budem ďalej pýtať") }
            }
            ui.networks.forEach { (n, allow) ->
                Column(Modifier.fillMaxWidth().padding(top = 8.dp).background(t.part, RoundedCornerShape(10.dp)).padding(horizontal = 16.dp, vertical = 8.dp)) {
                    T(n + if (n == ui.netName) " (pripojená)" else "", Modifier.padding(top = 4.dp), bold = true, lines = 1)
                    Choice("Moja sieť, zdieľať", allow, t.read) { Core.setNetwork(n, true) }
                    Choice("Cudzia sieť, nikdy nezdieľať", !allow, t.read) { Core.setNetwork(n, false) }
                    Link("Zabudnúť sieť", Modifier.offset(x = (-6).dp), bad = true) { Core.setNetwork(n, null) }
                }
            }

            Title("Nová verzia")
            Switch("Upozorniť na novú verziu", "Raz za deň sa opýta GitHubu na číslo poslednej verzie. Nič iné neposiela a nič nesťahuje.", ui.news) { Core.setNews(it) }

            Title("Prepojené zariadenia")
            val paired = ui.devices.filter { it.fp != null }
            if (paired.isEmpty()) T("Zatiaľ žiadne", color = t.soft)
            paired.forEach { d ->
                Row(Modifier.fillMaxWidth().heightIn(min = 56.dp), verticalAlignment = Alignment.CenterVertically) {
                    Column(Modifier.weight(1f)) { T(d.name, lines = 1); T(if (d.kind == "android") "Android" else "Windows", size = 14, color = t.soft) }
                    Link("Zrušiť prepojenie", bad = true) { Core.act { it.unpair(d.fp!!) } }
                }
            }
            val c = LocalContext.current
            T("Verzia " + remember { c.packageManager.getPackageInfo(c.packageName, 0).versionName }, Modifier.padding(top = 28.dp), size = 14, color = t.soft)
            if (ui.newer != null) Link("Pozrieť verziu ${ui.newer}", Modifier.offset(x = (-6).dp)) { News.show(c) }
        }
    }
}

/* ---------- okná ---------- */

@Composable
fun Sheet(back: () -> Unit, content: @Composable ColumnScope.() -> Unit) {
    val t = th
    BackHandler(onBack = back)
    Box(Modifier.fillMaxSize().background(Color(0xb3121315)).clickable(remember { MutableInteractionSource() }, null) {}.safeDrawingPadding().padding(20.dp), Alignment.Center) {
        Column(Modifier.widthIn(max = 420.dp).fillMaxWidth().background(t.panel, RoundedCornerShape(24.dp)).verticalScroll(rememberScrollState()).padding(24.dp), content = content)
    }
}

@Composable
private fun Buttons(content: @Composable FlowRowScope.() -> Unit) =
    FlowRow(Modifier.fillMaxWidth().padding(top = 20.dp), Arrangement.spacedBy(8.dp), Arrangement.spacedBy(8.dp), content = content)

@Composable
private fun Ask(title: String, value: String, ok: String, close: () -> Unit, done: (String) -> Unit) {
    var text by remember { mutableStateOf(value) }
    Sheet(close) {
        T(title, Modifier.padding(bottom = 14.dp), size = 20, bold = true)
        Field(value, "Meno", max = 120, live = true) { text = it }
        Buttons { Btn(ok, go = true, enabled = text.isNotBlank() && text != value) { close(); done(text.trim()) }; Btn("Späť", onClick = close) }
    }
}

@Composable
fun LanDialog(asks: Asks, close: () -> Unit, ok: () -> Unit) {
    val t = th
    var refused by remember { mutableStateOf(false) }
    Sheet(close) {
        T("Prístup k miestnej sieti", size = 20, bold = true)
        T(if (refused) "Bez povolenia Zariadenia v okolí sa telefón v sieti s nikým nespojí. Zapneš ho v nastaveniach appky." else
            "Android sa teraz opýta na zariadenia v okolí. $APP tak nájde a spojí tvoje zariadenia v tejto Wi-Fi. Tvoje súbory do internetu neposiela. Notifikácia ti ukáže, že sa zdieľa, a dá sa ňou vypnúť.",
            Modifier.padding(top = 8.dp), color = t.soft)
        Buttons {
            Btn(if (refused) "Otvoriť nastavenia" else "Pokračovať", go = true) {
                if (refused) { close(); asks.settings() } else asks.lan { granted -> if (granted) ok() else if (asks.canAsk()) close() else refused = true }
            }
            Btn("Teraz nie", onClick = close)
        }
    }
}

@Composable
fun AddressDialog(close: () -> Unit) {
    val t = th
    var text by remember { mutableStateOf("") }
    val m = Regex("(\\d{1,3}(?:\\.\\d{1,3}){3})(?::(\\d{1,5}))?").matchEntire(text.trim())
    val good = m != null && m.groupValues[1].split('.').all { it.toInt() <= 255 } && (m.groupValues[2].ifEmpty { "2122" }.toInt() in 1..65535)
    Sheet(close) {
        T("Zadať adresu ručne", size = 20, bold = true)
        T("Pre siete, v ktorých sa zariadenia nevidia. Adresu nájdeš na druhom zariadení v nastaveniach appky $APP.", Modifier.padding(top = 6.dp, bottom = 14.dp), color = t.soft)
        Field("", "Adresa", hint = "192.168.0.12", max = 21, live = true) { text = it }
        Buttons {
            Btn("Pripojiť", go = true, enabled = good) { close(); Core.pair(m!!.groupValues[1], m.groupValues[2].ifEmpty { "2122" }.toInt()) }
            Btn("Späť", onClick = close)
        }
    }
}

@Composable
fun PairDialog(p: PairView, byCode: Boolean) {
    val t = th
    // Ťuknutie hneď po zmene kódu by mohlo patriť predchádzajúcemu oknu.
    var ready by remember(p.code, p.stage) { mutableStateOf(false) }
    LaunchedEffect(p.code, p.stage) { delay(700); ready = true }
    Sheet({ Core.act { it.dismiss() } }) {
        when (p.stage) {
            PairStage.CONNECTING -> {
                T("Pripájam sa", size = 20, bold = true)
                T(p.name, Modifier.padding(top = 6.dp), color = t.soft)
                Buttons { Btn("Zrušiť") { Core.act { it.dismiss() } } }
            }
            PairStage.COMPARE, PairStage.WAITING -> {
                T(if (p.stage == PairStage.WAITING) "Čakám na druhé zariadenie" else if (p.incoming) "${p.name} sa chce prepojiť" else "Prepojiť so zariadením ${p.name}", size = 20, bold = true)
                Box(Modifier.padding(vertical = 18.dp).fillMaxWidth().background(t.well, RoundedCornerShape(16.dp)).padding(vertical = 18.dp).semantics(true) {
                    contentDescription = "Kód " + (p.code ?: "").replace(" ", "").toList().joinToString(" ")
                }, Alignment.Center) { T(p.code ?: "", size = 42, bold = true, spacing = 1f, lines = 1) }
                if (p.stage == PairStage.WAITING) T("Potvrď rovnaký kód aj na zariadení ${p.name}.", color = t.soft) else {
                    T("Vidíš na oboch zariadeniach rovnaký kód?")
                    T("Prepojené zariadenie uvidí priečinky, ktoré zdieľaš.", Modifier.padding(top = 6.dp), color = t.soft)
                }
                if (p.stage == PairStage.COMPARE) Buttons {
                    Btn("Áno, je rovnaký", enabled = ready) { val c = p.code!!; Core.act { it.answer(true, c) } }
                    Btn("Nie", enabled = ready) { val c = p.code!!; Core.act { it.answer(false, c) } }
                } else Buttons { Btn("Zrušiť") { Core.act { it.dismiss() } } }
            }
            PairStage.FAILED -> {
                val (title, text) = when (if (byCode && p.error == "timeout") "offline" else p.error) {
                    "badcode" -> "Tento kód sa nedá použiť" to "Nie je to platný kód z tejto appky. Zobraz na druhom zariadení nový a naskenuj ho znova."
                    "foreign" -> "Zariadenie je v inej sieti" to "Adresa v kóde nepatrí do Wi-Fi, v ktorej je tento telefón. Pripoj obe zariadenia do rovnakej siete a zobraz nový kód."
                    "unsupported" -> "Druhé zariadenie to ešte nevie" to "Aktualizuj na ňom $APP alebo ho prepoj zadaním adresy."
                    "mismatch" -> "Je tam iné zariadenie" to "Na adrese z kódu odpovedalo iné zariadenie, preto sa nič neprepojilo. Zobraz nový kód a skús to znova."
                    "rejected" -> if (byCode) "Kód už neplatí" to "Vypršal alebo sa už použil. Zobraz na druhom zariadení nový a naskenuj ho znova." else "Kód sa nepotvrdil" to "Na jednom zo zariadení niekto vybral Nie. Nič sa neprepojilo."
                    "timeout" -> "Čas vypršal" to "Na potvrdenie kódu je minúta. Skús to znova."
                    "busy" -> "Zariadenie je zaneprázdnené" to "Práve sa prepája s iným zariadením alebo čaká po odmietnutí. Skús to o pol minúty."
                    else -> "Nepodarilo sa pripojiť" to "Skontroluj, či je na druhom zariadení zapnuté zdieľanie a či ste v rovnakej sieti."
                }
                T(title, size = 20, bold = true)
                T(text, Modifier.padding(top = 6.dp), color = t.soft)
                Buttons { Btn("Zavrieť") { Core.act { it.dismiss() } } }
            }
        }
    }
}
