package app.wifishare.engine

import java.io.IOException
import java.net.InetAddress
import java.net.InetSocketAddress
import java.net.Socket
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.SynchronousQueue
import java.util.concurrent.ThreadPoolExecutor
import java.util.concurrent.TimeUnit

/** Vlastný port z hello; neplatný sa ignoruje. */
internal fun portOf(hello: Obj): Int? = hello.long("port")?.takeIf { it in 1..65535 }?.toInt()

/** Celý rýchly režim na jednom mieste: server, párovanie, klient a prenosy. Bez tried Androidu. */
class Node(
    val identity: Identity,
    private val store: Store,
    name: String,
    val kind: String,
    /** Socket viazaný na povolenú sieť, ešte nepripojený. */
    private val socket: () -> Socket = { Socket() },
    pauseAll: Long = 5_000, pauseAddr: Long = 30_000, decide: Long = 60_000,
    /** Vyrobí náhľad obrázka ako JPEG s dlhšou stranou najviac toľko bodov; null = nedá sa. Bez neho zariadenie náhľady neponúka. */
    internal val thumbs: ((Fs, List<String>, Int) -> ByteArray?)? = null,
    /** Vlastná adresa a dĺžka predpony v povolenej sieti, keď je zdieľanie vypnuté. Bez nej sa vtedy QR kód odmietne. */
    private val lan: () -> Pair<InetAddress, Int>? = { null },
    private val onEvent: (Event) -> Unit = {},
) {
    val fp: String = identity.fp
    /** Čo ohlasuje v pozdrave. */
    internal val abilities = listOfNotNull("note", "thumb".takeIf { thumbs != null }, "find", "qr")
    /** Koľko smie trvať hľadanie, menia to len testy. */
    internal var findMs = 10_000L
    val tls = Tls(identity)
    internal val dog = Watchdog()
    internal val client = PeerClient(this)
    internal val pairing = Pairing(this, pauseAll, pauseAddr, decide)
    /** Čiastočné súbory, do ktorých sa práve píše. */
    internal val writing: MutableSet<String> = ConcurrentHashMap.newKeySet()

    private val pool = ThreadPoolExecutor(0, 200, 3, TimeUnit.SECONDS, SynchronousQueue()) { r -> Thread(r, "wfs").apply { isDaemon = true } }
    @Volatile var name: String = Paths.cleanName(name); set(v) { field = Paths.cleanName(v) }
    @Volatile var shares: List<Share> = emptyList(); private set
    @Volatile var nearby: List<Nearby> = emptyList(); set(v) { field = v.filter { it.id != fp.take(16) } }
    @Volatile var look = Look()
    @Volatile var shareLook = true
    @Volatile private var paired: List<Paired> = store.load()
    @Volatile private var server: Server? = null
    private val transfers = ArrayList<Transfer>()
    private var counter = 0

    /** Rozbehnuté zálohy; so zrušením prepojenia alebo siete končia aj ich spojenia. */
    internal val backups: MutableSet<Backup> = ConcurrentHashMap.newKeySet()

    val port: Int? get() = server?.port

    internal fun run(f: () -> Unit) { pool.execute(f) }
    internal fun emit(e: Event) = onEvent(e)

    /* ---------- zdieľanie ---------- */

    /** Zapne server na adrese povolenej siete. Obsadený port nahradí iným, platí ten z mDNS. */
    @Synchronized fun start(ip: InetAddress, prefix: Int, port: Int, shares: List<Share>) {
        stop()
        setShares(shares)
        server = try { Server(this, ip, prefix).also { it.start(port) } } catch (e: IOException) {
            if (port == 0) throw e
            Server(this, ip, prefix).also { it.start(0) }
        }
        val old = System.currentTimeMillis() / 1000 - 7 * 86_400
        run { for (s in this.shares) if (s.mode != Mode.READ) try { s.fs.cleanParts(old) } catch (_: Exception) {} }
    }

    @Synchronized fun stop() { server?.stop(); server = null; pairing.stop() }

    /** Mená musia byť platné a jedinečné, inak by sa k priečinku nedalo dostať. */
    fun setShares(list: List<Share>) { shares = list.filter { Paths.okPart(it.name) }.distinctBy { it.name } }

    fun clients(): List<Client> = server?.clients() ?: emptyList()

    /* ---------- zariadenia ---------- */

    fun paired(): List<Paired> = paired
    fun find(fp: String): Paired? = paired.firstOrNull { it.fp == fp }
    fun isPaired(fp: String) = find(fp) != null
    fun found(fp: String): Nearby? = nearby.firstOrNull { it.id == fp.take(16) }

    private val contact = ConcurrentHashMap<String, Long>()
    /** Ozvalo sa za posledného pol minúty, aj keď ho mDNS neukazuje. */
    fun recent(fp: String) = contact[fp]?.let { nowMs() - it < 30_000 } == true

    /** Najprv čo hlási mDNS, potom miesto, kde bolo naposledy. */
    internal fun addresses(fp: String): List<Pair<String, Int>> =
        listOfNotNull(found(fp)?.let { it.addr to it.port }, find(fp)?.let { p -> p.addr?.let { it to p.port } }).distinct()

    private val abilitiesOf = ConcurrentHashMap<String, Set<String>>()

    /** Leží adresa v sieti, na ktorej toto zariadenie práve je? */
    internal fun near(addr: String): Boolean {
        val (ip, prefix) = server?.net ?: lan() ?: return false
        return sameNet(ip, prefix, InetAddress.getByName(addr))
    }

    @Synchronized internal fun remember(p: Paired) { paired = paired.filter { it.fp != p.fp } + p; store.save(paired) }

    @Synchronized internal fun met(fp: String, hello: Obj, addr: String, dialed: Int? = null) {
        val p = find(fp) ?: return
        val name = Paths.cleanName(hello.text("name"))
        val kind = if (hello.text("kind") == null) p.kind else kindOf(hello.text("kind"))
        contact[fp] = nowMs()
        abilitiesOf[fp] = Extras.can(hello)
        val port = portOf(hello) ?: dialed
        val now = p.copy(name = name, kind = kind, addr = if (port != null) addr else p.addr, port = port ?: p.port)
        if (now == p) return
        paired = paired.map { if (it.fp == fp) now else it }
        store.save(paired)
    }

    internal fun forget(fp: String) {
        val p = synchronized(this) {
            val x = find(fp) ?: return
            paired = paired.filter { it.fp != fp }
            store.save(paired)
            x
        }
        abilitiesOf.remove(fp)
        server?.drop(fp)
        client.drop(fp)
        backups.forEach { if (it.fp == fp) it.stop() }
        synchronized(transfers) { transfers.filter { it.fp == fp } }.forEach { it.cancel() }
        emit(Event.Unpaired(p.name))
    }

    /** Druhej strane to povie, ak je dostupná; zabudne aj bez nej. */
    fun unpair(fp: String) = run {
        try { client.control(fp, false) { client.ask(it, mapOf("op" to "unpair")) } } catch (_: FastError) {} catch (_: IOException) {}
        forget(fp)
    }

    fun pair(addr: String, port: Int = 2122) = pairing.start(addr, port)
    /**
     * Párovanie kódom z QR. Výsledok ukáže [pairView] a [Event.PairedWith], chyby navyše: badcode = nie je to náš kód,
     * foreign = adresa mimo tejto siete, mismatch = na adrese je iné zariadenie, rejected = kód už neplatí, unsupported.
     */
    fun pairQr(text: String) = pairing.startQr(text)
    fun pairView(): PairView? = pairing.view()
    fun answer(ok: Boolean, code: String) = pairing.answer(ok, code)
    fun dismiss() = pairing.dismiss()

    internal fun connect(addr: String, port: Int): Socket {
        val s = socket()
        try { s.connect(InetSocketAddress(InetAddress.getByName(addr), port), 5_000) } catch (e: Exception) {
            try { s.close() } catch (_: IOException) {}
            throw if (e is IOException) e else IOException(e)
        }
        return s
    }

    /* ---------- spoločný vzhľad ---------- */

    /** Zmenil ho používateľ: nový čas a hneď ho pošle dostupným zariadeniam. */
    fun changeLook(l: Look) {
        look = l.copy(at = maxOf(System.currentTimeMillis() / 1000, look.at + 1))
        if (shareLook) paired.forEach { if (found(it.fp) != null || recent(it.fp)) syncLook(it.fp) }
    }

    /** Vráti true, ak je náš vzhľad novší. Pri rovnakom čase platí serverov, [tie] = druhá strana je server. */
    internal fun adopt(o: Obj?, tie: Boolean): Boolean {
        val mine = look
        val l = Look.parse(o, mine, System.currentTimeMillis() / 1000) ?: return true
        if (l.at < mine.at) return true
        if (l != mine && (l.at > mine.at || tie)) { look = l; emit(Event.LookChanged(l)) }
        return false
    }

    internal fun offerLook(o: Obj?): Obj? {
        if (o == null) throw FastError("badrequest")
        if (!shareLook) return o
        adopt(o, tie = false)
        return look.json()
    }

    /** Krátke spojenie: pozdrav vymení vzhľad, prípadne pošle náš. */
    fun syncLook(fp: String) = run { try { client.control(fp, true) { if (shareLook) client.push(it) } } catch (_: FastError) {} catch (_: IOException) {} }

    /* ---------- súbory ---------- */

    fun list(fp: String, path: String): List<Item> = client.control(fp, true) { client.items(it, "list", path) }
    fun mkdir(fp: String, path: String) { client.control(fp, false) { client.ask(it, mapOf("op" to "mkdir", "path" to path)) } }
    fun delete(fp: String, path: String) { client.control(fp, false) { client.ask(it, mapOf("op" to "delete", "path" to path)) } }
    fun rename(fp: String, path: String, to: String) { client.control(fp, false) { client.ask(it, mapOf("op" to "rename", "path" to path, "to" to to)) } }

    /* ---------- voliteľné schopnosti (časť 11), chyba unsupported = druhá strana to nevie ---------- */

    /** Čo zariadenie vie navyše, podľa posledného pozdravu; prázdne, kým sa neozvalo. */
    fun can(fp: String): Set<String> = abilitiesOf[fp] ?: emptySet()
    fun note(fp: String, text: String) {
        val t = Extras.note(text) ?: throw FastError("badrequest")
        client.control(fp, false) { client.able(fp, "note"); client.ask(it, mapOf("op" to "note", "text" to t)) }
    }
    /** Náhľady majú vlastné spojenie, aby nezdržiavali prehliadanie. Vráti nedôveryhodné bajty, overený je len začiatok a dĺžka. */
    fun thumb(fp: String, path: String, max: Int = 256): ByteArray {
        if (max !in Extras.thumbSide) throw FastError("badrequest")
        return client.control(fp, true, " thumb") { client.able(fp, "thumb"); client.thumb(it, path, max) }
    }
    /** Beží najviac 10 s na vlastnom spojení. Nové hľadanie na tom istom zariadení predošlé ukončí chybou cancelled. */
    fun find(fp: String, path: String, text: String): Found {
        if (Extras.wanted(text) == null) throw FastError("badrequest")
        return client.find(fp, path, text)
    }

    fun download(fp: String, paths: List<String>, dest: Fs, dir: List<String> = emptyList()): String =
        begin { Download(this, it, fp, paths, dest, dir) }
    fun upload(fp: String, dir: String, sources: () -> List<Source>): String = begin { Upload(this, it, fp, dir, sources) }

    /** Záloha do [share]/[phone]. Beží na vlákne volajúceho a medzi prenosmi ju nevidno. */
    fun backup(fp: String, share: String, phone: String): Backup = Backup(this, fp, share, phone).also { backups.add(it) }

    private fun begin(make: (String) -> Transfer): String {
        val t = synchronized(transfers) { make("t${++counter}").also { transfers.add(it) } }
        t.start()
        return t.id
    }

    fun transfers(): List<TransferView> = synchronized(transfers) { transfers.toList() }.map { it.view() }
    private fun transfer(id: String) = synchronized(transfers) { transfers.firstOrNull { it.id == id } }
    fun cancel(id: String) { transfer(id)?.cancel() }
    fun retry(id: String) { transfer(id)?.takeIf { it.view().state != TState.RUNNING }?.start() }
    fun clear(id: String) { synchronized(transfers) { transfers.removeAll { it.id == id && it.view().state != TState.RUNNING } } }

    /** Sieť zmizla: odchádzajúce spojenia končia, prenosy ostanú na pokračovanie. */
    fun offline() { client.dropAll(); backups.forEach { it.drop() } }

    fun close() { stop(); client.dropAll(); backups.forEach { it.stop() }; transfers().forEach { cancel(it.id) }; dog.stop(); pool.shutdownNow() }
}
