package app.wifishare.engine

import java.util.Base64

/** Meno v mDNS (PROTOCOL, časť 3). */
object Label {
    /** DNS dovolí menu 63 bajtov, 40 znakov s diakritikou môže mať viac. */
    fun of(name: String): String {
        var n = name
        while (n.toByteArray().size > 63) n = n.dropLast(if (n.last().isLowSurrogate()) 2 else 1)
        return n.trimEnd()
    }

    /** Kľúč n, len ak meno nie je čisté ASCII. */
    fun hint(label: String): String? =
        if (label.all { it.code < 128 }) null else Base64.getUrlEncoder().withoutPadding().encodeToString(label.toByteArray())

    /** Windows vracia mená s diakritikou malými písmenami. Pravé sa použije, len ak ním meno začína; „ (2)“ ostane. */
    fun shown(instance: String, hint: String?): String {
        val real = try { String(Base64.getUrlDecoder().decode(hint ?: ""), Charsets.UTF_8) } catch (_: IllegalArgumentException) { "" }
        return if (real.length in 1..40 && instance.startsWith(real, ignoreCase = true)) real + instance.drop(real.length) else instance
    }
}