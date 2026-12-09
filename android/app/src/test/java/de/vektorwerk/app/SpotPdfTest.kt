package de.vektorwerk.app

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.ByteArrayOutputStream
import java.util.zip.Inflater

class SpotPdfTest {

    private fun rect(x: Double, y: Double, w: Double, h: Double) = listOf(
        Exporter.Seg('M', doubleArrayOf(x, y)), Exporter.Seg('L', doubleArrayOf(x + w, y)),
        Exporter.Seg('L', doubleArrayOf(x + w, y + h)), Exporter.Seg('L', doubleArrayOf(x, y + h)), Exporter.Seg('Z', DoubleArray(0)))

    private fun doc() = Exporter.Doc(-20.0, -20.0, 890.0, 590.0, listOf(
        Exporter.Group(0, "#FFFFFF", null, "white", listOf(rect(100.0, 100.0, 300.0, 200.0)), spot = "RDG_WHITE"),
        Exporter.Group(0, "#C8102E", null, "color", listOf(rect(100.0, 100.0, 300.0, 200.0))),
        Exporter.Group(0, "#FF00FF", null, "cut", listOf(rect(0.0, 0.0, 850.0, 550.0)), strokeW = 1.0, spot = "CutContour"),
    ), trim = doubleArrayOf(0.0, 0.0, 850.0, 550.0))

    private fun boxMm(pdf: String, key: String): List<Double> =
        Regex("/$key \\[([^\\]]+)]").find(pdf)!!.groupValues[1].trim().split(" ").map { Math.round(it.toDouble() * 25.4 / 72 * 100) / 100.0 }

    @Test
    fun sonderfarbenUndFormat() {
        val bytes = SpotPdf.write(doc(), 8.9, "Test (1)")
        val pdf = String(bytes, Charsets.ISO_8859_1)
        assertTrue(pdf.startsWith("%PDF-1.6"))
        assertTrue("CutContour als Separation", pdf.contains("/Separation /CutContour /DeviceCMYK"))
        assertTrue("Weiß mit Profilnamen", pdf.contains("/Separation /RDG_WHITE /DeviceCMYK"))
        assertEquals(listOf(0.0, 0.0, 89.0, 59.0), boxMm(pdf, "MediaBox"))
        assertEquals(listOf(2.0, 2.0, 87.0, 57.0), boxMm(pdf, "TrimBox"))
        // Inhalt: Überdrucken + Kontur für die Schnittlinie
        val start = pdf.indexOf("stream\n") + 7
        val len = Regex("/Length (\\d+)").find(pdf)!!.groupValues[1].toInt()
        val inf = Inflater(); inf.setInput(bytes, start, len)
        val out = ByteArrayOutputStream(); val buf = ByteArray(4096)
        while (!inf.finished()) out.write(buf, 0, inf.inflate(buf))
        val content = out.toString("US-ASCII")
        assertTrue(content.contains("/GSop gs /CS1 CS 1 SCN"))
        assertTrue(content.contains("\nS\n"))
        // xref zeigt auf echte Objekte
        val xref = Regex("startxref\n(\\d+)").find(pdf)!!.groupValues[1].toInt()
        assertTrue(pdf.startsWith("xref", xref))
    }

    @Test
    fun sonderzeichenImNamen() {
        assertEquals("/Thru-cut", SpotPdf.pdfName("Thru-cut"))
        assertEquals("/Wei#C3#9F", SpotPdf.pdfName("Weiß"))
        assertEquals("/Kiss#20Cut", SpotPdf.pdfName("Kiss Cut"))
    }
}
