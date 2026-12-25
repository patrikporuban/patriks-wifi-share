package app.wifishare

import android.Manifest
import android.content.Context
import android.content.pm.PackageManager
import android.util.Size
import androidx.camera.compose.CameraXViewfinder
import androidx.camera.core.CameraSelector
import androidx.camera.core.ImageAnalysis
import androidx.camera.core.ImageProxy
import androidx.camera.core.Preview
import androidx.camera.core.SurfaceRequest
import androidx.camera.core.resolutionselector.ResolutionSelector
import androidx.camera.core.resolutionselector.ResolutionStrategy
import androidx.camera.lifecycle.ProcessCameraProvider
import androidx.camera.lifecycle.awaitInstance
import androidx.camera.viewfinder.core.ImplementationMode
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.hapticfeedback.HapticFeedbackType
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalHapticFeedback
import androidx.compose.ui.platform.LocalView
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.compose.LocalLifecycleOwner
import com.google.zxing.BinaryBitmap
import com.google.zxing.DecodeHintType
import com.google.zxing.LuminanceSource
import com.google.zxing.PlanarYUVLuminanceSource
import com.google.zxing.ReaderException
import com.google.zxing.common.HybridBinarizer
import com.google.zxing.qrcode.QRCodeReader
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.delay
import java.util.concurrent.Executors

fun hasCamera(c: Context) = c.packageManager.hasSystemFeature(PackageManager.FEATURE_CAMERA_ANY)
private fun mayCamera(c: Context) = c.checkSelfPermission(Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED

/** Prepojenie kódom QR. Kamera beží, len kým je toto otvorené, a obraz sa nikam neukladá. */
@Composable
fun ScanPanel(asks: Asks, close: () -> Unit, address: () -> Unit) {
    val t = th
    val ctx = LocalContext.current
    val haptic = LocalHapticFeedback.current
    var allowed by remember { mutableStateOf(mayCamera(ctx)) }
    var refused by remember { mutableStateOf(false) }
    var broken by remember { mutableStateOf(false) }
    var done by remember { mutableStateOf(false) }
    var strange by remember { mutableIntStateOf(0) }
    val ask = { asks.camera { ok -> allowed = ok; refused = !ok } }
    LaunchedEffect(Unit) { if (!allowed) ask() }
    // Povolenie sa dá zapnúť aj v nastaveniach systému.
    val owner = LocalLifecycleOwner.current
    DisposableEffect(owner) {
        val o = LifecycleEventObserver { _, e -> if (e == Lifecycle.Event.ON_RESUME) allowed = mayCamera(ctx) }
        owner.lifecycle.addObserver(o)
        onDispose { owner.lifecycle.removeObserver(o) }
    }
    LaunchedEffect(strange) { if (strange > 0) { delay(3000); strange = 0 } }

    fun read(text: String) {
        if (done) return
        if (!ourCode(text)) { if (strange == 0) strange = 1; return }
        done = true
        haptic.performHapticFeedback(HapticFeedbackType.Confirm)
        Core.pairQr(text)
        close()
    }

    @Composable fun words() {
        T(if (strange > 0) tr("Toto nie je kód z tejto appky") else tr("Zobraz kód v appke {0} na druhom zariadení a namier naň telefón.", APP), Modifier.semantics { liveRegion = LiveRegionMode.Polite },
            color = if (strange > 0) t.bad else t.soft)
        Link(tr("Zadať adresu ručne"), Modifier.offset(x = (-6).dp), onClick = address)
    }
    Column(Modifier.fillMaxSize()) {
        Head(tr("Naskenovať QR kód"), close)
        when {
            broken || !allowed -> Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(horizontal = 20.dp)) {
                T(if (broken) tr("Kamera sa nedá spustiť. Možno ju práve používa iná appka.") else if (refused) tr("Bez povolenia na kameru sa kód nedá naskenovať. Zariadenia môžeš prepojiť aj zadaním adresy.")
                    else tr("Android sa opýta na kameru. Appka ňou len prečíta kód, obraz nikam neukladá ani neposiela."), color = t.soft)
                FlowRow(Modifier.padding(top = 16.dp), Arrangement.spacedBy(8.dp), Arrangement.spacedBy(8.dp)) {
                    if (broken) Btn(tr("Skúsiť znova"), go = true) { broken = false }
                    else if (refused && !asks.canAskCamera()) Btn(tr("Otvoriť nastavenia"), go = true) { asks.settings() }
                    else Btn(tr("Povoliť kameru"), go = true) { ask() }
                    Btn(tr("Zadať adresu ručne"), onClick = address)
                }
            }
            else -> BoxWithConstraints(Modifier.fillMaxSize().padding(start = 20.dp, end = 20.dp, bottom = 12.dp)) {
                val tall = maxHeight
                val view = Modifier.clip(RoundedCornerShape(24.dp)).background(t.well).clearAndSetSemantics { contentDescription = tr("Obraz z kamery") }
                if (maxWidth > maxHeight) Row(Modifier.fillMaxSize(), Arrangement.spacedBy(20.dp), Alignment.CenterVertically) {
                    Camera(view.weight(1f).fillMaxHeight(), ::read) { broken = true }
                    Column(Modifier.width(240.dp).verticalScroll(rememberScrollState())) { words() }
                } else Column(Modifier.fillMaxSize(), Arrangement.spacedBy(12.dp)) {
                    Camera(view.weight(1f).fillMaxWidth(), ::read) { broken = true }
                    Column(Modifier.fillMaxWidth().heightIn(max = tall * .45f).verticalScroll(rememberScrollState())) { words() }
                }
            }
        }
    }
}

@Composable
private fun Camera(modifier: Modifier, read: (String) -> Unit, broken: () -> Unit) {
    val ctx = LocalContext.current
    val owner = LocalLifecycleOwner.current
    val view = LocalView.current
    val latest by rememberUpdatedState(read)
    var request by remember { mutableStateOf<SurfaceRequest?>(null) }
    val preview = remember { Preview.Builder().build() }
    // Aktivita sa pri otočení neobnovuje, natočenie treba obrazu povedať.
    val turned = LocalConfiguration.current
    LaunchedEffect(turned) { view.display?.let { preview.targetRotation = it.rotation } }
    LaunchedEffect(owner) {
        val worker = Executors.newSingleThreadExecutor()
        val eyes = ImageAnalysis.Builder().setBackpressureStrategy(ImageAnalysis.STRATEGY_KEEP_ONLY_LATEST)
            .setResolutionSelector(ResolutionSelector.Builder().setResolutionStrategy(ResolutionStrategy(Size(1280, 720), ResolutionStrategy.FALLBACK_RULE_CLOSEST_HIGHER_THEN_LOWER)).build()).build()
        var cameras: ProcessCameraProvider? = null
        try {
            cameras = ProcessCameraProvider.awaitInstance(ctx.applicationContext)
            preview.setSurfaceProvider { request = it }
            val qr = QrReader()
            eyes.setAnalyzer(worker) { f -> f.use(qr::read)?.let { s -> view.post { latest(s) } } }
            cameras.bindToLifecycle(owner, if (cameras.hasCamera(CameraSelector.DEFAULT_BACK_CAMERA)) CameraSelector.DEFAULT_BACK_CAMERA else CameraSelector.DEFAULT_FRONT_CAMERA, preview, eyes)
            awaitCancellation()
        } catch (e: CancellationException) { throw e } catch (_: Exception) { broken() }
        finally {
            eyes.clearAnalyzer()
            cameras?.unbind(preview, eyes)
            worker.shutdown()
        }
    }
    Box(modifier) { request?.let { CameraXViewfinder(it, Modifier.fillMaxSize(), implementationMode = ImplementationMode.EMBEDDED) } }
}

/** Číta len QR, priamo z jasu obrazu. Jedna pamäť na snímku sa používa dookola. */
private class QrReader {
    private val reader = QRCodeReader()
    private val hints = mapOf(DecodeHintType.TRY_HARDER to true)
    private var data = ByteArray(0)
    private var odd = false

    fun read(f: ImageProxy): String? {
        val p = f.planes[0]
        val n = p.buffer.remaining()
        if (data.size != n) data = ByteArray(n)
        p.buffer.get(data)
        val s = PlanarYUVLuminanceSource(data, p.rowStride, f.height, 0, 0, f.width, f.height, false)
        odd = !odd
        return find(s) ?: if (odd) find(s.invert()) else null           // svetlý kód na tmavom pozadí
    }

    private fun find(s: LuminanceSource): String? =
        try { reader.decode(BinaryBitmap(HybridBinarizer(s)), hints).text } catch (_: ReaderException) { null } catch (_: RuntimeException) { null } finally { reader.reset() }
}