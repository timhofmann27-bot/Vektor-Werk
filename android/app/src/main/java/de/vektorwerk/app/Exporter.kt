package de.vektorwerk.app

import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.DashPathEffect
import android.graphics.Paint
import android.graphics.Path
import android.graphics.Typeface
import android.graphics.pdf.PdfDocument
import android.util.Xml
import org.json.JSONArray
import org.json.JSONObject
import org.xmlpull.v1.XmlPullParser
import java.io.ByteArrayOutputStream
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.zip.ZipEntry
import java.util.zip.ZipOutputStream
import kotlin.math.ceil
import kotlin.math.max
import kotlin.math.min
import kotlin.math.roundToInt
import kotlin.math.sqrt

/**
 * Export – Port von vektorwerk/app/export.py: SVG, PDF, EPS, PNG (300 dpi), Siebdruck-Filme und ZIP.
 * Liest das (in der Oberfläche bearbeitete) SVG wieder ein; PDF und EPS bleiben echte Vektoren.
 */
object Exporter {

    val SUFFIX = linkedMapOf("svg" to ".svg", "pdf" to ".pdf", "eps" to ".eps", "png" to ".png", "films" to "_Filme.pdf",
        "dxf" to ".dxf", "plotter" to "_Plotter.zip")
    val MIME = mapOf("svg" to "image/svg+xml", "pdf" to "application/pdf", "eps" to "application/postscript",
        "png" to "image/png", "films" to "application/pdf", "dxf" to "application/dxf", "plotter" to "application/zip")

    private const val MARGIN = 25.0  // mm Rand um das Motiv
    private const val MARK_GAP = 9.0 // mm Abstand Passkreuz <-> Motiv
    private const val MARK_R = 4.0   // mm Radius Passkreuz
    private const val FOOT = 12.0    // mm Platz für die Fußzeile
    private const val PT_PER_MM = 72.0 / 25.4

    // ------------------------------------------------------------ SVG einlesen

    /** Pfadsegmente absolut: 'M' x y, 'L' x y, 'C' x1 y1 x2 y2 x y, 'Z'. */
    class Seg(val op: Char, val v: DoubleArray)
    class Group(val color: Int, val hex: String, val pantone: String?, val role: String, val paths: List<List<Seg>>,
                val strokeW: Double = 0.0,  // > 0: Linie statt Fläche (Schnittlinie „CutContour“)
                val spot: String? = null)   // Name der Sonderfarbe (Schnittlinie/Weißdruck), aus data-spot
    class Doc(val vbX: Double, val vbY: Double, val vbW: Double, val vbH: Double, val groups: List<Group>,
              val trim: DoubleArray? = null) {  // Endformat (x y w h in viewBox-Einheiten), aus data-trim
        /** Ohne Schnittlinie – für Siebdruck-Filme (die Linie wird nicht gedruckt). */
        fun printable() = Doc(vbX, vbY, vbW, vbH, groups.filter { it.role != "cut" }, trim)
        /** Ohne Schnittlinie und Weißdruck – fürs PNG. */
        fun pixels() = Doc(vbX, vbY, vbW, vbH, groups.filter { it.role != "cut" && it.role != "white" }, trim)
        val hasSpot get() = trim != null || groups.any { it.role == "cut" || it.role == "white" }
    }

    fun parse(svg: String): Doc {
        val p = Xml.newPullParser()
        p.setFeature(XmlPullParser.FEATURE_PROCESS_NAMESPACES, false)
        p.setInput(svg.reader())
        var vb = doubleArrayOf(0.0, 0.0, 100.0, 100.0)
        var trim: DoubleArray? = null
        val groups = ArrayList<Group>()
        var cur: MutableList<List<Seg>>? = null
        var hex = "#000000"; var pms: String? = null; var role = "color"; var sw = 0.0; var spot: String? = null
        while (true) {
            val ev = p.next()
            if (ev == XmlPullParser.END_DOCUMENT) break
            if (ev == XmlPullParser.START_TAG) {
                when (p.name) {
                    "svg" -> if (groups.isEmpty() && cur == null) p.getAttributeValue(null, "viewBox")?.let { s ->
                        val v = s.trim().split(Regex("[\\s,]+")).mapNotNull { it.toDoubleOrNull() }
                        if (v.size == 4) vb = v.toDoubleArray()
                        p.getAttributeValue(null, "data-trim")?.let { t ->
                            val tv = t.trim().split(Regex("[\\s,]+")).mapNotNull { it.toDoubleOrNull() }
                            if (tv.size == 4) trim = tv.toDoubleArray()
                        }
                    }
                    "g" -> p.getAttributeValue(null, "data-color")?.let { c ->
                        hex = (p.getAttributeValue(null, "fill") ?: c).uppercase()
                        pms = p.getAttributeValue(null, "data-pantone")
                        role = p.getAttributeValue(null, "data-role") ?: "color"
                        spot = p.getAttributeValue(null, "data-spot")
                        sw = 0.0
                        if (role == "cut") {
                            hex = c.uppercase()
                            sw = p.getAttributeValue(null, "stroke-width")?.toDoubleOrNull() ?: 0.0
                            if (sw <= 0) sw = 0.01
                        }
                        cur = ArrayList()
                    }
                    "path" -> cur?.let { list -> p.getAttributeValue(null, "d")?.let { list.add(parsePath(it)) } }
                }
            } else if (ev == XmlPullParser.END_TAG && p.name == "g" && cur != null) {
                val c = try { Color.parseColor(hex) } catch (_: Exception) { Color.BLACK }
                groups.add(Group(c, hex, pms, role, cur!!, sw, spot)); cur = null
            }
        }
        return Doc(vb[0], vb[1], vb[2], vb[3], groups, trim)
    }

    private val TOK = Regex("[MmLlHhVvCcZz]|-?(?:\\d+\\.?\\d*|\\.\\d+)(?:[eE][-+]?\\d+)?")

    fun parsePath(d: String): List<Seg> {
        val t = TOK.findAll(d).map { it.value }.toList()
        val out = ArrayList<Seg>()
        var i = 0; var cmd = 'M'; var x = 0.0; var y = 0.0; var sx = 0.0; var sy = 0.0
        fun num(): Double = t[i++].toDouble()
        while (i < t.size) {
            if (t[i][0].isLetter()) { cmd = t[i][0]; i++ }
            val rel = cmd.isLowerCase()
            when (cmd.uppercaseChar()) {
                'Z' -> { out.add(Seg('Z', DoubleArray(0))); x = sx; y = sy; continue }
                'M' -> { var nx = num(); var ny = num(); if (rel) { nx += x; ny += y }
                    x = nx; y = ny; sx = x; sy = y; out.add(Seg('M', doubleArrayOf(x, y))); cmd = if (rel) 'l' else 'L' }
                'L' -> { var nx = num(); var ny = num(); if (rel) { nx += x; ny += y }; x = nx; y = ny; out.add(Seg('L', doubleArrayOf(x, y))) }
                'H' -> { var nx = num(); if (rel) nx += x; x = nx; out.add(Seg('L', doubleArrayOf(x, y))) }
                'V' -> { var ny = num(); if (rel) ny += y; y = ny; out.add(Seg('L', doubleArrayOf(x, y))) }
                'C' -> { val v = DoubleArray(6) { num() }
                    if (rel) for (k in 0 until 6) v[k] += if (k % 2 == 0) x else y
                    x = v[4]; y = v[5]; out.add(Seg('C', v)) }
                else -> i++
            }
        }
        return out
    }

    private fun toPath(segs: List<Seg>): Path {
        val p = Path(); p.fillType = Path.FillType.EVEN_ODD
        for (s in segs) when (s.op) {
            'M' -> p.moveTo(s.v[0].toFloat(), s.v[1].toFloat())
            'L' -> p.lineTo(s.v[0].toFloat(), s.v[1].toFloat())
            'C' -> p.cubicTo(s.v[0].toFloat(), s.v[1].toFloat(), s.v[2].toFloat(), s.v[3].toFloat(), s.v[4].toFloat(), s.v[5].toFloat())
            'Z' -> p.close()
        }
        return p
    }

    private fun fillPaint(color: Int) = Paint(Paint.ANTI_ALIAS_FLAG).apply { style = Paint.Style.FILL; this.color = color }

    /** Zeichnet das Motiv in das Rechteck (x, y, w, h) der aktuellen Canvas-Einheit. */
    private fun drawDoc(c: Canvas, doc: Doc, x: Double, y: Double, w: Double, h: Double, groups: List<Group> = doc.groups,
                        override: Int? = null) {
        c.save()
        c.translate(x.toFloat(), y.toFloat())
        c.scale((w / doc.vbW).toFloat(), (h / doc.vbH).toFloat())
        c.translate(-doc.vbX.toFloat(), -doc.vbY.toFloat())
        for (g in groups) {
            val paint = if (g.strokeW > 0) Paint(Paint.ANTI_ALIAS_FLAG).apply {
                style = Paint.Style.STROKE; strokeWidth = g.strokeW.toFloat(); color = override ?: g.color
                strokeJoin = Paint.Join.ROUND; strokeCap = Paint.Cap.ROUND
            } else fillPaint(override ?: g.color)
            for (segs in g.paths) c.drawPath(toPath(segs), paint)
        }
        c.restore()
    }

    // ------------------------------------------------------------ Formate

    fun convert(svg: String, fmt: String, widthCm: Double, name: String, film: JSONObject? = null,
                plot: JSONObject? = null): ByteArray = when (fmt) {
        "svg" -> svg.toByteArray()
        "pdf" -> parse(svg).let { d -> if (d.hasSpot) SpotPdf.write(d, widthCm, name) else pdf(d, widthCm) }
        "eps" -> parse(svg).let { d -> if (d.hasSpot) SpotPdf.eps(d, widthCm, name) else eps(d, widthCm) }
        "png" -> png(parse(svg).pixels(), widthCm)
        "films" -> films(parse(svg).printable(), name, widthCm, filmOpts(film))
        "dxf" -> dxfOf(parse(svg), widthCm)
        "plotter" -> plotter(parse(svg), name, widthCm, plot?.opt("mirror") != false, plot?.opt("frame") != false, plot?.opt("marks") != false)
        else -> throw IllegalArgumentException("Unbekanntes Format.")
    }

    private fun pdf(doc: Doc, widthCm: Double): ByteArray {
        val wPt = widthCm / 2.54 * 72; val hPt = wPt * doc.vbH / doc.vbW
        val pdf = PdfDocument()
        val page = pdf.startPage(PdfDocument.PageInfo.Builder(ceil(wPt).toInt(), ceil(hPt).toInt(), 1).create())
        drawDoc(page.canvas, doc, 0.0, 0.0, wPt, hPt)
        pdf.finishPage(page)
        return ByteArrayOutputStream().also { pdf.writeTo(it); pdf.close() }.toByteArray()
    }

    private fun eps(doc: Doc, widthCm: Double): ByteArray {
        val wPt = widthCm / 2.54 * 72; val hPt = wPt * doc.vbH / doc.vbW
        val s = wPt / doc.vbW
        fun f(v: Double) = Tracer.fmt(v)
        val sb = StringBuilder()
        sb.append("%!PS-Adobe-3.0 EPSF-3.0\n%%BoundingBox: 0 0 ${ceil(wPt).toInt()} ${ceil(hPt).toInt()}\n")
        sb.append("%%HiResBoundingBox: 0 0 ${f(wPt)} ${f(hPt)}\n%%Creator: Vektorwerk\n%%Pages: 1\n%%EndComments\n")
        sb.append("gsave\n0 ${f(hPt)} translate ${"%.6f".format(Locale.ROOT, s)} ${"%.6f".format(Locale.ROOT, -s)} scale ${f(-doc.vbX)} ${f(-doc.vbY)} translate\n")
        for (g in doc.groups) {
            val r = Color.red(g.color) / 255.0; val gr = Color.green(g.color) / 255.0; val b = Color.blue(g.color) / 255.0
            sb.append("%.4f %.4f %.4f setrgbcolor\n".format(Locale.ROOT, r, gr, b))
            if (g.strokeW > 0) sb.append("${f(g.strokeW)} setlinewidth 1 setlinejoin\n")
            for (segs in g.paths) {
                sb.append("newpath\n")
                for (sg in segs) when (sg.op) {
                    'M' -> sb.append(f(sg.v[0])).append(' ').append(f(sg.v[1])).append(" moveto\n")
                    'L' -> sb.append(f(sg.v[0])).append(' ').append(f(sg.v[1])).append(" lineto\n")
                    'C' -> { for (k in 0 until 6) sb.append(f(sg.v[k])).append(' '); sb.append("curveto\n") }
                    'Z' -> sb.append("closepath\n")
                }
                sb.append(if (g.strokeW > 0) "stroke\n" else "eofill\n")
            }
        }
        sb.append("grestore\nshowpage\n%%EOF\n")
        return sb.toString().toByteArray(Charsets.US_ASCII)
    }

    /** PNG mit 300 dpi in Druckbreite, transparent (auf Handy-Speicher begrenzt). */
    private fun png(doc: Doc, widthCm: Double): ByteArray {
        var pw = (widthCm / 2.54 * 300).roundToInt()
        var ph = (pw * doc.vbH / doc.vbW).roundToInt()
        val limit = min(12000.0 / max(pw, ph), sqrt(36e6 / (pw.toDouble() * ph)))
        if (limit < 1) { pw = (pw * limit).toInt(); ph = (ph * limit).toInt() }
        val bmp = Bitmap.createBitmap(max(1, pw), max(1, ph), Bitmap.Config.ARGB_8888)
        drawDoc(Canvas(bmp), doc, 0.0, 0.0, pw.toDouble(), ph.toDouble())
        val out = ByteArrayOutputStream(); bmp.compress(Bitmap.CompressFormat.PNG, 100, out); bmp.recycle()
        return PngInfo.withDpi(out.toByteArray(), pw / (widthCm / 2.54))
    }

    // ------------------------------------------------------------ Siebdruck-Filme

    private fun labels(groups: List<Group>): List<Pair<String, String>> {
        var n = 0
        return groups.map { g ->
            if (g.role == "underbase") "Unterleger Weiß" to g.hex
            else if (g.role == "white") "Weißdruck (${g.spot ?: "White"})" to g.hex
            else if (g.role == "bg") "Hintergrund" to g.hex
            else if (g.role == "border") "Rand" to g.hex
            else { n++; "Farbe $n" to (if (!g.pantone.isNullOrEmpty()) "${g.pantone} (${g.hex})" else g.hex) }
        }
    }

    // Filme auf festem Papier (Hochformat in mm); Querformat, wenn es nur so passt – wie export.film_layout
    private val PAPERS = mapOf("a4" to Triple(210.0, 297.0, "A4"), "a3" to Triple(297.0, 420.0, "A3"), "a3plus" to Triple(329.0, 483.0, "A3+"))
    private const val FILM_M = 16.0
    private const val BAR_W = 100.0

    class FilmError(msg: String) : IllegalArgumentException(msg)

    data class FilmOpts(val paper: String?, val mirror: Boolean, val bar: Boolean)
    fun filmOpts(o: JSONObject?): FilmOpts {
        val p = o?.optString("paper", "")?.takeIf { it in PAPERS }
        return FilmOpts(p, o?.opt("mirror") == true, o?.opt("bar") != false)
    }

    /** (Seite B, Seite H, x, y, Rand) oder null, wenn das Motiv nicht passt. */
    private fun filmLayout(w: Double, h: Double, extraH: Double, paper: String?, bar: Boolean = false): DoubleArray? {
        if (paper == null) {
            val pw = max(w + 2 * MARGIN, if (bar) BAR_W + 20 else 0.0)
            return doubleArrayOf(pw, h + 2 * MARGIN + extraH + FOOT, (pw - w) / 2, MARGIN, MARGIN)
        }
        val (pW, pH, _) = PAPERS.getValue(paper)
        val needW = max(w + 2 * FILM_M, if (bar) BAR_W + 20 else 0.0); val needH = h + 2 * FILM_M + extraH + FOOT
        for ((pw, ph) in listOf(pW to pH, pH to pW))
            if (needW <= pw + 1e-6 && needH <= ph + 1e-6)
                return doubleArrayOf(pw, ph, (pw - w) / 2, (ph - FOOT - (h + 2 * FILM_M + extraH)) / 2 + FILM_M, FILM_M)
        return null
    }

    private fun barExtra(paper: String?) = if (paper == null) 0.0 else 27.0 - FILM_M

    /** 10-cm-Kontrollmaß: nach dem Ausdruck nachmessen, ob der Drucker nicht skaliert hat. */
    private fun bar(c: Canvas, cx: Double, y: Double) {
        val x0 = (cx - BAR_W / 2).toFloat(); val yb = (y + 3).toFloat()
        c.drawLine(x0, yb, x0 + BAR_W.toFloat(), yb, stroke(0.35f))
        val p = stroke(0.25f)
        for (i in 0..10) c.drawLine(x0 + i * 10f, yb - (if (i % 5 == 0) 3.5f else 2f), x0 + i * 10f, yb, p)
        c.drawText("10 cm Kontrollmaß – nach dem Ausdruck nachmessen (Druck ohne Skalierung)", cx.toFloat(), (y + 8).toFloat(),
            text(2.6f).apply { textAlign = Paint.Align.CENTER })
    }

    /** Seite 1: farbige Übersicht mit Druckreihenfolge. Danach ein schwarzer Film pro Ebene (wie export.films_pdf). */
    private fun films(doc: Doc, name: String, widthCm: Double, o: FilmOpts = FilmOpts(null, false, true)): ByteArray {
        require(doc.groups.isNotEmpty()) { "Keine Farbebenen im SVG." }
        val w = widthCm * 10.0; val h = w * doc.vbH / doc.vbW
        val size = "%.1f × %.1f cm".format(Locale.ROOT, w / 10, h / 10).replace(".", ",")
        val bx = if (o.bar) barExtra(o.paper) else 0.0
        if (filmLayout(w, h, bx, o.paper, o.bar) == null) {
            val (pw, ph, label) = PAPERS.getValue(o.paper!!)
            throw FilmError("Das Motiv ($size) passt mit Passkreuzen nicht auf $label (${Tracer.fmt(pw / 10).replace(".", ",")} × " +
                "${Tracer.fmt(ph / 10).replace(".", ",")} cm, auch nicht quer) – kleiner drucken oder größeres Papier wählen.")
        }
        val today = SimpleDateFormat("dd.MM.yyyy", Locale.GERMANY).format(Date())
        val labs = labels(doc.groups); val n = doc.groups.size
        val tail = (o.paper?.let { " · ${PAPERS.getValue(it).third}" } ?: "") + (if (o.mirror) " · gespiegelt" else "")
        val pdf = PdfDocument()
        val rowH = 6.5; val legH = n * rowH + 4

        fun page(no: Int, pw0: Double, ph0: Double, extraH: Double, footer: String, mirror: Boolean, withBar: Boolean,
                 body: (Canvas, Double, Double, Double) -> Unit, after: (Canvas, Double, Double, Double) -> Unit = { _, _, _, _ -> }) {
            val l = filmLayout(pw0, ph0, extraH, o.paper, withBar)!!
            val (pw, ph, ox) = Triple(l[0], l[1], l[2]); val oy = l[3]; val m = l[4]
            val pg = pdf.startPage(PdfDocument.PageInfo.Builder(ceil(pw * PT_PER_MM).toInt(), ceil(ph * PT_PER_MM).toInt(), no).create())
            val c = pg.canvas
            c.scale(PT_PER_MM.toFloat(), PT_PER_MM.toFloat()) // ab hier alles in mm
            c.drawColor(Color.WHITE)
            c.save()
            if (mirror) { c.translate((2 * ox + pw0).toFloat(), 0f); c.scale(-1f, 1f) }  // schichtseitig, Schrift bleibt lesbar
            body(c, ox, oy, m)
            marks(c, ox, oy, pw0, ph0)
            c.restore()
            after(c, ox, oy, m)
            if (withBar) bar(c, ox + pw0 / 2, oy + ph0 + 17)
            c.drawText(footer, (if (o.paper == null) MARGIN else 10.0).toFloat(), (ph - FOOT / 2).toFloat(), text(3.4f))
            pdf.finishPage(pg)
        }

        // Übersicht, auf festem Papier notfalls verkleinert
        var ow = w; var oh = h; var note = ""
        if (filmLayout(w, h, legH, o.paper) == null) {
            val (pW, pH, _) = PAPERS.getValue(o.paper!!)
            val k = listOf(pW to pH, pH to pW).maxOf { (pw, ph) -> min((pw - 2 * FILM_M) / w, (ph - FOOT - 2 * FILM_M - legH) / h) }
            ow = w * k; oh = h * k; note = " · verkleinert ${"%.0f".format(Locale.ROOT, k * 100)} %"
        }
        page(1, ow, oh, legH, "$name · Übersicht · $n Filme · $size$note · $today", false, false,
            { c, ox, oy, _ -> drawDoc(c, doc, ox, oy, ow, oh) }) { c, ox, oy, m ->
            c.drawText("Druckreihenfolge", ox.toFloat(), (oy + oh + m - 4).toFloat(), text(3.6f, bold = true))
            doc.groups.forEachIndexed { i, g ->
                val y = (oy + oh + m + 2 + i * rowH).toFloat(); val x = ox.toFloat()
                c.drawRect(x, y, x + 4.5f, y + 4.5f, fillPaint(g.color))
                c.drawRect(x, y, x + 4.5f, y + 4.5f, stroke(0.2f))
                c.drawText("${i + 1}. ${labs[i].first} – ${labs[i].second}", x + 7f, y + 3.6f, text(3.4f))
            }
        }
        doc.groups.forEachIndexed { i, g ->
            page(i + 2, w, h, bx, "$name · Film ${i + 1}/$n · ${labs[i].first} · ${labs[i].second} · $size$tail · $today", o.mirror, o.bar,
                { c, ox, oy, _ -> drawDoc(c, doc, ox, oy, w, h, listOf(g), override = Color.BLACK) })
        }
        return ByteArrayOutputStream().also { pdf.writeTo(it); pdf.close() }.toByteArray()
    }

    private fun text(size: Float, bold: Boolean = false) = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = Color.BLACK; textSize = size; typeface = Typeface.create(Typeface.SANS_SERIF, if (bold) Typeface.BOLD else Typeface.NORMAL)
    }

    private fun stroke(width: Float) = Paint(Paint.ANTI_ALIAS_FLAG).apply { style = Paint.Style.STROKE; strokeWidth = width; color = Color.BLACK }

    /** Passkreuze mittig an allen vier Seiten + Eckmarken (alles in mm). */
    private fun marks(c: Canvas, ox: Double, oy: Double, w: Double, h: Double) {
        val p = stroke(0.25f)
        val cx = ox + w / 2; val cy = oy + h / 2; val r = MARK_R
        for ((x, y) in listOf(cx to oy - MARK_GAP, cx to oy + h + MARK_GAP, ox - MARK_GAP to cy, ox + w + MARK_GAP to cy)) {
            c.drawCircle(x.toFloat(), y.toFloat(), (r * 0.6).toFloat(), p)
            c.drawLine((x - r).toFloat(), y.toFloat(), (x + r).toFloat(), y.toFloat(), p)
            c.drawLine(x.toFloat(), (y - r).toFloat(), x.toFloat(), (y + r).toFloat(), p)
        }
        val l = 6.0
        for ((pt, s) in listOf((ox to oy) to (-1 to -1), (ox + w to oy) to (1 to -1), (ox to oy + h) to (-1 to 1), (ox + w to oy + h) to (1 to 1))) {
            val (x, y) = pt; val (sx, sy) = s
            c.drawLine((x + sx * 3).toFloat(), y.toFloat(), (x + sx * (3 + l)).toFloat(), y.toFloat(), p)
            c.drawLine(x.toFloat(), (y + sy * 3).toFloat(), x.toFloat(), (y + sy * (3 + l)).toFloat(), p)
        }
    }

    // ------------------------------------------------------------ Freigabe-PDF (A4) für Kunden – wie export.proof_pdf

    private const val A4_W = 210.0; private const val A4_H = 297.0; private const val PM = 15.0
    private val CUT_STROKE = Color.rgb(0xE6, 0x00, 0x7E)

    private fun wrap(t: String, p: Paint, width: Float): List<String> {
        val out = ArrayList<String>()
        for (para in t.split('\n')) {
            var line = ""
            for (w in para.split(' ').filter { it.isNotEmpty() }) {
                val cand = if (line.isEmpty()) w else "$line $w"
                if (line.isNotEmpty() && p.measureText(cand) > width) { out.add(line); line = w } else line = cand
            }
            out.add(line)
        }
        return out
    }

    private fun tx(size: Float, bold: Boolean = false, color: Int = Color.BLACK, right: Boolean = false) =
        text(size, bold).apply { this.color = color; if (right) textAlign = Paint.Align.RIGHT }

    private fun parseHex(h: String?): Int = try { Color.parseColor(h ?: "#000000") } catch (_: Exception) { Color.BLACK }

    fun proof(svg: String, meta: JSONObject, name: String): ByteArray {
        val doc = parse(svg)
        val grey = Color.rgb(0x55, 0x55, 0x55)
        val pdf = PdfDocument()
        val pg = pdf.startPage(PdfDocument.PageInfo.Builder(595, 842, 1).create())
        val c = pg.canvas
        c.scale(PT_PER_MM.toFloat(), PT_PER_MM.toFloat())
        c.drawColor(Color.WHITE)
        val today = SimpleDateFormat("dd.MM.yyyy", Locale.GERMANY).format(Date())
        c.drawText("Druckfreigabe", PM.toFloat(), 22f, tx(7.5f, true))
        c.drawText(meta.optString("date").ifEmpty { today }, (A4_W - PM).toFloat(), 22f, tx(3.6f, color = grey, right = true))
        c.drawLine(PM.toFloat(), 26.5f, (A4_W - PM).toFloat(), 26.5f, stroke(0.35f))
        c.drawText(meta.optString("title").ifEmpty { name }, PM.toFloat(), 33.5f, tx(4.6f, true))
        meta.optString("subtitle").takeIf { it.isNotEmpty() }?.let { c.drawText(it, PM.toFloat(), 39f, tx(3.4f, color = grey)) }

        // Vorschau
        val bx = PM; val by = 43.0; val bw = A4_W - 2 * PM; val bh = 92.0; val pad = 8.0
        c.drawRect(bx.toFloat(), by.toFloat(), (bx + bw).toFloat(), (by + bh).toFloat(), fillPaint(Color.rgb(0xF4, 0xF4, 0xF2)))
        val k = min((bw - 2 * pad) / doc.vbW, (bh - 2 * pad) / doc.vbH)
        val w = doc.vbW * k; val h = doc.vbH * k
        val x0 = bx + (bw - w) / 2; val y0 = by + (bh - h) / 2
        meta.optString("backdrop").takeIf { it.isNotEmpty() }?.let {
            c.drawRect(x0.toFloat(), y0.toFloat(), (x0 + w).toFloat(), (y0 + h).toFloat(), fillPaint(parseHex(it)))
        }
        val fills = doc.groups.filter { it.role != "cut" && it.role != "white" }
        val cuts = doc.groups.filter { it.role == "cut" }
        drawDoc(c, doc, x0, y0, w, h, fills)
        if (cuts.isNotEmpty()) {
            c.save(); c.translate(x0.toFloat(), y0.toFloat()); c.scale(k.toFloat(), k.toFloat())
            c.translate(-doc.vbX.toFloat(), -doc.vbY.toFloat())
            val dash = (1.6 / k).toFloat()
            val p = Paint(Paint.ANTI_ALIAS_FLAG).apply { style = Paint.Style.STROKE; strokeWidth = (0.35 / k).toFloat(); color = CUT_STROKE
                pathEffect = DashPathEffect(floatArrayOf(dash, dash * 0.6f), 0f) }
            for (g in cuts) for (segs in g.paths) c.drawPath(toPath(segs), p)
            c.restore()
            c.drawText("- - - Schnittkante", (bx + bw - 3).toFloat(), (by + bh - 3).toFloat(), tx(2.8f, color = CUT_STROKE, right = true))
        }

        // Daten links, Auftrag und Farben rechts
        val y = by + bh + 9
        c.drawText("Daten", PM.toFloat(), y.toFloat(), tx(3.8f, true))
        var ry = y + 6
        val rows = meta.optJSONArray("rows") ?: JSONArray()
        for (i in 0 until min(rows.length(), 14)) {
            val r = rows.optJSONArray(i) ?: continue
            c.drawText(r.optString(0), PM.toFloat(), ry.toFloat(), tx(3.2f, color = grey))
            val vp = tx(3.3f, true); val lines = wrap(r.optString(1), vp, 52f).take(3)
            lines.forEachIndexed { j, ln -> c.drawText(ln, (PM + 34).toFloat(), (ry + j * 4.2).toFloat(), vp) }
            ry += 5.6 + (lines.size - 1) * 4.2
        }
        val cx = 112.0
        c.drawText("Auftrag", cx.toFloat(), y.toFloat(), tx(3.8f, true))
        var cy = y + 6
        for ((label, key) in listOf("Kunde" to "kunde", "Auftrag" to "auftrag", "Stückzahl" to "menge")) {
            c.drawText(label, cx.toFloat(), cy.toFloat(), tx(3.2f, color = grey))
            val v = meta.optString(key).trim()
            if (v.isNotEmpty()) c.drawText(wrap(v, tx(3.3f, true), 60f).first(), (cx + 22).toFloat(), cy.toFloat(), tx(3.3f, true))
            else c.drawLine((cx + 22).toFloat(), (cy + 0.8).toFloat(), (A4_W - PM).toFloat(), (cy + 0.8).toFloat(),
                stroke(0.25f).apply { color = Color.rgb(0xBB, 0xBB, 0xBB) })
            cy += 6.2
        }
        val colors = meta.optJSONArray("colors") ?: JSONArray()
        val nc = min(colors.length(), 12)
        if (nc > 0) {
            cy += 3
            c.drawText("Farben", cx.toFloat(), cy.toFloat(), tx(3.8f, true))
            cy += 6
            for (i in 0 until nc) {
                val o = colors.optJSONObject(i) ?: continue
                val xx = (cx + (i % 2) * 42).toFloat(); val yy = (cy + (i / 2) * 6).toFloat()
                c.drawRect(xx, yy - 3.4f, xx + 4.2f, yy + 0.8f, fillPaint(parseHex(o.optString("hex"))))
                c.drawRect(xx, yy - 3.4f, xx + 4.2f, yy + 0.8f, stroke(0.2f).apply { color = Color.rgb(0x99, 0x99, 0x99) })
                c.drawText(o.optString("name").ifEmpty { o.optString("hex") }.take(22), xx + 6f, yy, tx(3.0f))
            }
            cy += ((nc + 1) / 2) * 6
        }
        var yb = max(ry, cy) + 4
        val note = meta.optString("notiz").trim()
        if (note.isNotEmpty()) {
            c.drawText("Hinweis", PM.toFloat(), yb.toFloat(), tx(3.8f, true))
            val lines = wrap(note, tx(3.3f), (A4_W - 2 * PM).toFloat()).take(4)
            lines.forEachIndexed { i, ln -> c.drawText(ln, PM.toFloat(), (yb + 6 + i * 4.4).toFloat(), tx(3.3f)) }
            yb += 8 + lines.size * 4.4
        }

        // Freigabe
        val fy = max(yb + 2, 236.0)
        c.drawLine(PM.toFloat(), fy.toFloat(), (A4_W - PM).toFloat(), fy.toFloat(), stroke(0.35f))
        val info = "Bitte prüfen Sie Motiv, Schreibweise, Farben und Maße. Farben am Bildschirm können vom Druck abweichen. " +
            "Mit Ihrer Unterschrift geben Sie den Druck in dieser Form frei."
        wrap(info, tx(3.1f), (A4_W - 2 * PM).toFloat()).forEachIndexed { i, ln ->
            c.drawText(ln, PM.toFloat(), (fy + 6 + i * 4.2).toFloat(), tx(3.1f, color = Color.rgb(0x33, 0x33, 0x33)))
        }
        val cyb = (fy + 20).toFloat()
        listOf("Freigegeben", "Freigegeben mit Änderungen", "Nicht freigegeben").forEachIndexed { i, lab ->
            val xx = (PM + i * 60).toFloat()
            c.drawRect(xx, cyb - 3.6f, xx + 4.2f, cyb + 0.6f, stroke(0.3f))
            c.drawText(lab, xx + 6.5f, cyb, tx(3.3f))
        }
        val ly = cyb + 18
        c.drawLine(PM.toFloat(), ly, (PM + 60).toFloat(), ly, stroke(0.3f))
        c.drawLine((PM + 75).toFloat(), ly, (A4_W - PM).toFloat(), ly, stroke(0.3f))
        c.drawText("Datum", PM.toFloat(), ly + 4.5f, tx(2.9f, color = grey))
        c.drawText("Unterschrift", (PM + 75).toFloat(), ly + 4.5f, tx(2.9f, color = grey))
        c.drawText("Erstellt mit Vektorwerk", (A4_W - PM).toFloat(), (A4_H - 8).toFloat(), tx(2.6f, color = Color.rgb(0x99, 0x99, 0x99), right = true))
        pdf.finishPage(pg)
        return ByteArrayOutputStream().also { pdf.writeTo(it); pdf.close() }.toByteArray()
    }

    // ------------------------------------------------------------ Plotter (Flex/Flock) und DXF – wie export.plotter_zip / svg_to_dxf

    private const val PLOT_GAP = 3.0   // mm Entgitterrahmen bzw. Passermarken → Motiv
    private const val MARK = 6.0       // mm Passermarke (Plus-Form)
    private val CUT_NAMES = setOf("CutContour", "cutkontur", "kiss_cut", "Thru-cut", "Kiss-cut")

    private class Layer(val label: String, val hex: String, val paths: List<List<Seg>>)

    /** Ebenen in mm (y nach unten); roles = welche Ebenen. */
    private fun layersMm(doc: Doc, widthCm: Double, roles: Set<String>): Triple<List<Layer>, Double, Double> {
        val w = widthCm * 10.0; val k = w / doc.vbW
        val labs = labels(doc.groups)
        val out = doc.groups.indices.filter { doc.groups[it].role in roles }.map { i ->
            val g = doc.groups[i]
            val paths = g.paths.map { segs -> segs.map { sg ->
                Seg(sg.op, DoubleArray(sg.v.size) { j -> if (j % 2 == 0) (sg.v[j] - doc.vbX) * k else (sg.v[j] - doc.vbY) * k }) } }
            Layer(if (g.role == "cut") (g.spot ?: "CutContour") else labs[i].first, g.hex.uppercase(), paths)
        }.filter { it.paths.isNotEmpty() }
        return Triple(out, w, doc.vbH * k)
    }

    private fun flatten(segs: List<Seg>, tol: Double = 0.05): List<List<DoubleArray>> {
        val polys = ArrayList<List<DoubleArray>>(); var cur = ArrayList<DoubleArray>(); var x = 0.0; var y = 0.0
        for (sg in segs) when (sg.op) {
            'M' -> { if (cur.size > 1) polys.add(cur); cur = arrayListOf(doubleArrayOf(sg.v[0], sg.v[1])); x = sg.v[0]; y = sg.v[1] }
            'L' -> { cur.add(doubleArrayOf(sg.v[0], sg.v[1])); x = sg.v[0]; y = sg.v[1] }
            'C' -> {
                val (x1, y1, x2) = Triple(sg.v[0], sg.v[1], sg.v[2]); val y2 = sg.v[3]; val x3 = sg.v[4]; val y3 = sg.v[5]
                val d = Math.abs(x1 - x) + Math.abs(y1 - y) + Math.abs(x2 - x1) + Math.abs(y2 - y1) + Math.abs(x3 - x2) + Math.abs(y3 - y2)
                val n = max(2, min(64, sqrt(d / tol).toInt() + 1))
                for (i in 1..n) {
                    val t = i.toDouble() / n; val u = 1 - t
                    cur.add(doubleArrayOf(u * u * u * x + 3 * u * u * t * x1 + 3 * u * t * t * x2 + t * t * t * x3,
                                          u * u * u * y + 3 * u * u * t * y1 + 3 * u * t * t * y2 + t * t * t * y3))
                }
                x = x3; y = y3
            }
            'Z' -> { if (cur.size > 1) polys.add(cur); cur = if (cur.isNotEmpty()) arrayListOf(cur[0]) else ArrayList() }
        }
        if (cur.size > 1) polys.add(cur)
        return polys
    }

    private fun closed(p: List<DoubleArray>) = p.size > 2 && Math.abs(p[0][0] - p.last()[0]) < 1e-6 && Math.abs(p[0][1] - p.last()[1]) < 1e-6

    /** DXF R12 (mm): je Polygon eine POLYLINE auf ihrer Ebene. */
    private fun dxf(ents: List<Triple<String, List<DoubleArray>, Boolean>>): ByteArray {
        val o = StringBuilder()
        fun add(vararg a: String) { for (x in a) o.append(x).append("\r\n") }
        add("0", "SECTION", "2", "HEADER", "9", "\$ACADVER", "1", "AC1009", "9", "\$INSUNITS", "70", "4",
            "9", "\$MEASUREMENT", "70", "1", "0", "ENDSEC", "0", "SECTION", "2", "ENTITIES")
        for ((layer, pts, isClosed) in ents) {
            add("0", "POLYLINE", "8", layer, "66", "1", "10", "0", "20", "0", "30", "0", "70", if (isClosed) "1" else "0")
            for (q in pts) add("0", "VERTEX", "8", layer, "10", "%.3f".format(Locale.ROOT, q[0]), "20", "%.3f".format(Locale.ROOT, q[1]), "30", "0")
            add("0", "SEQEND", "8", layer)
        }
        add("0", "ENDSEC", "0", "EOF")
        return o.toString().toByteArray(Charsets.US_ASCII)
    }

    private fun layerName(l: Layer): String {
        val raw = if (l.label in CUT_NAMES || !l.label.startsWith("Farbe")) l.label else "${l.label}_${l.hex.drop(1)}"
        return raw.replace(Regex("[^A-Za-z0-9_-]+"), "_").take(31)
    }

    private fun dxfOf(doc: Doc, widthCm: Double): ByteArray {
        val (layers, _, h) = layersMm(doc, widthCm, setOf("color", "cut", "underbase", "white", "bg", "border"))
        require(layers.isNotEmpty()) { "Keine Pfade im SVG." }
        val ents = ArrayList<Triple<String, List<DoubleArray>, Boolean>>()
        for (l in layers) for (segs in l.paths) for (poly in flatten(segs)) {
            val pts = poly.map { doubleArrayOf(it[0], h - it[1]) }; val c = closed(pts)
            ents.add(Triple(layerName(l), if (c) pts.dropLast(1) else pts, c))
        }
        return dxf(ents)
    }

    private fun plus(cx: Double, cy: Double): List<DoubleArray> {
        val a = MARK / 2; val b = 0.6
        return listOf(cx - b to cy - a, cx + b to cy - a, cx + b to cy - b, cx + a to cy - b, cx + a to cy + b, cx + b to cy + b,
            cx + b to cy + a, cx - b to cy + a, cx - b to cy + b, cx - a to cy + b, cx - a to cy - b, cx - b to cy - b)
            .map { doubleArrayOf(it.first, it.second) }
    }

    /** Flex/Flock: je Folienfarbe eine SVG- und eine DXF-Datei mit gleichem Rahmen und gleichen Passermarken. */
    private fun plotter(doc: Doc, name: String, widthCm: Double, mirror: Boolean, frame: Boolean, marks: Boolean): ByteArray {
        val (layers, w, h) = layersMm(doc, widthCm, setOf("color"))
        require(layers.isNotEmpty()) { "Keine Farbebenen im SVG." }
        val flat = layers.map { l -> l to l.paths.flatMap { flatten(it) } }
        val all = flat.flatMap { it.second }.flatten()
        val bx0 = all.minOf { it[0] }; val by0 = all.minOf { it[1] }; val bx1 = all.maxOf { it[0] }; val by1 = all.maxOf { it[1] }
        val extra = if (marks) { val o = PLOT_GAP + MARK / 2; listOf(plus(bx0 - o, by0 - o), plus(bx1 + o, by0 - o), plus(bx0 - o, by1 + o)) } else emptyList()
        val ext = all + extra.flatten()
        val fx0 = ext.minOf { it[0] } - PLOT_GAP; val fy0 = ext.minOf { it[1] } - PLOT_GAP
        val fx1 = ext.maxOf { it[0] } + PLOT_GAP; val fy1 = ext.maxOf { it[1] } + PLOT_GAP
        val rect = listOf(doubleArrayOf(fx0, fy0), doubleArrayOf(fx1, fy0), doubleArrayOf(fx1, fy1), doubleArrayOf(fx0, fy1))
        val m = 2.0; val pw = fx1 - fx0 + 2 * m; val ph = fy1 - fy0 + 2 * m
        fun tx(x: Double, y: Double): DoubleArray { val xx = x - fx0 + m; return doubleArrayOf(if (mirror) pw - xx else xx, y - fy0 + m) }
        fun f3(v: Double) = "%.3f".format(Locale.ROOT, v)
        fun svgPath(segs: List<Seg>) = segs.joinToString("") { sg ->
            sg.op + (0 until sg.v.size step 2).joinToString(" ") { j -> val q = tx(sg.v[j], sg.v[j + 1]); "${f3(q[0])} ${f3(q[1])}" } }
        fun polyD(pts: List<DoubleArray>) = "M" + pts.joinToString("L") { val q = tx(it[0], it[1]); "${f3(q[0])} ${f3(q[1])}" } + "Z"
        val size = "%.1f × %.1f cm".format(Locale.ROOT, w / 10, h / 10).replace(".", ",")
        val buf = ByteArrayOutputStream()
        ZipOutputStream(buf).use { z ->
            fun put(n: String, b: ByteArray) { z.putNextEntry(ZipEntry(n)); z.write(b); z.closeEntry() }
            flat.forEachIndexed { i, (l, polys) ->
                val fname = safeName("${name}_${i + 1}_${l.label}_${l.hex.drop(1)}").replace(' ', '_')
                val parts = arrayListOf("<g id=\"Schnitt\" fill=\"${l.hex}\" fill-rule=\"evenodd\">" + l.paths.joinToString("") { "<path d=\"${svgPath(it)}\"/>" } + "</g>")
                if (extra.isNotEmpty()) parts.add("<g id=\"Passermarken\" fill=\"${l.hex}\">" + extra.joinToString("") { "<path d=\"${polyD(it)}\"/>" } + "</g>")
                if (frame) parts.add("<g id=\"Entgitterrahmen\" fill=\"none\" stroke=\"#000000\" stroke-width=\"0.1\"><path d=\"${polyD(rect)}\"/></g>")
                put("$fname.svg", ("<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n<svg xmlns=\"http://www.w3.org/2000/svg\" width=\"${"%.2f".format(Locale.ROOT, pw)}mm\" " +
                    "height=\"${"%.2f".format(Locale.ROOT, ph)}mm\" viewBox=\"0 0 ${f3(pw)} ${f3(ph)}\">\n<!-- Vektorwerk Plotterdatei: ${l.label} ${l.hex}, $size" +
                    (if (mirror) ", gespiegelt" else "") + " -->\n" + parts.joinToString("\n") + "\n</svg>\n").toByteArray())
                val ents = ArrayList<Triple<String, List<DoubleArray>, Boolean>>()
                for (poly in polys) { val pts = poly.map { tx(it[0], it[1]) }; val c = closed(pts)
                    ents.add(Triple("Schnitt", (if (c) pts.dropLast(1) else pts).map { doubleArrayOf(it[0], ph - it[1]) }, c)) }
                for (p in extra) ents.add(Triple("Passermarken", p.map { val q = tx(it[0], it[1]); doubleArrayOf(q[0], ph - q[1]) }, true))
                if (frame) ents.add(Triple("Entgitterrahmen", rect.map { val q = tx(it[0], it[1]); doubleArrayOf(q[0], ph - q[1]) }, true))
                put("$fname.dxf", dxf(ents))
            }
            put("LIESMICH.txt", listOf(
                "Vektorwerk – Plotterdateien für $name ($size)", "",
                "Je Folienfarbe eine Datei (SVG und DXF, Maße in mm). ${flat.size} Farbe(n).",
                if (mirror) "Gespiegelt: ja – Flex/Flock wird mit der Klebeseite nach oben geschnitten."
                else "Gespiegelt: nein – vor dem Schneiden in der Plotter-Software spiegeln!",
                if (frame) "Entgitterrahmen: 3 mm um Motiv und Passermarken – erleichtert das Entgittern." else "",
                if (marks) "Passermarken: drei Kreuze an denselben Stellen in allen Farben. Beim Pressen die Kreuze der Farben" +
                    " übereinanderlegen, dann sitzt alles genau." else "",
                "", "Mindeststrich: Flex ab etwa 1 mm, Flock ab etwa 1,5 mm – feinere Linien lösen sich beim Entgittern.",
                "Beim Pressen: hellere Farben zuerst, dunklere darüber. Folie nur kurz vorpressen, erst die letzte Farbe voll.",
            ).joinToString("\r\n").toByteArray())
        }
        return buf.toByteArray()
    }

    // ------------------------------------------------------------ ZIP

    private val SAFE = Regex("[^\\p{L}\\p{N}._ -]+")
    fun safeName(name: String): String = SAFE.replace(name, "_").trim().ifEmpty { "motiv" }

    fun zip(items: JSONArray, formats: List<String>, film: JSONObject? = null, plot: JSONObject? = null): ByteArray {
        val buf = ByteArrayOutputStream()
        val used = HashSet<String>()
        ZipOutputStream(buf).use { z ->
            for (i in 0 until items.length()) {
                val it = items.getJSONObject(i)
                val base = safeName(it.optString("name", "motiv"))
                var folder = base; var k = 2
                while (folder in used) folder = "${base}_${k++}"
                used.add(folder)
                for (fmt in formats) {
                    if (fmt in setOf("films", "plotter") && it.has("textil") && !it.optBoolean("textil", true)) continue  // nur Shirt-Motive
                    val body = convert(it.getString("svg"), fmt, it.optDouble("width_cm", 28.0), base, film, plot)
                    z.putNextEntry(ZipEntry("$folder/$base${SUFFIX[fmt]}")); z.write(body); z.closeEntry()
                }
                val cut = it.optString("cut_svg", "")
                if (cut.isNotBlank()) {  // nur Schnittlinie, für Schneideplotter
                    z.putNextEntry(ZipEntry("$folder/${base}_Schnittlinie.svg")); z.write(cut.toByteArray()); z.closeEntry()
                    z.putNextEntry(ZipEntry("$folder/${base}_Schnittlinie.pdf"))
                    z.write(convert(cut, "pdf", it.optDouble("width_cm", 28.0), base)); z.closeEntry()
                    z.putNextEntry(ZipEntry("$folder/${base}_Schnittlinie.dxf"))
                    z.write(convert(cut, "dxf", it.optDouble("width_cm", 28.0), base)); z.closeEntry()
                }
            }
        }
        return buf.toByteArray()
    }
}
