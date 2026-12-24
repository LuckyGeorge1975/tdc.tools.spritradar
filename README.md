# SpritRadar

Tankstellenpreise, Preisänderungen, eine lokale 7-Tage-Prognose und E-Ladestationen für Desktop und Mobilgeräte.

Die App startet im Reiter **Tanken** mit dem günstigsten gemessenen Preis und dem niedrigsten erwarteten Preis der 7-Tage-Prognose. **Laden** zeigt bis zu zwei passende freie Ladestationen nach Entfernung und das günstigste beobachtete Belegungsfenster. **Übersicht** enthält Karte, Stationslisten und Detaildaten. Die Einstellungen speichern Ladeanbieter, bevorzugten Kraftstoff, Mindestladeleistung und maximale Belegung im Browser. Das Zurücksetzen stellt die Standardwerte wieder her und behält den gewählten Standort.

## GitHub Pages einrichten

1. In **Settings → Pages → Build and deployment → Source** den Eintrag **GitHub Actions** wählen.
2. In **Settings → Secrets and variables → Actions** das Repository-Secret **`TANKERKOENIG_API_KEY`** mit dem persönlichen Schlüssel von [Tankerkönig](https://onboarding.tankerkoenig.de/) anlegen.
3. Unter **Actions → SpritRadar Pages → Run workflow** eine deutsche PLZ in **postcode** eintragen oder **collect_fuel** für die vier Gebiete aus [regions.json](regions.json) auswählen. Der Lauf erfasst alle drei Kraftstoffe im Umkreis bis 10 km und veröffentlicht erfolgreiche Messungen. Ein manueller Lauf mit leerer PLZ und deaktiviertem **collect_fuel** veröffentlicht die bereits vorhandenen Preise.

Verwende einen eigenen persönlichen API-Schlüssel. GitHub gibt ihn nur an den Schritt für den Preisabruf weiter. Auf Pages werden echte Preise pro veröffentlichtem Messgebiet angezeigt. Bei neuen Orten ohne Messung meldet die App den fehlenden Preisstand. Nach einem fehlerhaften Abruf bleibt die letzte erfolgreiche Messung mit Zeitstempel sichtbar.

Die Orts- und PLZ-Suche ist deutschlandweit verfügbar. Jede Preisabfrage erfasst alle drei Kraftstoffe zusammen. Zwischen Tankerkönig-Aufrufen liegen mindestens 61 Sekunden. Die Umkreissuche bleibt innerhalb des Tankerkönig-Limits von 25 km. [Tankerkönig-API und Nutzungsbedingungen](https://creativecommons.tankerkoenig.de/)

Die GPS-Schaltfläche neben der Ortssuche verwendet nach Freigabe den Standort des Geräts. In GitHub Pages werden die Entfernungen zu den veröffentlichten Tank- und Ladestationen im Browser berechnet. Die Prognose im GPS-Modus gilt für das zugeordnete Messgebiet. SpritRadar merkt sich den ausgewählten Ort oder die GPS-Position im lokalen Speicher des Browsers und lädt sie beim nächsten Besuch ohne neue Standortabfrage.

Für Livepreise auf GitHub Pages braucht SpritRadar einen dauerhaft erreichbaren HTTPS-Preisserver. `server.py` benötigt die serverseitigen Variablen `TANKERKOENIG_API_KEY`, `SPRITRADAR_WEB_ORIGIN=https://spritradar.thinkdesigncode.de` und `SPRITRADAR_DB` mit einem Pfad auf persistentem Speicher. Gib am HTTPS-Proxy nur `/api/postcode-fuel` frei und setze anschließend die Actions-Variable `SPRITRADAR_FUEL_API_URL` auf `https://<preisserver>/api/postcode-fuel`. Mit gesetzter URL überspringt Actions den direkten Tankerkönig-Abruf. Damit gibt es pro Schlüssel nur einen gemeinsamen Abrufzustand.

Mit Preisserver verwendet SpritRadar jede gültige deutsche PLZ beim Öffnen, bei der Standortwahl und bei „Aktualisieren“. Radius- und Kraftstoffwechsel lesen vorhandene Messungen. Der Preisserver cached einen Abruf pro PLZ für mindestens zwölf Stunden und hält für alle PLZ zusammen mindestens 61 Sekunden zwischen Tankerkönig-Anfragen ein. Ein Abruf umfasst bis zu 25 km und alle drei Kraftstoffe. Bei GPS-Nutzung bestimmt der Browser die nächste PLZ aus den veröffentlichten Ortsdaten und übermittelt nur die PLZ und die gewählten Filter. Wenn der Live-Abruf scheitert, zeigt SpritRadar verfügbare Archivpreise als solchen Stand an. Liefert der Standardradius keine Tankstelle, prüft die App bei Standortwahl oder Seitenstart, ob im Umkreis bis zehn Kilometer eine Tankstelle liegt.

## Messarchiv und Prognose

Preisabrufe starten auf ausdrückliche Anforderung per **Run workflow**. Je Gebiet liegt zwischen zwei Abrufversuchen ein **rollierender Abstand von mindestens zwölf Stunden**, auch bei einem API-Fehler. Der Workflow schreibt die Abrufreservierung vor der Anfrage in den Branch **`data-history`**. Dadurch gilt der Abstand auch nach Abbruch, Wiederholung oder Neustart. [Tankerkönig-API und Nutzungsbedingungen](https://creativecommons.tankerkoenig.de/)

GitHub Actions gleicht das Messarchiv täglich um **03:37 und 15:37 UTC** ab, berechnet die Sieben-Tage-Prognose und veröffentlicht den Stand auf GitHub Pages. Die geplanten Läufe nutzen die archivierten Kraftstoffmessungen. GitHub kann geplante Läufe verzögern oder auslassen. **Aktualisieren** lädt den jüngsten veröffentlichten Stand erneut und unterscheidet im Hinweis zwischen neuer Preismessung, neuer Prognose und unverändertem Stand. Ein neuer Preisabruf lässt sich mit Repository-Zugriff über **Quellen und Lizenzen → Preisabruf auf GitHub** starten.

Jede erfolgreiche Messung wird auf `data-history` als komprimierte JSON-Datei mit UTC-Zeitpunkt gespeichert. Das Archiv ist ebenso öffentlich wie das Repository. Einzelne fehlende Preise bleiben leer. Eine Preisänderung erhält die Uhrzeit der ersten Stichprobe mit dem veränderten Preis. Die letzten zwölf verfügbaren Stichproben einer Tankstelle können in ihrem Detailfenster eingesehen werden.

Die Prognose verwendet bis zu 42 Tage und berücksichtigt für den Vergleich Daten ab dem 1. April 2026. Ein Gebietstag zählt, wenn für mindestens die Hälfte der bepreisten Stationen mindestens zwei unterschiedliche Messstunden vorliegen. Für das Wochentagsmodell müssen je Wochentag mindestens zwei qualifizierte Tage als Lernbasis dienen. Der tägliche Lauf prüft an mindestens sieben späteren, qualifizierten Tagen, ob das Modell für Ausblicke bis sieben Tage den mittleren absoluten Fehler gegenüber der Median-Fortschreibung senkt. Ohne diesen Nachweis schreibt SpritRadar den letzten gemessenen Median fort. Die modellierte Schätzspanne orientiert sich am Fehler im zeitlich getrennten Vergleich.

### Historische Tankerkönig-CSV-Dateien

Nach Freischaltung können heruntergeladene Tagesdateien unter `prices/JJJJ/MM/JJJJ-MM-TT-prices.csv` für einen lokalen Testbuild eingelesen werden. Der Import ordnet die Preisänderungen über `station_uuid` bereits gemessenen Tankstellen zu. Er rekonstruiert Preisstände um 08:00 und 18:00 Uhr deutscher Ortszeit aus den jeweils bis dahin bekannten Änderungen. Nach fehlenden Tagesdateien beginnt die Rekonstruktion erneut. Ein Preis ohne neue Meldung wird bis zu 48 Stunden fortgeführt. Qualifizierte eigene Messungen haben für denselben Tag Vorrang. CSV-Daten fließen in die Prognose ein. Preislisten, Messzeitpunkte der Live-Daten und öffentliche Archivdateien werden dadurch nicht ergänzt.

```sh
python3 publish.py --archive <spritradar-archiv> --site <testausgabe> --csv-history <tankerkönig-ordner>
```

Der öffentliche GitHub-Lauf verwendet bis zur Freischaltung und Prüfung der Archivlieferungen das SpritRadar-Messarchiv. Historische CSV-Dateien und Zugangsdaten gehören nicht in dieses öffentliche Repository. Tankerkönig veröffentlicht das Historienarchiv unter CC BY-NC-SA 4.0. [Tankerkönig-Historienarchiv](https://data.tankerkoenig.de/tankerkoenig-organization/tankerkoenig-data)

## E-Ladestationen

Die Standortdaten kommen deutschlandweit aus dem [Ladesäulenregister der Bundesnetzagentur](https://www.bundesnetzagentur.de/DE/Fachthemen/ElektrizitaetundGas/E-Mobilitaet/Ladesaeulenkarte/start.html) (CC BY 4.0). Die Webseite lädt die Registereinträge für das gewählte Gebiet oder den GPS-Umkreis. Ohne Belegungsfeed zeigt sie Standorte, Ladepunktanzahlen und den Status „Belegung unbekannt“.

Für tatsächliche Belegung **`EV_OCPI_URL`** als Actions-Variable oder Secret setzen. Die URL muss einen zur Veröffentlichung freigegebenen **OCPI-2.2-Locations-Feed** mit `status_code: 1000`, `data: [...]` und veröffentlichten Locations liefern. Der Pfad muss der direkte Locations-Endpunkt sein, nicht der Versions- oder Modul-Discovery-Endpunkt. Ein erforderliches OCPI-Token kommt in das optionale Actions-Secret **`EV_OCPI_TOKEN`**. Der Adapter unterstützt `Link: …; rel="next"` auf demselben Host. Nur freigegebene Standorte werden verarbeitet. Registereinträge mit vollständig übereinstimmenden EVSE-IDs werden zusammengeführt. Bei abweichenden oder fehlenden IDs können sich Standorte beider Quellen überschneiden.

Auslastung ist der Anteil der gemeldeten, ladenden EVSEs (`CHARGING`) unter den eindeutig als ladend oder frei (`AVAILABLE`) gemeldeten EVSEs. Sonstige Zustände werden separat gezählt. Für die günstigste beobachtete Uhrzeit werden Stichproben mit mindestens 75 % eindeutigen Zuständen in lokale Drei-Stunden-Fenster eingeteilt. Der Vergleich benötigt mindestens zwei Fenster mit je drei unterschiedlichen Messtagen. Angezeigt wird das Fenster mit der geringsten mittleren Belegung unter den erfassten Zeitfenstern. Die Anzeige nennt den letzten Stichprobenzeitpunkt und schätzt keine unbeobachteten Stunden. Standort- und Statusdaten dürfen nur in das öffentliche Archiv übernommen werden, soweit der Anbieter ihre Weiterveröffentlichung erlaubt.

Das Laden-Dashboard zählt einen freien Ladepunkt nur, wenn der Feed ihn als verfügbar meldet. Es berücksichtigt die Leistung der freien Punkte, den gewählten Anbieter und die Belegungsgrenze. Stichproben ab einem Alter von mehr als neun Stunden werden für die zwei freien Stationen ausgeblendet. Die Leistungsgrenzen ≤ 50 kW und ≤ 150 kW sind kumulativ. Aus der Gesamtleistung einer Ladeeinrichtung mit mehreren Ladepunkten wird keine einzelne Ladepunktleistung abgeleitet.

### EnBW-Statusdaten

Für den EnBW-Datenbezug werden ein kostenloses Mobilithek-Nutzerkonto, die Zuordnung zu einer Organisation und die beiden Abonnements [Stammdaten](https://mobilithek.info/offers/907574882292453376) und [Belegungsstatus](https://mobilithek.info/offers/907575401287241728) benötigt. Für den automatischen Bezug im **PULL**-Modus braucht die Organisation ein Maschinenkonto mit Client-Zertifikat. Ein von der Mobilithek ausgestelltes Zertifikat ist kostenlos. Die EnBW-Angebote sind als AFIR-Daten unter CC BY 4.0 ausgewiesen. Unter **Meine Abonnements → API-Spezifikation herunterladen** stehen die konkreten Abrufdetails. Zugangsdaten und private Schlüssel gehören nicht in das Repository. [Mobilithek-FAQ](https://mobilithek.info/help/faq)

Nach Aktivierung der Abonnements lassen sich über **Dateien oder Inhalte** bezogene DATEX-II-JSON-Dateien lokal mit dem Ladesäulenregister abgleichen. `<archiv>` bezeichnet eine lokale Kopie des Branches `data-history`, einschließlich `ev-register.json.gz`.

```sh
python3 enbw_pilot.py --archive <archiv> --static enbw-statisch.json --status enbw-status.json
```

Der Import akzeptiert nur eindeutig zugeordnete EnBW-EVSE-IDs aus dem deutschen Register. EnBW liefert im dynamischen Feed Änderungen. Nicht enthaltene Ladepunkte gelten je Publikation als unbekannt. Für eine laufende Auswertung des vollständigen Status sind ein initialer Vollstand und eine lückenlose Verarbeitung der Änderungen nötig. Der manuelle Import speichert normalisierte Statusangaben in `ev-enbw/de/`, damit der nächste Pages-Build sie darstellen kann. Auswertungen zum günstigsten Ladezeitfenster benötigen mindestens zwei Zeitfenster mit je sieben Messtagen. Testpublikationen werden abgelehnt. Der automatische Abruf erfordert die abonnierte API-Spezifikation und verifizierte Testlieferungen.

## Lokal starten

Python 3.10 oder höher genügt. Die dynamische lokale Preisübersicht unterstützt eine freie Ortssuche und speichert Stichproben sowie Abrufzeitpunkte in SQLite. Sie verwendet pro Suchmittelpunkt eine für alle Radien gemeinsame Zwölf-Stunden-Zwischenspeicherung. Ohne Schlüssel zeigt sie Beispieldaten. Der lokale Server und GitHub Actions haben getrennte Abrufzustände. Betreibe den Preisabruf mit demselben Schlüssel nur an einer Stelle, damit die Limits eingehalten werden.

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
