# SpritRadar

Tankstellenpreise, Preisänderungen, eine lokale 7-Tage-Prognose und E-Ladestationen für Desktop und Mobilgeräte.

Die App startet im Reiter **Tanken** mit dem günstigsten gemessenen Preis und dem niedrigsten erwarteten Preis der 7-Tage-Prognose. **Laden** zeigt bis zu zwei passende freie Ladestationen nach Entfernung und das günstigste beobachtete Belegungsfenster. **Übersicht** enthält Karte, Stationslisten und Detaildaten. Die Einstellungen speichern Ladeanbieter, bevorzugten Kraftstoff, Mindestladeleistung und maximale Belegung im Browser. Das Zurücksetzen stellt die Standardwerte wieder her und behält den gewählten Standort.

## GitHub Pages einrichten

1. In **Settings → Pages → Build and deployment → Source** den Eintrag **GitHub Actions** wählen.
2. In **Settings → Secrets and variables → Actions** das Repository-Secret **`TANKERKOENIG_API_KEY`** mit dem persönlichen Schlüssel von [Tankerkönig](https://onboarding.tankerkoenig.de/) anlegen.
3. Unter **Actions → SpritRadar Pages → Run workflow** den ersten Preisabruf starten. Änderungen auf `main` veröffentlichen die vorhandenen Preismessungen. Sie lösen keinen Tankerkönig-Abruf aus.

Verwende einen eigenen persönlichen API-Schlüssel. GitHub gibt ihn nur an den Schritt für den Preisabruf weiter. Er gelangt weder in die Webseite noch in das Messarchiv oder die Logs. Ohne Schlüssel oder erste erfolgreiche Abfrage zeigt das betroffene Gebiet beschriftete Beispielpreise. Nach einem fehlerhaften Abruf bleiben die letzten erfolgreichen Messungen mit Zeitstempel sichtbar.

[regions.json](regions.json) bestimmt die erfassten Suchgebiete. Eingetragen sind München, Berlin, Hamburg und Bad Homburg vor der Höhe (61350) mit je maximal 10 km Radius. Die Webseite verwendet veröffentlichte Messungen für diese Gebiete und filtert nach Radius und Kraftstoff. Eine Messung fragt alle drei Kraftstoffe zusammen ab. Zwischen Aufrufen liegen mindestens 61 Sekunden. Die Umkreissuche bleibt innerhalb des Tankerkönig-Limits von 25 km. [Tankerkönig-API und Nutzungsbedingungen](https://creativecommons.tankerkoenig.de/)

Die GPS-Schaltfläche neben der Ortssuche verwendet nach Freigabe den Standort des Geräts. In GitHub Pages werden die Entfernungen zu den veröffentlichten Tank- und Ladestationen im Browser berechnet. Außerhalb der konfigurierten Gebiete kann weiterhin ein Ort manuell gewählt werden. Die Prognose im GPS-Modus gilt für das zugeordnete Messgebiet. SpritRadar merkt sich die ausgewählte Stadt oder GPS-Position im lokalen Speicher des Browsers und lädt sie beim nächsten Besuch ohne neue Standortabfrage. Eine neue Auswahl ersetzt die gespeicherte Position.

## Messarchiv und Prognose

Preisabrufe starten standardmäßig manuell per **Run workflow**. Tankerkönig sieht für Websites anlassbezogene Abfragen vor und rät von regelmäßigen Abrufen ohne ausdrückliche Auslösung durch Nutzer ab. Je Gebiet liegt zwischen zwei Abrufversuchen ein **rollierender Abstand von mindestens zwölf Stunden**, auch bei einem API-Fehler. Der Workflow schreibt die Abrufreservierung vor der Anfrage in den Branch **`data-history`**. Dadurch gilt der Abstand auch nach Abbruch, Wiederholung oder Neustart.

Wenn Tankerkönig zeitgesteuerte Abrufe für den konkreten Einsatz zulässt, aktiviert die Actions-Variable `TANKERKOENIG_SCHEDULED_COLLECTION=true` zwei tägliche Abruffenster ab 07:17 und 19:17 UTC. Jeweils um :47 prüft ein weiterer Lauf nur, welche Gebiete inzwischen fällig sind. Die Zwölf-Stunden-Sperre hat Vorrang. GitHub kann geplante Läufe verzögern oder auslassen. Die bestehenden Ladepunkt-Läufe um 04:17, 10:17, 15:17 und 20:17 UTC nutzen die bereits archivierten Kraftstoffpreise.

Jede erfolgreiche Messung wird auf `data-history` als komprimierte JSON-Datei mit UTC-Zeitpunkt gespeichert. Das Archiv ist ebenso öffentlich wie das Repository. Einzelne fehlende Preise bleiben leer. Eine Preisänderung erhält die Uhrzeit der ersten Stichprobe mit dem veränderten Preis. Die letzten zwölf verfügbaren Stichproben einer Tankstelle können in ihrem Detailfenster eingesehen werden.

Die Prognose verwendet bis zu 42 Tage beobachteter Zeitreihen und berücksichtigt für den Vergleich nur Daten aus dem aktuellen Preisregime ab 1. April 2026. Mindestens zwei unterschiedliche Messstunden je Station und Tag sowie Daten für mindestens die Hälfte der aktuell bepreisten Stationen machen einen Gebietstag qualifiziert. Ab sieben qualifizierten Tagen wird ein Wochentagseffekt aus den relativen Tagesmedianen geschätzt. Bis dahin wird der letzte Median fortgeschrieben. Die modellierte Schätzspanne orientiert sich an der beobachteten Streuung. Sie ist kein statistisches Konfidenzintervall.

## E-Ladestationen

Die Standortdaten kommen aus dem [Ladesäulenregister der Bundesnetzagentur](https://www.bundesnetzagentur.de/DE/Fachthemen/ElektrizitaetundGas/E-Mobilitaet/Ladesaeulenkarte/start.html) (CC BY 4.0) und werden gefiltert nach Suchgebiet übernommen. Ohne Belegungsfeed zeigt die Seite Standorte, Ladepunktanzahlen und den Status „Belegung unbekannt“.

Für tatsächliche Belegung **`EV_OCPI_URL`** als Actions-Variable oder Secret setzen. Die URL muss einen zur Veröffentlichung freigegebenen **OCPI-2.2-Locations-Feed** mit `status_code: 1000`, `data: [...]` und veröffentlichten Locations liefern. Der Pfad muss der direkte Locations-Endpunkt sein, nicht der Versions- oder Modul-Discovery-Endpunkt. Ein erforderliches OCPI-Token kommt in das optionale Actions-Secret **`EV_OCPI_TOKEN`**. Der Adapter unterstützt `Link: …; rel="next"` auf demselben Host. Nur freigegebene Standorte werden verarbeitet. Registereinträge mit vollständig übereinstimmenden EVSE-IDs werden zusammengeführt. Bei abweichenden oder fehlenden IDs können sich Standorte beider Quellen überschneiden.

Auslastung ist der Anteil der gemeldeten, ladenden EVSEs (`CHARGING`) unter den eindeutig als ladend oder frei (`AVAILABLE`) gemeldeten EVSEs. Sonstige Zustände werden separat gezählt. Für die günstigste beobachtete Uhrzeit werden Stichproben mit mindestens 75 % eindeutigen Zuständen in lokale Drei-Stunden-Fenster eingeteilt. Der Vergleich benötigt mindestens zwei Fenster mit je drei unterschiedlichen Messtagen. Angezeigt wird das Fenster mit der geringsten mittleren Belegung unter den erfassten Zeitfenstern. Die Anzeige nennt den letzten Stichprobenzeitpunkt und schätzt keine unbeobachteten Stunden. Standort- und Statusdaten dürfen nur in das öffentliche Archiv übernommen werden, soweit der Anbieter ihre Weiterveröffentlichung erlaubt.

Das Laden-Dashboard zählt einen freien Ladepunkt nur, wenn der Feed ihn als verfügbar meldet. Es berücksichtigt die Leistung der freien Punkte, den gewählten Anbieter und die Belegungsgrenze. Stichproben ab einem Alter von mehr als neun Stunden werden für die zwei freien Stationen ausgeblendet. Die Leistungsgrenzen ≤ 50 kW und ≤ 150 kW sind kumulativ. Aus der Gesamtleistung einer Ladeeinrichtung mit mehreren Ladepunkten wird keine einzelne Ladepunktleistung abgeleitet.

### EnBW-Pilot für 61350 Bad Homburg

Für den EnBW-Datenbezug werden ein kostenloses Mobilithek-Nutzerkonto, die Zuordnung zu einer Organisation und die beiden Abonnements [Stammdaten](https://mobilithek.info/offers/907574882292453376) und [Belegungsstatus](https://mobilithek.info/offers/907575401287241728) benötigt. Für den automatischen Bezug im **PULL**-Modus braucht die Organisation ein Maschinenkonto mit Client-Zertifikat. Ein von der Mobilithek ausgestelltes Zertifikat ist kostenlos. Die EnBW-Angebote sind als AFIR-Daten unter CC BY 4.0 ausgewiesen. Unter **Meine Abonnements → API-Spezifikation herunterladen** stehen die konkreten Abrufdetails. Zugangsdaten und private Schlüssel gehören nicht in das Repository. [Mobilithek-FAQ](https://mobilithek.info/help/faq)

Nach Aktivierung der Abonnements lassen sich über **Dateien oder Inhalte** bezogene DATEX-II-JSON-Dateien lokal mit dem Ladesäulenregister abgleichen. `<archiv>` bezeichnet eine lokale Kopie des Branches `data-history`, einschließlich `ev-register.json.gz`.

```sh
python3 enbw_pilot.py --archive <archiv> --static enbw-statisch.json --status enbw-status.json
```

Der Pilot akzeptiert nur eindeutig zugeordnete EnBW-EVSE-IDs im Gebiet Bad Homburg. EnBW liefert im dynamischen Feed Änderungen. Nicht enthaltene Ladepunkte gelten je Publikation als unbekannt. Für eine laufende Auswertung des vollständigen Status sind ein initialer Vollstand und eine lückenlose Verarbeitung der Änderungen nötig. Der manuelle Pilot speichert nur normalisierte Statusangaben in `ev-enbw/bad-homburg/`, damit der nächste Pages-Build sie darstellen kann. Auswertungen zum günstigsten Ladezeitfenster benötigen mindestens zwei Zeitfenster mit je sieben Messtagen. Testpublikationen werden abgelehnt. Der automatische Abruf wird erst mit der abonnierten API-Spezifikation und verifizierten Testlieferungen eingerichtet.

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
