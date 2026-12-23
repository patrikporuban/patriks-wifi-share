package app.wifishare.engine

import java.nio.CharBuffer
import java.nio.charset.CharacterCodingException
import java.text.Normalizer

/** Pravidlá voliteľných schopností (časť 11), spoločné pre klienta aj server. */
internal object Extras {
    val known = setOf("note", "thumb", "find", "qr")
    const val NOTES_PER_MINUTE = 20
    const val THUMB_BYTES = 262_144
    const val THUMB_SOURCE = 100_000_000L
    val thumbSide = 64..512
    const val FOUND = 500

    /** Chýbajúce alebo nezmyselné `can` znamená, že zariadenie navyše nevie nič. */
    fun can(hello: Obj): Set<String> = (hello["can"] as? List<*>).orEmpty().filterIsInstance<String>().filterTo(LinkedHashSet()) { it in known }

    /** Text bez riadiacich znakov okrem nového riadka a tabulátora; null = prázdny, pridlhý alebo sa nedá zapísať v UTF-8. */
    fun note(raw: String?): String? {
        val t = raw?.filter { !it.isISOControl() || it == '\n' || it == '\t' } ?: return null
        val size = try { Charsets.UTF_8.newEncoder().encode(CharBuffer.wrap(t)).remaining() } catch (_: CharacterCodingException) { return null }
        return t.takeIf { size in 1..65_536 }
    }

    /** Hľadaný text v tvare na porovnanie, null = zlá dĺžka. */
    fun wanted(text: String?): String? = text?.takeIf { it.codePointCount(0, it.length) in 1..100 }?.let(::fold)

    /** Bez diakritiky a veľkosti písmen. Cez veľké písmená, aby sa ß rovnalo ss a obe podoby sigmy sebe. */
    fun fold(s: String): String {
        val plain = if (s.all { it.code < 128 }) s else Normalizer.normalize(s, Normalizer.Form.NFD).filter { it.category !in marks }
        return String(plain.uppercase().map { it.lowercaseChar() }.toCharArray())
    }

    private val marks = setOf(CharCategory.NON_SPACING_MARK, CharCategory.ENCLOSING_MARK, CharCategory.COMBINING_SPACING_MARK)

    fun isJpeg(b: ByteArray) = b.size > 3 && b[0] == 0xff.toByte() && b[1] == 0xd8.toByte() && b[2] == 0xff.toByte()
}

/** Obsah QR kódu. Adresa sa berie len ako čísla, nič sa neprekladá cez DNS. */
internal class QrCode(val addr: String, val port: Int, val fp: String, val secret: ByteArray) {
    companion object {
        private val form = Regex("wfs:1:([0-9.]{7,15}):([1-9][0-9]{0,4}):([0-9a-f]{64}):([0-9a-f]{32})")

        fun parse(text: String): QrCode? {
            val (addr, port, fp, secret) = form.matchEntire(text)?.destructured ?: return null
            val parts = addr.split('.')
            if (parts.size != 4 || parts.any { it.length !in 1..3 || it.length > 1 && it[0] == '0' || it.toInt() > 255 }) return null
            return QrCode(addr, port.toInt().takeIf { it <= 65535 } ?: return null, fp, Crypto.unhex(secret, 16)!!)
        }
    }
}