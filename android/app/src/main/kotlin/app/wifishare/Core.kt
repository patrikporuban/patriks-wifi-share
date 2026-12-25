package app.wifishare

import android.Manifest
import android.app.Application
import android.content.ClipData
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.media.MediaScannerConnection
import android.net.Network
import android.net.Uri
import android.net.wifi.WifiManager
import android.os.Build
import android.os.Environment
import android.os.PowerManager
import android.provider.DocumentsContract
import android.provider.OpenableColumns
import android.provider.Settings
import android.util.AtomicFile
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import app.wifishare.engine.*
import java.io.File
import java.io.FileInputStream
import java.io.IOException
import java.net.Socket
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit

class App : Application() {
    override fun onCreate() { super.onCreate(); Core.init(this) }
    override fun onTrimMemory(level: Int) { super.onTrimMemory(level); if (level >= TRIM_MEMORY_BACKGROUND) Thumbs.clear() }
}

enum class Status { OFF, STARTING, ON, OFFLINE, NEW, DENIED, ERROR }

/** [tree] null = prijímací priečinok Download/WiFi Share s priamym prístupom. */
data class Folder(val id: String, val name: String, val mode: Mode, val on: Boolean, val tree: String?)
data class Device(val key: String, val fp: String?, val name: String, val kind: String, val online: Boolean, val sub: String,
                  val share: String?, val active: Boolean, val up: Boolean, val percent: Int?, val addr: String?, val port: Int)
/** Riadok prehľadu prenosov. Bez [id] ide o to, čo si druhé zariadenie robí samo. */
data class Move(val key: String, val id: String?, val run: Boolean, val write: Boolean, val title: String, val who: String, val percent: Int?, val rate: Long, val left: Long)
data class Log(val time: Long, val kind: String, val text: String)
/** Prijatý text. Žije len v pamäti, nikam sa nezapisuje. */
class Note(val id: Long, val who: String, val text: String) { val links = links(text) }

data class Ui(
    val status: Status = Status.STARTING, val armed: Boolean = false, val wifi: Boolean = false, val netName: String? = null, val address: String? = null,
    val folders: List<Folder> = emptyList(), val devices: List<Device> = emptyList(), val pairing: PairView? = null,
    val transfers: List<TransferView> = emptyList(), val log: List<Log> = emptyList(), val name: String = "", val look: Look = Look(),
    val moves: List<Move> = emptyList(), val shareLook: Boolean = true, val find: Boolean = true, val byName: Boolean = false, val networks: Map<String, Boolean> = emptyMap(), val view3d: Boolean = false,
    /** Prepája sa kódom QR. */
    val byCode: Boolean = false,
    /** Upozorňovanie na novú verziu a jej číslo, ak vyšla. */
    val news: Boolean = true, val newer: String? = null,
    val backup: BackupView = BackupView(),
)

/** Stav appky. Všetko mení jedno vlákno [work], obrazovka číta hotovú snímku [ui]. */
object Core {
    private lateinit var app: Context
    lateinit var node: Node; private set
    var ui by mutableStateOf(Ui()); private set
    private val work = Executors.newSingleThreadScheduledExecutor { r -> Thread(r, "core").apply { isDaemon = true } }

    private val folders = ArrayList<Folder>()
    private val networks = LinkedHashMap<String, Boolean>()
    private var byName = false
    /** Ohlasovanie a hľadanie cez mDNS. Nastavenie len tohto telefónu. */
    private var find = true
    private var view3d = false
    private var byCode = false
    private var news = true
    private var newsAt = 0L
    private var newest: String? = null
    private var newsRuns = false
    private var newsLook = 0L
    private var installed: String? = null
    /** Len ak ho používateľ sám zmenil. */
    private var ownName: String? = null
    private var paired: List<Paired> = emptyList()
    private val log = ArrayDeque<Log>()
    private lateinit var times: Times
    private lateinit var watch: WifiWatch
    private lateinit var discovery: Discovery

    private var visible = false
    /** Záloha hľadá počítač, ktorý zmenil adresu. */
    private var seeking = false
    private var armed = false
    @Volatile private var wifis: List<Wifi> = emptyList()
    /** Sieť potvrdená používateľom. Platí len dovtedy, kým sa telefón neodpojí. */
    private var confirmed: Network? = null
    @Volatile private var serving: Wifi? = null
    private var asked: Network? = null
    private var status = Status.STARTING
    private var offlineSince = 0L
    private val ended = HashMap<String, Long>()
    private var ran = emptySet<String>()
    /** Zariadenie a jeho naposledy dokončený prenos. */
    private val last = HashMap<String, String>()
    private val fresh = java.util.concurrent.ConcurrentLinkedQueue<String>()
    /** Krátka správa pre obrazovku, tá ju po ukázaní zmaže. */
    var notice by mutableStateOf<String?>(null)
    /** Prijaté texty, najstarší prvý. */
    var notes by mutableStateOf<List<Note>>(emptyList()); private set
    private var noteId = 0L
    private val seen = HashMap<String, Pair<Move, Long>>()
    private var wake: PowerManager.WakeLock? = null
    private var fast: WifiManager.WifiLock? = null

    fun init(ctx: Context) {
        app = ctx
        work.execute {
            ctx.cacheDir.listFiles { f -> f.name.startsWith("send") }?.forEach { it.delete() }       // odložené kópie po ukončenej appke
            times = Times(File(ctx.noBackupFilesDir, "times"))
            val saved = load()
            val (identity, fresh) = Keys.load(ctx)
            if (fresh) paired = emptyList()
            node = Node(identity, object : Store {
                override fun load() = paired
                override fun save(list: List<Paired>) { work.execute { paired = list; save(); refresh() } }
            }, saved.text("ownName")?.also { ownName = it } ?: deviceName(), "android", socket = ::wifiSocket,
                thumbs = { fs, path, max -> Pictures.make(ctx, inboxDir, fs, path, max) },
                lan = { (serving ?: wifis.firstOrNull())?.let { it.ip to it.prefix } }) { e -> work.execute { on(e) } }
            node.look = Look.parse(saved.child("look"), Look(), Long.MAX_VALUE / 2) ?: Look()
            node.shareLook = saved.bool("shareLook") != false
            installed = try { ctx.packageManager.getPackageInfo(ctx.packageName, 0).versionName } catch (_: PackageManager.NameNotFoundException) { null }
            discovery = Discovery(ctx, work) { node.nearby = it; refresh() }
            watch = WifiWatch(ctx) { list -> work.execute {
                val other = list.any { n -> wifis.none { it.network == n.network } }
                wifis = list
                apply()
                if (other) Backups.arrived()
            } }
            status = Status.OFF
            watch.start(byName && canName())
            save()
            Backups.ready()
            refresh()
        }
        work.scheduleWithFixedDelay({ try { tick() } catch (_: RuntimeException) {} }, 1000, 500, TimeUnit.MILLISECONDS)
    }

    /** Meno telefónu v systéme často obsahuje meno majiteľa a do siete nepatrí. Predvolený je názov modelu. */
    private fun deviceName(): String {
        val market = try { Settings.Global.getString(app.contentResolver, "default_device_name") } catch (_: SecurityException) { null }
        val maker = Build.MANUFACTURER.replaceFirstChar { it.uppercase() }
        return Paths.cleanName(market?.ifBlank { null } ?: if (Build.MODEL.startsWith(maker, true)) Build.MODEL else "$maker ${Build.MODEL}")
    }

    /** Aj odchádzajúce spojenia idú len cez Wi-Fi, nikdy cez mobilné dáta. */
    private fun wifiSocket(): Socket {
        val net = (serving ?: wifis.firstOrNull())?.network ?: throw IOException("no wifi")
        return Socket().also { net.bindSocket(it) }
    }

    /* ---------- povolenia ---------- */

    private fun has(p: String) = app.checkSelfPermission(p) == PackageManager.PERMISSION_GRANTED
    fun canLan() = (Build.VERSION.SDK_INT < 37 || has(Manifest.permission.ACCESS_LOCAL_NETWORK)) && (Build.VERSION.SDK_INT > 29 || has(Manifest.permission.WRITE_EXTERNAL_STORAGE))
    fun canNotify() = Build.VERSION.SDK_INT < 33 || has(Manifest.permission.POST_NOTIFICATIONS)
    fun canName() = has(Manifest.permission.ACCESS_FINE_LOCATION)
    fun lanPermissions(): Array<String> = listOfNotNull(
        Manifest.permission.ACCESS_LOCAL_NETWORK.takeIf { Build.VERSION.SDK_INT >= 37 },
        Manifest.permission.WRITE_EXTERNAL_STORAGE.takeIf { Build.VERSION.SDK_INT <= 29 },
        Manifest.permission.POST_NOTIFICATIONS.takeIf { Build.VERSION.SDK_INT >= 33 },
    ).toTypedArray()

    /* ---------- uložené nastavenia ---------- */

    private val file get() = AtomicFile(File(app.noBackupFilesDir, "state.json"))

    private fun load(): Obj {
        val o = try { Json.obj(file.readFully()) } catch (_: Exception) { emptyMap() }
        o.objects("folders")?.forEach { f ->
            folders.add(Folder(f.text("id") ?: return@forEach, f.text("name") ?: return@forEach, Mode.of(f.text("mode")) ?: Mode.READ, f.bool("on") == true, f.text("tree")))
        }
        lang = o.text("lang")?.takeIf { it in LANGS } ?: DEFAULT_LANG
        val inbox = folders.indexOfFirst { it.tree == null }
        if (inbox < 0) folders.add(0, Folder("inbox", tr(INBOX), Mode.UPLOAD, true, null))
        else if ("lang" !in o && folders[inbox].name == INBOX) folders[inbox] = folders[inbox].copy(name = freeName(tr(INBOX), folders[inbox].id))      // z verzie bez jazykov
        o.child("networks")?.forEach { (k, v) -> if (v is Boolean) networks[k] = v }
        byName = o.bool("byName") == true
        find = o.bool("find") != false
        view3d = o.bool("view3d") == true
        news = o.bool("news") != false
        newsAt = o.long("newsAt") ?: 0
        newest = o.text("newest")
        Backups.load(app, o.child("backup"))
        paired = o.objects("paired")?.mapNotNull { p ->
            Paired(p.text("fp") ?: return@mapNotNull null, p.text("cert") ?: "", p.text("name") ?: "", p.text("kind") ?: "", p.long("paired_at") ?: 0, p.text("addr"), p.long("port")?.toInt() ?: 0)
        } ?: emptyList()
        return o
    }

    private fun save() {
        val f = file
        val out = f.startWrite()
        try {
            out.write(Json.bytes(mapOf(
                "ownName" to ownName, "look" to node.look.json(), "shareLook" to node.shareLook, "byName" to byName, "find" to find, "view3d" to view3d, "lang" to lang, "news" to news, "newsAt" to newsAt, "newest" to newest, "backup" to Backups.set.json(), "networks" to networks.toMap(),
                "folders" to folders.map { mapOf("id" to it.id, "name" to it.name, "mode" to it.mode.id, "on" to it.on, "tree" to it.tree) },
                "paired" to paired.map { mapOf("fp" to it.fp, "cert" to it.cert, "name" to it.name, "kind" to it.kind, "paired_at" to it.pairedAt, "addr" to it.addr, "port" to it.port) },
            )))
            f.finishWrite(out)
        } catch (e: IOException) { f.failWrite(out) }
    }

    /* ---------- zdieľanie ---------- */

    val inboxDir: File @Suppress("DEPRECATION") get() = File(Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DOWNLOADS), "WiFi Share")
    private fun inbox() = FileFs(inboxDir.apply { mkdirs() }, "\"*/:<>?\\|") { fresh.add(it.path) }
    fun fs(f: Folder): Fs = if (f.tree == null) inbox() else SafFs(app, Uri.parse(f.tree), times)
    private fun shares() = folders.filter { it.on }.map { Share(it.id, it.name, it.mode, fs(it)) }

    /** Zapnutý vypínač ešte neznamená zdieľanie: rozhoduje, či je táto sieť potvrdená. */
    private fun apply() {
        val before = status
        if (wifis.isEmpty()) node.offline()
        if (wifis.none { it.network == confirmed }) confirmed = null
        val net = wifis.firstOrNull { it.network == confirmed } ?: wifis.firstOrNull { it.name != null && networks[it.name] == true } ?: wifis.firstOrNull()
        val allowed = net != null && (net.network == confirmed || byName && net.name != null && networks[net.name] == true)
        val now = when {
            !armed -> Status.OFF
            net == null -> Status.OFFLINE
            allowed -> Status.ON
            byName && net.name != null && networks[net.name] == false -> Status.DENIED
            else -> Status.NEW
        }
        if (now == Status.ON) {
            if (serving?.let { it.network == net!!.network && it.ip == net.ip } != true || node.port == null) serve(net!!) else { serving = net; status = Status.ON }
        } else {
            unserve()
            status = now
        }
        if (now == Status.OFFLINE) { if (offlineSince == 0L) offlineSince = System.currentTimeMillis() } else offlineSince = 0
        if (now == Status.NEW) { if (asked != net!!.network) { asked = net.network; if (!visible) ShareService.askNetwork(app, net.name, net.network.networkHandle); sound("network") } }
        else { ShareService.cancelAsk(app); if (now != Status.OFFLINE) asked = null }
        if (before != status) { if (status == Status.ON) sound("connect") else if (before == Status.ON) sound("disconnect") }
        browse()
        refresh()
    }

    private fun serve(net: Wifi) {
        unserve()
        try {
            node.start(net.ip, net.prefix, 2122, shares())
            serving = net
            announce()
            status = Status.ON
        } catch (_: IOException) { status = Status.ERROR }
    }

    private fun unserve() {
        if (serving == null && node.port == null) return
        serving = null
        discovery.withdraw()
        node.stop()
    }

    private fun announce() {
        val net = serving
        val port = node.port
        if (find && net != null && port != null) discovery.publish(net, node.name, node.fp.take(16), port) else discovery.withdraw()
    }

    fun setView3d(on: Boolean) = run { view3d = on; save(); refresh() }
    /** Priečinok na prijaté sa premenuje len vtedy, keď má ešte pôvodný názov. */
    fun changeLang(to: String) = run {
        val i = folders.indexOfFirst { it.tree == null }; val before = tr(INBOX)
        lang = to
        if (i >= 0 && folders[i].name == before) folders[i] = folders[i].copy(name = freeName(tr(INBOX), folders[i].id))
        save(); ShareService.renamed(app); apply(); refresh()
    }
    fun setFind(on: Boolean) = run { find = on; save(); announce(); browse(); refresh() }

    private fun browse() {
        val net = (serving ?: wifis.firstOrNull())?.takeIf { find && (visible || seeking) && canLan() }
        if (net != null) discovery.browse(net) else discovery.quiet()
    }

    /* ---------- pre zálohu fotiek ---------- */

    internal val onScreen get() = visible
    internal val hasWifi get() = wifis.isNotEmpty()
    internal fun store() { save(); refresh() }
    internal fun tell(kind: String, text: String) = note(kind, text)
    internal fun post(f: () -> Unit) = run { f(); refresh() }
    /** Krátke hľadanie na pozadí, telefón sa ním neohlasuje. False = hľadanie je vypnuté v nastaveniach. */
    internal fun seek(on: Boolean): Boolean { if (on && !find) return false; run { if (seeking != on) { seeking = on; browse() } }; return true }

    /** Volá sa z viditeľnej obrazovky, preto smie spustiť službu v popredí. */
    fun setArmed(on: Boolean) = run {
        armed = on
        if (on) { asked = wifis.firstOrNull()?.network; ShareService.start(app) } else confirmed = null
        apply()
    }

    fun allowHere(yes: Boolean, handle: Long? = null) = run {
        val net = wifis.firstOrNull { handle == null || it.network.networkHandle == handle } ?: return@run
        if (yes) {
            confirmed = net.network
            if (byName && net.name != null) { networks[net.name] = true; save() }
        } else if (byName && net.name != null) { networks[net.name] = false; confirmed = null; save() } else armed = false
        apply()
    }

    fun setNetwork(name: String, allow: Boolean?) = run {
        if (allow == null) networks.remove(name) else networks[name] = allow
        if (allow != true && wifis.any { it.name == name && it.network == confirmed }) confirmed = null
        save(); apply()
    }

    fun setByName(on: Boolean) = run {
        byName = on
        if (!on) networks.clear()
        save()
        watch.start(on && canName())
    }

    fun setVisible(v: Boolean) = run { visible = v; if (v) ShareService.cancelNote(app); if (status != Status.STARTING) apply(); if (v) Backups.visible() }

    /* ---------- priečinky a vzhľad ---------- */

    private fun foldersChanged() { save(); node.setShares(shares()); refresh() }

    fun addFolder(uri: Uri) = run {
        try { app.contentResolver.takePersistableUriPermission(uri, Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_GRANT_WRITE_URI_PERMISSION) }
        catch (_: SecurityException) { app.contentResolver.takePersistableUriPermission(uri, Intent.FLAG_GRANT_READ_URI_PERMISSION) }
        if (folders.any { it.tree == uri.toString() }) return@run
        val shown = try { SafFs(app, uri, times).stat(emptyList())?.name } catch (_: Exception) { null }
        folders.add(Folder("f" + System.currentTimeMillis(), freeName(shown ?: tr("Priečinok"), null), Mode.READ, true, uri.toString()))
        foldersChanged()
    }

    private fun freeName(wanted: String, id: String?): String {
        val base = Paths.cleanName(wanted.map { if (it in "\\/:*?\"<>|") ' ' else it }.joinToString("")).trimEnd('.', ' ').ifEmpty { tr("Priečinok") }
        var name = base
        var n = 2
        while (folders.any { it.id != id && it.name.equals(name, true) } || !Paths.okPart(name, true)) name = "$base ${n++}"
        return name
    }

    fun changeFolder(id: String, name: String? = null, mode: Mode? = null, on: Boolean? = null) = run {
        val i = folders.indexOfFirst { it.id == id }
        if (i < 0) return@run
        val f = folders[i]
        folders[i] = f.copy(name = if (name != null) freeName(name, id) else f.name, mode = mode ?: f.mode, on = on ?: f.on)
        foldersChanged()
    }

    fun removeFolder(id: String) = run {
        val f = folders.firstOrNull { it.id == id && it.tree != null } ?: return@run
        folders.remove(f)
        try { app.contentResolver.releasePersistableUriPermission(Uri.parse(f.tree), Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_GRANT_WRITE_URI_PERMISSION) } catch (_: SecurityException) {}
        foldersChanged()
    }

    fun setName(name: String) = run {
        ownName = name
        node.name = name
        save()
        announce()
        refresh()
    }

    fun changeLook(f: (Look) -> Look) = run { node.changeLook(f(node.look)); save(); refresh() }
    fun setShareLook(on: Boolean) = run { node.shareLook = on; save(); refresh() }

    /* ---------- zariadenia a prenosy ---------- */

    fun pair(addr: String, port: Int) = run { byCode = false; node.pair(addr, port) }
    /** Text kódu sa nikam nezapisuje, je v ňom tajomstvo. */
    fun pairQr(text: String) = run { byCode = true; node.pairQr(text); refresh() }

    /** Pošle text a počká na potvrdenie. Čo druhé zariadenie vie, je známe až po pozdrave. */
    fun sendText(fp: String, text: String) {
        if ("note" !in node.can(fp)) node.list(fp, "")
        node.note(fp, text)
    }
    fun closeNotes(all: Boolean) = run { notes = if (all) emptyList() else notes.drop(1) }

    fun setNews(on: Boolean) = run { news = on; save(); refresh() }

    /** Najviac raz za deň, aj keď sa to nepodarí, a len keď sa používateľ na appku pozerá. */
    private fun askNews() {
        val now = System.currentTimeMillis()
        if (!news || !visible || newsRuns || now - newsLook in 0 until 60_000 || !due(now, newsAt)) return
        newsLook = now
        val net = News.network(app) ?: return
        newsRuns = true
        newsAt = now
        save()
        Thread({
            val tag = News.latest(net)
            work.execute { newsRuns = false; if (tag != null) { newest = newer(tag, "0.0.0"); save() }; refresh() }
        }, "news").apply { isDaemon = true }.start()
    }

    fun download(fp: String, paths: List<String>) = run {
        ShareService.start(app)
        node.download(fp, paths, inbox())
        refresh()
    }

    /** Súbory z výberu alebo z inej appky. Služba dostane povolenie na čítanie, aby prežilo zatvorenie obrazovky. */
    fun upload(fp: String, dir: String, uris: List<Uri>, tree: Uri? = null) = run {
        if (tree == null && uris.size <= 500) ShareService.start(app, uris) else ShareService.start(app)
        val now = System.currentTimeMillis() / 1000              // rovnaký čas aj pri pokračovaní, inak by sa začínalo odznova
        node.upload(fp, dir) {
            if (tree != null) {
                val fs = SafFs(app, tree, times)
                val e = fs.stat(emptyList()) ?: throw FastError("notfound")
                fun walk(at: List<String>, rel: String): List<Source> = fs.list(at, false).flatMap { c ->
                    val s = FsSource(fs, at + c.name, "$rel/${c.name}", c)
                    if (c.dir) listOf(s) + walk(at + c.name, "$rel/${c.name}") else listOf(s)
                }
                listOf(FsSource(fs, emptyList(), e.name, e)) + walk(emptyList(), e.name)
            } else names(uris.map { UriSource(app, it, now) })
        }
        refresh()
    }

    /** Dva súbory rovnakého mena z rôznych miest by sa v cieli prepísali. */
    private fun names(list: List<UriSource>): List<Source> {
        val used = HashSet<String>()
        for (s in list) {
            val dot = s.path.lastIndexOf('.').let { if (it <= 0) s.path.length else it }
            var n = 2
            var name = s.path
            while (!used.add(name.lowercase())) name = s.path.take(dot) + " (${n++})" + s.path.drop(dot)
            s.path = name
        }
        return list
    }

    fun retry(id: String) = run { ShareService.start(app); node.retry(id); refresh() }
    fun act(f: (Node) -> Unit) = run { f(node); refresh() }

    private fun run(f: () -> Unit) { work.execute { try { f() } catch (_: SecurityException) {} } }

    /* ---------- udalosti a snímka ---------- */

    private fun sound(name: String) { if (node.look.sounds) Sound.play(name) }

    private fun note(kind: String, text: String) {
        log.addFirst(Log(System.currentTimeMillis(), kind, text))
        while (log.size > 60) log.removeLast()
    }

    private fun on(e: Event) {
        when (e) {
            is Event.LookChanged -> save()
            is Event.PairRequest -> { byCode = false; sound("network"); if (!visible) ShareService.askPair(app, e.name) }
            is Event.PairedWith -> { ShareService.cancelPair(app); sound("join"); note("login", tr("Prepojené: {0}", e.name)); if (byCode) { byCode = false; notice = tr("Prepojené: {0}", e.name) } }
            is Event.Note -> {
                notes = (notes + Note(++noteId, e.name, e.text)).takeLast(20)
                sound("join")
                note("login", tr("Text od: {0}", e.name))
                if (!visible) ShareService.tellNote(app, e.name)
            }
            is Event.Unpaired -> { note("login", tr("Zrušené prepojenie: {0}", e.name)); Backups.unpaired() }
            is Event.Activity -> when (e.kind) {
                "login" -> { sound("join"); note("login", tr("{0} sa pripája", e.who)) }
                else -> note(e.kind, (if (e.kind == "up") tr("Od {0}: ", e.who) else tr("Pre {0}: ", e.who)) + e.file?.substringAfterLast('/'))
            }
            is Event.TransferDone -> {
                last[e.view.fp] = e.view.id
                if (visible && allThere(e.view)) notice = if (e.view.up) (if (e.view.files == 1) tr("Tento súbor už na druhom zariadení je") else tr("Všetky tieto súbory už na druhom zariadení sú"))
                    else if (e.view.files == 1) tr("Tento súbor už v telefóne máš") else tr("Všetky tieto súbory už v telefóne máš")
                if (e.view.state == TState.DONE) sound("done")
            }
            is Event.PairingChanged -> if (node.pairView() == null || node.pairView()?.stage == PairStage.FAILED) ShareService.cancelPair(app)
        }
        refresh()
    }

    private fun busy() = node.transfers().any { it.state == TState.RUNNING } || node.clients().any { it.active }

    private fun tick() {
        if (status == Status.STARTING) return
        if (offlineSince != 0L && System.currentTimeMillis() - offlineSince > 10 * 60_000) { armed = false; apply() }     // čakať na Wi-Fi donekonečna nemá zmysel
        locks(busy())
        askNews()
        // Bez toho by sa prijaté fotky v Galérii ukázali až po náhodnom prehľadaní úložiska.
        if (fresh.isNotEmpty()) MediaScannerConnection.scanFile(app, generateSequence { fresh.poll() }.take(500).toList().toTypedArray(), null, null)
        if (visible || ShareService.running) refresh()
    }

    /** Procesor a Wi-Fi drží hore len počas prenosu. */
    private fun locks(on: Boolean) {
        if (on == (wake != null)) return
        if (on) {
            wake = app.getSystemService(PowerManager::class.java).newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "wifishare:transfer").apply { setReferenceCounted(false); acquire(6 * 3600_000L) }
            @Suppress("DEPRECATION")
            fast = app.getSystemService(WifiManager::class.java).createWifiLock(WifiManager.WIFI_MODE_FULL_HIGH_PERF, "wifishare:transfer").apply { setReferenceCounted(false); acquire() }
        } else { wake?.release(); fast?.release(); wake = null; fast = null }
    }

    /** Čo sa práve prenáša oboma smermi. Výsledok chvíľu ostane, malé súbory by inak len blikali. */
    private fun moves(all: List<TransferView>, clients: Collection<Client>): List<Move> {
        val now = System.currentTimeMillis()
        for (t in all) if (t.id in ran && (t.state == TState.DONE || t.state == TState.FAILED)) ended[t.id] = now + 6000
        ran = all.filter { it.state == TState.RUNNING }.map { it.id }.toSet()
        ended.entries.removeAll { (id, until) -> until < now || id in ran || all.none { it.id == id } }
        val own = all.filter { it.id in ran || it.id in ended }.map { t ->
            val run = t.state == TState.RUNNING
            Move(t.id, t.id, run, t.up, if (run) base(t.name).ifEmpty { tr("Pripravujem") } else result(t),
                (node.find(t.fp)?.name ?: tr("Zariadenie")) + if (!run) "" else if (t.up) tr(", posielam") else tr(", sťahujem"), percentOf(t), if (run) t.rate else 0,
                if (run && t.rate > 0) (t.bytes - t.bytesDone) / t.rate else 0)
        }
        for (c in clients) if (c.active && c.file != null)
            seen["${c.fp} ${c.up}"] = Move("c${c.fp} ${c.up}", null, true, c.up, base(c.file!!), c.name + if (c.up) tr(" nahráva") else tr(" sťahuje"), c.percent, c.rate, 0) to now + 3000
        seen.entries.removeAll { (key, v) -> v.second < now || clients.none { key.startsWith(it.fp) } }
        return own + seen.values.map { it.first }
    }

    private fun refresh() {
        val net = serving ?: wifis.firstOrNull()
        val clients = node.clients().groupBy { it.fp }
        val transfers = node.transfers()
        val mine = node.paired().map { p ->
            val near = node.found(p.fp)
            val c = clients[p.fp]?.first()
            val t = transfers.lastOrNull { it.fp == p.fp && it.state == TState.RUNNING }
            val failed = transfers.firstOrNull { it.id == last[p.fp] && it.state == TState.FAILED }
            val percent = t?.let(::percentOf) ?: c?.takeIf { it.active }?.percent
            val sub = when {
                t != null -> (if (t.up) tr("Posielam") else tr("Sťahujem")) + (if (percent != null) " $percent %" else "") + if (t.name.isEmpty()) "" else ", " + base(t.name)
                c?.active == true -> (if (c.up) tr("Nahráva ") else tr("Sťahuje ")) + base(c.file ?: "") + if (percent != null && percent < 100) ", $percent %" else ""
                failed != null -> result(failed)
                c?.file != null -> tr("Naposledy {0}", base(c.file!!))
                c != null || near != null || node.recent(p.fp) -> "Online"
                !find && p.addr != null -> tr("Ťuknutím sa pripojíš")
                else -> "Offline"
            }
            Device(p.fp, p.fp, p.name, p.kind, c != null || near != null || t != null || node.recent(p.fp), sub, c?.share, c?.active == true || t != null, t?.up?.not() ?: (c?.up == true), percent, near?.addr ?: p.addr, near?.port ?: p.port)
        }
        Backups.seen { fp -> clients[fp] != null || node.found(fp) != null }
        val known = node.paired().map { it.fp.take(16) }.toSet()
        val others = node.nearby.filter { it.id !in known }.map { Device(it.id, null, it.name, it.kind, true, tr("Ťuknutím prepojíš"), null, false, false, null, it.addr, it.port) }
        ui = Ui(status, armed, net != null, net?.name, serving?.let { it.ip.hostAddress + (node.port?.takeIf { p -> p != 2122 }?.let { p -> ":$p" } ?: "") }, folders.toList(),
            mine.sortedByDescending { it.online } + others, node.pairView(), transfers.reversed(), log.toList(), node.name, node.look, moves(transfers, clients.values.flatten()), node.shareLook, find, byName, networks.toMap(), view3d,
            byCode, news, if (news) newer(newest, installed) else null, Backups.view())
        ShareService.update(app, ui)
    }
}

/** Súbor z inej appky alebo zo systémového výberu. */
class UriSource(private val ctx: Context, private val uri: Uri, now: Long) : Source {
    override var path: String
    override val dir = false
    override val size: Long
    override val mtime: Long
    private var copy: File? = null

    init {
        var name: String? = null
        var bytes = -1L
        var time = 0L
        try {
            ctx.contentResolver.query(uri, null, null, null, null)?.use { c ->
                if (c.moveToFirst()) {
                    fun col(n: String) = c.getColumnIndex(n).takeIf { it >= 0 && !c.isNull(it) }
                    name = col(OpenableColumns.DISPLAY_NAME)?.let(c::getString)
                    bytes = col(OpenableColumns.SIZE)?.let(c::getLong) ?: -1
                    time = col(DocumentsContract.Document.COLUMN_LAST_MODIFIED)?.let { c.getLong(it) / 1000 } ?: col("date_modified")?.let(c::getLong) ?: 0
                }
            }
        } catch (_: RuntimeException) {}
        path = clean(name ?: uri.lastPathSegment.orEmpty())
        mtime = if (time > 0) time else now
        // Údaj o veľkosti od cudzej appky nemusí sedieť, protokol potrebuje presnú.
        val real = try { ctx.contentResolver.openFileDescriptor(uri, "r")?.use { it.statSize } ?: -1 } catch (_: Exception) { -1 }
        size = if (real >= 0) real else spool()
    }

    private fun clean(s: String): String {
        val n = s.substringAfterLast('/').map { if (it < ' ' || it in "\\/:*?\"<>|\u007f") '_' else it }.joinToString("").trim().trimEnd('.')
        return if (Paths.okPart(n, true)) n else "subor_${System.currentTimeMillis()}"
    }

    /** Appka posiela dáta len ako prúd bez dĺžky: najprv sa uložia bokom. */
    private fun spool(): Long {
        val f = File.createTempFile("send", null, ctx.cacheDir)
        copy = f
        try { ctx.contentResolver.openInputStream(uri)?.use { i -> f.outputStream().use { i.copyTo(it) } } ?: throw FastError("notfound") }
        catch (e: RuntimeException) { f.delete(); throw FastError("notfound") }
        catch (e: IOException) { f.delete(); throw if (e is java.io.FileNotFoundException) FastError("notfound") else e }
        return f.length()
    }

    override fun open(): Reader {
        val f = copy
        if (f != null) return FdReader(android.os.ParcelFileDescriptor.open(f, android.os.ParcelFileDescriptor.MODE_READ_ONLY), size, mtime)
        return FdReader(ctx.contentResolver.openFileDescriptor(uri, "r") ?: throw FastError("notfound"), size, mtime)
    }
}

fun clip(uris: List<Uri>): ClipData = ClipData.newRawUri("", uris[0]).apply { uris.drop(1).forEach { addItem(ClipData.Item(it)) } }
