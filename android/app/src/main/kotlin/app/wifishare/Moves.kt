package app.wifishare

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.semantics.ProgressBarRangeInfo
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.progressBarRangeInfo
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp

private const val VIA = "Rýchly režim, šifrovaný"

/** Prebiehajúce prenosy nad plochou. [room] je miesto po hlavný vypínač, ten nesmie zakryť ani otvorený zoznam. */
@Composable
fun Moves(list: List<Move>, open: Boolean, room: Dp, modifier: Modifier, toggle: () -> Unit, back: androidx.compose.ui.graphics.Color, history: () -> Unit) {
    val t = th
    val run = list.filter { it.run }
    val known = run.mapNotNull { it.percent }
    val percent = if (known.isNotEmpty()) known.average().toInt() else if (run.isEmpty()) 100 else null
    val rate = run.sumOf { it.rate }
    val one = list.singleOrNull()
    val title = when {
        one != null && !open -> one.title
        run.isEmpty() -> if (one != null) "Prenos skončil" else "Prenosy skončili"
        else -> "${run.size} " + if (run.size == 1) "prenos" else if (run.size < 5) "prenosy" else "prenosov"
    }
    BackHandler(open, toggle)
    Column(modifier.fillMaxWidth().heightIn(max = if (open) room else Dp.Unspecified).clip(RoundedCornerShape(16.dp)).background(back)) {
        Row(Modifier.fillMaxWidth().clickable(onClickLabel = if (open) "Zbaliť" else "Zobraziť prenosy", role = Role.Button, onClick = toggle)
            .semantics(true) { stateDescription = if (open) "Rozbalené" else "Zbalené" }.heightIn(min = 60.dp).padding(horizontal = 16.dp, vertical = 8.dp), verticalAlignment = Alignment.CenterVertically) {
            Ring(percent, if ((run.firstOrNull() ?: list[0]).write) t.write else t.read)
            Column(Modifier.padding(start = 14.dp)) {
                Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                    T(title, Modifier.weight(1f), bold = true, lines = 1)
                    if (rate > 0) T("${size(rate)}/s", bold = true, lines = 1) else if (percent != null && run.isNotEmpty()) T("$percent %", bold = true, lines = 1)
                }
                Via(VIA)
            }
        }
        if (open) Column(Modifier.weight(1f, fill = false).verticalScroll(rememberScrollState()).padding(start = 16.dp, end = 16.dp, bottom = 6.dp)) { list.forEach { key(it.key) { MoveRow(it, history) } } }
    }
}

@Composable
private fun Via(text: String, modifier: Modifier = Modifier) = Row(modifier, verticalAlignment = Alignment.CenterVertically) {
    Glyph("lock", th.soft, Modifier.size(14.dp))
    T(text, Modifier.padding(start = 6.dp), size = 14, color = th.soft, lines = 2)
}

@Composable
private fun Ring(percent: Int?, color: androidx.compose.ui.graphics.Color) {
    val back = th.wire
    Canvas(Modifier.size(28.dp).semantics { if (percent != null) progressBarRangeInfo = ProgressBarRangeInfo(percent / 100f, 0f..1f) }) {
        val s = Stroke(4 * density, cap = StrokeCap.Butt)
        val r = size.minDimension / 2 - 2 * density
        drawCircle(back, r, style = s)
        if (percent != null && percent > 0) drawArc(color, -90f, 3.6f * percent, false, center - androidx.compose.ui.geometry.Offset(r, r), androidx.compose.ui.geometry.Size(2 * r, 2 * r), style = s)
    }
}

@Composable
private fun MoveRow(m: Move, history: () -> Unit) {
    val t = th
    Column(Modifier.fillMaxWidth().padding(top = 8.dp)) {
        Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            T(m.title, Modifier.weight(1f), bold = true, lines = 1)
            if (m.run && m.percent != null) T("${m.percent} %", lines = 1)
        }
        if (m.run && m.percent != null) Bar(m.percent, if (m.write) t.write else t.read, m.title)
        T(m.who + if (m.left > 0) ", ešte ${eta(m.left)}" else "", size = 14, color = t.soft, lines = 2)
        Row(Modifier.fillMaxWidth().heightIn(min = if (m.id != null) 48.dp else 28.dp), verticalAlignment = Alignment.CenterVertically) {
            Via(VIA + if (m.rate > 0) ", ${size(m.rate)}/s" else "", Modifier.weight(1f))
            if (m.id != null) { if (m.run) Link("Zastaviť") { Core.act { it.cancel(m.id) } } else Link("Zobraziť", onClick = history) }
        }
    }
}

@Composable
fun Bar(percent: Int, color: androidx.compose.ui.graphics.Color, label: String) {
    Box(Modifier.padding(vertical = 8.dp).fillMaxWidth().height(5.dp).background(th.wire, RoundedCornerShape(3.dp))
        .semantics { contentDescription = label; progressBarRangeInfo = ProgressBarRangeInfo(percent / 100f, 0f..1f) }) {
        Box(Modifier.fillMaxWidth(percent / 100f).height(5.dp).background(color, RoundedCornerShape(3.dp)))
    }
}