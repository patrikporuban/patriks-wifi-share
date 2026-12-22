package app.wifishare

import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioTrack
import kotlin.concurrent.thread
import kotlin.math.PI
import kotlin.math.min
import kotlin.math.sin

/** Krátke tiché zvuky, vypočítané ako na počítači (žiadne zvukové súbory). */
object Sound {
    private const val RATE = 44100
    private const val VOLUME = 0.16
    private class Note(val hz: Int, val start: Double, val length: Double)

    private val notes = mapOf(
        "connect" to listOf(Note(392, 0.00, 0.10), Note(587, 0.07, 0.22)),
        "disconnect" to listOf(Note(587, 0.00, 0.10), Note(392, 0.07, 0.20)),
        "join" to listOf(Note(784, 0.00, 0.16)),
        "done" to listOf(Note(659, 0.00, 0.12), Note(880, 0.09, 0.24)),
        "network" to listOf(Note(523, 0.00, 0.14), Note(523, 0.18, 0.18)),
    )
    private val cache = HashMap<String, ShortArray>()
    private val busy = java.util.concurrent.atomic.AtomicBoolean()

    private fun render(list: List<Note>): ShortArray {
        val buf = DoubleArray((RATE * (list.maxOf { it.start + it.length } + 0.02)).toInt())
        for (n in list) {
            val count = (n.length * RATE).toInt()
            val first = (n.start * RATE).toInt()
            for (i in 0 until count) {
                val t = i.toDouble() / RATE
                val fade = 1 - i.toDouble() / count
                buf[first + i] += min(1.0, t / 0.006) * fade * fade * (sin(2 * PI * n.hz * t) + 0.25 * sin(4 * PI * n.hz * t))
            }
        }
        return ShortArray(buf.size) { ((buf[it] * VOLUME).coerceIn(-1.0, 1.0) * 32767).toInt().toShort() }
    }

    fun play(name: String) {
        if (!busy.compareAndSet(false, true)) return            // radšej vynechať než ukladať do radu
        thread(isDaemon = true, name = "sound") {
            var track: AudioTrack? = null
            try {
                val pcm = synchronized(cache) { cache.getOrPut(name) { render(notes.getValue(name)) } }
                track = AudioTrack.Builder()
                    .setAudioAttributes(AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_ASSISTANCE_SONIFICATION)
                        .setContentType(AudioAttributes.CONTENT_TYPE_SONIFICATION).build())
                    .setAudioFormat(AudioFormat.Builder().setEncoding(AudioFormat.ENCODING_PCM_16BIT).setSampleRate(RATE)
                        .setChannelMask(AudioFormat.CHANNEL_OUT_MONO).build())
                    .setTransferMode(AudioTrack.MODE_STATIC).setBufferSizeInBytes(pcm.size * 2).build()
                track.write(pcm, 0, pcm.size)
                track.play()
                Thread.sleep(pcm.size * 1000L / RATE + 60)
            } catch (_: RuntimeException) {                      // zvuk nie je dôvod na pád
            } finally { track?.release(); busy.set(false) }
        }
    }
}
