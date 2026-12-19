# SpritRadar

Tankstellenpreise, Preisänderungen, eine lokale 7-Tage-Prognose und E-Ladestationen für Desktop und Mobilgeräte.

## GitHub Pages einrichten

1. In **Settings → Pages → Build and deployment → Source** den Eintrag **GitHub Actions** wählen.
2. In **Settings → Secrets and variables → Actions** das Repository-Secret **`TANKERKOENIG_API_KEY`** mit dem persönlichen Schlüssel von [Tankerkönig](https://onboarding.tankerkoenig.de/) anlegen.
3. Unter **Actions → SpritRadar Pages → Run workflow** den ersten Abruf starten. Die Seite wird auch bei Änderungen auf `main` sowie nach den geplanten Abrufen gebaut.

Der Schlüssel wird nur an den Sammelprozess im Workflow übergeben. Er gelangt weder in die Webseite noch in das Messarchiv. Ohne Schlüssel oder erste erfolgreiche Abfrage zeigt das betroffene Gebiet beschriftete Beispielpreise. Nach einem fehlerhaften Abruf bleiben die letzten erfolgreichen Messungen mit Zeitstempel sichtbar.

[regions.json](regions.json) bestimmt die erfassten Suchgebiete. Eingetragen sind München, Berlin, Hamburg und Bad Homburg vor der Höhe (61350) mit je maximal 10 km Radius. Innerhalb des veröffentlichten Gebiets lässt sich der Radius auf der Seite eingrenzen. Bei GitHub Pages können nur die konfigurierten Gebiete ausgewählt werden. Weitere Regionen erhöhen die Abrufdauer, da zwischen Anfragen an Tankerkönig mindestens 61 Sekunden liegen. Für eine großflächige oder großvolumige Erfassung müssen die Bedingungen des Datenanbieters berücksichtigt werden.

Die GPS-Schaltfläche neben der Ortssuche verwendet nach Freigabe den Standort des Geräts. In GitHub Pages werden die Entfernungen zu den veröffentlichten Tank- und Ladestationen im Browser berechnet. Außerhalb der konfigurierten Gebiete kann weiterhin ein Ort manuell gewählt werden. Die Prognose im GPS-Modus gilt für das zugeordnete Messgebiet. SpritRadar merkt sich die ausgewählte Stadt oder GPS-Position im lokalen Speicher des Browsers und lädt sie beim nächsten Besuch ohne neue Standortabfrage. Eine neue Auswahl ersetzt die gespeicherte Position.

## Messarchiv und Prognose

Der Workflow plant **vier Abrufe pro Tag** (04:17, 10:17, 15:17, 20:17 UTC). GitHub kann geplante Läufe verzögern oder auslassen. Pro erfolgreichem Lauf werden die gemeldeten Stationen und verfügbaren Kraftstoffpreise samt UTC-Zeitpunkt als komprimierte JSON-Dateien dauerhaft im Branch **`data-history`** gespeichert. Das Archiv ist ebenso öffentlich wie das Repository. Einzelne fehlende Preise bleiben leer. Eine Preisänderung erhält die Uhrzeit der ersten Stichprobe mit dem veränderten Preis. Die letzten zwölf verfügbaren Stichproben einer Tankstelle können in ihrem Detailfenster eingesehen werden.

Die Prognose verwendet bis zu 42 Tage beobachteter Zeitreihen und berücksichtigt für den Vergleich nur Daten aus dem aktuellen Preisregime ab 1. April 2026. Mindestens drei unterschiedliche Messstunden je Station und Tag sowie Daten für mindestens die Hälfte der aktuell bepreisten Stationen machen einen Gebietstag qualifiziert. Ab sieben qualifizierten Tagen wird ein Wochentagseffekt aus den relativen Tagesmedianen geschätzt. Bis dahin wird der letzte Median fortgeschrieben. Die modellierte Schätzspanne orientiert sich an der beobachteten Streuung. Sie ist kein statistisches Konfidenzintervall.

## E-Ladestationen

Die Standortdaten kommen aus dem [Ladesäulenregister der Bundesnetzagentur](https://www.bundesnetzagentur.de/DE/Fachthemen/ElektrizitaetundGas/E-Mobilitaet/Ladesaeulenkarte/start.html) (CC BY 4.0) und werden gefiltert nach Suchgebiet übernommen. Ohne Belegungsfeed zeigt die Seite Standorte, Ladepunktanzahlen und den Status „Belegung unbekannt“.

Für tatsächliche Belegung **`EV_OCPI_URL`** als Actions-Variable oder Secret setzen. Die URL muss einen zur Veröffentlichung freigegebenen **OCPI-2.2-Locations-Feed** mit `status_code: 1000`, `data: [...]` und veröffentlichten Locations liefern. Der Pfad muss der direkte Locations-Endpunkt sein, nicht der Versions- oder Modul-Discovery-Endpunkt. Ein erforderliches OCPI-Token kommt in das optionale Actions-Secret **`EV_OCPI_TOKEN`**. Der Adapter unterstützt `Link: …; rel="next"` auf demselben Host. Nur freigegebene Standorte werden verarbeitet. Registereinträge mit vollständig übereinstimmenden EVSE-IDs werden zusammengeführt. Bei abweichenden oder fehlenden IDs können sich Standorte beider Quellen überschneiden.

Auslastung ist der Anteil der gemeldeten, ladenden EVSEs (`CHARGING`) unter den eindeutig als ladend oder frei (`AVAILABLE`) gemeldeten EVSEs. Sonstige Zustände werden separat gezählt. Für die günstigste beobachtete Uhrzeit werden Stichproben mit mindestens 75 % eindeutigen Zuständen in lokale Drei-Stunden-Fenster eingeteilt. Der Vergleich benötigt mindestens zwei Fenster mit je drei unterschiedlichen Messtagen. Angezeigt wird das Fenster mit der geringsten mittleren Belegung unter den erfassten Zeitfenstern. Die Anzeige nennt den letzten Stichprobenzeitpunkt und schätzt keine unbeobachteten Stunden. Standort- und Statusdaten dürfen nur in das öffentliche Archiv übernommen werden, soweit der Anbieter ihre Weiterveröffentlichung erlaubt.

## Lokal starten

Python 3.10 oder höher genügt. Die dynamische lokale Preisübersicht unterstützt eine freie Ortssuche und speichert Stichproben in SQLite. Sie hat einen eigenen Datenbestand und zeigt weiterhin ohne Schlüssel Beispieldaten.

```sh
python3 server.py
```

Die Pages-Fassung ist lokal so prüfbar:

```sh
python3 publish.py --archive .archive --site site
python3 -m http.server 3000 --directory site
```

Zum Abruf freigegebener Daten `--collect` ergänzen und Schlüssel als Umgebungsvariablen setzen.

Preisdaten: [Tankerkönig](https://creativecommons.tankerkoenig.de/) (CC BY 4.0). Karte: [OpenStreetMap-Mitwirkende](https://www.openstreetmap.org/copyright). Lokale Ortssuche: [Open-Meteo](https://open-meteo.com/) und [GeoNames](https://www.geonames.org/) (Postleitzahldaten unter CC BY 4.0).
