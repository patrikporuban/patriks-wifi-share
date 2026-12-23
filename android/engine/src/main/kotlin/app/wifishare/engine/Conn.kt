package app.wifishare.engine

import java.io.EOFException
import java.io.IOException
import java.io.InputStream
import java.net.Socket
import java.net.SocketTimeoutException
import java.security.Principal
import java.security.PrivateKey
import java.security.cert.CertificateException
import java.security.cert.X509Certificate
import java.util.concurrent.ConcurrentHashMap
import javax.net.ssl.SSLContext
import javax.net.ssl.SSLEngine
import javax.net.ssl.SSLPeerUnverifiedException
import javax.net.ssl.SSLSocket
import javax.net.ssl.X509ExtendedKeyManager
import javax.net.ssl.X509ExtendedTrustManager

const val MAX_FRAME = 1 shl 20
const val CHUNK = 256 * 1024

/** Druhá strana porušila protokol, spojenie sa zavrie. */
class ProtocolError(msg: String) : IOException(msg)

internal fun nowMs(): Long = System.nanoTime() / 1_000_000

/** Zatvára spojenia po termíne. Časový limit na sockete by nezachytil zaseknutý zápis. */
class Watchdog {
    private val conns = ConcurrentHashMap.newKeySet<Conn>()
    @Volatile private var alive = true

    init {
        Thread {
            while (alive) {
                try { Thread.sleep(250) } catch (_: InterruptedException) {}
                val now = nowMs()
                for (c in conns) if (now > c.deadline || now > c.lifeEnd) { c.timedOut = true; c.kill() }
            }
        }.apply { isDaemon = true; name = "wfs-watchdog"; start() }
    }

    fun add(c: Conn) { conns.add(c) }
    fun remove(c: Conn) { conns.remove(c) }
    fun stop() { alive = false }
}

/** Jedno TLS spojenie s rámcami J a D (časť 5 protokolu). */
class Conn(private val raw: Socket, private val dog: Watchdog) {
    @Volatile internal var deadline = nowMs() + 10_000
    @Volatile internal var lifeEnd = Long.MAX_VALUE
    @Volatile var timedOut = false; internal set
    @Volatile var closed = false; private set
    @Volatile var idle = 120_000L
    /** Odtlačok druhej strany, null = neposlala certifikát. */
    var peer: X509Certificate? = null; private set
    val addr: String get() = raw.inetAddress?.hostAddress ?: ""

    private lateinit var tls: SSLSocket
    private lateinit var input: InputStream
    private val head = ByteArray(5)
    /** Bajt prečítaný dopredu pri zisťovaní, či druhá strana ešte počúva; -1 = žiadny. */
    private var ahead = -1
    private val out = ByteArray(5 + CHUNK)
    private val outLock = Any()

    fun handshake(ctx: SSLContext, client: Boolean) {
        dog.add(this)
        try {
            raw.tcpNoDelay = true
            tls = ctx.socketFactory.createSocket(raw, addr, raw.port, true) as SSLSocket
            tls.useClientMode = client
            tls.enabledProtocols = arrayOf("TLSv1.3")
            if (!client) tls.wantClientAuth = true
            tls.startHandshake()
            if (tls.session.protocol != "TLSv1.3") throw ProtocolError("tls")
            peer = try { tls.session.peerCertificates.firstOrNull() as? X509Certificate } catch (_: SSLPeerUnverifiedException) { null }
            input = tls.inputStream
            touch()
        } catch (e: Exception) { kill(); throw e }
    }

    fun touch(ms: Long = idle) { deadline = nowMs() + ms }

    private fun readFully(buf: ByteArray, off: Int, len: Int) {
        var n = 0
        if (ahead >= 0 && len > 0) { buf[off] = ahead.toByte(); ahead = -1; n = 1 }
        while (n < len) {
            val r = input.read(buf, off + n, len - n)
            if (r < 0) throw EOFException()
            n += r
        }
    }

    /** Zavrela to medzitým druhá strana? Len z vlákna, ktoré spojenie obsluhuje, a len medzi rámcami. */
    fun gone(): Boolean {
        if (closed) return true
        if (ahead >= 0) return false
        return try { tls.soTimeout = 1; ahead = input.read(); ahead < 0 }
        catch (_: SocketTimeoutException) { false } catch (_: IOException) { true }
        finally { try { tls.soTimeout = 0 } catch (_: IOException) {} }
    }

    /** Hlavička ďalšieho rámca. Dĺžka sa overí skôr, než sa pre ňu čokoľvek vyhradí. */
    private fun header(type: Char): Int {
        readFully(head, 0, 5)
        val len = (head[1].toInt() and 255 shl 24) or (head[2].toInt() and 255 shl 16) or (head[3].toInt() and 255 shl 8) or (head[4].toInt() and 255)
        if (head[0].toInt() != type.code) throw ProtocolError("frame type")
        if (len !in 1..MAX_FRAME) throw ProtocolError("frame length")
        return len
    }

    fun readJson(): Obj {
        val buf = ByteArray(header('J'))
        readFully(buf, 0, buf.size)
        touch()
        return try { Json.obj(buf) } catch (e: JsonError) { throw ProtocolError("json") }
    }

    /** Presne [total] bajtov v rámcoch D. */
    fun readData(total: Long, buf: ByteArray, sink: (ByteArray, Int) -> Unit) {
        var left = total
        while (left > 0) {
            var frame = header('D')
            if (frame > left) throw ProtocolError("too much data")
            left -= frame
            while (frame > 0) {
                val n = minOf(frame, buf.size)
                readFully(buf, 0, n)
                touch()
                sink(buf, n)
                frame -= n
            }
        }
        touch()
    }

    fun send(vararg pairs: Pair<String, Any?>) = send(mapOf(*pairs))

    fun send(o: Obj) {
        val b = Json.bytes(o)
        if (b.size > MAX_FRAME) throw ProtocolError("frame too big")
        synchronized(outLock) {
            if (b.size <= CHUNK) { b.copyInto(out, 5); frame('J', b.size) }
            else {
                val whole = ByteArray(5 + b.size)
                b.copyInto(whole, 5); putHead(whole, 'J', b.size)
                tls.outputStream.write(whole)
            }
        }
        touch()
    }

    /** [fill] vloží najviac [CHUNK] bajtov od pozície 5 a vráti ich počet. */
    fun sendData(fill: (ByteArray, Int, Int) -> Int): Int = synchronized(outLock) {
        val n = fill(out, 5, CHUNK)
        if (n > 0) { frame('D', n); touch() }
        n
    }

    private fun putHead(b: ByteArray, type: Char, len: Int) {
        b[0] = type.code.toByte()
        for (i in 0..3) b[1 + i] = (len shr (24 - 8 * i)).toByte()
    }

    private fun frame(type: Char, len: Int) { putHead(out, type, len); tls.outputStream.write(out, 0, 5 + len) }

    /** Slušné zatvorenie z vlákna, ktoré spojenie obsluhuje. */
    fun close() {
        if (closed) return
        touch(2_000)
        try { if (::tls.isInitialized) tls.close() } catch (_: Exception) {}
        kill()
    }

    /** Okamžité zatvorenie z ľubovoľného vlákna. */
    fun kill() {
        closed = true
        dog.remove(this)
        try { raw.shutdownInput() } catch (_: Exception) {}
        try { raw.shutdownOutput() } catch (_: Exception) {}
        try { raw.close() } catch (_: Exception) {}
    }
}

/** Kontexty TLS. O dôvere rozhoduje len odtlačok certifikátu, nikdy nie vydavateľ ani platnosť. */
class Tls(private val identity: Identity) {
    fun server(trusted: (String) -> Boolean): SSLContext = context(true) { trusted(Crypto.fp(it)) }

    /** Nový kontext na každé spojenie, aby sa neobnovovali staré relácie. [expect] null = párovanie. */
    fun client(expect: String?, seen: (Boolean) -> Unit = {}): SSLContext =
        context(expect != null) { (if (expect == null) Crypto.isP256(it.publicKey) else Crypto.fp(it) == expect).also(seen) }

    private fun context(present: Boolean, ok: (X509Certificate) -> Boolean): SSLContext =
        SSLContext.getInstance("TLSv1.3").apply { init(arrayOf(Keys(present)), arrayOf(Trust(ok)), Crypto.random) }

    private inner class Keys(private val present: Boolean) : X509ExtendedKeyManager() {
        private fun alias(types: Array<out String>?) = if (present && types?.any { it.startsWith("EC") } == true) "me" else null
        override fun chooseClientAlias(t: Array<out String>?, i: Array<out Principal>?, s: Socket?) = alias(t)
        override fun chooseServerAlias(t: String?, i: Array<out Principal>?, s: Socket?) = alias(t?.let { arrayOf(it) })
        override fun chooseEngineClientAlias(t: Array<out String>?, i: Array<out Principal>?, e: SSLEngine?) = alias(t)
        override fun chooseEngineServerAlias(t: String?, i: Array<out Principal>?, e: SSLEngine?) = alias(t?.let { arrayOf(it) })
        override fun getClientAliases(t: String?, i: Array<out Principal>?) = alias(t?.let { arrayOf(it) })?.let { arrayOf(it) }
        override fun getServerAliases(t: String?, i: Array<out Principal>?) = getClientAliases(t, i)
        override fun getCertificateChain(alias: String?): Array<X509Certificate> = arrayOf(identity.cert)
        override fun getPrivateKey(alias: String?): PrivateKey = identity.key
    }

    private class Trust(private val ok: (X509Certificate) -> Boolean) : X509ExtendedTrustManager() {
        private fun check(chain: Array<out X509Certificate>?) {
            if (chain.isNullOrEmpty() || !ok(chain[0])) throw CertificateException("unknown device")
        }
        override fun checkClientTrusted(c: Array<out X509Certificate>?, a: String?) = check(c)
        override fun checkClientTrusted(c: Array<out X509Certificate>?, a: String?, s: Socket?) = check(c)
        override fun checkClientTrusted(c: Array<out X509Certificate>?, a: String?, e: SSLEngine?) = check(c)
        override fun checkServerTrusted(c: Array<out X509Certificate>?, a: String?) = check(c)
        override fun checkServerTrusted(c: Array<out X509Certificate>?, a: String?, s: Socket?) = check(c)
        override fun checkServerTrusted(c: Array<out X509Certificate>?, a: String?, e: SSLEngine?) = check(c)
        override fun getAcceptedIssuers(): Array<X509Certificate> = emptyArray()
    }
}
