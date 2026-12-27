# Anwesenheit Nachtrag

Home-Assistant-Integration, die Lücken in der Anwesenheit füllt, wenn Home Assistant aus war (zum Beispiel nach einem Stromausfall) und die FRITZ!Box weiterlief.

Die Integration liest das WLAN-Ereignisprotokoll der FRITZ!Box über TR-064 und speichert gefüllte Intervalle in ihrem eigenen Speicher. Sie schreibt nichts in die Recorder-Datenbank.

## Voraussetzungen

- Home Assistant 2026.12 oder neuer
- Eine FRITZ!Box, deren Ereignisprotokoll per TR-064 erreichbar ist (das XML-Protokoll braucht FRITZ!OS 8)
- Ein FRITZ!Box-Benutzer mit dem Recht **FRITZ!Box-Einstellungen**
- In den Benutzerdaten der FRITZ!Box: **Zugriff für Anwendungen zulassen**

## Einrichtung

1. Den Ordner `custom_components/anwesenheit_nachtrag` in das Konfigurationsverzeichnis von Home Assistant kopieren, oder das Repository über HACS als benutzerdefiniertes Repository hinzufügen. `hacs.json` nennt die Mindestversion.
2. Die Integration hinzufügen. Host (Vorgabe `fritz.box`), Benutzername und Passwort eintragen. Das Passwort liegt nur im Konfigurationseintrag.
3. Personen zuordnen. Geräte-Tracker der Integration FRITZ!Box Tools werden über die Geräte-Registrierung auf ihre WLAN-MAC abgebildet. Weitere MAC-Adressen, etwa wegen wechselnder privater Adressen, können zusätzlich eingetragen werden, zum Beispiel `02:00:00:00:00:01`.
4. Kurze Unterbrechungen bis zur eingestellten Minutengrenze (Vorgabe 3) werden zu einem Intervall zusammengefasst.

Nach dem Start und danach stündlich wird das Protokoll gelesen. Alle paar Minuten wird ein Zeitstempel gespeichert. War Home Assistant aus, ist die Lücke die Zeit von diesem Zeitstempel bis zum nächsten Start. Dieselbe Lücke ergibt sich aus den Recorder-Läufen: zwischen dem Ende eines Laufs und dem Start des nächsten, bei einem unsauber beendeten Lauf ab dem letzten gespeicherten Zustand. Ein Neustart von wenigen Minuten zählt nicht. Zusätzlich werden Zeiten gelesen, in denen die zugeordneten Geräte-Tracker `unavailable` oder `unknown` waren.

Der Diagnosesensor zeigt den letzten Abruf, die Zahl der Lücken und der gefüllten Intervalle. Der Dienst `anwesenheit_nachtrag.refresh` holt das Protokoll sofort. Der Websocket-Befehl `anwesenheit_nachtrag/intervals` liefert optional mit `start` und `end`:

```json
{
  "persons": {
    "person.alice": [{"start": "2020-01-01T08:00:00+00:00", "end": "2020-01-01T09:30:00+00:00"}]
  },
  "gaps": [
    {"start": "2020-01-01T08:00:00+00:00", "end": "2020-01-01T10:00:00+00:00", "status": "filled"}
  ]
}
```

`status` ist `filled`, wenn das Protokoll die Lücke abdeckt, `pending`, solange das Protokoll sie noch nicht abdeckt, und `unknown`, wenn die FRITZ!Box neu startete. Gespeichert wird höchstens 60 Tage. Diagnosedaten schwärzen Zugangsdaten und MAC-Adressen.

Die FRITZ!Box schreibt ihre Uhrzeit ohne Zeitzone. Die Integration liest diese Angaben in der Zeitzone von Home Assistant.

## Wechselnde private MAC

Ein Telefon mit rotierender privater WLAN-Adresse taucht an der FRITZ!Box als neues Gerät auf. Die Integration fragt nach, sie ordnet nicht von selbst zu. In den Optionen kann ein Benachrichtigungsdienst eingetragen werden, zum Beispiel `notify.mobile_app_phone`. Die Aktionen lauten **Ja, ist …** und **Nein**. Ohne Dienst gibt es eine dauerhafte Benachrichtigung und das Ereignis `anwesenheit_nachtrag_mac_rotation`. Ja übernimmt die neue Adresse, behält die alte bei den weiteren MACs und füllt Lücken neu. Nein merkt sich die Adresse und fragt nicht wieder. Pro Person ist höchstens eine Frage offen. Das Zeitfenster ist 30 Minuten, die Grenze für langes Wegbleiben 6 Stunden. Ein Gerätename der Form `PC-` plus MAC zählt wie ein leerer oder UUID-ähnlicher Name. Ein älterer zugeordneter Tracker, der `unavailable` ist, verhindert die Frage nicht, solange ein anderer Tracker `not_home` ist.

## Grenze

Ein Neustart oder Stromausfall der FRITZ!Box leert ihr Ereignisprotokoll. Liegt der Start der Box in oder nach dem Beginn einer Lücke, bleibt diese Lücke **unbekannt** und wird nicht mit Anwesenheit gefüllt.

## English

This integration backfills presence after Home Assistant was down while the FRITZ!Box kept running. It reads the WLAN event log over TR-064 and stores filled intervals in its own storage. It does not write to the recorder database.

Create a FRITZ!Box user with the **FRITZ!Box settings** right and enable **Allow access for applications** (Zugriff für Anwendungen zulassen). Add the integration with host `fritz.box`, that user, and a password. Then map each person, such as `person.alice`, to FRITZ!Box Tools device trackers and any extra WLAN MAC addresses used by rotating private addresses.

Downtime is the heartbeat gap, any longer gap between recorder runs (an unclean run ends at its last recorded state), and periods where a mapped device tracker was unavailable or unknown. A restart of only a few minutes is ignored. A FRITZ!Box reboot or power loss clears the event log. Gaps the log does not cover stay `pending` and are tried again; a gap after a box reboot is `unknown` and is not filled. The log clock is read in the Home Assistant time zone. A rotating private MAC is suggested, not applied: set a notify service such as `notify.mobile_app_phone` in the options to get a yes or no question. Without one, a persistent notification and the event `anwesenheit_nachtrag_mac_rotation` are used. Yes keeps the old MAC and refills gaps. No ignores that address. At most one open question per person. A FRITZ!Box name of the form `PC-` plus a MAC is treated like an empty or UUID-like name. An older mapped tracker that is `unavailable` does not block the question while another tracker is `not_home`.
