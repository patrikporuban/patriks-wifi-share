package app.wifishare

import android.content.Intent
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.provider.Settings
import androidx.activity.ComponentActivity
import androidx.activity.SystemBarStyle
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.runtime.*

class MainActivity : ComponentActivity() {
    private var incoming by mutableStateOf<Incoming?>(null)

    override fun onCreate(state: Bundle?) {
        super.onCreate(state)
        enableEdgeToEdge(SystemBarStyle.dark(0), SystemBarStyle.dark(0))
        window.isNavigationBarContrastEnforced = false
        if (state == null) take(intent)
        setContent { Screen(Core.ui, incoming, { incoming = null }, asks()) }
    }

    override fun onNewIntent(intent: Intent) { super.onNewIntent(intent); take(intent) }
    override fun onStart() { super.onStart(); Core.setVisible(true) }
    override fun onStop() { Core.setVisible(false); super.onStop() }

    /** Prijíma len odkazy na súbory od iných appiek (content://), nikdy cesty, a obyčajný text. */
    private fun take(i: Intent) {
        @Suppress("DEPRECATION")
        val list = when (i.action) {
            Intent.ACTION_SEND -> listOfNotNull(i.getParcelableExtra(Intent.EXTRA_STREAM) as? Uri)
            Intent.ACTION_SEND_MULTIPLE -> i.getParcelableArrayListExtra<Uri>(Intent.EXTRA_STREAM).orEmpty()
            else -> return
        }
        val files = list.filter { it.scheme == "content" }
        val text = if (files.isEmpty() && i.action == Intent.ACTION_SEND) i.getCharSequenceExtra(Intent.EXTRA_TEXT)?.toString()?.ifBlank { null } else null
        incoming = Incoming(files, text)
    }

    /** Všetko, na čo treba systémové okno. */
    @Composable
    private fun asks(): Asks {
        var after by remember { mutableStateOf<(Boolean) -> Unit>({}) }
        var pickedFiles by remember { mutableStateOf<(List<Uri>) -> Unit>({}) }
        var pickedTree by remember { mutableStateOf<(Uri) -> Unit>({}) }
        val lan = rememberLauncherForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) {
            after(Core.canLan())
        }
        val place = rememberLauncherForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) { after(Core.canName()) }
        val camera = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { after(it) }
        val photos = rememberLauncherForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) { Core.act {}; after(true) }
        val files = rememberLauncherForActivityResult(ActivityResultContracts.OpenMultipleDocuments()) { if (it.isNotEmpty()) pickedFiles(it) }
        val tree = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocumentTree()) { if (it != null) pickedTree(it) }
        return remember {
            Asks(
                lan = { f -> after = f; lan.launch(Core.lanPermissions()) },
                location = { f -> after = f; place.launch(arrayOf(android.Manifest.permission.ACCESS_COARSE_LOCATION, android.Manifest.permission.ACCESS_FINE_LOCATION)) },
                camera = { f -> after = f; camera.launch(android.Manifest.permission.CAMERA) },
                photos = { videos, f -> after = { f() }; photos.launch(Media.permissions(videos)) },
                files = { f -> pickedFiles = f; try { files.launch(arrayOf("*/*")) } catch (_: RuntimeException) {} },
                tree = { f -> pickedTree = f; try { tree.launch(null) } catch (_: RuntimeException) {} },
                settings = { startActivity(Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.fromParts("package", packageName, null))) },
                canAsk = { Build.VERSION.SDK_INT < 37 || shouldShowRequestPermissionRationale(android.Manifest.permission.ACCESS_LOCAL_NETWORK) },
                canAskPhotos = { shouldShowRequestPermissionRationale(if (Build.VERSION.SDK_INT >= 33) android.Manifest.permission.READ_MEDIA_IMAGES else android.Manifest.permission.READ_EXTERNAL_STORAGE) },
                canAskCamera = { shouldShowRequestPermissionRationale(android.Manifest.permission.CAMERA) },
            )
        }
    }
}

/** Čo prišlo z inej appky. */
class Incoming(val files: List<Uri>, val text: String?)

class Asks(val lan: ((Boolean) -> Unit) -> Unit, val location: ((Boolean) -> Unit) -> Unit, val camera: ((Boolean) -> Unit) -> Unit, val photos: (Boolean, () -> Unit) -> Unit, val files: ((List<Uri>) -> Unit) -> Unit,
           val tree: ((Uri) -> Unit) -> Unit, val settings: () -> Unit, val canAsk: () -> Boolean, val canAskPhotos: () -> Boolean, val canAskCamera: () -> Boolean)
