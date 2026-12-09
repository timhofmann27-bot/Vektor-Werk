<p align="center"><img src="docs/logo.png" alt="Vektorwerk" width="200"></p>

# Vektorwerk

Macht aus Logos und Motiven (PNG/JPG/WEBP) druckfertige Vektordateien – für T-Shirts (Siebdruck, Flex/Flock, DTF), Sticker, Aufnäher und Buttons.

- **PC-App** (`vektorwerk/`): läuft lokal im Browser, es werden keine Bilder hochgeladen.
- **Android-App** (`android/`): offline, gleiche Oberfläche, eigene Kotlin-Engine. Nur die Update-Prüfung fragt einmal am Tag kurz bei GitHub nach (in der Hilfe abschaltbar).

Funktionen, Bedienung und Export: siehe [vektorwerk/README.md](vektorwerk/README.md).

## Schnellstart

PC ohne Installation: unter **Releases** herunterladen –
- **Linux:** `Vektorwerk-…-x86_64.AppImage` ausführbar machen und starten (Doppelklick).
- **Windows:** `Vektorwerk-Windows-….zip` entpacken und `Vektorwerk/Vektorwerk.exe` starten.

Der Browser öffnet sich von selbst; das Programm beendet sich, wenn der Tab geschlossen wird. Projekte liegen unter `~/.local/share/vektorwerk` bzw. `%APPDATA%\Vektorwerk`.

PC aus dem Quellcode (Linux/macOS, braucht [uv](https://docs.astral.sh/uv/) und Cairo):

```bash
cd vektorwerk && ./start.sh
```

Android: die APK unter **Releases** herunterladen und installieren (Android 10+, arm64).

Selbst bauen (JDK 21, Android SDK):

```bash
cd android && ./gradlew :app:assembleRelease
```

Ohne eigenen Signaturschlüssel wird die APK mit dem Debug-Schlüssel signiert. Für einen eigenen Schlüssel siehe `android/signing.properties.example`.

PC-Pakete: `packaging/build-appimage.sh` (Linux). Bei jedem Release baut GitHub Actions AppImage und Windows-Paket und hängt sie an (`.github/workflows/desktop.yml`).

## Lizenz

MIT – siehe [LICENSE](LICENSE). Fremde Bestandteile: [THIRD_PARTY.md](THIRD_PARTY.md).
