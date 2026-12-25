package app.wifishare

import android.Manifest
import android.app.job.JobInfo
import android.app.job.JobParameters
import android.app.job.JobScheduler
import android.app.job.JobService
import android.content.BroadcastReceiver
import android.content.ComponentName
import android.content.ContentResolver
import android.content.ContentUris
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.database.Cursor
import android.net.NetworkCapabilities
import android.net.NetworkRequest
import android.net.Uri
import android.os.BatteryManager
import android.os.Build
import android.os.Bundle
import android.os.ParcelFileDescriptor
import android.os.SystemClock
import android.provider.MediaStore
import android.provider.MediaStore.Files.FileColumns
import android.system.Os
import android.util.AtomicFile
import app.wifishare.engine.*
import java.io.File
import java.io.IOException
import java.time.ZoneId
import java.util.concurrent.Executors

/** Prístup k fotkám. SOME = Android 14 a novší, len položky vybrané v okne systému. */
enum class Access { ALL, SOME, NONE }

/** Čo o zálohe vidí obrazovka. [at] z [total] súborov tohto behu, [waiting] null = ešte sa nespočítalo. */
data class BackupView(
    val set: BackupSet = BackupSet(), val run: Boolean = false, val manual: Boolean = false, val at: Int = 0, val total: Int = 0, val percent: Int = 0,
    val done: Int = 0, val waiting: Int? = null, val why: String? = null, val photos: Access = Access.NONE, val videos: Access = Access.NONE,
) {
    fun access(withVideos: Boolean) = if (withVideos) videos else photos
}

/* ---------- fotky v telefóne ---------- */

/** Čítanie systémovej knižnice. Nikdy do nej nezapisuje ani z nej nemaže. */
object Media {
    class Shot(val id: Long, val video: Boolean, val name: String, val size: Long, val mtime: Long, val taken: Long)

    private val ALL: Uri = MediaStore.Files.getContentUri(MediaStore.VOLUME_EXTERNAL)
    private val COLUMNS = arrayOf(FileColumns._ID, FileColumns.MEDIA_TYPE, FileColumns.DISPLAY_NAME, FileColumns.SIZE, FileColumns.DATE_MODIFIED, MediaStore.MediaColumns.DATE_TAKEN)

    private fun has(c: Context, p: String) = c.checkSelfPermission(p) == PackageManager.PERMISSION_GRANTED

    fun access(c: Context, videos: Boolean): Access = when {
        Build.VERSION.SDK_INT < 33 -> if (has(c, Manifest.permission.READ_EXTERNAL_STORAGE)) Access.ALL else Access.NONE
        has(c, Manifest.permission.READ_MEDIA_IMAGES) && (!videos || has(c, Manifest.permission.READ_MEDIA_VIDEO)) -> Access.ALL
        Build.VERSION.SDK_INT >= 34 && has(c, Manifest.permission.READ_MEDIA_VISUAL_USER_SELECTED) -> Access.SOME
        else -> Access.NONE
    }

    fun permissions(videos: Boolean): Array<String> = listOfNotNull(
        Manifest.permission.READ_EXTERNAL_STORAGE.takeIf { Build.VERSION.SDK_INT < 33 },
        Manifest.permission.READ_MEDIA_IMAGES.takeIf { Build.VERSION.SDK_INT >= 33 },
        Manifest.permission.READ_MEDIA_VIDEO.takeIf { videos && Build.VERSION.SDK_INT >= 33 },
        Manifest.permission.READ_MEDIA_VISUAL_USER_SELECTED.takeIf { Build.VERSION.SDK_INT >= 34 },
        Manifest.permission.ACCESS_MEDIA_LOCATION,
    ).toTypedArray()

    /** Po premazaní knižnice systémom sa čísla položiek zmenia. */
    fun version(c: Context): String = MediaStore.getVersion(c, MediaStore.VOLUME_EXTERNAL)

    private fun query(c: Context, columns: Array<String>, videos: Boolean, albums: Set<String>?, below: Long, limit: Int?): Cursor? {
        val kinds = if (videos) "${FileColumns.MEDIA_TYPE_IMAGE},${FileColumns.MEDIA_TYPE_VIDEO}" else "${FileColumns.MEDIA_TYPE_IMAGE}"
        // Rozpracované a vyhodené položky systém vynecháva sám, podmienka to len poisťuje.
        var where = "media_type IN ($kinds) AND _size > 0 AND is_pending = 0 AND _id < ?" + if (Build.VERSION.SDK_INT >= 30) " AND is_trashed = 0" else ""
        val args = arrayListOf(below.toString())
        // Pri ručnom výbere platí výber, len to, čo prišlo cez túto appku, sa nevracia späť.
        if (albums == null) where += " AND (relative_path IS NULL OR relative_path NOT LIKE 'Download/WiFi Share/%')"
        else albums.take(900).let { a -> where += " AND relative_path IN (${a.joinToString(",") { "?" }})"; args.addAll(a) }
        return c.contentResolver.query(ALL, columns, Bundle().apply {
            putString(ContentResolver.QUERY_ARG_SQL_SELECTION, where)
            putStringArray(ContentResolver.QUERY_ARG_SQL_SELECTION_ARGS, args.toTypedArray())
            putString(ContentResolver.QUERY_ARG_SQL_SORT_ORDER, "_id DESC")
            if (limit != null) putInt(ContentResolver.QUERY_ARG_LIMIT, limit)
        }, null)
    }

    private fun shot(q: Cursor): Shot {
        val taken = q.getLong(5)
        return Shot(q.getLong(0), q.getInt(1) == FileColumns.MEDIA_TYPE_VIDEO, q.getString(2) ?: "", q.getLong(3), q.getLong(4).takeIf { it > 0 } ?: (taken / 1000), taken)
    }

    /** Najnovšie prvé, najviac [n] s číslom pod [below]. */
    fun page(c: Context, videos: Boolean, albums: Set<String>?, below: Long, n: Int): List<Shot> {
        val out = ArrayList<Shot>()
        query(c, COLUMNS, videos, albums, below, n)?.use { q -> while (out.size < n && q.moveToNext()) out.add(shot(q)) }
        return out
    }

    /** Prejde všetky po jednej, v pamäti ich nedrží. */
    fun each(c: Context, videos: Boolean, albums: Set<String>?, f: (Shot) -> Unit) { query(c, COLUMNS, videos, albums, Long.MAX_VALUE, null)?.use { q -> while (q.moveToNext()) f(shot(q)) } }

    fun albums(c: Context): List<Album> {
        val found = HashMap<String, IntArray>()
        c.contentResolver.query(ALL, arrayOf(FileColumns.RELATIVE_PATH, FileColumns.MEDIA_TYPE), "media_type IN (${FileColumns.MEDIA_TYPE_IMAGE},${FileColumns.MEDIA_TYPE_VIDEO})", null, null)?.use { q ->
            while (q.moveToNext()) found.getOrPut(q.getString(0) ?: continue) { IntArray(2) }[if (q.getInt(1) == FileColumns.MEDIA_TYPE_VIDEO) 1 else 0]++
        }
        return found.map { (p, n) -> Album(p, n[0], n[1]) }
    }

    private fun fd(c: Context, s: Shot): ParcelFileDescriptor {
        val plain = ContentUris.withAppendedId(if (s.video) MediaStore.Video.Media.EXTERNAL_CONTENT_URI else MediaStore.Images.Media.EXTERNAL_CONTENT_URI, s.id)
        fun get(u: Uri): ParcelFileDescriptor? =
            // Bez tejto žiadosti môže Android dať namiesto videa HEVC prekódovanú kópiu.
            if (Build.VERSION.SDK_INT >= 31) c.contentResolver.openTypedAssetFileDescriptor(u, "*/*", Bundle().apply { putBoolean(MediaStore.EXTRA_ACCEPT_ORIGINAL_MEDIA_FORMAT, true) })?.parcelFileDescriptor
            else c.contentResolver.openFileDescriptor(u, "r")
        // S povolením na miesto fotky prídu pôvodné bajty, inak systém miesto z údajov vymaže.
        if (has(c, Manifest.permission.ACCESS_MEDIA_LOCATION)) try { get(MediaStore.setRequireOriginal(plain))?.let { return it } } catch (_: UnsupportedOperationException) {} catch (_: SecurityException) {}
        return get(plain) ?: throw FastError("notfound")
    }

    /** Skutočná veľkosť, údaj v knižnici môže zaostávať. */
    fun size(c: Context, s: Shot): Long = fd(c, s).use { it.statSize }

    fun open(c: Context, s: Shot, size: Long): Reader {
        val fd = fd(c, s)
        try { if (fd.statSize != size) throw IOException("changed"); return Steady(fd, size, s.mtime) } catch (e: Exception) { fd.close(); throw e }
    }

    /** Pred odoslaním posledného kusa overí, že sa súbor počas čítania nezmenil. */
    private class Steady(private val fd: ParcelFileDescriptor, override val size: Long, override val mtime: Long) : Reader {
        private val inner = FdReader(fd, size, mtime)
        private val time = Os.fstat(fd.fileDescriptor).st_mtime
        private var at = 0L
        override fun seek(offset: Long) { inner.seek(offset); at = offset }
        override fun read(buf: ByteArray, off: Int, len: Int): Int {
            val n = inner.read(buf, off, len)
            if (n > 0) at += n
            if (at >= size && Os.fstat(fd.fileDescriptor).let { it.st_size != size || it.st_mtime != time }) throw IOException("changed")
            return n
        }
        override fun close() = inner.close()
    }
}

/* ---------- záloha ---------- */

/**
 * Záloha fotiek do počítača. Nastavenie mení len vlákno Core, prenos a zoznam hotových patria vláknu [io].
 * Samo sa spúšťa cez JobScheduler: WATCH čaká na nové fotky, RUN prenáša. Ručne ju drží služba v popredí, tá istá ako iné prenosy.
 */
object Backups {
    private const val WATCH = 1
    private const val RUN = 2
    private const val PAGE = 500
    private val PAUSES = longArrayOf(2_000, 5_000, 10_000)

    private lateinit var app: Context
    private val io = Executors.newSingleThreadExecutor { r -> Thread(r, "backup").apply { isDaemon = true } }
    @Volatile var set = BackupSet(); private set
    @Volatile private var run: Run? = null
    @Volatile private var done = 0
    @Volatile private var waiting: Int? = null
    private var born = 0L
    /** Po skončení behu hneď začať nový, nastavenie sa zmenilo. */
    private var next = false
    private var told = false

    private class Run(val set: BackupSet, @Volatile var manual: Boolean, @Volatile var job: Pair<JobService, JobParameters>?) {
        @Volatile var halted: String? = null
        @Volatile var session: Backup? = null
        @Volatile var files = 0
        @Volatile var bytes = 0L
        @Volatile var saved = 0
        @Volatile var savedBytes = 0L
        /** Odoslané z dávky, ktorú počítač ešte nepotvrdil. */
        @Volatile var flying = 0L
        @Volatile var soon = false
        fun halt(why: String) { if (halted == null) halted = why; session?.stop() }
        fun pause(ms: Long) { val end = System.nanoTime() + ms * 1_000_000; while (halted == null && System.nanoTime() < end) Thread.sleep(100) }
    }

    /* Volá Core na svojom vlákne. */

    fun load(ctx: Context, o: Obj?) { app = ctx; born = System.currentTimeMillis(); set = BackupSet.parse(o) }
    fun ready() { unpaired(); if (set.on) ensure() }

    /** Zrušené prepojenie zálohu vypne, iný počítač sa nikdy nevyberie. */
    fun unpaired() {
        if (set.fp.isEmpty() || Core.node.isPaired(set.fp)) return
        if (set.on) Core.notice = tr("Záloha fotiek je vypnutá, počítač už nie je prepojený")
        off(BackupSet())
    }

    fun visible() {
        if (!set.on) return
        if (set.reason == "permission" && Media.access(app, set.videos) != Access.NONE || set.reason == "lan" && Core.canLan()) { change(set.copy(reason = "", fails = 0)); ensure() }
        if (set.reason in HELD) { if (!told) { told = true; Core.notice = backupWhy(set.reason) }; return }
        count { n -> if (n > 0 && set.on && set.reason !in HELD && set.reason != "user" && set.reason != "some" && run == null) plan(0) }
    }

    /** Pripojila sa iná Wi-Fi. Hneď po štarte procesu to nič neznamená. */
    fun arrived() { if (set.on && run == null && System.currentTimeMillis() - born > 10_000 && set.reason.isNotEmpty() && set.reason !in HELD && set.reason != "user" && set.reason != "some") plan(0) }

    private var tried = Long.MIN_VALUE / 2

    /** Obnovuje sa zoznam zariadení, [here] sú tie, ktoré je práve vidieť. */
    fun seen(here: (String) -> Boolean) {
        if (!set.on || run != null || !back(set.reason, set.fails, SystemClock.elapsedRealtime() - tried) || !here(set.fp)) return
        tried = SystemClock.elapsedRealtime()
        plan(0)
    }

    fun view(): BackupView {
        val r = run
        val s = set
        val why = if (r != null) null else if (s.reason.isEmpty() && s.charging && (waiting ?: 0) > 0 && !app.getSystemService(BatteryManager::class.java).isCharging) backupWhy("charging") else backupWhy(s.reason)
        return BackupView(s, r != null, r?.manual == true, r?.saved ?: 0, r?.files ?: 0, if (r == null || r.bytes == 0L) 0 else ((r.savedBytes + r.flying) * 100 / r.bytes).toInt().coerceIn(0, 99),
            done, waiting, why.takeIf { s.on }, Media.access(app, false), Media.access(app, true))
    }

    private fun change(s: BackupSet) { set = s; Core.store() }

    private fun off(s: BackupSet) {
        next = false
        run?.halt("off")
        jobs().run { cancel(WATCH); cancel(RUN) }
        ShareService.cancelBackup(app)
        waiting = null
        change(s)
    }

    /* Volá obrazovka. */

    /** Zapne alebo zmení zálohu. Prvý beh začne hneď, ak sa nemá čakať na nabíjačku. */
    fun configure(fp: String, share: String, videos: Boolean, albums: Set<String>, charging: Boolean) = Core.post {
        val same = set.fp == fp && set.share == share && set.phone.isNotEmpty()
        val s = BackupSet(true, fp, share, if (same) set.phone else BackupNames.safe(Core.node.name), videos, albums, charging, if (same) set.last else 0)
        off(s)
        watch()
        plan(0)
        if (!charging) { if (run != null) next = true else begin(true, null) }
    }

    fun turnOff() = Core.post { off(set.copy(on = false, reason = "", fails = 0)) }

    fun now() = Core.post {
        if (!set.on) return@post
        change(set.copy(reason = "", fails = 0))
        ensure()
        begin(true, null)
    }

    fun stop() = Core.post { next = false; run?.halt("user") }

    /* ---------- plánovanie ---------- */

    private fun jobs() = app.getSystemService(JobScheduler::class.java)
    private fun job(id: Int) = JobInfo.Builder(id, ComponentName(app, BackupJob::class.java))

    /** Systém ohlási nové fotky sám. Takáto úloha neprežije reštart telefónu, preto ju vracia [BackupBoot]. */
    private fun watch() {
        val b = job(WATCH).setTriggerContentUpdateDelay(20_000).setTriggerContentMaxDelay(5 * 60_000)
        for (u in listOf(MediaStore.Images.Media.EXTERNAL_CONTENT_URI, MediaStore.Video.Media.EXTERNAL_CONTENT_URI))
            b.addTriggerContentUri(JobInfo.TriggerContentUri(u, JobInfo.TriggerContentUri.FLAG_NOTIFY_FOR_DESCENDANTS))
        schedule(b.build())
    }

    /** Len Wi-Fi. S VPN sa úloha smie spustiť tiež, spojenie však ide vždy priamo cez Wi-Fi, inak vôbec. */
    private fun plan(delay: Long) {
        schedule(job(RUN).setRequiredNetwork(NetworkRequest.Builder().addTransportType(NetworkCapabilities.TRANSPORT_WIFI).removeCapability(NetworkCapabilities.NET_CAPABILITY_NOT_VPN).build())
            .setRequiresCharging(set.charging).setPersisted(true).setMinimumLatency(delay).setBackoffCriteria(60_000, JobInfo.BACKOFF_POLICY_EXPONENTIAL).build())
    }

    private fun schedule(j: JobInfo) { try { jobs().schedule(j) } catch (_: RuntimeException) {} }

    private fun ensure() {
        if (set.reason in HELD) return
        if (jobs().getPendingJob(WATCH) == null) watch()
        if (jobs().getPendingJob(RUN) == null) plan(0)
    }

    /** Pravda = úloha pracuje ďalej a ohlási koniec sama. */
    internal fun started(service: JobService, p: JobParameters): Boolean {
        Core.post {
            val idle = set.on && set.reason !in HELD
            if (p.jobId == WATCH) {
                if (idle) { watch(); if (run == null) plan(0) else run?.soon = true }
                service.jobFinished(p, false)
            } else if (idle && run == null) begin(false, service to p) else service.jobFinished(p, false)
        }
        return true
    }

    /** Pravda = systém ju má spustiť znova. Ručne spustený beh drží služba v popredí, ten pokračuje. */
    internal fun stopped(p: JobParameters): Boolean {
        val r = run ?: return false
        if (r.job?.second?.jobId != p.jobId) return false
        if (r.manual) { r.job = null; return false }
        r.halt(if (Build.VERSION.SDK_INT < 31) "system" else when (p.stopReason) { JobParameters.STOP_REASON_CONSTRAINT_CHARGING -> "charging"; JobParameters.STOP_REASON_CONSTRAINT_CONNECTIVITY -> "offline"; else -> "system" })
        return true
    }

    /* ---------- beh ---------- */

    private fun begin(manual: Boolean, job: Pair<JobService, JobParameters>?) {
        if (manual) ShareService.start(app)
        run?.let { if (manual) { if (it.halted == null) it.manual = true else next = true }; return }
        val r = Run(set, manual, job)
        run = r
        io.execute {
            val why = try { work(r) } catch (e: FastError) { e.code } catch (_: SecurityException) { "permission" } catch (_: Exception) { "io" }
            Core.post { end(r, r.halted ?: why) }
        }
    }

    private fun end(r: Run, why: String) {
        run = null
        tried = SystemClock.elapsedRealtime()
        r.job?.let { (s, p) -> s.jobFinished(p, false) }
        if (r.saved > 0) Core.tell("down", tr("Zálohované do počítača: {0}", r.saved))
        val more = next
        next = false
        if (!set.on) return
        if (more) return begin(true, null)
        if (why == "off") return plan(0)                            // medzitým sa zmenilo nastavenie
        val before = set.reason
        change(set.copy(last = if (why.isEmpty() && r.saved > 0) System.currentTimeMillis() else set.last, reason = why, fails = if (why.isEmpty() || r.saved > 0) 0 else set.fails + 1))
        val wait = again(why, set.fails - 1, r.soon)
        if (wait != null) plan(wait) else jobs().run { cancel(WATCH); cancel(RUN) }
        if (why in HELD) { if (Core.onScreen) Core.notice = backupWhy(why) else if (before != why) ShareService.tellBackup(app, backupWhy(why)!!) } else ShareService.cancelBackup(app)
    }

    private val file get() = AtomicFile(File(app.noBackupFilesDir, "backup.bin"))
    private var cached: Pair<String, DoneList>? = null

    /** Len na vlákne [io]. */
    private fun list(s: BackupSet): DoneList {
        val key = listOf(s.fp, s.share, s.phone, Media.version(app)).joinToString("\n")
        cached?.let { if (it.first == key) return it.second }
        return DoneList(key, try { file.readFully() } catch (_: IOException) { null }).also { cached = key to it }
    }

    private fun save(l: DoneList) {
        val f = file
        try { val o = f.startWrite(); try { o.write(l.bytes()); f.finishWrite(o) } catch (_: IOException) { f.failWrite(o) } } catch (_: IOException) {}
    }

    private fun albums(s: BackupSet) = if (Media.access(app, s.videos) == Access.SOME) null else spellings(s.albums, Media.albums(app))

    private fun count(then: (Int) -> Unit) {
        val s = set
        io.execute {
            if (run != null || Media.access(app, s.videos) == Access.NONE) return@execute
            val n = try { val l = list(s); var n = 0; Media.each(app, s.videos, albums(s)) { if (!l.has(it.id, it.size, it.mtime)) n++ }; done = l.size; n } catch (_: RuntimeException) { return@execute }
            Core.post { if (set.on && run == null) { waiting = n; then(n) } }
        }
    }

    /** Vráti dôvod, prečo sa nedokončilo všetko, prázdny = hotovo. */
    private fun work(r: Run): String {
        val s = r.set
        if (!Core.canLan()) return "lan"
        if (Media.access(app, s.videos) == Access.NONE) return "permission"
        val from = albums(s)
        val l = list(s)
        Media.each(app, s.videos, from) { if (!l.has(it.id, it.size, it.mtime)) { r.files++; r.bytes += it.size } }
        done = l.size
        waiting = r.files
        if (r.files == 0) return ""
        for (i in 1..50) if (!Core.hasWifi && r.halted == null) Thread.sleep(100)
        if (!Core.hasWifi) return "wifi"

        val bad = HashSet<Long>()
        var written = System.nanoTime()
        val backup = Core.node.backup(s.fp, s.share, s.phone)
        r.session = backup
        if (r.halted != null) backup.stop()
        try {
            val sizes = HashMap<Long, Media.Shot>()
            val watch = object : Backup.Watch {
                override fun saved(i: BackupItem, sent: Boolean) {
                    val shot = sizes.remove(i.key) ?: return
                    l.add(shot.id, shot.size, shot.mtime)
                    r.saved++; r.savedBytes += shot.size; r.flying = maxOf(0, r.flying - i.size)
                    done = l.size; waiting = maxOf(0, r.files - r.saved)
                }
                override fun failed(i: BackupItem, code: String) { sizes.remove(i.key); bad.add(i.key) }
                override fun progress(bytes: Long) { r.flying += bytes }
            }
            var below = Long.MAX_VALUE
            while (r.halted == null) {
                val page = Media.page(app, s.videos, from, below, PAGE)
                if (page.isEmpty()) break
                below = page.last().id
                for (batch in batches(page.filter { !l.has(it.id, it.size, it.mtime) }, 50, 64L shl 20) { it.size }) {
                    if (r.halted != null) break
                    val now = System.currentTimeMillis()
                    val items = batch.mapNotNull { shot ->
                        // Súbor spred pár sekúnd môže iná appka ešte dopisovať.
                        if (now / 1000 - shot.mtime in 0..9) { r.soon = true; return@mapNotNull null }
                        val size = try { Media.size(app, shot) } catch (e: Exception) { if (e is InterruptedException) throw e; -1 }
                        if (size <= 0) { bad.add(shot.id); return@mapNotNull null }
                        sizes[shot.id] = shot
                        BackupItem(shot.id, shot.name, size, shot.mtime, months(shot.taken, shot.mtime, now, ZoneId.systemDefault())) { Media.open(app, shot, size) }
                    }
                    r.flying = 0
                    send(r, backup, items, sizes, watch)
                    sizes.clear()
                    if (System.nanoTime() - written > 15_000_000_000) { save(l); written = System.nanoTime() }
                }
            }
        } finally {
            r.session = null
            backup.close()
            Core.seek(false)
            if (r.saved > 0) save(l)
        }
        return if (bad.isNotEmpty()) "some" else ""
    }

    /** Krátky výpadok preklenie, dlhší nechá na ďalší beh. V [left] sú nepotvrdené súbory. */
    private fun send(r: Run, b: Backup, items: List<BackupItem>, left: Map<Long, Media.Shot>, watch: Backup.Watch) {
        var tries = 0
        var sought = false
        while (true) {
            val rest = items.filter { it.key in left }
            if (rest.isEmpty()) return
            try { b.send(rest, watch); return } catch (e: FastError) {
                if (r.halted != null) throw e
                if (left.size < rest.size) tries = 0
                r.flying = 0
                when (e.code) {
                    // Počítač mohol dostať inú adresu. Hľadá sa len chvíľu a telefón sa pritom neohlasuje.
                    "offline", "mismatch" -> {
                        if (sought || !Core.seek(true)) throw e
                        sought = true
                        val end = System.nanoTime() + 8_000_000_000
                        while (Core.node.found(r.set.fp) == null && System.nanoTime() < end && r.halted == null) Thread.sleep(200)
                        if (Core.node.found(r.set.fp) == null) throw e
                    }
                    "closed", "timeout", "busy", "io", "unpaired" -> { if (tries >= PAUSES.size) throw e; r.pause(PAUSES[tries++]) }
                    else -> throw e
                }
            }
        }
    }
}

/** Úlohy systému: nové fotky a samotná záloha. */
class BackupJob : JobService() {
    override fun onStartJob(p: JobParameters) = Backups.started(this, p)
    override fun onStopJob(p: JobParameters) = Backups.stopped(p)
}

/** Po reštarte telefónu a po aktualizácii appky obnoví čakanie na nové fotky. O všetko sa postará Core pri štarte procesu. */
class BackupBoot : BroadcastReceiver() {
    override fun onReceive(c: Context, i: Intent) { val p = goAsync(); Core.post { p.finish() } }
}
