package app.wifishare.engine

enum class Mode(val id: String) {
    READ("read"), UPLOAD("upload"), FULL("full");
    companion object { fun of(s: String?) = entries.firstOrNull { it.id == s } }
}

class Share(val id: String, val name: String, val mode: Mode, val fs: Fs)

/** [addr] a [port] sú miesto, kde bolo zariadenie naposledy. Nič nedokazujú, len kam skúsiť zavolať. */
data class Paired(val fp: String, val cert: String, val name: String, val kind: String, val pairedAt: Long,
                  val addr: String? = null, val port: Int = 0)

data class Look(val theme: String = "royal", val background: String = "dots", val sounds: Boolean = true, val at: Long = 0) {
    fun json(): Obj = mapOf("theme" to theme, "background" to background, "sounds" to sounds, "at" to at)
    companion object {
        val THEMES = listOf("royal", "midnight", "lagoon", "forest", "dusk", "graphite")
        val BACKGROUNDS = listOf("none", "dots", "waves", "veil")
        /** Neznáme hodnoty sa nahradia vlastnými, čas z budúcnosti sa neberie. */
        fun parse(o: Obj?, mine: Look, now: Long): Look? {
            val at = o?.long("at") ?: return null
            if (at < 0 || at > now + 86_400) return null
            return Look(o.text("theme")?.takeIf { it in THEMES } ?: mine.theme,
                o.text("background")?.takeIf { it in BACKGROUNDS } ?: mine.background, o.bool("sounds") ?: mine.sounds, at)
        }
    }
}

class Nearby(val id: String, val name: String, val kind: String, val addr: String, val port: Int)

/** Položka v prehliadači; [mode] majú len samotné zdieľané priečinky. */
class Item(val name: String, val dir: Boolean, val size: Long, val mtime: Long, val mode: Mode? = null)

/** Výsledok hľadania; [cut] = server skončil skôr, než prešiel všetko. */
class Found(val items: List<Item>, val cut: Boolean)

enum class PairStage { CONNECTING, COMPARE, WAITING, FAILED }
class PairView(val name: String, val kind: String, val incoming: Boolean, val stage: PairStage, val code: String?, val error: String?)

/** Čo práve robí pripojené zariadenie; ak prenáša oboma smermi, sú to dva riadky. Smer je z jeho pohľadu: down = sťahuje si. */
class Client(val fp: String, val name: String, val kind: String, val share: String?, val file: String?,
             val up: Boolean, val percent: Int?, val active: Boolean, val rate: Long = 0)

enum class TState { RUNNING, DONE, FAILED, CANCELLED }
class TransferView(val id: String, val fp: String, val up: Boolean, val state: TState, val name: String, val files: Int,
                   val filesDone: Int, val bytes: Long, val bytesDone: Long, val rate: Long, val skipped: Int,
                   val errors: List<Pair<String, String>>)

sealed class Event {
    class LookChanged(val look: Look) : Event()
    class PairRequest(val name: String) : Event()
    class PairingChanged : Event()
    class PairedWith(val name: String) : Event()
    class Unpaired(val name: String) : Event()
    /** [kind]: login | down | up | blocked. */
    class Activity(val kind: String, val who: String, val file: String?) : Event()
    class TransferDone(val view: TransferView) : Event()
    /** Text alebo odkaz, ktorý sem niekto poslal. Nepatrí do záznamu ani na disk. */
    class Note(val fp: String, val name: String, val text: String) : Event()
}

interface Store {
    fun load(): List<Paired>
    fun save(list: List<Paired>)
}
