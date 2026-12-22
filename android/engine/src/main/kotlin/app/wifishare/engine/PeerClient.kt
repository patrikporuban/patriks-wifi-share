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
        val h = ask(c, mapOf("op" to "hello", "v" to 1, "name" to node.name, "kind" to node.kind) + (node.port?.let { mapOf("port" to it) } ?: emptyMap()))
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

    /** `list` aj `tree`. Cesty od servera sa overujú rovnako ako cudzie požiadavky. */
    fun items(c: Conn, op: String, path: String, bad: (String) -> Unit = {}): List<Item> {
        val out = ArrayList<Item>()
        c.send("op" to op, "path" to path)
        while (true) {
            val o = check(c.readJson())
            val items = o.objects("items") ?: throw ProtocolError("items")
            val more = o.bool("more") == true
            if (more && items.isEmpty()) throw ProtocolError("empty page")
            for (x in items) {
                val name = x.text("name") ?: throw ProtocolError("name")
                val dir = x.bool("dir") == true
                val size = if (dir) 0 else x.long("size")?.takeIf { it >= 0 } ?: throw ProtocolError("size")
                val ok = if (op == "list") Paths.okPart(name) else try { Paths.parse(name).isNotEmpty() } catch (_: FastError) { false }
                if (!ok) { bad(Paths.cleanName(name)); continue }
                out.add(Item(name, dir, size, x.long("mtime") ?: 0, Mode.of(x.text("mode"))))
            }
            if (out.size > 200_000) throw ProtocolError("too many items")
            if (!more) return out
        }
    }

    /* ---------- prehliadač: jedno spojenie na zariadenie, po 15 s nečinnosti sa zavrie ---------- */

    private val cached = ConcurrentHashMap<String, Conn>()
    private val locks = ConcurrentHashMap<String, Any>()

    fun <T> control(fp: String, again: Boolean, f: (Conn) -> T): T = synchronized(locks.getOrPut(fp) { Any() }) {
        val old = cached.remove(fp)?.takeIf { !it.closed }
        if (old != null) try { return run(fp, old, f) } catch (e: IOException) { old.close(); if (!again) throw FastError(if (old.timedOut) "timeout" else "io") }
        val c = open(fp)
        try { run(fp, c, f) } catch (e: IOException) { c.close(); throw FastError(if (c.timedOut) "timeout" else "io") }
    }

    private fun <T> run(fp: String, c: Conn, f: (Conn) -> T): T {
        c.idle = 60_000
        c.touch()
        val r = try { f(c) } catch (e: FastError) { keep(fp, c); throw e }
        keep(fp, c)
        return r
    }

    private fun keep(fp: String, c: Conn) { c.idle = 15_000; c.touch(); cached[fp] = c }

    fun drop(fp: String) { cached.remove(fp)?.kill() }
    fun dropAll() { cached.keys.forEach(::drop) }
}
