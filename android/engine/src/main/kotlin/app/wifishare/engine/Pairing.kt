package app.wifishare.engine

import java.io.IOException
import java.security.MessageDigest
import java.security.cert.X509Certificate
import java.util.Base64
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

/** Párovanie porovnaním čísel (časť 7). Naraz beží najviac jedno. */
class Pairing(private val node: Node, private val pauseAll: Long, private val pauseAddr: Long, private val decide: Long) {
    private inner class Session(val incoming: Boolean, val addr: String) {
        @Volatile var name = addr
        @Volatile var kind = ""
        @Volatile var stage = PairStage.CONNECTING
        @Volatile var code: String? = null
        @Volatile var error: String? = null
        @Volatile var conn: Conn? = null
        var nonceSent = false
        var replaced = false
        var local: Boolean? = null
        var sent = false
        var remote = false
        var done = false
        val finished = CountDownLatch(1)
        lateinit var peer: () -> Paired
        val live get() = !done
    }

    private val lock = Any()
    @Volatile private var session: Session? = null
    private var allUntil = 0L
    private val addrUntil = HashMap<String, Long>()

    /** Cudzia výzva sa ukáže, až keď je overený záväzok a je čo porovnať. */
    fun view(): PairView? = session?.takeIf { !it.incoming || it.code != null }?.let { PairView(it.name, it.kind, it.incoming, it.stage, it.code?.let { c -> c.take(3) + " " + c.drop(3) }, it.error) }

    /* ---------- server ---------- */

    /** Vráti true, ak sa má spojenie zavrieť. */
    fun serve(c: Conn, name: String, kind: String, port: Int?, req: Obj): Boolean {
        val cert = try { Base64.getDecoder().decode(req.text("cert") ?: "") } catch (_: IllegalArgumentException) { null }?.let(Crypto::parseCert)
        val commit = Crypto.unhex(req.text("commit"), 32)
        if (cert == null || commit == null) { c.send("err" to "badrequest"); return true }
        val fpA = Crypto.fp(cert)
        if (fpA == node.fp) { c.send("err" to "rejected"); return true }
        val s = Session(true, c.addr).apply { this.name = name; this.kind = kind; conn = c }
        val free = synchronized(lock) {
            val now = nowMs()
            addrUntil.values.removeIf { it <= now }
            val cur = session?.takeIf { it.live }
            val mine = cur != null && !cur.incoming && cur.addr == c.addr && cur.stage == PairStage.CONNECTING && node.fp > fpA
            if (now < allUntil || c.addr in addrUntil || cur != null && !mine) false
            else {
                if (mine) { cur.replaced = true; cur.done = true; cur.conn?.kill() }      // obaja naraz: vyšší odtlačok obsluhuje
                session = s
                true
            }
        }
        if (!free) { c.send("err" to "busy"); return false }
        try {
            val nb = Crypto.nonce()
            s.nonceSent = true
            c.send("nonce" to Crypto.hex(nb))
            val na = Crypto.unhex(c.readJson().text("nonce"), 32)
            if (na == null || !MessageDigest.isEqual(Crypto.commit(na), commit)) {
                c.send("err" to "rejected")
                fail(s, "rejected")
                return true
            }
            compare(s, c, cert, name, kind, Crypto.code(Crypto.unhex(fpA, 32)!!, Crypto.unhex(node.fp, 32)!!, na, nb), c.addr.takeIf { port != null }, port ?: 0)
        } catch (e: IOException) { fail(s, if (c.timedOut) "timeout" else "closed") }
        return true
    }

    /* ---------- klient ---------- */

    fun start(addr: String, port: Int) {
        val s = Session(false, addr)
        synchronized(lock) {
            val cur = session
            if (cur?.live == true) {
                if (!cur.incoming || cur.stage != PairStage.CONNECTING) return
                fail(cur, null)                                 // nedokončená cudzia výzva nesmie blokovať používateľa
                cur.conn?.kill()
            }
            session = s
        }
        node.emit(Event.PairingChanged())
        node.run {
            var c: Conn? = null
            try {
                c = node.client.dial(addr, port, null) { s.conn = it; if (s.replaced) it.kill() }
                val cert = c.peer ?: throw FastError("offline")
                val fpB = Crypto.fp(cert)
                if (fpB == node.fp) throw FastError("rejected")
                val hello = node.client.hello(c)
                s.name = Paths.cleanName(hello.text("name"))
                s.kind = kindOf(hello.text("kind"))
                val na = Crypto.nonce()
                val nb = Crypto.unhex(node.client.ask(c, mapOf("op" to "pair", "cert" to Base64.getEncoder().encodeToString(node.identity.cert.encoded),
                    "commit" to Crypto.hex(Crypto.commit(na)))).text("nonce"), 32) ?: throw FastError("badrequest")
                val code = Crypto.code(Crypto.unhex(node.fp, 32)!!, Crypto.unhex(fpB, 32)!!, na, nb)
                synchronized(lock) { if (s.done) return@run; s.stage = PairStage.COMPARE; s.code = code }
                c.send("nonce" to Crypto.hex(na))
                compare(s, c, cert, s.name, s.kind, code, addr, portOf(hello) ?: port)
            } catch (e: FastError) { fail(s, e.code) }
            catch (e: IOException) { fail(s, if (c?.timedOut == true) "timeout" else if (s.stage == PairStage.CONNECTING) "offline" else "closed") }
            finally { c?.close() }
        }
    }

    /* ---------- spoločné ---------- */

    private fun compare(s: Session, c: Conn, cert: X509Certificate, name: String, kind: String, code: String, addr: String?, port: Int) {
        s.peer = { Paired(Crypto.fp(cert), Base64.getEncoder().encodeToString(cert.encoded), name, kind, System.currentTimeMillis() / 1000, addr, port) }
        c.idle = decide
        c.lifeEnd = minOf(c.lifeEnd, nowMs() + decide)
        c.touch()
        synchronized(lock) { if (s.done) return; s.code = code; s.stage = PairStage.COMPARE }
        node.emit(if (s.incoming) Event.PairRequest(name) else Event.PairingChanged())
        try {
            while (true) {
                val m = c.readJson()
                val end = synchronized(lock) {
                    if (s.done) return@synchronized true
                    if (s.remote) throw ProtocolError("unexpected frame")
                    if (m.bool("ok") != true) throw FastError("rejected")
                    s.remote = true
                    s.sent
                }
                if (end) break
            }
            complete(s)
        } catch (e: FastError) { fail(s, e.code) }
        catch (e: IOException) {
            // Druhá strana mohla po svojom „áno“ už zavrieť; o výsledku rozhodne naše odosielanie.
            val deciding = synchronized(lock) { s.done || s.remote && s.local == true }
            if (deciding) s.finished.await(3, TimeUnit.SECONDS) else fail(s, if (c.timedOut) "timeout" else "closed")
        }
    }

    /** [code] je kód, ktorý používateľ videl. Ak ho medzitým nahradil iný, odpoveď neplatí. */
    fun answer(ok: Boolean, code: String) {
        val s = session?.takeIf { it.code == code.replace(" ", "") } ?: return
        val c = s.conn ?: return
        synchronized(lock) {
            if (s.done || s.stage != PairStage.COMPARE || s.local != null) return
            s.local = ok
            if (ok) s.stage = PairStage.WAITING
        }
        node.emit(Event.PairingChanged())
        node.run {
            try {
                c.send("ok" to ok)
                if (!ok) { fail(s, null); c.close(); return@run }
                if (synchronized(lock) { s.sent = true; s.remote }) complete(s)
            } catch (e: IOException) { fail(s, if (c.timedOut) "timeout" else "closed") }
        }
    }

    private fun complete(s: Session) {
        synchronized(lock) {
            if (s.done) return
            s.done = true
            node.remember(s.peer())
            if (session === s) session = null
        }
        s.finished.countDown()
        s.conn?.close()
        node.emit(Event.PairedWith(s.name))
        if (!s.incoming) node.syncLook(s.peer().fp)
    }

    /** [error] null = odmietol to sám používateľ, niet čo ukazovať. */
    private fun fail(s: Session, error: String?) {
        synchronized(lock) {
            if (s.done) return
            s.done = true
            if (s.incoming && s.nonceSent) {
                allUntil = nowMs() + pauseAll
                addrUntil[s.addr] = nowMs() + pauseAddr
            } else if (!s.incoming && s.code != null) allUntil = nowMs() + pauseAll      // cudzí kód nesmie hneď vystriedať vlastný
            s.stage = PairStage.FAILED
            s.error = error
            if ((error == null || s.incoming && s.code == null) && session === s) session = null
        }
        s.finished.countDown()
        if (error != null && (!s.incoming || s.code != null)) node.emit(Event.PairingChanged())
    }

    fun dismiss() {
        val s = session ?: return
        if (s.live) {
            if (s.stage == PairStage.COMPARE) return answer(false, s.code ?: "")
            fail(s, null)
            s.conn?.kill()
        }
        synchronized(lock) { if (session === s) session = null }
        node.emit(Event.PairingChanged())
    }

    fun stop() { session?.let { if (it.live && it.incoming) { fail(it, "closed"); it.conn?.kill() } } }
}

fun kindOf(s: String?) = if (s == "android") s else "windows"
