package app.wifishare

import android.net.Uri
import androidx.activity.compose.PredictiveBackHandler
import androidx.compose.animation.core.Animatable
import androidx.compose.animation.core.EaseOut
import androidx.compose.animation.core.LinearEasing
import androidx.compose.animation.core.keyframes
import androidx.compose.animation.core.tween
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.runtime.*
import androidx.compose.runtime.snapshots.SnapshotStateMap
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Rect
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.PathEffect
import androidx.compose.ui.graphics.PathMeasure
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.StrokeJoin
import androidx.compose.ui.graphics.drawscope.DrawScope
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.hapticfeedback.HapticFeedbackType
import androidx.compose.ui.layout.LayoutCoordinates
import androidx.compose.ui.layout.onGloballyPositioned
import androidx.compose.ui.layout.onPlaced
import androidx.compose.ui.layout.positionInRoot
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.platform.LocalHapticFeedback
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import app.wifishare.engine.Mode
import app.wifishare.engine.TState
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

val MODES = mapOf(Mode.READ to "Iba čítať", Mode.UPLOAD to "Čítať a nahrávať nové", Mode.FULL to "Čítať, nahrávať aj mazať")
private const val SHOWN = 4                          // viac káblov vedľa seba sa na výšku nezmestí

sealed class Panel {
    class Browse(val fp: String) : Panel()
    data object Transfers : Panel()
    class Folders(val open: String?) : Panel()
    data object Settings : Panel()
    class Send(val files: List<Uri>) : Panel()
    class Text(val text: String) : Panel()
    data object Scan : Panel()
}

/** Malé okno nad plochou. */
sealed class Dialog {
    class Lan(val then: () -> Unit) : Dialog()
    data object Address : Dialog()
}

@Composable
fun Screen(ui: Ui, incoming: Incoming?, taken: () -> Unit, asks: Asks) {
    CompositionLocalProvider(LocalTheme provides (THEMES[ui.look.theme] ?: THEMES.getValue("royal"))) {
        val t = th
        var panel by remember { mutableStateOf<Panel?>(null) }
        var dialog by remember { mutableStateOf<Dialog?>(null) }
        var toast by remember { mutableStateOf<String?>(null) }
        val slide = remember { Animatable(0f) }
        val scope = rememberCoroutineScope()
        var gate by remember { mutableStateOf(Offset.Zero) }
        var closing by remember { mutableStateOf(false) }

        fun open(p: Panel) { closing = false; panel = p; scope.launch { slide.animateTo(1f, tween(220, easing = EaseOut)) } }
        fun close() { closing = true; scope.launch { slide.animateTo(0f, tween(200, easing = EaseOut)); if (closing) panel = null } }
        fun say(s: String) { toast = s }
        /** Najprv vysvetlenie, až potom systémové okno. */
        fun withLan(f: () -> Unit) { if (Core.canLan()) f() else dialog = Dialog.Lan(f) }

        LaunchedEffect(incoming) {
            if (incoming == null) return@LaunchedEffect
            when {
                incoming.files.isNotEmpty() -> open(Panel.Send(incoming.files))
                incoming.text == null -> say(tr("Toto sa nedá poslať"))
                !fits(incoming.text) -> say(TOO_LONG)
                else -> open(Panel.Text(incoming.text))
            }
            taken()
        }

        LaunchedEffect(Core.notice) { Core.notice?.let { say(it); Core.notice = null } }

        Box(Modifier.fillMaxSize().background(t.bg)) {
            Backdrop(if (ui.view3d) "none" else ui.look.background, ui.status == Status.ON, slide.value < 1f) { gate }
            Main(ui, panel == null || slide.value < 1f, ::say, { gate = it }, { withLan { Core.setArmed(!ui.armed) } }, ::open, { withLan { dialog = Dialog.Address } }, { withLan { open(Panel.Scan) } }, ::withLan)

            if (panel != null) {
                PredictiveBackHandler(!closing) { events ->
                    try { events.collect { slide.snapTo(1f - it.progress * .3f) }; close() } catch (_: CancellationException) { scope.launch { slide.animateTo(1f) } }
                }
                Box(Modifier.fillMaxSize().graphicsLayer { alpha = slide.value * .6f }.background(Color(0xff121315)))
                Box(Modifier.fillMaxSize().graphicsLayer { translationX = (1 - slide.value) * size.width }.background(t.panel)
                    .clickable(remember { MutableInteractionSource() }, null) {}.safeDrawingPadding()) {
                    when (val p = panel) {
                        is Panel.Browse -> BrowsePanel(ui, p.fp, null, asks, ::close, { open(Panel.Transfers) }, ::say)
                        is Panel.Transfers -> TransfersPanel(ui, ::close)
                        is Panel.Folders -> FoldersPanel(ui, p.open, asks, ::close, ::say)
                        is Panel.Settings -> SettingsPanel(ui, asks, ::withLan, ::close, ::say)
                        is Panel.Send -> SendPanel(ui, p.files, asks, ::close, { open(Panel.Transfers) }, ::say)
                        is Panel.Text -> TextPanel(ui, null, p.text, ::close, ::say)
                        is Panel.Scan -> ScanPanel(asks, ::close) { close(); dialog = Dialog.Address }
                        null -> {}
                    }
                }
            }
            when (val d = dialog) {
                is Dialog.Lan -> LanDialog(asks, { dialog = null }) { dialog = null; d.then() }
                is Dialog.Address -> AddressDialog { dialog = null }
                null -> {}
            }
            val pairing = ui.pairing
            if (pairing != null) PairDialog(pairing, ui.byCode) else Core.notes.firstOrNull()?.let { NoteCard(it, Core.notes.size - 1, ::say) }
            Toast(toast) { toast = null }
        }
    }
}

@Composable
private fun BoxScope.Toast(text: String?, gone: () -> Unit) {
    if (text == null) return
    LaunchedEffect(text) { delay(2600); gone() }
    Box(Modifier.align(Alignment.BottomCenter).safeDrawingPadding().padding(start = 24.dp, end = 24.dp, bottom = 92.dp)
        .background(Color(0xffececee), RoundedCornerShape(20.dp)).padding(horizontal = 18.dp, vertical = 10.dp).semantics { liveRegion = LiveRegionMode.Polite }) {
        T(text, color = Color(0xff1f2022), align = TextAlign.Center)
    }
}

/* ---------- hlavná plocha ---------- */

@Composable
private fun Main(ui: Ui, seen: Boolean, say: (String) -> Unit, gateAt: (Offset) -> Unit, toggle: () -> Unit, open: (Panel) -> Unit, address: () -> Unit, scan: () -> Unit, withLan: (() -> Unit) -> Unit) {
    val t = th
    val live = ui.status == Status.ON
    val spots = remember { mutableStateMapOf<String, Rect>() }
    var root by remember { mutableStateOf<LayoutCoordinates?>(null) }
    fun Modifier.spot(key: String) = onPlaced { c -> root?.takeIf { it.isAttached }?.let { val r = it.localBoundingBoxOf(c, false); if (spots[key] != r) spots[key] = r } }

    val folders = if (ui.folders.size <= SHOWN) ui.folders else ui.folders.sortedByDescending { it.on }.take(SHOWN - 1)
    val devices = if (ui.devices.size <= SHOWN) ui.devices else ui.devices.take(SHOWN - 1)
    val snap = remember { Animatable(1100f) }
    val press = remember { Animatable(1f) }
    var was by remember { mutableStateOf<Boolean?>(null) }
    val haptic = LocalHapticFeedback.current
    LaunchedEffect(live) {
        if (was == false && live && motion()) {
            snap.snapTo(0f)
            launch { press.animateTo(1f, keyframes { durationMillis = 780; 1f at 280; .93f at 455 using SNAP; 1.03f at 640; 1f at 780 }) }
            launch { delay(300); haptic.performHapticFeedback(HapticFeedbackType.ToggleOn) }
            snap.animateTo(1100f, tween(1100, easing = LinearEasing))
        }
        if (ui.status != Status.STARTING) was = live
    }
    val flow = remember { mutableFloatStateOf(0f) }
    val flowing = ui.devices.any { it.active } && motion()
    LaunchedEffect(flowing) { if (flowing) while (isActive) { delay(16); withFrameNanos { flow.floatValue = (it / 1_000_000 % 1000) / 1000f } } }

    val tapped: (Device) -> Unit = { d -> withLan { if (d.fp != null) open(Panel.Browse(d.fp)) else Core.pair(d.addr!!, d.port) } }
    var movesOpen by remember { mutableStateOf(false) }
    if (ui.moves.isEmpty()) movesOpen = false
    var gateTop by remember { mutableFloatStateOf(0f) }
    var barTop by remember { mutableFloatStateOf(0f) }
    val scroll = rememberScrollState()
    val scope = rememberCoroutineScope()
    LaunchedEffect(scroll.isScrollInProgress) { if (scroll.isScrollInProgress && scroll.value > 0) movesOpen = false }     // plocha by vypínač podsunula pod zoznam
    Box(Modifier.fillMaxSize().safeDrawingPadding()) {
    Column(Modifier.fillMaxSize(), horizontalAlignment = Alignment.CenterHorizontally) {
        // Pruh hore je vyhradený stále, aby sa konektor pri prenose neposunul.
        Row(Modifier.fillMaxWidth().padding(top = 8.dp).height(60.dp).padding(horizontal = 24.dp), verticalAlignment = Alignment.CenterVertically) {
            if (ui.moves.isEmpty()) { T(APP, Modifier.weight(1f), size = 17, bold = true, color = t.soft, lines = 1); Views(ui.view3d) }
        }
        if (ui.view3d) Deep(ui, seen, Modifier.weight(1f), { gateTop = it }, toggle, open, address, scan) { what, id ->
            when (what) {
                "gate" -> toggle()
                "folder" -> open(Panel.Folders(id))
                "device" -> ui.devices.firstOrNull { it.key == id }?.let(tapped)
                "broken" -> { Core.setView3d(false); say(tr("3D pohľad na tomto telefóne nefunguje")) }
            }
        } else BoxWithConstraints(Modifier.weight(1f).widthIn(max = 460.dp)) {
            val tall = maxHeight
            Box(Modifier.fillMaxSize().verticalScroll(scroll)) {
                Box(Modifier.fillMaxWidth().heightIn(min = tall).onPlaced { root = it }) {
                    Canvas(Modifier.matchParentSize().clearAndSetSemantics {}) { wires(ui, folders, devices, spots, t, live, snap.value, flow.floatValue) }
                    Column(Modifier.fillMaxWidth().heightIn(min = tall).padding(vertical = 18.dp), Arrangement.SpaceEvenly) {
                        Column(Modifier.fillMaxWidth().padding(start = 72.dp, end = 20.dp), Arrangement.spacedBy(12.dp)) {
                            folders.forEach { f ->
                                key(f.id) { Part(f.name, if (f.on) tr(MODES.getValue(f.mode)) else tr("Vypnutý"), !f.on, true, Modifier.spot("f" + f.id)) { open(Panel.Folders(f.id)) } }
                            }
                            if (folders.size < ui.folders.size) Link(tr("Ďalšie priečinky: {0}", ui.folders.size - folders.size)) { open(Panel.Folders(null)) }
                        }
                        Column(Modifier.fillMaxWidth().padding(horizontal = 56.dp, vertical = 14.dp), horizontalAlignment = Alignment.CenterHorizontally) {
                            Gate(ui.armed, live, Modifier.onGloballyPositioned { gateTop = it.positionInRoot().y; gateAt(it.positionInRoot() + Offset(it.size.width / 2f, it.size.height / 2f)) }.spot("gate")
                                .graphicsLayer { scaleX = press.value; scaleY = press.value }, toggle)
                            Say(ui, open = open)
                        }
                        Column(Modifier.fillMaxWidth().padding(start = 20.dp, end = 72.dp), Arrangement.spacedBy(12.dp)) {
                            devices.forEach { d ->
                                key(d.key) { Part(d.name, d.sub, d.fp != null && !d.online, false, Modifier.spot("d" + d.key)) { tapped(d) } }
                            }
                            if (devices.size < ui.devices.size) T(tr("Ďalšie zariadenia: {0}", ui.devices.size - devices.size), color = t.soft)
                            if (ui.devices.isEmpty()) Column(Modifier.spot("none")) {
                                T(tr("Zatiaľ nikto"), bold = true, size = 17)
                                T(nobody(ui), color = t.soft)
                            }
                            ByHand(Modifier.offset(x = (-6).dp), Arrangement.Start, address, scan)
                        }
                    }
                }
            }
        }
        if (ui.newer != null) {
            val ctx = LocalContext.current
            FlowRow(Modifier.fillMaxWidth().padding(horizontal = 16.dp), Arrangement.Center, itemVerticalAlignment = Alignment.CenterVertically) {
                T(tr("Vyšla verzia {0}", ui.newer), Modifier.padding(horizontal = 6.dp), size = 14, color = t.soft)
                Link(tr("Pozrieť")) { News.show(ctx) }
            }
        }
        val running = ui.transfers.count { it.state == TState.RUNNING }
        FlowRow(Modifier.fillMaxWidth().padding(start = 16.dp, end = 16.dp, top = 8.dp, bottom = 12.dp), Arrangement.spacedBy(8.dp, Alignment.CenterHorizontally), Arrangement.spacedBy(8.dp)) {
            Btn(if (running > 0) tr("Prenosy ({0})", running) else tr("Prenosy")) { open(Panel.Transfers) }
            Btn(tr("Nastavenia")) { open(Panel.Settings) }
            Btn(tr("Priečinky"), go = true) { open(Panel.Folders(null)) }
        }
    }
    if (ui.moves.isNotEmpty()) {
        val room = with(LocalDensity.current) { (gateTop - barTop).toDp() } - 10.dp
        Moves(ui.moves, movesOpen, room.coerceAtLeast(170.dp), Modifier.align(Alignment.TopCenter).widthIn(max = 460.dp).padding(start = 12.dp, end = 12.dp, top = 8.dp).onGloballyPositioned { barTop = it.positionInRoot().y },
            { movesOpen = !movesOpen; if (movesOpen) scope.launch { scroll.scrollTo(0) } }, t.panel) { movesOpen = false; open(Panel.Transfers) }
    }
    }
}

private fun nobody(ui: Ui) = if (!ui.find) tr("Vyhľadávanie v sieti je vypnuté. Zadaj adresu druhého zariadenia ručne.") else if (Core.canLan()) tr("Otvor {0} na druhom zariadení a objaví sa tu.", APP) else tr("Zapni zdieľanie a zariadenia v tvojej sieti sa tu objavia.")

/** Prepojenie bez vyhľadania v sieti. */
@Composable
private fun ByHand(modifier: Modifier, at: Arrangement.Horizontal, address: () -> Unit, scan: () -> Unit) {
    val ctx = LocalContext.current
    FlowRow(modifier, at) {
        if (remember { hasCamera(ctx) }) Link(tr("Naskenovať QR kód"), onClick = scan)
        Link(tr("Zadať adresu ručne"), onClick = address)
    }
}

/** Prepínač pohľadu. */
@Composable
private fun Views(deep: Boolean) = Row(Modifier.selectableGroup()) {
    val t = th
    listOf("2D" to false, "3D" to true).forEach { (text, v) ->
        Box(Modifier.size(52.dp, 48.dp).selectable(deep == v, remember { MutableInteractionSource() }, null, role = Role.RadioButton) { Core.setView3d(v) }.semantics { contentDescription = tr("{0} pohľad", text) }, Alignment.Center) {
            Box(Modifier.size(48.dp, 34.dp).background(if (deep == v) t.partHi else Color.Transparent, RoundedCornerShape(17.dp)), Alignment.Center) { T(text, size = 15, color = if (deep == v) t.text else t.soft) }
        }
    }
}

/** Plocha v 3D: scéna a pod ňou (na šírku vedľa nej) stav siete. */
@Composable
private fun Deep(ui: Ui, seen: Boolean, modifier: Modifier, gateTop: (Float) -> Unit, toggle: () -> Unit, open: (Panel) -> Unit, address: () -> Unit, scan: () -> Unit, tap: (String, String) -> Unit) {
    val latest by rememberUpdatedState(tap)          // scéna prežije prekreslenie, reakcia musí byť vždy aktuálna
    val scene = remember { movableContentOf<Ui, Boolean, Modifier> { u, run, m -> Space3D(u, run, m) { what, id -> latest(what, id) } } }
    @Composable fun words() {
        Say(ui, Modifier, open)
        if (ui.devices.isEmpty() && (ui.status == Status.ON || ui.status == Status.OFF)) T(nobody(ui), Modifier.padding(top = 6.dp), size = 15, color = th.soft, align = TextAlign.Center)
        ByHand(Modifier, Arrangement.Center, address, scan)
    }
    BoxWithConstraints(modifier.fillMaxWidth()) {
        val tall = maxHeight
        val place = Modifier.onGloballyPositioned { gateTop(it.positionInRoot().y + it.size.height * .3f) }
        if (maxWidth > maxHeight) Row(Modifier.fillMaxSize(), verticalAlignment = Alignment.CenterVertically) {
            scene(ui, seen, place.weight(1f).fillMaxHeight())
            Column(Modifier.width(260.dp).verticalScroll(rememberScrollState()).padding(end = 20.dp), horizontalAlignment = Alignment.CenterHorizontally) { words() }
        } else Column(Modifier.fillMaxSize(), horizontalAlignment = Alignment.CenterHorizontally) {
            scene(ui, seen, place.weight(1f).fillMaxWidth())
            Column(Modifier.fillMaxWidth().heightIn(max = tall * .5f).verticalScroll(rememberScrollState()).padding(horizontal = 32.dp), horizontalAlignment = Alignment.CenterHorizontally) { words() }
        }
    }
}

/** Diel s menom a stavom. Zaoblený je na strane, kde z neho ide kábel. */
@Composable
private fun Part(name: String, sub: String, dim: Boolean, left: Boolean, modifier: Modifier, click: () -> Unit) {
    val t = th
    val shape = if (left) RoundedCornerShape(16.dp, 5.dp, 5.dp, 16.dp) else RoundedCornerShape(5.dp, 16.dp, 16.dp, 5.dp)
    Column(modifier.fillMaxWidth().clip(shape).background(if (dim) t.dim else t.part).clickable(role = Role.Button, onClick = click)
        .heightIn(min = 60.dp).padding(horizontal = 16.dp, vertical = 9.dp), Arrangement.Center) {
        T(name, bold = true, lines = 1, color = if (dim) Color(0xffb0b2b7) else t.text)
        T(sub, size = 14, lines = 1, color = if (dim) Color(0xffa6a8ad) else t.soft)
    }
}

@Composable
private fun Say(ui: Ui, modifier: Modifier = Modifier.heightIn(min = 140.dp), open: (Panel) -> Unit) {
    val t = th
    @Composable fun words(title: String, sub: String) {
        T(title, Modifier.padding(top = 14.dp), size = 21, bold = true, align = TextAlign.Center, spacing = -.2f)
        T(sub, Modifier.padding(top = 2.dp), size = 15, color = t.soft, align = TextAlign.Center)
    }
    Column(modifier.semantics { liveRegion = LiveRegionMode.Polite }, horizontalAlignment = Alignment.CenterHorizontally) {
        when (ui.status) {
            Status.ON -> words(ui.netName ?: tr("Zdieľam"), tr("Ťuknutím na konektor rozpojíš"))
            Status.OFF -> words(tr("Rozpojené"), tr("Ťuknutím na konektor zapneš zdieľanie"))
            Status.STARTING -> words(tr("Spájam"), tr("Chvíľu počkaj"))
            Status.OFFLINE -> words(tr("Bez Wi-Fi"), tr("Keď sa pripojíš, opýtam sa, či tam chceš zdieľať"))
            Status.ERROR -> words(tr("Nedá sa spustiť"), tr("Skús vypnúť a zapnúť Wi-Fi"))
            Status.DENIED -> {
                words(tr("Tu nezdieľam"), tr("Sieť {0} máš označenú ako cudziu", ui.netName))
                Btn(tr("Zmeniť"), Modifier.padding(top = 12.dp)) { open(Panel.Settings) }
            }
            Status.NEW -> {
                words(tr("Je táto sieť tvoja?"), (if (ui.netName != null) tr("Kto je v sieti {0}", ui.netName) else tr("Kto je v tej istej Wi-Fi")) + tr(", môže ťa požiadať o prepojenie. V cudzej sieti nezdieľaj."))
                FlowRow(Modifier.padding(top = 12.dp), Arrangement.spacedBy(8.dp, Alignment.CenterHorizontally), Arrangement.spacedBy(8.dp)) {
                    Btn(tr("Áno, je moja"), go = true) { Core.allowHere(true) }
                    Btn(if (ui.netName != null) tr("Tu nikdy") else tr("Nie")) { Core.allowHere(false) }
                }
            }
        }
    }
}

/* ---------- káble ---------- */

private fun DrawScope.wires(ui: Ui, folders: List<Folder>, devices: List<Device>, spots: SnapshotStateMap<String, Rect>, t: Theme, live: Boolean, snap: Float, flow: Float) {
    val g = spots["gate"] ?: return
    val u = density
    val bend = 14 * u
    val gy = g.center.y
    fun kind(m: Mode) = if (m == Mode.READ) t.read else t.write
    fun line(w: Float) = Stroke(w * u, cap = StrokeCap.Round, join = StrokeJoin.Round)

    /** Z bodu na hrane dielu do zvislého pruhu a z neho ku konektoru. [side] -1 = vľavo, 1 = vpravo. */
    fun cable(x1: Float, y1: Float, lane: Float, x2: Float, y2: Float, side: Int) = Path().apply {
        val dir = if (y2 > y1) 1 else -1
        moveTo(x1, y1); lineTo(lane - side * bend, y1)
        quadraticTo(lane, y1, lane, y1 + dir * bend)
        lineTo(lane, y2 - dir * bend)
        quadraticTo(lane, y2, lane - side * bend, y2)
        lineTo(x2, y2)
    }
    fun draw(p: Path, c: Color, from: Float) {
        val f = ((snap - from) / 450f).coerceIn(0f, 1f)
        if (f <= 0f) return
        if (f >= 1f) return drawPath(p, c, style = line(5f))
        val m = PathMeasure().apply { setPath(p, false) }
        val part = Path()
        val e = 1 - (1 - f) * (1 - f)
        m.getSegment(0f, m.length * e, part, true)
        drawPath(part, c, style = line(5f))
    }
    fun moving(p: Path, forward: Boolean) = drawPath(p, Color(0xffe6eaff), style = Stroke(5 * u, cap = StrokeCap.Round,
        pathEffect = PathEffect.dashPathEffect(floatArrayOf(2 * u, 26 * u), (if (forward) 1 - flow else flow) * 28 * u)))
    fun idle(p: Path) = drawPath(p, t.wire, style = Stroke(4 * u, cap = StrokeCap.Round, pathEffect = PathEffect.dashPathEffect(floatArrayOf(.1f, 11 * u))))
    fun spread(i: Int, n: Int) = if (n < 2) 0f else (i / (n - 1f) - .5f) * minOf(60f, (n - 1) * 20f) * u

    val on = folders.filter { it.on }
    val busy = ui.devices.filter { it.active && it.share != null }.associateBy { it.share }
    for (f in folders) {
        val r = spots["f" + f.id] ?: continue
        if (!f.on) { idle(Path().apply { moveTo(r.left - 8 * u, r.center.y); lineTo(r.left - 38 * u, r.center.y) }); continue }
        val k = on.size - 1 - on.indexOf(f)                    // spodný priečinok má pruh najbližšie, káble sa nekrížia
        val p = cable(r.left, r.center.y, r.left - (18 + k * 12) * u, g.left, gy + spread(k, on.size), -1)
        draw(p, if (live) kind(f.mode) else t.wire, 0f)
        if (live) busy[f.id]?.let { moving(p, !it.up) }
    }
    // zvrchu nadol: horné zariadenie má pruh najbližšie
    val shown = devices.filter { it.online }
    for (d in devices) {
        val r = spots["d" + d.key] ?: continue
        if (!d.online) { idle(Path().apply { moveTo(r.right + 8 * u, r.center.y); lineTo(r.right + 38 * u, r.center.y) }); continue }
        val k = shown.indexOf(d)
        val p = cable(r.right, r.center.y, r.right + (18 + k * 12) * u, g.right, gy + spread(shown.size - 1 - k, shown.size), 1)
        if (d.fp == null) { idle(p); continue }
        // kreslí sa od konektora, preto sa pri spojení odkrýva opačne
        val out = Path().apply { val m = PathMeasure().apply { setPath(p, false) }; reverse(m, this) }
        draw(out, if (d.active || live) ui.folders.firstOrNull { it.id == d.share }?.let { kind(it.mode) } ?: t.read else t.wire, if (live) 450f else 0f)
        if (d.active) moving(out, !d.up)
    }
    if (live && ui.devices.isEmpty()) spots["none"]?.let { r ->
        idle(Path().apply { val x = r.right + 24 * u; moveTo(g.right + 14 * u, gy); lineTo(x - bend, gy); quadraticTo(x, gy, x, gy + bend); lineTo(x, r.top + 12 * u) })
    }
}

/** Tá istá čiara od konca, ako lomená čiara s jemným krokom. */
private fun reverse(m: PathMeasure, out: Path) {
    val n = (m.length / 4).toInt().coerceAtLeast(2)
    for (i in 0..n) { val p = m.getPosition(m.length * (1 - i / n.toFloat())); if (i == 0) out.moveTo(p.x, p.y) else out.lineTo(p.x, p.y) }
}
