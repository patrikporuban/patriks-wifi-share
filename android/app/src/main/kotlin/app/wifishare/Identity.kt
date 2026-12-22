package app.wifishare

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import app.wifishare.engine.Crypto
import app.wifishare.engine.Identity
import java.io.File
import java.security.KeyPairGenerator
import java.security.KeyStore
import java.security.PrivateKey
import java.security.spec.ECGenParameterSpec

/** Súkromný kľúč ostáva v AndroidKeyStore, appka má len odkaz naň. Certifikát je verejný, stačí mu súbor. */
object Keys {
    private const val ALIAS = "device"

    /** Druhá hodnota je true, ak vznikla nová identita a staré prepojenia už neplatia. */
    fun load(ctx: Context): Pair<Identity, Boolean> {
        val file = File(ctx.noBackupFilesDir, "identity.der")
        val ks = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
        val key = try { ks.getKey(ALIAS, null) as? PrivateKey } catch (_: Exception) { null }
        val cert = if (file.exists()) Crypto.parseCert(file.readBytes()) else null
        if (key != null && cert != null && ks.getCertificate(ALIAS)?.publicKey?.encoded.contentEquals(cert.publicKey.encoded)) return Identity(key, cert) to false

        val spec = KeyGenParameterSpec.Builder(ALIAS, KeyProperties.PURPOSE_SIGN)
            .setAlgorithmParameterSpec(ECGenParameterSpec("secp256r1"))
            // Conscrypt si odtlačok pri TLS počíta sám a žiada podpis hotového (NONE)
            .setDigests(KeyProperties.DIGEST_NONE, KeyProperties.DIGEST_SHA256)
            .build()
        val pair = KeyPairGenerator.getInstance(KeyProperties.KEY_ALGORITHM_EC, "AndroidKeyStore").run { initialize(spec); generateKeyPair() }
        val fresh = Crypto.selfSigned(pair.private, pair.public)
        file.writeBytes(fresh.encoded)
        return Identity(pair.private, fresh) to true
    }
}
