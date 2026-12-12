# Vektorwerk

Lokale App, die Logos und Motive automatisch in druckfertige Vektordateien umwandelt. Eingabe: PNG, JPG, WEBP, HEIC (iPhone-Fotos) sowie Kundendateien als PDF, SVG oder Illustrator-.ai (mit PDF-Inhalt). PDFs werden auf den Inhalt der ersten Seite zugeschnitten; EPS geht nicht.

## Starten

```bash
./start.sh
```

Danach läuft die App unter http://localhost:8765. Alles bleibt lokal, es werden keine Bilder hochgeladen.

## So funktioniert es

1. **Hochskalieren und entrauschen:** Kleine oder stark komprimierte JPGs werden geglättet (Mean-Shift + Bilateralfilter).
2. **Hintergrund erkennen:** Einfarbiger Rand oder Transparenz wird entfernt.
3. **Farben finden:** k-Means im Lab-Farbraum, nur auf flachen Flächen. Kantenpixel und Mischfarben (Antialiasing-Säume) werden verworfen.
4. **Farben säubern:** Fast-Weiß wird zu `#FFFFFF`, Fast-Schwarz zu `#000000`.
5. **Kanten glätten:** Jede Farbmaske wird weichgezeichnet und dann per argmax zugeordnet, so entstehen keine Treppen und keine neuen Farben.
6. **Nachzeichnen:** Jede Farbe einzeln mit vtracer, Ergebnis ist eine Ebene pro Farbe (Inkscape/Illustrator-kompatibel).

## Presets

| Preset | Farben | Ebenen | Gedacht für |
|---|---|---|---|
| Siebdruck | bis 6 | nebeneinander + 1 px Überfüllung | ein Sieb pro Farbe |
| Flex / Flock | bis 3 | nebeneinander, stark vereinfacht | Plotter |
| DTF / Digitaldruck | bis 16 | gestapelt (keine Blitzer) | Digitaldruck |
| Maximale Details | bis 32 | gestapelt | Illustrationen |

## Werkzeuge für den Textildruck

- **Pantone:** Zu jeder Farbe wird der nächste Pantone-Ton (Solid Coated, CIEDE2000) angezeigt und lässt sich per Klick übernehmen. Die Hex-Werte sind Bildschirm-Näherungen, verbindlich ist der Farbfächer. Datenquelle: npm-Paket `pantone-colors` (MIT).
- **Farben zusammenlegen:** Eine Farbe lässt sich in eine andere aufnehmen. Die Engine rechnet dann mit fester Palette neu, deshalb entstehen keine Nahtstellen. Mit „Trennen“ wird das rückgängig gemacht.
- **Weiß-Unterleger:** Weiße Grundierung unter allen gedruckten Farben, um 0–1,5 mm geschrumpft. Sie wird als erster Film gedruckt.
- **Shirtfarbe aussparen (automatisch):** Ebenen in Shirtfarbe werden nach dem Vektorisieren und bei jedem Wechsel der Shirtfarbe automatisch ausgeblendet, dort scheint der Stoff durch. Weiß-auf-Schwarz-Motive werden so ohne Klick zu 1 Sieb. Manuell per Auge ein- oder ausgeblendete Ebenen bleiben unangetastet. Der Druck-Check zählt nur gedruckte Ebenen.
- **Weitere Größe (Varianten):** Über das Symbol am Motiv entsteht eine Kopie in anderer Druckbreite – Schnellwahl Brust 10 cm, Rücken 28 cm, Ärmel 7 cm oder eigener Wert. Alle Bearbeitungen bleiben, Druck-Check und Unterleger werden für die neue Größe neu gerechnet; der Name bekommt einen Zusatz (z. B. `_Ruecken_28cm`).
- **Mockup:** Das Motiv in echter Größe auf einem T-Shirt (S–3XL, vorne/hinten, Abstand zum Kragen), mit Warnung bei zu großem Motiv.

## Prüfen und Nachbessern

- **Druck-Check:** Findet je Farbe Linien und Details unter der Mindeststärke (Siebdruck 0,5 mm, Plotter 1,0 mm, DTF 0,3 mm, anpassbar) sowie zu enge Lücken zum Shirt hin, die beim Druck zulaufen. Die Stellen werden im Bild rot bzw. blau markiert. „Dünne Stellen verdicken“ bringt Linien automatisch auf Mindeststärke.
- **Nachbessern (Pinsel, Taste B):** Flächen direkt im Bild umfärben oder mit dem Radierer zu Hintergrund machen. Die Striche werden nach jedem Absetzen übernommen, und das Motiv wird mit fester Palette neu berechnet. `[` und `]` ändern die Pinselgröße, rechte Maustaste oder Leertaste verschiebt das Bild.
- **Rückgängig/Wiederholen:** `Strg+Z` / `Strg+Y` (oder `Strg+Umschalt+Z`) für alle Änderungen am Motiv, bis zu 50 Schritte pro Motiv.

## Bedienung

Linke Seitenleiste: Tabs **Motive** und **Einstellungen**. Rechte Seitenleiste: Tabs **Ebenen & Prüfen** und **Export**. In der Mitte liegt immer die Vorschau. In schmalen Fenstern (unter 900 px) wechselt die Oberfläche zur Handy-Ansicht mit einer Navigationsleiste unten.

## Hilfe für Einsteiger

- **Einführung:** Beim ersten Start erklären fünf kurze Schritte den Ablauf. Über **?** oben → „Einführung ansehen“ lässt sie sich wieder öffnen.
- **Hilfe (?):** Schnellstart, Begriffe von Vektor bis Pantone und häufige Fragen. Das kleine **?** neben einer Überschrift springt direkt zur passenden Erklärung.
- **Erste Schritte:** Eine Checkliste unter „Motive“ hakt sich beim Benutzen selbst ab: Bild laden → Shirtfarbe → Druck-Check → Speichern.

## Projekte

- **Speichern/Öffnen:** `Strg+S` oder „Speichern“ legt das Projekt im Ordner `projekte/` ab, mit Originalbildern, Ergebnissen, Farben, Pinselstrichen und Mockup-Einstellungen.
- **Automatische Sicherung:** Jede Änderung wird nach kurzer Zeit als „Letzte Sitzung“ gesichert. Beim nächsten Start lässt sie sich mit einem Klick wiederherstellen.
- **Auftragsdaten:** Kunde, Auftrag, Stückzahl und Hinweis aus dem Freigabe-Dialog gehören zum Projekt und werden mit ihm gespeichert. Die Projektliste zeigt Kunde und Auftrag und lässt sich danach durchsuchen.
- **Als Kopie speichern:** „Kopie“ legt ein neues Projekt unter neuem Namen an, das Original bleibt unverändert – praktisch für Nachbestellungen.

## Merch: Sticker, Aufnäher, Buttons

Unter **Einstellungen → Produkt** wählst du, was gedruckt wird. Die Form, die Schnittlinie und der Rand werden in der Oberfläche berechnet. Deshalb liefern PC und Handy dieselben Dateien.

- **T-Shirt & Textil:** mit Druckbreite, Shirt-Mockup und Siebdruck-Filmen. Die Druckbreite gilt für das Motiv selbst, ein Rand im Kundenbild zählt nicht mit.
- **Sticker:**
  - Formen: Kontur ums Motiv, Kreis, Rechteck oder abgerundet.
  - Einstellbar sind die Druckerei (Profil), der Abstand zur Schnittlinie, eine bedruckte Hintergrundfarbe oder transparente Folie (mit Weißdruck, wenn die Druckerei ihn kann) und der Beschnitt. Der Beschnitt gilt auch bei Klarfolie, dort bleibt er leer.
- **Aufnäher:**
  - Formen: Kontur, Kreis, Oval, Rechteck oder abgerundet.
  - Einstellbar sind die Stofffarbe sowie der gestickte Rand mit Breite und Farbe.
  - Der Druck-Check prüft hier ab 1 mm.
  - Die Stickdatei (DST) erstellt der Hersteller aus dem PDF.
- **Button:**
  - Größen 25, 32, 38, 56 und 59 mm.
  - Die Druckvorlage enthält den Umschlag, der Ø ist anpassbar.
  - Das Motiv füllt die sichtbare Fläche.

Die **Motivbreite** ist die Breite des sichtbaren Motivs. Die Endgröße kommt mit Abstand und Rand dazu. Farben, die der Hintergrund- oder Stofffarbe entsprechen, werden automatisch ausgespart.

Schnittlinie und Weißdruck liegen in PDF und EPS als **echte Sonderfarben** (Separation) mit Überdrucken. Den Namen bestimmt das Druckerei-Profil: z. B. `CutContour`, `RDG_WHITE` (Roland) oder bei WIRmachenDRUCK `cutkontur` für Sticker in freier Form – bei festen Formen (Rechteck, Kreis, Oval) will WIRmachenDRUCK keine Linie in der Datei. Das PDF hat das Datenformat als Seite und das Endformat als TrimBox. Im PNG und in den Filmen fehlen Schnittlinie und Weiß. Zusätzlich gibt es **Schnittlinie SVG/PDF/DXF** einzeln für Schneideplotter wie Cricut, Silhouette oder Summa. Die ZIP legt alle drei Schnittlinien-Dateien automatisch dazu.

**Konturschnitt-Prüfung:** Bei der Form „Kontur“ warnt die Prüfliste, wenn der Sticker (oder Aufnäher) in mehrere Teile zerfällt – dann den Abstand vergrößern – und wenn die Form irgendwo schmaler als 2 mm ist (dort reißt er beim Schneiden oder Abziehen).

Grenzen:
- Die Umschlag-Maße für Buttons sind Richtwerte und sollten mit dem Hersteller abgeglichen werden.

## Export

- **PDF / EPS** für die Druckerei, in echter Druckgröße (cm)
- **SVG** zum Weiterbearbeiten, jede Farbe als benannte Ebene
- **PNG** mit 300 dpi (als Angabe in der Datei, damit Photoshop und DTF-Software die richtige Größe öffnen), transparent
- **Siebdruck-Filme:** mehrseitiges PDF. Seite 1 ist eine farbige Übersicht mit Druckreihenfolge, danach folgt pro Farbe ein schwarzer Film mit Passkreuzen, Eckmarken und Beschriftung (Farbe/Pantone, Größe, Datum). Papier „Automatisch“ (Seite so groß wie nötig) oder A4/A3/A3+ für den eigenen Drucker, wahlweise gespiegelt und mit 10-cm-Kontrollmaß zum Nachmessen. Passt das Motiv nicht aufs Papier, sagt die App das vorher.
- **Plotterdateien Flex/Flock:** ZIP mit je Folienfarbe einer SVG- und einer DXF-Datei in mm, gespiegelt, mit Entgitterrahmen (3 mm) und drei Passermarken an denselben Stellen in allen Farben. Mindeststrich: Flex etwa 1 mm, Flock etwa 1,5 mm.
- **Schnittlinie DXF:** für Sticker & Co., zusätzlich zu SVG und PDF – die kostenlose Silhouette Studio öffnet nur DXF.
- **Teilen:** Nach dem Herunterladen lässt sich die Datei direkt per WhatsApp, Mail usw. teilen (Android-App; im Browser, wenn er Dateien teilen kann).
- **ZIP:** alle Motive in den gewählten Formaten, ein Ordner pro Motiv

## Auf einem Server betreiben

Damit auch iPhone-, Mac- oder Windows-Nutzer Vektorwerk im Browser verwenden können, lässt es sich als Docker-Container betreiben:

```bash
docker build -t vektorwerk vektorwerk/
docker run -d -p 127.0.0.1:8030:7860 -e VEKTORWERK_PER_VISITOR=1 -v ./projekte:/tmp/projekte vektorwerk
# optional MCP für Claude: -e VEKTORWERK_MCP_TOKEN=… -e VEKTORWERK_PUBLIC_URL=https://…
```

Davor gehört ein Reverse-Proxy mit HTTPS (z. B. Caddy). Für einen öffentlichen Server `VEKTORWERK_PER_VISITOR=1` setzen: Jeder Browser bekommt per Cookie einen eigenen Projektordner (max. 500 MB, `VEKTORWERK_VISITOR_QUOTA_MB`), niemand sieht fremde Projekte. Optional schützt `VEKTORWERK_PASSWORD` den ganzen Server mit einem Passwort (Benutzername egal).

## Vektorwerk mit Claude nutzen (MCP)

Vektorwerk bringt einen MCP-Server mit. Damit kann Claude (Claude Code, Claude Desktop oder ein anderer MCP-Client) die Druckdateien direkt erzeugen, etwa: „Mach aus logo.png einen Kontur-Sticker, 8 cm breit, für WIRmachenDRUCK“.

| Werkzeug | Was es macht |
|---|---|
| `verfahren`, `druckereien` | listen die Voreinstellungen und die Druckerei-Profile |
| `vektorisieren` | Bild → SVG mit einer Ebene je Farbe, Farben mit Pantone-Vorschlag, Druck-Check |
| `textil_dateien` | T-Shirt/Textil: PDF, SVG, EPS, PNG 300 dpi, Siebdruck-Filme (Papier, gespiegelt, Kontrollmaß), Flex/Flock-Plotterdateien; Unterleger bei dunklem Textil |
| `sticker` | Druck-PDF mit Schnittlinie, Beschnitt und Weißdruck passend zur Druckerei, Schnittlinie auch als SVG/PDF/DXF, dazu eine Prüfliste (inkl. Konturschnitt: zerfällt der Sticker, Engstellen unter 2 mm) |
| `aufnaeher`, `button` | Aufnäher mit Rand bzw. Button-Vorlage mit Umschlag |

Als Bild gehen auch PDF, SVG, .ai (mit PDF-Inhalt) und HEIC. Mit `kunde`, `auftrag`, `stueckzahl` oder `notiz` entsteht zusätzlich ein Freigabe-PDF. Sticker, Aufnäher und Buttons rechnet der Server genau wie die Oberfläche (`app/product.py`, ein Test vergleicht beide).

**Lokal** (Eingabe: Dateipfad, Ausgabe: Ordner „Vektorwerk“ neben dem Bild oder `ausgabe_ordner`):

```bash
claude mcp add vektorwerk -- uv run --directory /pfad/zu/vektorwerk python -m app.mcp_server
```

Mit den PC-Paketen geht es ohne Python: `Vektorwerk-1.4.0-x86_64.AppImage --mcp` (Linux) bzw. `Vektorwerk-MCP.exe` aus dem Windows-ZIP. Für Claude Desktop trägt man dasselbe Programm in `claude_desktop_config.json` unter `mcpServers` ein. Ist AppImageLauncher installiert, fängt er den Start ab und fragt per Fenster nach – dann beim Eintrag `APPIMAGELAUNCHER_DISABLE=1` als Umgebungsvariable setzen (`claude mcp add -e APPIMAGELAUNCHER_DISABLE=1 …`).

**Auf dem Server** (Streamable HTTP unter `/mcp`): `VEKTORWERK_MCP_TOKEN` (mindestens 24 Zeichen, z. B. `openssl rand -hex 32`) und `VEKTORWERK_PUBLIC_URL` (z. B. `https://vektor.example.org`) setzen. Zugang nur mit `Authorization: Bearer <Token>`. Bilder kommen als `bild_base64` oder als https-Adresse (nur öffentliche Server, höchstens 20 MB). Die Ergebnisse gibt es als Download-Links, die 24 Stunden gelten.

```bash
claude mcp add --transport http vektorwerk https://vektor.example.org/mcp --header "Authorization: Bearer <Token>"
```

## Android-App

Die Android-App liegt in `../android` und läuft komplett offline. Sie nutzt dieselbe Oberfläche (`app/static/index.html`) in einer WebView. Die Engine ist nach Kotlin portiert (OpenCV für Android plus ein eigener Bézier-Tracer statt vtracer).

- **Installieren:** `../Vektorwerk.apk` aufs Handy kopieren und öffnen, oder mit USB-Debugging `adb install -r ../Vektorwerk.apk`. Voraussetzung: Android 10 oder neuer, arm64.
- **Bilder laden:** über „Bilder auswählen“ oder per „Teilen“ aus der Galerie direkt an Vektorwerk.
- **Exporte** landen in `Download/Vektorwerk`, Projekte im App-Speicher.
- **Bedienung:** Unten ist eine Leiste mit **Motive · Einstellen · Vorschau · Ebenen · Export**. Speichern, Öffnen und Neu liegen hinter ⋮. Die Zurück-Taste springt zur vorherigen Ansicht. Zoomen und Verschieben geht mit zwei Fingern.
- **Signatur:** Liegt `~/.config/vektorwerk/signing.properties` vor (siehe `../android/signing.properties.example`), wird die Release-APK damit signiert, sonst mit dem Debug-Schlüssel.
- **Bauen** (JDK 21, Android SDK):
  ```
  cd ../android && ./gradlew :app:assembleRelease
  ```
  Für den Emulator zusätzlich `-Pvektorwerk.abis=x86_64` angeben.
