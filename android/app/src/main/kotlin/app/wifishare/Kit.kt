package app.wifishare

import android.animation.ValueAnimator
import androidx.compose.animation.animateColorAsState
import androidx.compose.animation.core.CubicBezierEasing
import androidx.compose.animation.core.animateDpAsState
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.animation.core.tween
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.toggleable
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicText
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.focus.onFocusChanged
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.*
import androidx.compose.ui.graphics.drawscope.DrawScope
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.drawscope.scale
import androidx.compose.ui.graphics.drawscope.translate
import androidx.compose.ui.graphics.vector.PathParser
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import app.wifishare.engine.TState
import app.wifishare.engine.TransferView
import kotlinx.coroutines.delay
import kotlin.math.cos
import kotlin.math.hypot
import kotlin.math.max
import kotlin.math.min
import kotlin.math.sin

/* ---------- farby: rovnaké témy a miešanie ako v ui/index.html ---------- */

class Theme(val name: String, val read: Color, val write: Color, val bg: Color, val part: Color, val plate: Color) {
    private fun mix(a: Color, p: Float, b: Color) = Color(a.red * p + b.red * (1 - p), a.green * p + b.green * (1 - p), a.blue * p + b.blue * (1 - p))
    val partHi = mix(part, .9f, Color.White)
    val well = mix(bg, .62f, Color.Black)
    val panel = mix(bg, .82f, Color.Black)
    val wire = mix(bg, .81f, Color.White)
    val link = mix(read, .45f, Color.White)
    val dim = mix(part, .5f, bg)
    val onRead = if (read.luminance() > .2f) Color(0xff17181a) else Color.White
    val text = Color(0xffececee)
    val soft = Color(0xffbfc1c6)
    val bad = Color(0xffff9c94)
}

val THEMES = linkedMapOf(
    "royal" to Theme("Kráľovská", Color(0xff4169e1), Color(0xff8b5cf6), Color(0xff313235), Color(0xff424449), Color(0xffe9eaf0)),
    "midnight" to Theme("Polnoc", Color(0xff4c7dff), Color(0xffb46cff), Color(0xff1d1e23), Color(0xff2f3139), Color(0xffe6e7f0)),
    "lagoon" to Theme("Lagúna", Color(0xff2a97c4), Color(0xff2fbf97), Color(0xff2c3235), Color(0xff3d464a), Color(0xffe6eeee)),
    "forest" to Theme("Ihličie", Color(0xff56a872), Color(0xffd0b04a), Color(0xff2e322f), Color(0xff404642), Color(0xffecefe9)),
    "dusk" to Theme("Súmrak", Color(0xffe58a3c), Color(0xffdd4f82), Color(0xff343133), Color(0xff474345), Color(0xfff2ebeb)),
    "graphite" to Theme("Grafit", Color(0xff9da1a9), Color(0xffeceded), Color(0xff2b2b2d), Color(0xff3e3e41), Color(0xff131314)),
)
val BACKGROUNDS = linkedMapOf("none" to "Žiadne", "dots" to "Body", "waves" to "Vlny", "veil" to "Závoj")

val LocalTheme = staticCompositionLocalOf { THEMES.getValue("royal") }
val th: Theme @Composable get() = LocalTheme.current

/* ---------- drobnosti ---------- */

@Composable
fun T(text: String, modifier: Modifier = Modifier, size: Int = 16, color: Color = th.text, bold: Boolean = false, lines: Int = Int.MAX_VALUE, align: TextAlign = TextAlign.Start, spacing: Float = 0f) =
    BasicText(text, modifier, TextStyle(color = color, fontSize = size.sp, lineHeight = (size * 1.35f).sp, fontWeight = if (bold) FontWeight.SemiBold else FontWeight.Normal,
        textAlign = align, letterSpacing = spacing.sp), overflow = TextOverflow.Ellipsis, maxLines = lines)

@Composable
fun Btn(text: String, modifier: Modifier = Modifier, go: Boolean = false, bad: Boolean = false, enabled: Boolean = true, onClick: () -> Unit) {
    val t = th
    Box(modifier.heightIn(min = 48.dp).clip(RoundedCornerShape(24.dp)).background(if (go && enabled) t.read else t.partHi)
        .clickable(enabled = enabled, role = Role.Button, onClick = onClick).padding(horizontal = 18.dp, vertical = 10.dp), Alignment.Center) {
        T(text, color = if (!enabled) t.soft.copy(alpha = .5f) else if (go) t.onRead else if (bad) t.bad else t.text, align = TextAlign.Center)
    }
}

/** Textové tlačidlo s cieľom 48 dp. */
@Composable
fun Link(text: String, modifier: Modifier = Modifier, bad: Boolean = false, onClick: () -> Unit) {
    val t = th
    Box(modifier.heightIn(min = 48.dp).clip(RoundedCornerShape(8.dp)).clickable(role = Role.Button, onClick = onClick).padding(horizontal = 6.dp), Alignment.Center) {
        T(text, color = if (bad) t.bad else t.link)
    }
}

@Composable
fun Switch(title: String, sub: String?, on: Boolean, change: (Boolean) -> Unit) {
    val t = th
    val x by animateDpAsState(if (on) 23.dp else 3.dp, tween(150), label = "sw")
    val c by animateColorAsState(if (on) t.read else Color(0xff5a5d63), tween(150), label = "swc")
    Row(Modifier.fillMaxWidth().heightIn(min = 56.dp).toggleable(on, role = Role.Switch, onValueChange = change).padding(vertical = 8.dp), verticalAlignment = Alignment.CenterVertically) {
        Column(Modifier.weight(1f).padding(end = 16.dp)) { T(title); if (sub != null) T(sub, size = 14, color = t.soft) }
        Box(Modifier.size(50.dp, 30.dp).background(c, CircleShape)) { Box(Modifier.offset(x, 3.dp).size(24.dp).background(Color.White, CircleShape)) }
    }
}

@Composable
fun Choice(text: String, on: Boolean, color: Color, pick: () -> Unit) {
    val t = th
    Row(Modifier.fillMaxWidth().heightIn(min = 48.dp).selectable(on, role = Role.RadioButton, onClick = pick), verticalAlignment = Alignment.CenterVertically) {
        Box(Modifier.size(20.dp).then(if (on) Modifier.background(Color.White, CircleShape).border(6.dp, color, CircleShape) else Modifier.background(t.well, CircleShape)))
        T(text, Modifier.padding(start = 12.dp), bold = on, color = if (on) Color.White else Color(0xffd3d4d8))
    }
}

@Composable
fun Field(value: String, label: String, modifier: Modifier = Modifier, hint: String = "", max: Int = 60, number: Boolean = false, live: Boolean = false, search: (() -> Unit)? = null, done: (String) -> Unit) {
    val t = th
    var text by remember(value) { mutableStateOf(value) }
    val focus = LocalFocusManager.current
    var had by remember { mutableStateOf(false) }
    val finish = { if (!live && text != value) done(text) }
    BasicTextField(text, { text = it.take(max).replace("\n", ""); if (live) done(text) },
        modifier.fillMaxWidth().heightIn(min = 48.dp).background(t.well, RoundedCornerShape(8.dp))
            .onFocusLost({ had }, { had = it }, finish).semantics { contentDescription = label },
        singleLine = true, textStyle = TextStyle(color = t.text, fontSize = 16.sp), cursorBrush = SolidColor(t.link),
        keyboardOptions = KeyboardOptions(imeAction = if (search != null) ImeAction.Search else ImeAction.Done, keyboardType = if (number) KeyboardType.Decimal else KeyboardType.Text, autoCorrectEnabled = false),
        keyboardActions = KeyboardActions(onDone = { focus.clearFocus() }, onSearch = { focus.clearFocus(); search?.invoke() }),
        decorationBox = { inner -> Box(Modifier.padding(horizontal = 14.dp, vertical = 12.dp), Alignment.CenterStart) { if (text.isEmpty()) T(hint, color = t.soft.copy(alpha = .7f)); inner() } })
}

private fun Modifier.onFocusLost(had: () -> Boolean, set: (Boolean) -> Unit, lost: () -> Unit) =
    this.then(Modifier.onFocusChanged { s -> val now = s.isFocused; if (had() && !now) lost(); set(now) })

/* ---------- konektor ---------- */

private val LEFT by lazy { PathParser().parsePathString("M16 12h14v11h8v18h-8v11H16A12 12 0 0 1 4 40V24a12 12 0 0 1 12-12z").toPath() }
private val RIGHT by lazy { PathParser().parsePathString("M34 12h14a12 12 0 0 1 12 12v16a12 12 0 0 1-12 12H34v-7h8V19h-8z").toPath() }

/** [apart] 0 = spojený, 1 = rozpojený. */
fun DrawScope.plug(left: Color, right: Color, apart: Float) {
    val k = size.minDimension / 64f
    scale(k, k, Offset.Zero) {
        translate(-3.2f * apart, 0f) { drawPath(LEFT, left) }
        translate(6.4f * apart, 0f) { drawPath(RIGHT, right) }
    }
}

@Composable
fun Plug(size: Dp, theme: Theme, modifier: Modifier = Modifier) = Canvas(modifier.size(size)) { plug(theme.read, theme.write, 0f) }

val SNAP = CubicBezierEasing(.3f, .9f, .4f, 1f)

@Composable
fun Gate(armed: Boolean, live: Boolean, modifier: Modifier = Modifier, toggle: () -> Unit) {
    val t = th
    val apart by animateFloatAsState(if (live) 0f else 1f, tween(220, easing = SNAP), label = "apart")
    val plate by animateColorAsState(if (live) t.plate else t.well, tween(200), label = "plate")
    val l by animateColorAsState(if (armed) t.read else Color(0xff85878d), tween(200), label = "l")
    val r by animateColorAsState(if (armed) t.write else Color(0xff85878d), tween(200), label = "r")
    Box(modifier.size(124.dp).clip(RoundedCornerShape(32.dp)).background(plate)
        .toggleable(armed, role = Role.Switch, onValueChange = { toggle() }).semantics { contentDescription = tr("Zdieľanie") }, Alignment.Center) {
        Canvas(Modifier.size(80.dp)) { plug(l, r, apart) }
    }
}

/* ---------- pozadie ---------- */

fun motion() = ValueAnimator.areAnimatorsEnabled()

/** 25 snímok za sekundu, len kým je na čo pozerať. Bez animácií v systéme je nehybné. */
@Composable
fun Backdrop(kind: String, live: Boolean, running: Boolean, center: () -> Offset) {
    val t = th
    var time by remember { mutableFloatStateOf(0f) }
    var glow by remember { mutableFloatStateOf(if (live) 1f else 0f) }
    val moving = running && kind != "none" && motion()
    LaunchedEffect(moving, live) {
        if (!moving) { glow = if (live) 1f else 0f; return@LaunchedEffect }
        var last = withFrameNanos { it }
        while (true) {
            delay(32)
            val now = withFrameNanos { it }
            val dt = min(.1f, (now - last) / 1e9f)
            last = now
            time += dt
            glow += ((if (live) 1f else 0f) - glow) * min(1f, dt * 2.5f)
        }
    }
    Canvas(Modifier.fillMaxSize()) {
        val c = center()
        when (kind) {
            "dots" -> dots(t, c, time, glow)
            "waves" -> waves(t, c, time, glow)
            "veil" -> veil(t, time, glow)
        }
    }
}

private fun DrawScope.dots(t: Theme, c: Offset, time: Float, glow: Float) {
    val d = density
    var i = 13f
    while (i * d < size.width) {
        var j = 13f
        while (j * d < size.height) {
            val far = hypot(i - c.x / d, j - c.y / d)
            val s = max(0f, sin(far / 46 - time * 1.1f))
            val v = s * s * s * max(0f, 1 - far / 760)
            val r = (1.1f + v * .9f) * d
            drawRect(if (v > .03f && glow > .05f) (if (i * d < c.x) t.read else t.write) else Color.White, Offset(i * d - r, j * d - r), Size(2 * r, 2 * r), alpha = .09f + v * (.1f + .45f * glow))
            j += 26
        }
        i += 26
    }
}

private fun DrawScope.waves(t: Theme, c: Offset, time: Float, glow: Float) {
    for (k in 0 until 9) {
        val r = (k + (time * .22f) % 1) * 92 + 62
        val f = max(0f, 1 - r / 860)
        val a = f * f * (.09f + .26f * glow)
        val at = Offset(c.x - r * density, c.y - r * density)
        val box = Size(2 * r * density, 2 * r * density)
        drawArc(if (glow > .05f) t.read else Color.White, 90f, 180f, false, at, box, alpha = a, style = Stroke(1.5f * density))
        drawArc(if (glow > .05f) t.write else Color.White, 270f, 180f, false, at, box, alpha = a, style = Stroke(1.5f * density))
    }
}

private fun DrawScope.veil(t: Theme, time: Float, glow: Float) {
    fun spot(c: Color, px: Float, py: Float, speed: Float, phase: Float) {
        val at = Offset(size.width * (px + .16f * sin(time * speed + phase)), size.height * (py + .2f * cos(time * speed * 1.3f + phase)))
        drawRect(Brush.radialGradient(listOf(c, c.copy(alpha = 0f)), at, size.maxDimension * .5f), alpha = .07f + .15f * glow)
    }
    spot(t.read, .25f, .3f, .17f, 0f); spot(t.write, .75f, .6f, .13f, 2f); spot(t.read, .6f, .1f, .11f, 4f)
}

/* ---------- značky ---------- */

/** Priečinok, súbor, šípka späť: jednoduché tvary v štýle konektora. */
@Composable
fun Glyph(kind: String, color: Color, modifier: Modifier = Modifier) = Canvas(modifier.size(24.dp)) {
    val u = size.width / 24
    val s = Stroke(2 * u, cap = StrokeCap.Round, join = StrokeJoin.Round)
    fun p(d: Path.() -> Unit) = Path().apply(d)
    when (kind) {
        "dir" -> drawPath(p { moveTo(3 * u, 6 * u); lineTo(9 * u, 6 * u); lineTo(11 * u, 8.5f * u); lineTo(21 * u, 8.5f * u); lineTo(21 * u, 19 * u); lineTo(3 * u, 19 * u); close() }, color)
        "file" -> drawPath(p { moveTo(6 * u, 3 * u); lineTo(14 * u, 3 * u); lineTo(18 * u, 7 * u); lineTo(18 * u, 21 * u); lineTo(6 * u, 21 * u); close() }, color, style = s)
        "back" -> drawPath(p { moveTo(15 * u, 5 * u); lineTo(8 * u, 12 * u); lineTo(15 * u, 19 * u) }, color, style = s)
        "lock" -> {
            drawRoundRect(color, Offset(4 * u, 11 * u), Size(16 * u, 10 * u), androidx.compose.ui.geometry.CornerRadius(2.5f * u), style = Stroke(2.4f * u))
            drawPath(p { moveTo(8 * u, 11 * u); lineTo(8 * u, 7 * u); cubicTo(8 * u, 1.7f * u, 16 * u, 1.7f * u, 16 * u, 7 * u); lineTo(16 * u, 11 * u) }, color, style = Stroke(2.4f * u))
        }
        "check" -> drawPath(p { moveTo(5 * u, 12.5f * u); lineTo(10 * u, 17.5f * u); lineTo(19 * u, 7 * u) }, color, style = s)
    }
}

fun size(b: Long): String = when {
    b < 1024 -> "$b B"
    b < 1L shl 20 -> unit(b / 1024.0, "kB")
    b < 1L shl 30 -> unit(b / 1048576.0, "MB")
    else -> unit(b / 1073741824.0, "GB")
}
private fun unit(v: Double, u: String) = String.format(LOC, if (v < 10) "%.1f" else "%.0f", v).removeSuffix(",0").removeSuffix(".0") + " " + u
fun eta(sec: Long) = if (sec < 60) "${maxOf(1, sec)} s" else if (sec < 5400) "${(sec + 30) / 60} min" else String.format(LOC, "%.1f h", sec / 3600.0)
fun base(p: String) = p.substringAfterLast('/')
fun percentOf(t: TransferView): Int = if (t.state == TState.DONE) 100 else if (t.bytes > 0) (t.bytesDone * 100 / t.bytes).toInt().coerceIn(0, 99) else 0
private fun partly(t: TransferView) = t.errors.isNotEmpty() && t.errors.all { it.first.isNotEmpty() }
/** Nič sa neposielalo, všetko už v cieli bolo. */
fun allThere(t: TransferView) = t.state == TState.DONE && t.errors.isEmpty() && t.files > 0 && t.skipped == t.files
fun result(t: TransferView) = when {
    t.state == TState.FAILED -> if (partly(t)) tr("Nič sa neprenieslo") else tr("Prenos sa prerušil")
    t.errors.isNotEmpty() -> tr("Časť sa nepreniesla")
    allThere(t) -> if (t.up) tr("Na druhom zariadení už je") else tr("V telefóne už je")
    else -> if (t.up) tr("Poslané") else tr("Stiahnuté")
}
/** Popis tlačidla na opakovanie. Null, ak zdroj zmizol a opakovať nie je čo. */
fun again(t: TransferView): String? = when {
    t.state == TState.DONE && t.errors.isEmpty() -> null
    t.up && t.files == 0 && t.errors.firstOrNull() == ("" to "notfound") -> null
    partly(t) || t.files == 0 -> tr("Skúsiť znova")
    else -> tr("Pokračovať")
}
const val APP = "Patrik's WiFi Share"
val LOC: java.util.Locale get() = java.util.Locale.forLanguageTag(when (lang) { "en" -> "en-GB"; "cs" -> "cs-CZ"; else -> "sk-SK" })
fun files(n: Int) = "$n " + when (lang) { "en" -> if (n == 1) "file" else "files"; "cs" -> if (n == 1) "soubor" else if (n in 2..4) "soubory" else "souborů"; else -> if (n == 1) "súbor" else if (n in 2..4) "súbory" else "súborov" }

fun why(code: String?): String = when (code) {
    "offline" -> tr("Zariadenie nie je dostupné")
    "mismatch" -> tr("Na tejto adrese je iné zariadenie než to prepojené. Spojenie je zrušené.")
    "unpaired" -> tr("Druhé zariadenie ťa už nemá medzi prepojenými. Zruš prepojenie a prepoj ich znova.")
    "denied" -> tr("Druhé zariadenie to nedovoľuje")
    "notfound" -> tr("Už tam nie je")
    "exists" -> tr("Súbor s týmto názvom tam už je")
    "badpath" -> tr("Tento názov sa tu nedá použiť")
    "busy" -> tr("Zariadenie je zaneprázdnené, skús to o chvíľu")
    "rejected" -> tr("Druhá strana to odmietla")
    "timeout" -> tr("Zariadenie neodpovedá")
    "closed" -> tr("Spojenie sa prerušilo")
    "nospace" -> tr("Nie je dosť miesta")
    "changed" -> tr("Súbor sa medzitým zmenil")
    "unsupported" -> tr("Druhé zariadenie to ešte nevie. Aktualizuj na ňom {0}.", APP)
    "badrequest" -> tr("Zariadenia si nerozumejú. Aktualizuj {0} na oboch.", APP)
    else -> tr("Čítanie alebo zápis zlyhal")
}
