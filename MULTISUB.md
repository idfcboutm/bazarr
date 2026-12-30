# Zwei externe Forced-Fassungen pro Film oder Folge

## Container für Linux amd64

Der Workflow [Build and publish Bazarr MultiSub](.github/workflows/multisub.yml) baut bei einem Push auf `idfcboutm/bazarr:develop-multisub` die Oberfläche und übernimmt die geänderten Python-Module. Das [Dockerfile](docker/multisub/Dockerfile) verwendet das feste LinuxServer-Image `v1.6.3-ls377` mit dessen Startskript, Python-Umgebung, Benutzerverwaltung und Konfigurationspfad `/config`. Bei einem Wechsel der Bazarr-Basis auch Abhängigkeiten, Migrationen und die Liste der kopierten Verzeichnisse prüfen.

Vor der Veröffentlichung startet ein Testcontainer ohne Netzwerkzugriff mit leerem `/config`. Der Test prüft die HTTP-Antwort, die neu erstellte Konfiguration und SQLite-Datenbank sowie die MultiSub-Dateien. Erst danach lädt der Workflow das Image unter `ghcr.io/idfcboutm/bazarr:multisub-<vollständige Commit-ID>` und `ghcr.io/idfcboutm/bazarr:multisub` hoch. Er greift auf keinen Medienserver zu.

Für den ersten Wechsel die feste Commit-ID verwenden. Das bisherige Image für den Rückweg behalten. Vor dem Wechsel Bazarr anhalten, das vollständige Konfigurationsverzeichnis sichern und bei externer PostgreSQL-Datenbank zusätzlich eine Datenbanksicherung erstellen. Bestehende Mounts, Benutzerkennungen und Netzwerke beibehalten. Nur das Image des Bazarr-Dienstes ändern und nach dem Start die vorhandenen Profile und Verbindungen prüfen.

## Sprachprofil einrichten

1. Unter **Settings → Languages** Deutsch aktivieren und ein Sprachprofil bearbeiten. Bazarr wandelt ältere Basic-Profile beim Start in Gruppen um und übernimmt dabei die Anzahl der Forced-Fassungen.
2. In der deutschen Zeile **Forced subtitles · foreign dialogue only** und **Forced versions → 2** wählen. Für die Bedingung „nur bei deutscher Tonspur“ unter **Search only when** die Option **Only when a matching audio track is present** wählen.
3. **Apply changes** anklicken, die Einstellungen speichern und das Profil dem Film oder der Serie zuweisen. Bei bereits vorhandenen Dateien den Untertitelindex neu einlesen. Falls gewünscht, die Suche über die fehlende Sprache starten.

Der Wert liegt als optionale Zahl `variant_count` in der jeweiligen Profilzeile. Ohne Wert oder bei **1** gelten die bisherigen Regeln für eine Spur. Der Wechsel zurück zu **1** löscht keine Dateien. Das Image enthält die Datenbankmigrationen aus dem Entwicklungsbranch. Beim Rückwechsel auf eine frühere Version auch die passende Sicherung der Datenbank und Konfiguration wiederherstellen.

## Dateien und Fortschritt

Bei `Film.mkv` können zum Beispiel diese beiden Dateien entstehen.

- `Film.Bazarr1-OpenSubtitles.de.forced.srt`
- `Film.Bazarr2-SubDL.de.forced.srt`

Auch `Film.de.forced.srt` zählt mit. Eine ältere `Film.forced.srt` ohne Sprachkennung zählt, wenn der Index sie über **Single Language** dem Deutschen zuordnet. Der Scanner prüft den vollständigen Videonamen. Für zwei Fassungen bleiben Sprach- und Forced-Kennung bei neuen Dateien auch mit **Single Language** erhalten. Bazarr speichert beide als SRT, auch bei **Use original format**. Eingebettete Spuren bleiben unberührt. Für diese Zeile ersetzen weder eine eingebettete Spur noch eine automatische Übersetzung den externen Treffer.

Die Details zeigen beispielsweise **DE forced 1/2**. Die erste Datei bleibt abspielbar. Solange die Profilregeln die Suche vorsehen, bleibt ein Eintrag `de:forced` in Wanted. Der vorhandene Zeitplan steuert weitere Versuche. Eine OR-Gruppe oder ein anderer erfüllter Cutoff kann die Suche wie bisher beenden. Ist die Forced-Zeile selbst das Abbruchkriterium, braucht sie beide Fassungen.

Die automatische Suche übernimmt Bazarrs Bewertung und prüft maximal zehn Downloadkandidaten pro Sprache und Lauf. Für Platz zwei bevorzugt sie eine andere Quelle. Eine abweichende Fassung desselben Anbieters ist zulässig. Die Prüfung vergleicht SRT-Text und absolute Start- und Endzeiten jeder Einblendung. BOM, Zeilenumbrüche, Nummerierung und unwesentlicher Leerraum entfallen. Verschobene Zeitcodes bleiben unterscheidbar, weil sie eine falsche Synchronisation ausgleichen können. Die Zahl der Einblendungen entscheidet nicht über die Eignung. Eine falsche Forced-Markierung beim Anbieter kann daher weiterhin vorkommen.

## Ersatz und Löschen

Die manuelle Anbietersuche füllt zuerst einen freien Platz. Bei **2/2** unter **Replace DE forced subtitle** den genauen Dateipfad auswählen und erst dann den gewünschten Treffer herunterladen. Bazarr prüft die Auswahl anhand der indexierten Untertitel-ID für dieses Medium. Ein Upgrade oder Ersatz behält den Pfad bei. Der Namenszusatz nennt die ursprüngliche Quelle, die aktuelle Quelle steht in der Historie. Zum Löschen das Menü der einzelnen Datei verwenden.

Die Prüfung liest reguläre SRT-Dateien bis 8 MiB und speichert Prüfsummen im Arbeitsspeicher. Für neue Dateien benötigt das Zielverzeichnis Schreibrechte und unter Unix Unterstützung für Hardlinks. Eine kurze Sperre schützt die Prüfung und Veröffentlichung. Eine verwaiste Datei `.<Videoname>.bazarr.lock` kann nach einem Prozessabbruch weitere Schreibvorgänge blockieren.

## Manuelle Abnahme in Jellyfin und Moonfin

1. Ein eigenes kurzes Testvideo mit deutscher Tonspur in einer getrennten lokalen Testbibliothek verwenden. Zwei SRTs wie oben benennen. In der ersten etwa „Fassung A“ ab Sekunde 2, in der zweiten „Fassung B“ ab Sekunde 4 anzeigen lassen.
2. Bazarr neu einlesen lassen und **2/2** prüfen. Anschließend die Testbibliothek im Medienserver aktualisieren.
3. In jedem Player getrennt prüfen, ob beide externen deutschen Spuren sichtbar sind, welche Beschriftungen sie haben und welche Spur beim Start aktiv ist.
4. Bei laufender Wiedergabe zwischen beiden Spuren wechseln und zum Anfang zurückspringen. Text und Zeitpunkt müssen zur ausgewählten Datei passen. Eine eventuell eingebettete Spur separat prüfen. Die automatische Auswahl bestimmt der Player.
