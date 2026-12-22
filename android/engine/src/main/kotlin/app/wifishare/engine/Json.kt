package app.wifishare.engine

import java.nio.ByteBuffer
import java.nio.charset.CodingErrorAction

class JsonError(msg: String) : Exception(msg)

typealias Obj = Map<String, Any?>

/** Malý JSON bez knižnice: objekt = Map, pole = List, celé číslo = Long, inak Double. */
object Json {
    fun parse(bytes: ByteArray): Any? {
        val text = try {
            Charsets.UTF_8.newDecoder().onMalformedInput(CodingErrorAction.REPORT)
                .onUnmappableCharacter(CodingErrorAction.REPORT).decode(ByteBuffer.wrap(bytes)).toString()
        } catch (e: java.nio.charset.CharacterCodingException) { throw JsonError("utf-8") }
        return parse(text)
    }

    fun parse(text: String): Any? = Parser(text).run {
        val v = value(0)
        ws()
        if (i != s.length) throw JsonError("trailing")
        v
    }

    @Suppress("UNCHECKED_CAST")
    fun obj(bytes: ByteArray): Obj = parse(bytes) as? Obj ?: throw JsonError("not an object")

    fun write(v: Any?): String = StringBuilder().also { put(it, v) }.toString()
    fun bytes(v: Any?): ByteArray = write(v).toByteArray(Charsets.UTF_8)

    private fun put(o: StringBuilder, v: Any?) {
        when (v) {
            null -> o.append("null")
            is String -> str(o, v)
            is Boolean, is Int, is Long -> o.append(v)
            is Double -> if (v.isFinite()) o.append(v) else throw JsonError("number")
            is Map<*, *> -> {
                o.append('{')
                var first = true
                for ((k, x) in v) { if (!first) o.append(','); first = false; str(o, k as String); o.append(':'); put(o, x) }
                o.append('}')
            }
            is List<*> -> {
                o.append('[')
                for (n in v.indices) { if (n > 0) o.append(','); put(o, v[n]) }
                o.append(']')
            }
            else -> throw JsonError("type")
        }
    }

    private fun str(o: StringBuilder, s: String) {
        o.append('"')
        for ((i, c) in s.withIndex()) when {
            c == '"' -> o.append("\\\"")
            c == '\\' -> o.append("\\\\")
            c < ' ' || c == '\u007f' || lone(s, i) -> o.append("\\u").append(c.code.toString(16).padStart(4, '0'))
            else -> o.append(c)
        }
        o.append('"')
    }

    private fun lone(s: String, i: Int): Boolean = when {
        s[i].isHighSurrogate() -> i + 1 >= s.length || !s[i + 1].isLowSurrogate()
        s[i].isLowSurrogate() -> i == 0 || !s[i - 1].isHighSurrogate()
        else -> false
    }

    private class Parser(val s: String) {
        var i = 0
        fun ws() { while (i < s.length && (s[i] == ' ' || s[i] == '\t' || s[i] == '\n' || s[i] == '\r')) i++ }
        fun bad(): Nothing = throw JsonError("syntax")
        fun peek(): Char = if (i < s.length) s[i] else bad()
        fun expect(c: Char) { if (peek() != c) bad(); i++ }

        fun value(depth: Int): Any? {
            if (depth > 32) bad()
            ws()
            return when (val c = peek()) {
                '{' -> map(depth)
                '[' -> list(depth)
                '"' -> string()
                't' -> word("true", true)
                'f' -> word("false", false)
                'n' -> word("null", null)
                else -> if (c == '-' || c in '0'..'9') number() else bad()
            }
        }

        fun map(depth: Int): Obj {
            i++
            val m = LinkedHashMap<String, Any?>()
            ws()
            if (peek() == '}') { i++; return m }
            while (true) {
                ws(); val k = string(); ws(); expect(':')
                m[k] = value(depth + 1)
                ws()
                if (peek() == ',') { i++; continue }
                expect('}'); return m
            }
        }

        fun list(depth: Int): List<Any?> {
            i++
            val l = ArrayList<Any?>()
            ws()
            if (peek() == ']') { i++; return l }
            while (true) {
                l.add(value(depth + 1))
                ws()
                if (peek() == ',') { i++; continue }
                expect(']'); return l
            }
        }

        fun word(w: String, v: Any?): Any? { if (!s.startsWith(w, i)) bad(); i += w.length; return v }

        fun number(): Any {
            val from = i
            if (peek() == '-') i++
            if (peek() == '0') i++ else digits()
            var whole = true
            if (i < s.length && s[i] == '.') { whole = false; i++; digits() }
            if (i < s.length && (s[i] == 'e' || s[i] == 'E')) {
                whole = false; i++
                if (peek() == '+' || peek() == '-') i++
                digits()
            }
            val t = s.substring(from, i)
            return if (whole) t.toLongOrNull() ?: t.toDouble() else t.toDouble()
        }

        fun digits() { if (peek() !in '0'..'9') bad(); while (i < s.length && s[i] in '0'..'9') i++ }

        fun string(): String {
            expect('"')
            val from = i
            while (true) {                                  // väčšina textov nemá žiadne \
                val c = peek()
                if (c == '"') return s.substring(from, i++)
                if (c < ' ') bad()
                if (c == '\\') break
                i++
            }
            val o = StringBuilder(s.substring(from, i))
            while (true) {
                val c = peek(); i++
                when {
                    c == '"' -> return o.toString()
                    c < ' ' -> bad()
                    c != '\\' -> o.append(c)
                    else -> when (val e = peek().also { i++ }) {
                        '"', '\\', '/' -> o.append(e)
                        'b' -> o.append('\b')
                        'f' -> o.append('\u000c')
                        'n' -> o.append('\n')
                        'r' -> o.append('\r')
                        't' -> o.append('\t')
                        'u' -> {
                            if (i + 4 > s.length) bad()
                            var x = 0
                            repeat(4) { val d = Character.digit(s[i++], 16); if (d < 0) bad(); x = x * 16 + d }
                            o.append(x.toChar())
                        }
                        else -> bad()
                    }
                }
            }
        }
    }
}

fun Obj.text(k: String): String? = this[k] as? String
fun Obj.long(k: String): Long? = this[k] as? Long
fun Obj.bool(k: String): Boolean? = this[k] as? Boolean
@Suppress("UNCHECKED_CAST")
fun Obj.child(k: String): Obj? = this[k] as? Obj
@Suppress("UNCHECKED_CAST")
fun Obj.objects(k: String): List<Obj>? = (this[k] as? List<*>)?.takeIf { l -> l.all { it is Map<*, *> } } as List<Obj>?
