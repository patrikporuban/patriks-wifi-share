package app.wifishare.engine

import java.io.IOException
import java.net.Socket
import java.util.concurrent.ConcurrentHashMap

/** Odchádzajúce spojenia. Vlastné kódy: offline = nedá sa pripojiť, mismatch = iný odtlačok, než má byť. */
class PeerClient(private val node: Node) {
    private val codes = setOf("unpaired", "denied", "notfound", "exists", "badpath", "badrequest", "busy", "rejected", "timeout", "io", "nospace", "changed")

    /** [expect] null = anonymné spojenie na párovanie. */
    fun dial(addr: String, port: Int, expect: String?, early: (Conn) -> Unit = {}): Conn {
        val raw: Socket = try { node.connect(addr, port) } catch (_: IOException) { throw FastError("offline") }
        val c = Conn(raw, node.dog)
        early(c)
        // Keď sme server spoznali a aj tak zavrel, neprijal náš certifikát.
        var right: Boolean? = null
        try { c.handshake(node.tls.client(expect) { right = it }, true) }
        catch (_: IOException) { throw FastError(if (right == false) "mismatch" else if (right == true && expect != null && !c.timedOut) "unpaired" else "offline") }
        if (expect != null && c.peer?.let(Crypto::fp) != expect) { c.close(); throw FastError("mismatch") }
        return c
    }

    fun hello(c: Conn): Obj {
        val h = ask(c, mapOf("op" to "hello", "v" to 1, "name" to node.name, "kind" to node.kind, "can" to node.abilities) + (node.port?.let { mapOf("port" to it) } ?: emptyMap()))
        if (h.long("v") != 1L) throw FastError("badrequest")
        return h
    }

    /** Overené spojenie so spárovaným zariadením, už po pozdrave. */
    fun open(fp: String, early: (Conn) -> Unit = {}): Conn {
        var error = FastError("offline")
        for ((addr, port) in node.addresses(fp)) {
            val c = try { dial(addr, port, fp, early) } catch (e: FastError) {
                if (e.code == "mismatch") throw e                // niekto sa vydáva za naše zariadenie, to má používateľ vedieť
                error = e
                continue
            }
            return greet(fp, c, port)
        }
        throw error
    }

    private fun greet(fp: String, c: Conn, port: Int): Conn {
        try {
            // V TLS 1.3 sa o odmietnutí certifikátu dozvieme až pri prvom čítaní.
            val h = try { hello(c) } catch (_: IOException) { throw FastError(if (c.timedOut) "timeout" else "unpaired") }
            if (h.bool("paired") != true) throw FastError("unpaired")
            node.met(fp, h, c.addr, port)
            if (node.shareLook) h.child("look")?.let { if (node.adopt(it, tie = true)) push(c) }
            return c
        } catch (e: FastError) { c.close(); throw e } catch (e: IOException) { c.close(); throw e }
    }

    /** Pošle náš novší vzhľad. */
    fun push(c: Conn) { ask(c, mapOf("op" to "look", "look" to node.look.json())).child("look")?.let { node.adopt(it, tie = true) } }

    fun ask(c: Conn, req: Obj): Obj { c.send(req); return check(c.readJson()) }

    fun check(o: Obj): Obj {
        val e = o["err"] ?: return o
        throw FastError((e as? String)?.takeIf { it in codes } ?: "io")
    }

    /** Čo druhá strana neohlásila, to sa jej nesmie ani poslať. */
    fun able(fp: String, what: String) { if (what !in node.can(fp)) throw FastError("unsupported") }

    /** `list`, `tree` aj `find`, [more] sú ďalšie polia požiadavky a [last] dostane posledný rámec. Cesty od servera sa overujú rovnako ako cudzie požiadavky. */
    fun items(c: Conn, op: String, path: String, more: Obj = emptyMap(), last: (Obj) -> Unit = {}, bad: (String) -> Unit = {}): List<Item> {
        val out = ArrayList<Item>()
        c.send(mapOf("op" to op, "path" to path) + more)
        while (true) {
            val o = check(c.readJson())
            val items = o.objects("items") ?: throw ProtocolError("items")
            val next = o.bool("more") == true
            if (next && items.isEmpty()) throw ProtocolError("empty page")
            for (x in items) {
                val name = x.text("name") ?: throw ProtocolError("name")
                val dir = x.bool("dir") == true
                val size = if (dir) 0 else x.long("size")?.takeIf { it >= 0 } ?: throw ProtocolError("size")
                val ok = if (op == "list") Paths.okPart(name) else try { Paths.parse(name).isNotEmpty() } catch (_: FastError) { false }
                if (!ok) { bad(Paths.cleanName(name)); continue }
                out.add(Item(name, dir, size, x.long("mtime") ?: 0, Mode.of(x.text("mode"))))
            }
            if (out.size > 200_000) throw ProtocolError("too many items")
            if (!next) { last(o); return out }
        }
    }

    fun thumb(c: Conn, path: String, max: Int): ByteArray {
        val size = ask(c, mapOf("op" to "thumb", "path" to path, "max" to max)).long("size")
        if (size == null || size !in 1..Extras.THUMB_BYTES) throw ProtocolError("size")
        val out = ByteArray(size.toInt())
        var n = 0
        c.readData(size, ByteArray(minOf(out.size, 65_536))) { b, len -> b.copyInto(out, n, 0, len); n += len }
        if (c.readJson().bool("done") != true) throw ProtocolError("done")
        if (!Extras.isJpeg(out)) throw ProtocolError("jpeg")
        return out
    }

    private val searching = ConcurrentHashMap<String, Conn>()

    /** Vlastné spojenie na jedno hľadanie: zatvorením sa zastaví aj server, preto nové nemusí čakať na staré. */
    fun find(fp: String, path: String, text: String): Found {
        var mine: Conn? = null
        try {
            val c = open(fp) { mine = it; searching.put(fp, it)?.kill() }
            able(fp, "find")
            var cut = false
            val items = items(c, "find", path, mapOf("text" to text), { cut = it.bool("cut") == true })
            return Found(items.take(Extras.FOUND), cut || items.size > Extras.FOUND)
        } catch (e: Exception) {
            if (e !is IOException && e !is FastError) throw e
            val c = mine
            if (c != null && searching[fp].let { it != null && it !== c }) throw FastError("cancelled")
            throw e as? FastError ?: FastError(if (c?.timedOut == true) "timeout" else "io")
        } finally { mine?.let { searching.remove(fp, it); it.close() } }
    }

    /* ---------- prehliadač: jedno spojenie na zariadenie (a jedno na náhľady, [lane]), po 15 s nečinnosti sa zavrie ---------- */

    private val cached = ConcurrentHashMap<String, Conn>()
    private val locks = ConcurrentHashMap<String, Any>()

    fun <T> control(fp: String, again: Boolean, lane: String = "", f: (Conn) -> T): T = synchronized(locks.getOrPut(fp + lane) { Any() }) {
        // Čo sa nesmie zopakovať, to sa neposiela do spojenia, ktoré druhá strana medzitým zavrela.
        val old = cached.remove(fp + lane)?.takeIf { if (again) !it.closed else !it.gone() || run { it.close(); false } }
        if (old != null) try { return run(fp + lane, old, f) } catch (e: IOException) { old.close(); if (!again) throw FastError(if (old.timedOut) "timeout" else "io") }
        val c = open(fp)
        try { run(fp + lane, c, f) } catch (e: IOException) { c.close(); throw FastError(if (c.timedOut) "timeout" else "io") }
    }

    private fun <T> run(key: String, c: Conn, f: (Conn) -> T): T {
        c.idle = 60_000
        c.touch()
        val r = try { f(c) } catch (e: FastError) { keep(key, c); throw e }
        keep(key, c)
        return r
    }

    private fun keep(key: String, c: Conn) { c.idle = 15_000; c.touch(); cached[key] = c }

    /** Prázdny [fp] = všetky. */
    fun drop(fp: String) { for (m in listOf(cached, searching)) for (k in m.keys) if (k.startsWith(fp)) m.remove(k)?.kill() }
    fun dropAll() = drop("")
}
