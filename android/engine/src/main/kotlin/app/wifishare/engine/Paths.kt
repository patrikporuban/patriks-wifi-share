package app.wifishare.engine

/** Chyba s kódom z protokolu. `offline` a `mismatch` vznikajú len u klienta. */
class FastError(val code: String, msg: String? = null) : Exception(msg ?: code)

object Paths {
    val windows = java.io.File.separatorChar == '\\'
    private val reserved = Regex("(?i)(CON|PRN|AUX|NUL|CONIN\\$|CONOUT\\$|(COM|LPT)[0-9\u00b9\u00b2\u00b3])\\s*(\\..*)?")

    fun isPart(name: String) = name.startsWith(".wfs-", true) && name.endsWith(".part", true)

    fun okPart(p: String, win: Boolean = windows): Boolean {
        if (p.isEmpty() || p == "." || p == ".." || isPart(p)) return false
        var bytes = 0
        var i = 0
        while (i < p.length) {
            val c = p.codePointAt(i)
            if (c < 0x20 || c in 0x7f..0x9f || c == '/'.code || c == '\\'.code || c in 0xd800..0xdfff) return false
            if (win && c < 128 && c.toChar() in "<>:\"|?*") return false
            bytes += if (c < 0x80) 1 else if (c < 0x800) 2 else if (c < 0x10000) 3 else 4
            i += Character.charCount(c)
        }
        return bytes <= 255 && !(win && (p.last() == '.' || p.last() == ' ' || reserved.matches(p)))
    }

    /** "" = koreň. Neplatná cesta vyhodí badpath. */
    fun parse(path: String, win: Boolean = windows): List<String> {
        if (path.isEmpty()) return emptyList()
        if (path.length > 64 * 256) throw FastError("badpath")
        val parts = path.split('/')
        if (parts.size > 64 || !parts.all { okPart(it, win) }) throw FastError("badpath")
        return parts
    }

    /** Mená zo siete sú nedôveryhodné: bez riadiacich a neviditeľných znakov, najviac 40. */
    fun cleanName(s: String?): String {
        val t = (s ?: "").filter { !it.isISOControl() && it.category != CharCategory.FORMAT && it != '\u2028' && it != '\u2029' }
        var n = minOf(40, t.length)
        if (n > 0 && n < t.length && t[n - 1].isHighSurrogate()) n--
        return t.take(n).trim().ifEmpty { "Zariadenie" }
    }
}
