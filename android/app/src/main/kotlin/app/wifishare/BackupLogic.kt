package app.wifishare

import app.wifishare.engine.*
import java.io.ByteArrayInputStream
import java.io.ByteArrayOutputStream
import java.io.DataInputStream
import java.io.DataOutputStream
import java.time.Instant
import java.time.ZoneId
import java.time.ZoneOffset
import java.util.zip.CRC32

/** Rozhodovanie zálohy fotiek bez Androidu, aby sa dalo overiť testami. */

/** Nastavenie a posledný výsledok. Počítač určuje odtlačok [fp], nikdy meno ani adresa. [phone] je priečinok tohto telefónu, premenovanie telefónu ho nemení. */
data class BackupSet(
    val on: Boolean = false, val fp: String = "", val share: String = "", val phone: String = "", val videos: Boolean = false,
    val albums: Set<String> = emptySet(), val charging: Boolean = false,
    val last: Long = 0, val reason: String = "", val fails: Int = 0,
) {
    fun json(): Obj = mapOf("on" to on, "fp" to fp, "share" to share, "phone" to phone, "videos" to videos, "albums" to albums.toList(), "charging" to charging, "last" to last, "reason" to reason, "fails" to fails)

    companion object {
        /** Neúplné alebo poškodené nastavenie znamená vypnutú zálohu. */
        fun parse(o: Obj?): BackupSet {
            if (o == null) return BackupSet()
            val s = BackupSet(o.bool("on") == true, o.text("fp") ?: "", o.text("share") ?: "", o.text("phone") ?: "", o.bool("videos") == true,
                (o["albums"] as? List<*>).orEmpty().filterIsInstance<String>().toSet(), o.bool("charging") == true, o.long("last") ?: 0, o.text("reason") ?: "", (o.long("fails") ?: 0).coerceIn(0, 100).toInt())
            return if (s.fp.isEmpty() || s.share.isEmpty() || s.phone.isEmpty() || s.albums.isEmpty()) s.copy(on = false) else s
        }
    }
}

/* ---------- albumy ---------- */

/** Priečinok s fotkami. [path] ako ho vedie Android, napríklad DCIM/Camera/, preto prežije aj preinštalovanie. */
data class Album(val path: String, val photos: Int, val videos: Int) {
    fun count(withVideos: Boolean) = photos + if (withVideos) videos else 0
}
const val CAMERA = "DCIM/Camera/"

/** Fotoaparát je v zozname vždy a prvý, aj keď je zatiaľ prázdny, potom najväčšie. Vybrané z neho nezmiznú. */
fun albums(found: Collection<Album>, videos: Boolean, chosen: Set<String> = emptySet()): List<Album> {
    // Úložisko veľkosť písmen nerozlišuje, knižnica áno: ten istý priečinok v nej môže byť zapísaný dvoma spôsobmi.
    val all = found.groupBy { it.path.lowercase() }.mapValues { (_, same) -> Album(same.maxBy { it.photos + it.videos }.path, same.sumOf { it.photos }, same.sumOf { it.videos }) }
    return (listOf(CAMERA) + chosen + all.values.filter { it.count(videos) > 0 }.sortedWith(compareByDescending<Album> { it.count(videos) }.thenBy { it.path }).map { it.path })
        .distinctBy { it.lowercase() }.map { p -> all[p.lowercase()]?.copy(path = p) ?: Album(p, 0, 0) }
}

/** Všetky zápisy vybraných priečinkov, ktoré knižnica pozná. */
fun spellings(chosen: Set<String>, found: Collection<Album>): Set<String> {
    val want = chosen.map { it.lowercase() }.toSet()
    return chosen + found.map { it.path }.filter { it.lowercase() in want }
}

/** Názov albumu; pri rovnakých názvoch pomôže celá cesta. */
fun albumName(path: String, all: List<Album>): String {
    fun short(p: String) = p.trimEnd('/').substringAfterLast('/').ifEmpty { tr("Úložisko telefónu") }
    if (path == CAMERA) return tr("Fotoaparát")
    return if (all.count { short(it.path).equals(short(path), true) } > 1) path.trimEnd('/').replace("/", " / ") else short(path)
}

/* ---------- kam ---------- */

private fun month(ms: Long, z: ZoneId) = Instant.ofEpochMilli(ms).atZone(z).let { "${it.year}-${it.monthValue.toString().padStart(2, '0')}" }

/**
 * Mesiace, v ktorých fotka môže byť. Prvý je cieľ podľa času odfotenia, inak podľa času súboru; ďalšie sú pre prípad,
 * že ju telefón uložil v inom časovom pásme alebo vtedy ešte čas odfotenia nepoznal.
 */
fun months(taken: Long, mtime: Long, now: Long, zone: ZoneId): List<String> {
    val shot = taken.takeIf { it in 315_532_800_000..now + 2 * DAY }          // od roku 1980
    val times = listOfNotNull(shot, (mtime * 1000).coerceIn(0, 32_503_680_000_000))
    return (listOf(month(times[0], zone)) + times.flatMap { t -> listOf(month(t, zone), month(t, ZoneOffset.ofHours(-12)), month(t, ZoneOffset.ofHours(14))) }).distinct()
}

/** Rozdelí na dávky, aby sa po prerušení overovalo málo a veľké video šlo samo. */
fun <T> batches(all: List<T>, count: Int, bytes: Long, size: (T) -> Long): List<List<T>> {
    val out = ArrayList<MutableList<T>>()
    var sum = 0L
    for (x in all) {
        if (out.isEmpty() || out.last().size >= count || sum + size(x) > bytes) { out.add(ArrayList()); sum = 0 }
        out.last().add(x)
        sum += size(x)
    }
    return out
}

/* ---------- zoznam hotových ---------- */

/**
 * Čo je v počítači, podľa čísla v systémovej knižnici, veľkosti a času. Je to len skratka: keď chýba, je poškodený alebo patrí
 * inému cieľu či inej knižnici [key], začína sa prázdny a všetko sa overí v počítači.
 */
class DoneList(private val key: String, saved: ByteArray?) {
    private val rows = HashMap<Long, Long>()
    init { if (saved != null) try { read(saved) } catch (_: Exception) { rows.clear() } }
    val size get() = rows.size

    private fun stamp(size: Long, mtime: Long) = size xor (mtime shl 33)
    fun has(id: Long, size: Long, mtime: Long) = rows[id] == stamp(size, mtime)
    fun add(id: Long, size: Long, mtime: Long) { rows[id] = stamp(size, mtime) }

    fun bytes(): ByteArray {
        val body = ByteArrayOutputStream(rows.size * 16 + 256)
        DataOutputStream(body).run { writeInt(MAGIC); writeUTF(key); writeInt(rows.size); rows.forEach { (id, s) -> writeLong(id); writeLong(s) } }
        val b = body.toByteArray()
        DataOutputStream(body).writeLong(CRC32().apply { update(b) }.value)
        return body.toByteArray()
    }

    private fun read(b: ByteArray) {
        if (b.size < 18 || DataInputStream(ByteArrayInputStream(b, b.size - 8, 8)).readLong() != CRC32().apply { update(b, 0, b.size - 8) }.value) return
        DataInputStream(ByteArrayInputStream(b, 0, b.size - 8)).run {
            if (readInt() != MAGIC || readUTF() != key) return
            repeat(readInt()) { rows[readLong()] = readLong() }
        }
    }

    companion object { private const val MAGIC = 0x57464231 }
}

/* ---------- kedy ďalej a čo povedať ---------- */

private const val MINUTE = 60_000L
/** Dôvody, po ktorých sa samo nič neskúša, kým s tým niečo neurobíš. Iný priečinok sa nikdy nevyberá. */
val HELD = setOf("folder", "readonly", "permission", "lan")

/** Za koľko sa má pokračovať samo; null = až po zásahu používateľa. [soon] = niektorá fotka sa práve zapisuje. */
fun again(reason: String, fails: Int, soon: Boolean): Long? = when (reason) {
    in HELD -> null
    "" -> if (soon) MINUTE else DAY
    "some" -> DAY
    "system", "charging" -> MINUTE
    "user" -> 120 * MINUTE
    else -> minOf(120 * MINUTE, 15 * MINUTE shl fails.coerceIn(0, 4))
}

/** Prerušilo sa len spojenie, treba počkať na počítač. */
private val LOST = setOf("offline", "wifi", "closed", "timeout", "busy", "io", "cancelled")

/** Počítač je znova vidieť: smie sa skúsiť skôr než podľa [again]? [since] = koľko prešlo od posledného pokusu. */
fun back(reason: String, fails: Int, since: Long): Boolean = reason in LOST && since >= if (fails <= 1) 10_000 else MINUTE shl (fails - 2).coerceAtMost(4)

/** Prečo záloha čaká. Null, ak netreba povedať nič. */
fun backupWhy(reason: String): String? = when (reason) {
    "" -> null
    "offline", "wifi", "mismatch" -> tr("Počítač v tejto Wi-Fi nevidím. Pokračovať bude samo, keď ho nájdem.")
    "charging" -> tr("Čaká na nabíjanie.")
    "closed", "timeout", "busy", "io", "cancelled", "badrequest", "badpath" -> tr("Spojenie s počítačom sa prerušilo. Pokračovať bude samo.")
    "nospace" -> tr("V počítači nie je dosť miesta. Uvoľni ho, potom bude pokračovať samo.")
    "permission" -> tr("Chýba povolenie na fotky, záloha stojí.")
    "lan" -> tr("Chýba povolenie na zariadenia v okolí, záloha stojí.")
    "folder" -> tr("Priečinok počítač už nezdieľa, záloha stojí. Zdieľaj ho znova alebo vyber iný.")
    "readonly" -> tr("Do priečinka sa už nedá nahrávať, záloha stojí. Povoľ to v počítači alebo vyber iný priečinok.")
    "unpaired" -> tr("Počítač ťa už nemá medzi prepojenými. Zruš prepojenie a prepoj ich znova.")
    "some" -> tr("Niektoré súbory sa nedali prečítať. Skúsim ich znova o deň.")
    "user" -> tr("Zastavené. Pokračovať bude samo o dve hodiny alebo pri novej fotke.")
    "system" -> tr("Android zálohu prerušil. O chvíľu bude pokračovať samo.")
    else -> tr("Záloha sa nepodarila. Skúsim to znova neskôr.")
}
