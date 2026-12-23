package app.wifishare.engine

import java.awt.image.BufferedImage
import java.io.ByteArrayInputStream
import java.io.ByteArrayOutputStream
import javax.imageio.ImageIO

/** Náhľad obrázka na PC, v telefóne to robí appka cez BitmapFactory. */
fun pictureOf(fs: Fs, path: List<String>, max: Int): ByteArray? {
    val raw = fs.open(path).use { r -> ByteArray(r.size.toInt()).also { b -> var n = 0; while (n < b.size) { val k = r.read(b, n, b.size - n); if (k < 0) break; n += k } } }
    val img = ImageIO.read(ByteArrayInputStream(raw)) ?: return null
    val k = minOf(1.0, max.toDouble() / maxOf(img.width, img.height))
    val small = BufferedImage(maxOf(1, (img.width * k).toInt()), maxOf(1, (img.height * k).toInt()), BufferedImage.TYPE_INT_RGB)
    small.createGraphics().run { drawImage(img, 0, 0, small.width, small.height, null); dispose() }
    return ByteArrayOutputStream().also { ImageIO.write(small, "jpg", it) }.toByteArray()
}