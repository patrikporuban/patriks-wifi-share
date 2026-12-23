package app.wifishare.engine

import java.io.ByteArrayInputStream
import java.io.ByteArrayOutputStream
import java.math.BigInteger
import java.security.AlgorithmParameters
import java.security.MessageDigest
import java.security.PrivateKey
import java.security.PublicKey
import java.security.SecureRandom
import java.security.Signature
import java.security.cert.CertificateFactory
import java.security.cert.X509Certificate
import java.security.interfaces.ECPublicKey
import java.security.spec.ECGenParameterSpec
import java.security.spec.ECParameterSpec
import javax.crypto.Mac
import javax.crypto.spec.SecretKeySpec

/** Kľúč a certifikát zariadenia. Na telefóne kľúč neopustí AndroidKeyStore. */
class Identity(val key: PrivateKey, val cert: X509Certificate) {
    val fp: String = Crypto.fp(cert)
}

object Crypto {
    val random = SecureRandom()

    fun sha256(vararg parts: ByteArray): ByteArray =
        MessageDigest.getInstance("SHA-256").run { parts.forEach(::update); digest() }

    fun hex(b: ByteArray): String = buildString(b.size * 2) {
        for (x in b) { append("0123456789abcdef"[x.toInt() shr 4 and 15]); append("0123456789abcdef"[x.toInt() and 15]) }
    }

    /** null, ak to nie je presne [size] bajtov malými šestnástkovými číslicami. */
    fun unhex(s: String?, size: Int): ByteArray? {
        if (s == null || s.length != size * 2 || s.any { it !in '0'..'9' && it !in 'a'..'f' }) return null
        return ByteArray(size) { (Character.digit(s[it * 2], 16) * 16 + Character.digit(s[it * 2 + 1], 16)).toByte() }
    }

    fun fp(cert: X509Certificate): String = hex(sha256(cert.encoded))
    fun nonce(): ByteArray = ByteArray(32).also(random::nextBytes)
    fun commit(na: ByteArray): ByteArray = sha256("wfs-commit".toByteArray(), na)

    fun code(fpA: ByteArray, fpB: ByteArray, na: ByteArray, nb: ByteArray): String {
        val h = sha256("wfs-code".toByteArray(), fpA, fpB, na, nb)
        return BigInteger(1, h.copyOf(8)).mod(BigInteger.valueOf(1_000_000)).toString().padStart(6, '0')
    }

    /** Dôkaz, že klient videl QR kód (časť 11). */
    fun proof(secret: ByteArray, fpA: ByteArray, fpB: ByteArray): ByteArray = Mac.getInstance("HmacSHA256").run {
        init(SecretKeySpec(secret, "HmacSHA256"))
        update("wfs-qr".toByteArray()); update(fpA); update(fpB)
        doFinal()
    }

    fun partName(peerFp: String, target: String, size: Long, mtime: Long): String =
        ".wfs-" + hex(sha256("$peerFp\n$target\n$size\n$mtime".toByteArray())).take(16) + ".part"

    private val p256: ECParameterSpec by lazy {
        AlgorithmParameters.getInstance("EC").run { init(ECGenParameterSpec("secp256r1")); getParameterSpec(ECParameterSpec::class.java) }
    }

    fun isP256(k: PublicKey): Boolean = k is ECPublicKey && k.params.run {
        order == p256.order && curve.a == p256.curve.a && curve.b == p256.curve.b && curve.field == p256.curve.field && generator == p256.generator
    }

    fun parseCert(der: ByteArray): X509Certificate? = try {
        (CertificateFactory.getInstance("X.509").generateCertificate(ByteArrayInputStream(der)) as X509Certificate)
            .takeIf { isP256(it.publicKey) && it.encoded.contentEquals(der) }
    } catch (e: Exception) { null }

    /**
     * Certifikát podpísaný sám sebou. Dôležitý je len jeho odtlačok, preto stačí minimum polí.
     * Meno je náhodné: OpenSSL hľadá dôveryhodné certifikáty podľa neho a rovnaké by sa plietli.
     */
    fun selfSigned(key: PrivateKey, pub: PublicKey): X509Certificate {
        val alg = der(0x30, oid(1, 2, 840, 10045, 4, 3, 2))
        val name = der(0x30, der(0x31, der(0x30, oid(2, 5, 4, 3), der(0x0c, "wfs-${hex(ByteArray(8).also(random::nextBytes))}".toByteArray()))))
        val validity = der(0x30, der(0x17, "200101000000Z".toByteArray()), der(0x17, "491231235959Z".toByteArray()))
        val serial = ByteArray(16).also(random::nextBytes).also { it[0] = (it[0].toInt() and 0x3f or 0x40).toByte() }
        val ski = MessageDigest.getInstance("SHA-1").digest(pub.encoded)
        val ext = der(0xa3, der(0x30,
            der(0x30, oid(2, 5, 29, 19), der(0x01, byteArrayOf(-1)), der(0x04, der(0x30))),
            der(0x30, oid(2, 5, 29, 14), der(0x04, der(0x04, ski)))))
        val tbs = der(0x30, der(0xa0, der(0x02, byteArrayOf(2))), der(0x02, serial), alg, name, validity, name, pub.encoded, ext)
        val sig = Signature.getInstance("SHA256withECDSA").run { initSign(key); update(tbs); sign() }
        val out = der(0x30, tbs, alg, der(0x03, byteArrayOf(0), sig))
        return CertificateFactory.getInstance("X.509").generateCertificate(ByteArrayInputStream(out)) as X509Certificate
    }

    private fun der(tag: Int, vararg parts: ByteArray): ByteArray {
        val n = parts.sumOf { it.size }
        val o = ByteArrayOutputStream(n + 4)
        o.write(tag)
        when {
            n < 128 -> o.write(n)
            n < 256 -> { o.write(0x81); o.write(n) }
            else -> { o.write(0x82); o.write(n shr 8); o.write(n) }
        }
        parts.forEach { o.write(it, 0, it.size) }
        return o.toByteArray()
    }

    private fun oid(vararg n: Int): ByteArray {
        val o = ByteArrayOutputStream()
        o.write(n[0] * 40 + n[1])
        for (x in n.drop(2)) {
            var shift = 28
            while (shift > 0 && x shr shift == 0) shift -= 7
            while (shift > 0) { o.write(x shr shift and 127 or 128); shift -= 7 }
            o.write(x and 127)
        }
        return der(0x06, o.toByteArray())
    }
}
