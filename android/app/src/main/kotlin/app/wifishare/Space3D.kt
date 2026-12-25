package app.wifishare

import android.annotation.SuppressLint
import android.content.Context
import android.os.Handler
import android.os.Looper
import android.view.View
import android.view.ViewGroup
import android.webkit.JavascriptInterface
import android.webkit.RenderProcessGoneDetail
import android.webkit.WebResourceRequest
import android.webkit.WebResourceResponse
import android.webkit.WebView
import android.webkit.WebViewClient
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.toArgb
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.viewinterop.AndroidView
import app.wifishare.engine.Json
import app.wifishare.engine.PairStage
import java.io.ByteArrayInputStream
import java.util.UUID

/**
 * 3D pohľad. Scéna je rovnaká ako vo Windows (space.js), beží v zabudovanom WebView.
 * Stránka je celá z appky a k sieti ani k súborom sa nedostane. Späť hlási len to, na čo používateľ ťukol.
 * [tap] dostane gate, folder, device alebo broken a k tomu kľúč.
 */
@Composable
fun Space3D(ui: Ui, run: Boolean, modifier: Modifier, tap: (String, String) -> Unit) {
    val t = th
    val latest by rememberUpdatedState(tap)
    val ctx = LocalContext.current
    var ready by remember { mutableStateOf(false) }
    val web = remember { try { page(ctx, { ready = true }) { what, id -> latest(what, id) } } catch (_: RuntimeException) { null } }       // WebView môže v telefóne chýbať
    if (web == null) { LaunchedEffect(Unit) { latest("broken", "") }; return }
    val zoom = (LocalConfiguration.current.fontScale * 100).toInt()
    SideEffect { if (web.settings.textZoom != zoom) web.settings.textZoom = zoom }
    val state = remember(ui.status, ui.armed, ui.folders, ui.devices, ui.pairing, t, lang) { String(Json.bytes(scene(ui, t)), Charsets.UTF_8) }
    LaunchedEffect(ready, run) { if (ready) web.evaluateJavascript("run($run)", null) }
    LaunchedEffect(ready, state) { if (ready) web.evaluateJavascript("put($state)", null) }
    AndroidView({ web }, modifier, onRelease = { it.destroy() })
}

private fun scene(ui: Ui, t: Theme): Map<String, Any?> {
    fun hex(c: Color) = "#%06x".format(c.toArgb() and 0xffffff)
    val (mine, others) = ui.devices.partition { it.fp != null }
    val rows = mine.map { mapOf("key" to it.key, "name" to it.name, "online" to it.online, "fast" to true, "active" to it.active, "direction" to if (it.up) "up" else "down", "percent" to it.percent, "share" to it.share, "sub" to it.sub) }
    return mapOf(
        // v rovnakom poradí ako WORDS v space.html
        "words" to listOf(tr("Zdieľanie"), tr("Iba čítať"), tr("Čítať a nahrávať nové"), tr("Čítať, nahrávať aj mazať"), tr("Vypnutý"), tr("Priečinok sa nenašiel"),
            tr("Prepojiť"), tr("Prepojiť so zariadením {0}", "{0}"), tr("Prepája sa")),
        "status" to if (ui.status == Status.ON) "on" else "off", "enabled" to ui.armed, "reach" to true, "wide" to 1.3, "calm" to !motion(),
        "look" to mapOf("read" to hex(t.read), "write" to hex(t.write), "bg" to hex(t.bg), "part" to hex(t.part), "plate" to hex(t.plate), "link" to hex(t.link)),
        "shares" to ui.folders.map { mapOf("path" to it.id, "name" to it.name, "mode" to it.mode.id, "enabled" to it.on, "exists" to true) },
        "devices" to rows, "rows" to rows, "paired" to mine.map { mapOf("fp" to it.key, "kind" to it.kind) },
        "nearby" to others.map { mapOf("id" to it.key, "kind" to it.kind, "name" to it.name) },
        "pairing" to ui.pairing?.takeIf { it.stage != PairStage.FAILED }?.let { mapOf("state" to it.stage.name.lowercase(), "name" to it.name, "kind" to it.kind) },
    )
}

private class Phone(private val tap: (String, String) -> Unit) {
    private val main = Handler(Looper.getMainLooper())
    @JavascriptInterface fun tap(what: String, id: String) { main.post { tap.invoke(what, id) } }
}

@SuppressLint("SetJavaScriptEnabled")
private fun page(ctx: Context, loaded: () -> Unit, tap: (String, String) -> Unit): WebView {
    fun asset(name: String) = ctx.assets.open(name).use { String(it.readBytes(), Charsets.UTF_8) }
    val html = asset("space.html").replace("{{nonce}}", UUID.randomUUID().toString()).replace("{{space}}", asset("space.js"))
    return WebView(ctx).apply {
        layoutParams = ViewGroup.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT)       // inak WebView ráta výšku stránky ako nulovú
        setBackgroundColor(0)
        overScrollMode = View.OVER_SCROLL_NEVER
        isVerticalScrollBarEnabled = false
        isHorizontalScrollBarEnabled = false
        settings.apply {
            javaScriptEnabled = true
            blockNetworkLoads = true
            allowFileAccess = false
            allowContentAccess = false
            setGeolocationEnabled(false)
            setSupportZoom(false)
        }
        webViewClient = object : WebViewClient() {
            override fun shouldOverrideUrlLoading(v: WebView, r: WebResourceRequest) = true
            override fun shouldInterceptRequest(v: WebView, r: WebResourceRequest): WebResourceResponse? =
                if (r.url.scheme == "data" || r.url.scheme == "about") null else WebResourceResponse("text/plain", "utf-8", ByteArrayInputStream(ByteArray(0)))
            override fun onPageFinished(v: WebView, url: String) = loaded()
            override fun onRenderProcessGone(v: WebView, d: RenderProcessGoneDetail): Boolean { tap("broken", ""); return true }
        }
        addJavascriptInterface(Phone(tap), "Phone")
        loadDataWithBaseURL(null, html, "text/html", "utf-8", null)
    }
}
