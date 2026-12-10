package de.vektorwerk.app

/** dpi-Angabe (pHYs) in PNG-Dateien – ohne Android-Klassen, damit es im Unit-Test läuft. */
object PngInfo {
    /**
     * pHYs-Block (Auflösung) direkt hinter IHDR einfügen. Ohne ihn öffnen Photoshop und DTF-Software das PNG
     * mit 72/96 dpi in falscher Größe. Bitmap.compress schreibt keinen.
     */
    fun withDpi(png: ByteArray, dpi: Double): ByteArray {
        if (png.size < 33) return png
        val ppm = Math.round(dpi / 0.0254).toInt()
        val data = java.nio.ByteBuffer.allocate(9).putInt(ppm).putInt(ppm).put(1.toByte()).array()
        val type = "pHYs".toByteArray(Charsets.US_ASCII)
        val crc = java.util.zip.CRC32().apply { update(type); update(data) }.value
        val chunk = java.nio.ByteBuffer.allocate(21).putInt(9).put(type).put(data).putInt(crc.toInt()).array()
        return png.copyOfRange(0, 33) + chunk + png.copyOfRange(33, png.size)  // 8 Byte Signatur + 25 Byte IHDR
    }

    /** dpi aus dem pHYs-Block (0, wenn keiner da ist). */
    fun pngDpi(png: ByteArray): Int {
        var i = 8
        while (i + 8 <= png.size) {
            val len = java.nio.ByteBuffer.wrap(png, i, 4).int
            val type = String(png, i + 4, 4, Charsets.US_ASCII)
            if (type == "pHYs" && len == 9 && png[i + 16].toInt() == 1)
                return Math.round(java.nio.ByteBuffer.wrap(png, i + 8, 4).int * 0.0254).toInt()
            if (type == "IDAT") break
            i += 12 + len
        }
        return 0
    }
}
