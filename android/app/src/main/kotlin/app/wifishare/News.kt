package app.wifishare

import android.content.Context
import android.content.Intent
import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import android.net.Uri
import app.wifishare.engine.Json
import app.wifishare.engine.JsonError
import app.wifishare.engine.text
import java.io.ByteArrayOutputStream
import java.io.IOException
import java.net.URL
import javax.net.ssl.HttpsURLConnection

/** Jediné spojenie do internetu: číslo poslednej verzie. Nič nesťahuje ani neinštaluje. */
object News {
    private const val ASK = "https://api.github.com/repos/patrikporuban/patriks-wifi-share/releases/latest"
    /** Pevná adresa, nikdy nie z odpovede. */
    private const val PAGE = "https://github.com/patrikporuban/patriks-wifi-share/releases/latest"
    private const val LIMIT = 512 * 1024

    /** Predvolená sieť telefónu, len ak má internet a neplatí sa za dáta. Sockety zdieľania sú viazané zvlášť, toto sa ich netýka. */
    fun network(c: Context): Network? {
        val cm = c.getSystemService(ConnectivityManager::class.java)
        val n = cm.activeNetwork ?: return null
        val caps = cm.getNetworkCapabilities(n) ?: return null
        return n.takeIf { caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_VALIDATED) && caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_NOT_METERED) }
    }

    /** Označenie posledného vydania, null = nepodarilo sa. Trvá najviac asi pol minúty. */
    fun latest(n: Network): String? {
        val c = try { n.openConnection(URL(ASK)) as HttpsURLConnection } catch (_: IOException) { return null }
        try {
            c.connectTimeout = 10_000
            c.readTimeout = 10_000
            c.instanceFollowRedirects = false
            c.useCaches = false
            c.setRequestProperty("User-Agent", "WiFiShare")            // predvolený by prezradil model telefónu
            c.setRequestProperty("Accept", "application/vnd.github+json")
            if (c.responseCode != 200) return null
            val end = System.nanoTime() + 15_000_000_000
            val out = ByteArrayOutputStream()
            val buf = ByteArray(8192)
            c.inputStream.use { i -> while (true) { val k = i.read(buf); if (k < 0) break; out.write(buf, 0, k); if (out.size() > LIMIT || System.nanoTime() > end) return null } }
            return Json.obj(out.toByteArray()).text("tag_name")
        } catch (_: IOException) { return null } catch (_: JsonError) { return null } catch (_: RuntimeException) { return null }
        finally { c.disconnect() }
    }

    fun show(c: Context) = browse(c, PAGE)
}

/** Otvorí adresu v prehliadači. False = nemá ju čo otvoriť. */
fun browse(c: Context, url: String): Boolean =
    try { c.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url)).addCategory(Intent.CATEGORY_BROWSABLE).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)); true } catch (_: RuntimeException) { false }