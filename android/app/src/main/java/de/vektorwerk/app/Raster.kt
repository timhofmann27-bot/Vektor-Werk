package de.vektorwerk.app

import android.graphics.Bitmap
import android.graphics.ImageDecoder
import android.graphics.Matrix
import android.graphics.pdf.PdfRenderer
import android.os.ParcelFileDescriptor
import java.io.ByteArrayOutputStream
import java.io.File
import java.nio.ByteBuffer
import kotlin.math.max
import kotlin.math.min
import kotlin.math.roundToInt

/**
 * Kundendateien als Pixelbild – wie vektorwerk/app/rasterize.py: PDF (auch Illustrator .ai mit PDF-Inhalt,
 * erste Seite, auf den Inhalt zugeschnitten, transparent) und HEIC. SVG rendert die Weboberfläche selbst.
 * Auf dem Handy höchstens 3000 Pixel lang (Arbeitsspeicher).
 */
object Raster {
    class RasterError(msg: String) : Exception(msg)

    private const val MAX_SIDE = 3000
    private val HEIC = setOf("heic", "heix", "hevc", "hevx", "heim", "heis", "mif1", "msf1")

    fun sniff(d: ByteArray): String? {
        val head = String(d, 0, min(d.size, 1024), Charsets.ISO_8859_1)
        if (head.startsWith("%PDF") || head.contains("%PDF-")) return "pdf"
        if (head.startsWith("%!PS") || (d.size > 4 && d[0] == 0xC5.toByte() && d[1] == 0xD0.toByte())) return "eps"
        if (d.size > 12 && String(d, 4, 4, Charsets.ISO_8859_1) == "ftyp" && String(d, 8, 4, Charsets.ISO_8859_1) in HEIC) return "heic"
        return null
    }

    fun targetPx(widthCm: Double) = min(MAX_SIDE.toDouble(), max(2000.0, widthCm / 2.54 * 300)).roundToInt()

    fun toPng(data: ByteArray, widthCm: Double, tmpDir: File): ByteArray {
        val bmp = when (sniff(data)) {
            "pdf" -> pdf(data, targetPx(widthCm), tmpDir)
            "heic" -> heic(data)
            "eps" -> throw RasterError("EPS und alte Illustrator-Dateien gehen nicht – bitte als PDF, SVG oder PNG speichern.")
            else -> throw RasterError("Kein PDF oder HEIC.")
        }
        val out = ByteArrayOutputStream()
        bmp.compress(Bitmap.CompressFormat.PNG, 100, out); bmp.recycle()
        return out.toByteArray()
    }

    private fun pdf(data: ByteArray, target: Int, tmpDir: File): Bitmap {
        tmpDir.mkdirs()
        val tmp = File(tmpDir, "kunde-${System.nanoTime()}.pdf")
        try {
            tmp.writeBytes(data)
            val pfd = ParcelFileDescriptor.open(tmp, ParcelFileDescriptor.MODE_READ_ONLY)
            val pr = try { PdfRenderer(pfd) } catch (e: Exception) {
                pfd.close(); throw RasterError("PDF lässt sich nicht öffnen (beschädigt oder mit Passwort geschützt).")
            }
            pr.use { r ->
                if (r.pageCount < 1) throw RasterError("Das PDF hat keine Seite.")
                r.openPage(0).use { page ->
                    val pw = page.width.toDouble(); val ph = page.height.toDouble()  // Punkte, Ursprung oben links
                    // 1. grob rendern, um den Inhalt zu finden (alles, was nicht durchsichtig ist)
                    val k0 = min(2.0, 1500 / max(pw, ph))
                    val w0 = max(1, (pw * k0).roundToInt()); val h0 = max(1, (ph * k0).roundToInt())
                    val b0 = Bitmap.createBitmap(w0, h0, Bitmap.Config.ARGB_8888)
                    page.render(b0, null, Matrix().apply { setScale(k0.toFloat(), k0.toFloat()) }, PdfRenderer.Page.RENDER_MODE_FOR_PRINT)
                    val px = IntArray(w0 * h0); b0.getPixels(px, 0, w0, 0, 0, w0, h0); b0.recycle()
                    var x0 = w0; var y0 = h0; var x1 = -1; var y1 = -1
                    for (j in 0 until h0) for (i in 0 until w0) if ((px[j * w0 + i] ushr 24) > 8) {
                        if (i < x0) x0 = i; if (i > x1) x1 = i; if (j < y0) y0 = j; if (j > y1) y1 = j
                    }
                    if (x1 < 0) throw RasterError("Die erste PDF-Seite ist leer.")
                    val pad = 2
                    val bx0 = max(0, x0 - pad) / k0; val bx1 = min(w0, x1 + 1 + pad) / k0
                    val by0 = max(0, y0 - pad) / k0; val by1 = min(h0, y1 + 1 + pad) / k0
                    // 2. nur den Inhalt in voller Auflösung
                    val k = target / max(bx1 - bx0, by1 - by0)
                    val w = max(1, ((bx1 - bx0) * k).roundToInt()); val h = max(1, ((by1 - by0) * k).roundToInt())
                    val b = Bitmap.createBitmap(w, h, Bitmap.Config.ARGB_8888)
                    val m = Matrix().apply { setScale(k.toFloat(), k.toFloat()); postTranslate((-bx0 * k).toFloat(), (-by0 * k).toFloat()) }
                    page.render(b, null, m, PdfRenderer.Page.RENDER_MODE_FOR_PRINT)
                    return b
                }
            }
        } finally { tmp.delete() }
    }

    private fun heic(data: ByteArray): Bitmap = try {
        ImageDecoder.decodeBitmap(ImageDecoder.createSource(ByteBuffer.wrap(data))) { dec, info, _ ->
            dec.allocator = ImageDecoder.ALLOCATOR_SOFTWARE
            val s = max(info.size.width, info.size.height)
            if (s > MAX_SIDE) dec.setTargetSize(info.size.width * MAX_SIDE / s, info.size.height * MAX_SIDE / s)
        }
    } catch (e: Exception) { throw RasterError("HEIC-Foto lässt sich nicht öffnen.") }
}
