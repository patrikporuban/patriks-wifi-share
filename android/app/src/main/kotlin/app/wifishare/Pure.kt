package app.wifishare

import java.io.DataInputStream
import java.io.IOException
import java.io.InputStream
import java.net.IDN

/** Rozhodovanie bez Androidu, aby sa dalo overiť testami. */

/* ---------- verzie ---------- */

private val VERSION = Regex("v?(\\d{1,4})\\.(\\d{1,2})\\.(\\d{1,2})")
private fun version(s: String?): List<Int>? = VERSION.matchEntire(s ?: "")?.groupValues?.drop(1)?.map { it.toInt() }

/** Číslo verzie z [tag], len ak je novšia než [mine]. Skladá sa z čísel, cudzí text sa ďalej nedostane. */
fun newer(tag: String?, mine: String?): String? {
    val a = version(tag) ?: return null
    val b = version(mine) ?: return null
    val i = a.indices.firstOrNull { a[it] != b[it] } ?: return null
    return if (a[i] > b[i]) a.joinToString(".") else null
}

const val DAY = 86_400_000L
/** Prešiel deň; čas z budúcnosti (posunuté hodiny) nesmie otázku zastaviť navždy. */
fun due(now: Long, at: Long) = now - at !in 0 until DAY

/* ---------- text a odkazy ---------- */

/** Najviac bajtov v jednom texte (PROTOCOL, časť 11). */
const val TEXT_MAX = 65536
fun fits(text: String) = text.length <= TEXT_MAX && text.toByteArray().size <= TEXT_MAX

private val LINK = Regex("(?i)\\bhttps?://[^\\s\\p{Z}\\p{C}<>\"]+")
private val HOST = Regex("[A-Za-z0-9._-]*[A-Za-z0-9][A-Za-z0-9._-]*|\\[[0-9A-Fa-f:.]+]")

/** Odkazy http a https v texte presne v tvare, v akom sa otvoria: samé ASCII, takže v nich nič nie je skryté. */
fun links(text: String, max: Int = 3): List<String> =
    LINK.findAll(text).mapNotNull { link(it.value) }.distinct().take(max).toList()

private fun link(raw: String): String? {
    var s = raw
    while (s.isNotEmpty() && (s.last() in ".,;:!?'“”‘’»" || s.last() == ')' && '(' !in s || s.last() == ']' && '[' !in s || s.last() == '}' && '{' !in s)) s = s.dropLast(1)
    if (s.length > 2000 || '\\' in s) return null
    val from = s.indexOf("://") + 3
    val to = s.indexOfAny(charArrayOf('/', '?', '#'), from).let { if (it < 0) s.length else it }
    val place = s.substring(from, to)
    if ('@' in place) return null                                  // https://banka.sk@inde.example vedie inam, než sa zdá
    val port = Regex(":\\d{1,5}$").find(place)?.value ?: ""
    val host = try { IDN.toASCII(place.removeSuffix(port)) } catch (_: IllegalArgumentException) { return null }
    if (!HOST.matches(host)) return null
    val rest = StringBuilder()
    for (b in s.substring(to).toByteArray()) { val c = b.toInt() and 255; if (c in 0x21..0x7e) rest.append(c.toChar()) else rest.append('%').append("%02X".format(c)) }
    return s.take(from).lowercase() + host + port + rest
}

/* ---------- QR ---------- */

/** Kód z tejto appky. Zvyšok overuje jadro. */
fun ourCode(text: String) = text.startsWith("wfs:1:")

/* ---------- súbory ---------- */

private val PICTURES = setOf("jpg", "jpeg", "jfif", "png", "webp", "gif", "bmp", "heic", "heif", "avif")
fun picture(name: String) = name.substringAfterLast('.', "").lowercase() in PICTURES

/** Bez položiek, ktoré sú v niektorom vybranom priečinku, inak by sa sťahovali dvakrát. */
fun outermost(paths: Collection<String>): List<String> {
    val all = paths.toSet()
    return all.filter { p -> generateSequence(p.substringBeforeLast('/', "")) { it.substringBeforeLast('/', "") }.takeWhile { it.isNotEmpty() }.none { it in all } }
}

/** Postupný JPEG, prekladané PNG a bezstratový WebP sa nedajú čítať po riadkoch, celé by sa rozbalili do pamäte. */
fun unpacksWhole(input: InputStream): Boolean = try {
    val d = DataInputStream(input.buffered())
    val head = d.readInt()
    if (head ushr 8 == 0xffd8ff) jpegWhole(d, head and 255) else when (head) {
        0x89504e47.toInt() -> { skip(d, 24); d.readUnsignedByte() == 1 }
        0x52494646 -> {
            skip(d, 8)
            when (d.readInt()) {
                0x5650384c -> true                                 // VP8L
                0x56503858 -> {                                    // VP8X: obraz je až v niektorom ďalšom bloku
                    var size = Integer.reverseBytes(d.readInt()).toLong() and 0xffffffffL
                    var whole: Boolean? = null
                    while (whole == null) {
                        skip(d, size + size % 2)
                        val kind = d.readInt()
                        size = Integer.reverseBytes(d.readInt()).toLong() and 0xffffffffL
                        if (kind == 0x5650384c || kind == 0x414e4d46) whole = true else if (kind == 0x56503820) whole = false
                    }
                    whole
                }
                else -> false
            }
        }
        else -> false
    }
} catch (_: IOException) { false }

private fun jpegWhole(d: DataInputStream, first: Int): Boolean {
    var kind = first
    while (true) {
        if (kind == 0xc2 || kind == 0xc6 || kind == 0xca || kind == 0xce) return true
        if (kind in 0xc0..0xcf && kind != 0xc4 && kind != 0xc8 && kind != 0xcc || kind == 0xd9 || kind == 0xda) return false
        skip(d, maxOf(0, d.readUnsignedShort() - 2).toLong())
        if (d.readUnsignedByte() != 0xff) return false
        do kind = d.readUnsignedByte() while (kind == 0xff)
    }
}

private fun skip(d: DataInputStream, n: Long) {
    var left = n
    while (left > 0) { val k = d.skip(left); if (k > 0) left -= k else { d.readByte(); left-- } }
}