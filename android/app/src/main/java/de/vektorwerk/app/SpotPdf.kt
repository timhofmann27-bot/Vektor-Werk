package de.vektorwerk.app

import java.io.ByteArrayOutputStream
import java.util.Locale
import java.util.zip.Deflater

/**
 * Vektor-PDF mit echten Sonderfarben (Separation) – Port von vektorwerk/app/pdfvec.py.
 * Android-PdfDocument kennt keine Sonderfarben; Druckerei-Software erkennt Schnittlinie („CutContour“)
 * und Weißdruck („White“) aber am Namen der Separation-Farbe. Ohne Android-Klassen, damit es im Unit-Test läuft.
 */
object SpotPdf {
    private const val PT_PER_MM = 72.0 / 25.4

    fun f(v: Double, nd: Int = 3): String {
        val s = String.format(Locale.ROOT, "%.${nd}f", v).trimEnd('0').trimEnd('.')
        return if (s == "-0" || s.isEmpty()) "0" else s
    }

    /** Matrixwerte genauer: 0,283 statt 0,28346 wäre schon 0,2 mm Fehler auf 111 mm. */
    fun m(v: Double) = f(v, 6)

    /**
     * Druckreihenfolge: Farbflächen, dann Weißdruck, zuletzt die Schnittlinie. Weiß und Schnitt überdrucken;
     * stünde Weiß zuerst, würden die Farbflächen es im RIP aussparen und die Weiß-Separation bliebe leer.
     */
    fun ordered(doc: Exporter.Doc): List<Exporter.Group> =
        doc.groups.filter { it.role != "white" && it.role != "cut" } + doc.groups.filter { it.role == "white" } +
            doc.groups.filter { it.role == "cut" }

    fun pdfName(s: String): String = "/" + (s.ifEmpty { "Spot" }).map { c ->
        if ((c in 'a'..'z') || (c in 'A'..'Z') || (c in '0'..'9') || c in "-_.+") c.toString()
        else c.toString().toByteArray(Charsets.UTF_8).joinToString("") { "#%02X".format(Locale.ROOT, it.toInt() and 0xFF) }
    }.joinToString("")

    private fun rgb(hex: String): DoubleArray {
        var h = hex.trim().removePrefix("#")
        if (h.length == 3) h = h.map { "$it$it" }.joinToString("")
        val n = h.toLongOrNull(16) ?: 0L
        return doubleArrayOf(((n shr 16) and 255) / 255.0, ((n shr 8) and 255) / 255.0, (n and 255) / 255.0)
    }

    private fun ops(sb: StringBuilder, segs: List<Exporter.Seg>) {
        for (s in segs) when (s.op) {
            'M' -> sb.append(f(s.v[0])).append(' ').append(f(s.v[1])).append(" m\n")
            'L' -> sb.append(f(s.v[0])).append(' ').append(f(s.v[1])).append(" l\n")
            'C' -> { for (k in 0 until 6) sb.append(f(s.v[k])).append(' '); sb.append("c\n") }
            'Z' -> sb.append("h\n")
        }
    }

    fun write(doc: Exporter.Doc, widthCm: Double, title: String): ByteArray {
        val wPt = widthCm * 10 * PT_PER_MM
        val s = wPt / doc.vbW
        val hPt = doc.vbH * s
        val spots = ArrayList<Pair<String, DoubleArray>>() // (Name, CMYK-Ersatzfarbe)
        val sb = StringBuilder()
        sb.append("q ${m(s)} 0 0 ${m(-s)} ${m(-doc.vbX * s)} ${m(hPt + doc.vbY * s)} cm\n")
        for (g in ordered(doc)) {
            if (g.paths.isEmpty()) continue
            when (g.role) {
                "cut" -> {
                    val key = "CS${spots.size}"; spots.add((g.spot ?: "CutContour") to doubleArrayOf(0.0, 1.0, 0.0, 0.0))
                    val sw = if (g.strokeW > 0) g.strokeW else 0.25 / s
                    sb.append("q /GSop gs /$key CS 1 SCN ${f(sw)} w 1 j 1 J\n")
                    for (p in g.paths) { ops(sb, p); sb.append("S\n") }
                    sb.append("Q\n")
                }
                "white" -> {
                    val key = "CS${spots.size}"; spots.add((g.spot ?: "White") to doubleArrayOf(0.25, 0.0, 0.0, 0.0))
                    sb.append("q /GSop gs /$key cs 1 scn\n")
                    for (p in g.paths) { ops(sb, p); sb.append("f*\n") }
                    sb.append("Q\n")
                }
                else -> {
                    val c = rgb(g.hex)
                    sb.append("${f(c[0])} ${f(c[1])} ${f(c[2])} rg\n")
                    for (p in g.paths) { ops(sb, p); sb.append("f*\n") }
                }
            }
        }
        sb.append("Q\n")
        val raw = sb.toString().toByteArray(Charsets.US_ASCII)
        val content = Deflater(6).run {
            setInput(raw); finish()
            val out = ByteArrayOutputStream(); val buf = ByteArray(65536)
            while (!finished()) out.write(buf, 0, deflate(buf)); end(); out.toByteArray()
        }

        fun box(b: DoubleArray) = b.joinToString(" ", "[", "]") { f(it) }
        val media = doubleArrayOf(0.0, 0.0, wPt, hPt)
        val trim = doc.trim?.let { t ->
            doubleArrayOf((t[0] - doc.vbX) * s, (doc.vbY + doc.vbH - t[1] - t[3]) * s,
                (t[0] - doc.vbX + t[2]) * s, (doc.vbY + doc.vbH - t[1]) * s)
        } ?: media

        val objs = ArrayList<ByteArray>()
        fun add(b: ByteArray): Int { objs.add(b); return objs.size }
        fun add(s: String) = add(s.toByteArray(Charsets.ISO_8859_1))
        val csRes = spots.mapIndexed { i, (name, alt) ->
            val fn = add("<< /FunctionType 2 /Domain [0 1] /C0 [0 0 0 0] /C1 [${alt.joinToString(" ") { f(it) }}] /N 1 >>")
            "/CS$i [/Separation ${pdfName(name)} /DeviceCMYK $fn 0 R]"
        }
        val gs = add("<< /Type /ExtGState /OP true /op true /OPM 1 >>")
        val stream = add("<< /Length ${content.size} /Filter /FlateDecode >>\nstream\n".toByteArray(Charsets.ISO_8859_1) +
            content + "\nendstream".toByteArray(Charsets.ISO_8859_1))
        val page = objs.size + 1; val pagesId = page + 1
        add("<< /Type /Page /Parent $pagesId 0 R /MediaBox ${box(media)} /BleedBox ${box(media)} /TrimBox ${box(trim)} " +
            "/Contents $stream 0 R /Resources << /ColorSpace << ${csRes.joinToString(" ")} >> /ExtGState << /GSop $gs 0 R >> >> >>")
        add("<< /Type /Pages /Kids [$page 0 R] /Count 1 >>")
        val safeTitle = title.replace(Regex("[()\\\\\r\n]"), "_").take(120).map { if (it.code < 256) it else '?' }.joinToString("")
        val info = add("<< /Producer (Vektorwerk) /Title ($safeTitle) >>")
        val catalog = add("<< /Type /Catalog /Pages $pagesId 0 R >>")

        val out = ByteArrayOutputStream()
        out.write("%PDF-1.6\n%".toByteArray()); out.write(byteArrayOf(0xE2.toByte(), 0xE3.toByte(), 0xCF.toByte(), 0xD3.toByte(), 10))
        val offs = ArrayList<Int>()
        objs.forEachIndexed { i, b ->
            offs.add(out.size()); out.write("${i + 1} 0 obj\n".toByteArray()); out.write(b); out.write("\nendobj\n".toByteArray())
        }
        val xref = out.size()
        val tail = StringBuilder("xref\n0 ${objs.size + 1}\n0000000000 65535 f \n")
        for (o in offs) tail.append(String.format(Locale.ROOT, "%010d 00000 n \n", o))
        tail.append("trailer\n<< /Size ${objs.size + 1} /Root $catalog 0 R /Info $info 0 R >>\nstartxref\n$xref\n%%EOF\n")
        out.write(tail.toString().toByteArray(Charsets.ISO_8859_1))
        return out.toByteArray()
    }

    private fun psStr(s: String): String =
        "(" + s.ifEmpty { "Spot" }.map { if (it.code < 256) it else '?' }.joinToString("")
            .replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)") + ")"

    private fun psOps(sb: StringBuilder, segs: List<Exporter.Seg>) {
        for (s in segs) when (s.op) {
            'M' -> sb.append(f(s.v[0])).append(' ').append(f(s.v[1])).append(" moveto\n")
            'L' -> sb.append(f(s.v[0])).append(' ').append(f(s.v[1])).append(" lineto\n")
            'C' -> { for (k in 0 until 6) sb.append(f(s.v[k])).append(' '); sb.append("curveto\n") }
            'Z' -> sb.append("closepath\n")
        }
    }

    /** EPS mit Separation-Farbräumen und Überdrucken – Gegenstück zu pdfvec.svg_to_eps. */
    fun eps(doc: Exporter.Doc, widthCm: Double, title: String): ByteArray {
        val wPt = widthCm * 10 * PT_PER_MM
        val s = wPt / doc.vbW
        val hPt = doc.vbH * s
        val groups = ordered(doc).filter { it.paths.isNotEmpty() }
        fun spotOf(g: Exporter.Group): Pair<String, DoubleArray>? = when (g.role) {
            "cut" -> (g.spot ?: "CutContour") to doubleArrayOf(0.0, 1.0, 0.0, 0.0)
            "white" -> (g.spot ?: "White") to doubleArrayOf(0.25, 0.0, 0.0, 0.0)
            else -> null
        }
        val spots = groups.mapNotNull { spotOf(it) }.distinctBy { it.first }
        val safeTitle = title.replace(Regex("[\r\n]"), " ").take(120).map { if (it.code < 256) it else '?' }.joinToString("")
        val sb = StringBuilder()
        sb.append("%!PS-Adobe-3.0 EPSF-3.0\n")
        sb.append("%%BoundingBox: 0 0 ${Math.ceil(wPt).toInt()} ${Math.ceil(hPt).toInt()}\n")
        sb.append("%%HiResBoundingBox: 0 0 ${f(wPt)} ${f(hPt)}\n%%Creator: Vektorwerk\n%%Title: $safeTitle\n%%LanguageLevel: 2\n")
        if (spots.isNotEmpty()) {
            sb.append("%%DocumentCustomColors: ").append(spots.joinToString(" ") { psStr(it.first) }).append('\n')
            for ((n, alt) in spots) sb.append("%%CMYKCustomColor: ${alt.joinToString(" ") { f(it) }} ${psStr(n)}\n")
        }
        sb.append("%%EndComments\nsave\n[${m(s)} 0 0 ${m(-s)} ${m(-doc.vbX * s)} ${m(hPt + doc.vbY * s)}] concat\n")
        for (g in groups) {
            val sp = spotOf(g)
            if (sp != null) {
                val a = sp.second
                sb.append("gsave [/Separation ${psStr(sp.first)} cvn /DeviceCMYK { dup ${f(a[0])} mul exch dup ${f(a[1])} mul exch dup ${f(a[2])} mul exch ${f(a[3])} mul }] setcolorspace 1 setcolor true setoverprint\n")
                if (g.role == "cut") {
                    val sw = if (g.strokeW > 0) g.strokeW else 0.25 / s
                    sb.append("${f(sw)} setlinewidth 1 setlinejoin 1 setlinecap\n")
                    for (p in g.paths) { sb.append("newpath\n"); psOps(sb, p); sb.append("stroke\n") }
                } else for (p in g.paths) { sb.append("newpath\n"); psOps(sb, p); sb.append("eofill\n") }
                sb.append("grestore\n")
            } else {
                val c = rgb(g.hex)
                sb.append("${f(c[0])} ${f(c[1])} ${f(c[2])} setrgbcolor\n")
                for (p in g.paths) { sb.append("newpath\n"); psOps(sb, p); sb.append("eofill\n") }
            }
        }
        sb.append("restore\nshowpage\n%%EOF\n")
        return sb.toString().toByteArray(Charsets.ISO_8859_1)
    }
}
