"""Einen ganzen Wettbewerb als ZIP sichern und wieder einlesen.

Die ZIP enthält eine ``wettbewerb.json``, im Ordner ``abgaben/`` die
Dateien, die die Teams hochgeladen haben, und im Ordner ``startdateien/`` die
Startdateien der Aufgaben. In der JSON steht alles, was zum
Wettbewerb gehört: Name, Untertitel, Gruß, Zeiten, die Aufgaben samt Hinweis
und Schwierigkeit, die Teams und ihre Abgaben mit Punkten und Feedback.

Was nur auf ausdrücklichen Wunsch mitkommt:

* Die Namen der Teammitglieder („mit Namen“). Sie sind die einzigen
  Angaben, die eine Schülerin oder einen Schüler direkt benennen, und für
  Rangliste und Punkte braucht es sie nicht.
* Die Passwörter der Teams („mit Passwörtern“), und auch dann nur als der
  Hash, den die Datenbank ohnehin hält. Eine Sicherung ist eine Datei, die
  weitergegeben und auf USB-Sticks kopiert wird, und aus einem Hash lässt
  sich ein schwaches Passwort wie „1234“ zurückraten - schlimm, sobald ein
  Kind dasselbe Passwort auch anderswo benutzt. Gebraucht werden sie nur,
  wenn der Wettbewerb auf einem anderen Rechner weiterlaufen soll. Für
  Rangliste und Urkunden braucht es kein Passwort; ohne sie vergibt die
  Lehrkraft auf der Teamseite neue.

Was nie mitkommt:

* Die Kennzeichen der Anmeldung (Team.uid). Beim Einlesen bekommt jedes
  Team ein neues, eine Sitzung aus der alten Installation passt also nicht.
* Die Einstellungen der Installation (Standardname, Unterschrift). Sie
  gehören nicht zu einem Wettbewerb.

Die Nummern von Teams, Aufgaben und Abgaben in der Datei sind eigene, ab 1
gezählt, nicht die aus der Datenbank. Beim Einlesen vergibt die Datenbank
neue, und die Dateien landen dort, wo eine Abgabe dieses Teams sie auch
abgelegt hätte. Ein Pfad aus der ZIP wird nie als Ziel benutzt.
"""

import json
import os
import re
import tempfile
import zipfile
import zlib
from datetime import datetime

from plattform.extensions import db
from plattform.models import (Challenge, Submission, Task, Team, ablage_von, format_member_names,
                    parse_member_names, MAX_ABGABE_BYTES, MAX_DAUER_MINUTEN,
                    MAX_GRUSS, MAX_MEMBERS, MAX_ORDNER, MAX_TEAMNAME, MAX_TITEL,
                    MAX_UNTERTITEL)
from plattform.task_exchange import MAX_TASKS  # dieselbe Grenze wie beim Einlesen von Aufgaben
from plattform.task_rules import clean_task_values
from plattform.uploads import abgelegter_dateiname, startdatei_ablegen
from plattform.models import WETTBEWERBSORDNER

FORMAT_NAME = "coding-wettbewerb-sicherung"
FORMAT_VERSION = 1
JSON_NAME = "wettbewerb.json"
ABGABEN_ORDNER = "abgaben"
STARTDATEIEN_ORDNER = "startdateien"

# Grenzen für das Einlesen. Die Datei kommt zwar nur von der angemeldeten
# Lehrkraft, aber eine kaputte oder falsche ZIP soll mit einer Meldung
# enden, nicht mit einer vollen Platte.
MAX_JSON_BYTES = 20 * 1024 * 1024
MAX_TEAMS = 500
MAX_FEEDBACK = 20000
# So groß darf eine einzelne Abgabe sein - dieselbe Grenze wie beim Hochladen.
MAX_DATEI_BYTES = MAX_ABGABE_BYTES
# Alle Dateien zusammen, ausgepackt.
MAX_GESAMT_BYTES = 2 * 1024 * 1024 * 1024
# So groß darf die hochgeladene ZIP werden. Scratch-Projekte bringen schnell
# ein paar MB mit, bei 30 Teams und fünf Aufgaben kommt einiges zusammen.
MAX_ZIP_BYTES = 1024 * 1024 * 1024


class SicherungFehler(ValueError):
    """Die Datei lässt sich nicht als Sicherung lesen. Die Meldung ist für die Lehrkraft."""


# ------------------------------------------------------------------ Sichern

def _zeit(wert):
    return wert.isoformat(timespec="seconds") if wert else None


def sicherung_bauen(challenge, mit_namen, mit_passwoertern=False):
    """Schreibt die ZIP in eine temporäre Datei und gibt (datei, zahlen) zurück.

    Die Datei liegt nicht im Verzeichnis der Anwendung und verschwindet,
    sobald sie geschlossen ist - nach dem Herunterladen also. zahlen ist ein
    dict mit teams, aufgaben, abgaben und fehlend (Abgaben, deren Datei auf
    der Platte nicht mehr lag).
    """
    tasks = Task.geordnet(challenge.id).all()
    teams = Team.query.filter_by(challenge_id=challenge.id).order_by(Team.name).all()

    aufgabe_nr = {task.id: nr for nr, task in enumerate(tasks, start=1)}
    team_nr = {team.id: nr for nr, team in enumerate(teams, start=1)}

    datei = tempfile.TemporaryFile()
    abgaben = []
    fehlend = 0

    with zipfile.ZipFile(datei, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for team in teams:
            for submission in sorted(team.submissions, key=lambda s: s.id):
                if submission.task_id not in aufgabe_nr:
                    continue

                eintrag = {
                    "team": team_nr[team.id],
                    "aufgabe": aufgabe_nr[submission.task_id],
                    "datei": None,
                    "zeit": _zeit(submission.timestamp),
                    "punkte": submission.points,
                    "feedback": submission.feedback or "",
                    "nachreichen_erlaubt": bool(submission.resubmit_allowed),
                    "korrektur": bool(submission.corrected),
                }

                pfad = submission.pfad
                if pfad and os.path.isfile(pfad):
                    name = os.path.basename(pfad)
                    ziel = f"{ABGABEN_ORDNER}/team_{team_nr[team.id]}/{name}"
                    zf.write(pfad, ziel)
                    eintrag["datei"] = ziel
                else:
                    fehlend += 1

                abgaben.append(eintrag)

        startdateien = {}
        for task in tasks:
            pfad = task.start_file_path
            if pfad and os.path.isfile(pfad):
                ziel = f"{STARTDATEIEN_ORDNER}/aufgabe_{aufgabe_nr[task.id]}/{task.start_file_name}"
                zf.write(pfad, ziel)
                startdateien[task.id] = ziel

        inhalt = {
            "format": FORMAT_NAME,
            "version": FORMAT_VERSION,
            "gesichert_am": _zeit(datetime.now()),
            "mit_namen": bool(mit_namen),
            "mit_passwoertern": bool(mit_passwoertern),
            "wettbewerb": {
                "titel": challenge.title,
                "untertitel": challenge.tagline or "",
                "gruss": challenge.greeting or "",
                "start": _zeit(challenge.start_time),
                "ende": _zeit(challenge.end_time),
                "pausiert": bool(challenge.paused),
                "pausiert_seit": _zeit(challenge.paused_at),
                "rangliste_einfrieren": bool(challenge.freeze_enabled),
                "einfrieren_minuten": challenge.freeze_minutes or 15,
                "eingefroren_seit": _zeit(challenge.frozen_since),
                "rangliste_aufgeloest": bool(challenge.scoreboard_revealed),
                # Nur ob es Durchsagen gibt, nicht ihr Text: Der gilt für den
                # Augenblick, nicht für eine Sicherung.
                "durchsagen": bool(challenge.announcements_enabled),
                "korrektur_ohne_freigabe": bool(challenge.self_correction),
                "startdateien_ordner": challenge.files_folder or "",
            },
            "aufgaben": [
                {
                    "nr": aufgabe_nr[task.id],
                    "titel": task.title,
                    "beschreibung": task.description or "",
                    "punkte": task.max_points or 0,
                    "dateiformat": task.allowed_extension,
                    "hinweis": task.hint or "",
                    "hinweis_sichtbar": bool(task.hint_visible),
                    "schwierigkeit": task.difficulty or "",
                    "startdatei": startdateien.get(task.id),
                }
                for task in tasks
            ],
            "teams": [
                _team_eintrag(team, team_nr[team.id], mit_namen, mit_passwoertern)
                for team in teams
            ],
            "abgaben": abgaben,
        }
        text = json.dumps(inhalt, ensure_ascii=False, indent=2) + "\n"
        zf.writestr(JSON_NAME, text.encode("utf-8"))

    datei.seek(0)
    return datei, {"teams": len(teams), "aufgaben": len(tasks),
                   "abgaben": len(abgaben), "fehlend": fehlend}


def _team_eintrag(team, nr, mit_namen, mit_passwoertern):
    eintrag = {"nr": nr, "name": team.name}
    if mit_namen:
        eintrag["namen"] = team.member_list
        eintrag["namen_freigegeben"] = bool(team.members_approved)
    if mit_passwoertern and team.password_hash:
        eintrag["passwort_hash"] = team.password_hash
    return eintrag


# ------------------------------------------------------------------ Einlesen

# Die Form, in der werkzeug einen Hash schreibt: Verfahren mit Parametern,
# Salz, Prüfwert. Was nicht so aussieht, wird verworfen - ein Hash, den
# check_password_hash nicht versteht, ließe die Anmeldung dieses Teams mit
# einem Serverfehler enden, und riesige Parameter ließen sie hängen.
PASSWORT_HASH = re.compile(
    r"(scrypt:\d{1,6}:\d{1,2}:\d{1,2}|pbkdf2:sha256:\d{1,7})"
    r"\$[A-Za-z0-9]{1,64}\$[0-9a-f]{1,256}")


def _passwort_hash(wert):
    """Der Hash aus der Datei, wenn er wie einer von werkzeug aussieht."""
    if isinstance(wert, str) and PASSWORT_HASH.fullmatch(wert):
        return wert
    return None


def _datum(wert):
    if not wert:
        return None
    try:
        return datetime.fromisoformat(str(wert))
    except ValueError:
        return None


def _ganzzahl(wert):
    if wert is None or isinstance(wert, bool):
        return None
    try:
        return int(wert)
    except (TypeError, ValueError):
        return None


def _einfrierminuten(wert):
    """Die Minuten vor Schluss aus einer Sicherung, im erlaubten Bereich."""
    minuten = _ganzzahl(wert)
    if minuten is None or minuten <= 0:
        return 15
    return min(minuten, MAX_DAUER_MINUTEN)


def _liste(daten, schluessel):
    wert = daten.get(schluessel, [])
    if not isinstance(wert, list):
        raise SicherungFehler(f"„{schluessel}“ muss eine Liste sein.")
    return [eintrag for eintrag in wert if isinstance(eintrag, dict)]


def _inhalt_lesen(zf):
    """Die wettbewerb.json aus der ZIP, geprüft auf Format und Größe."""
    try:
        info = zf.getinfo(JSON_NAME)
    except KeyError:
        raise SicherungFehler(
            f"In der ZIP fehlt die Datei {JSON_NAME}. Ist das eine Sicherung "
            "eines ganzen Wettbewerbs? Eine Aufgaben-Datei (.json) wird auf der "
            "Aufgaben-Seite eingelesen.")

    if info.file_size > MAX_JSON_BYTES:
        raise SicherungFehler(f"{JSON_NAME} ist unerwartet groß.")

    try:
        daten = json.loads(zf.read(info).decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise SicherungFehler(f"{JSON_NAME} ist keine gültige JSON-Datei.")

    if not isinstance(daten, dict) or daten.get("format") != FORMAT_NAME:
        raise SicherungFehler("Die Datei ist keine Sicherung eines Wettbewerbs.")

    version = _ganzzahl(daten.get("version"))
    if version is None or version > FORMAT_VERSION:
        raise SicherungFehler(
            "Die Sicherung stammt aus einer neueren Fassung der Plattform. "
            "Erst die Plattform aktualisieren, dann einlesen.")

    return daten


def sicherung_einlesen(dateiobjekt, upload_ordner):
    """Legt aus der ZIP einen neuen, inaktiven Wettbewerb an.

    Gibt (challenge, zahlen, hinweise) zurück. Wirft SicherungFehler, wenn
    die Datei nicht passt; dann ist nichts angelegt und keine Datei
    geschrieben.
    """
    try:
        zf = zipfile.ZipFile(dateiobjekt)
    except (zipfile.BadZipFile, OSError):
        raise SicherungFehler("Die Datei ist keine ZIP-Datei.")

    geschrieben = []
    try:
        with zf:
            try:
                daten = _inhalt_lesen(zf)
                ergebnis = _anlegen(zf, daten, upload_ordner, geschrieben)
            except (zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError,
                    RuntimeError) as fehler:
                # Beim Auspacken zeigt sich, was das Inhaltsverzeichnis nicht
                # verrät: falsche Prüfsumme, kaputte Daten (ein zu früh
                # abgezogener USB-Stick), eine verschlüsselte ZIP oder eine
                # unbekannte Kompression. Das ist eine Meldung, kein Absturz.
                raise SicherungFehler(
                    "Die ZIP ist beschädigt oder lässt sich nicht auspacken "
                    "(verschlüsselt oder unbekannt gepackt).") from fehler
        db.session.commit()
        return ergebnis
    except BaseException:
        db.session.rollback()
        for pfad in geschrieben:
            try:
                os.remove(pfad)
            except OSError:
                pass
        raise


def _anlegen(zf, daten, upload_ordner, geschrieben):
    hinweise = []

    wettbewerb = daten.get("wettbewerb")
    if not isinstance(wettbewerb, dict):
        raise SicherungFehler("In der Sicherung steht kein Wettbewerb.")

    titel = str(wettbewerb.get("titel") or "").strip()[:MAX_TITEL]
    if not titel:
        raise SicherungFehler("Der Wettbewerb in der Sicherung hat keinen Namen.")

    aufgaben = _liste(daten, "aufgaben")
    teams = _liste(daten, "teams")
    abgaben = _liste(daten, "abgaben")

    if len(aufgaben) > MAX_TASKS:
        raise SicherungFehler(f"Die Sicherung enthält mehr als {MAX_TASKS} Aufgaben.")
    if len(teams) > MAX_TEAMS:
        raise SicherungFehler(f"Die Sicherung enthält mehr als {MAX_TEAMS} Teams.")

    # Vor dem ersten Schreiben: Passt alles, was ausgepackt würde, auf die
    # Platte? Die Angaben stehen im Verzeichnis der ZIP.
    gesamt = sum(info.file_size for info in zf.infolist())
    if gesamt > MAX_GESAMT_BYTES:
        raise SicherungFehler("Ausgepackt wäre die Sicherung zu groß.")

    challenge = Challenge(
        title=titel,
        tagline=str(wettbewerb.get("untertitel") or "").strip()[:MAX_UNTERTITEL],
        greeting=str(wettbewerb.get("gruss") or "").strip()[:MAX_GRUSS],
        start_time=_datum(wettbewerb.get("start")),
        end_time=_datum(wettbewerb.get("ende")),
        # Nie aktiv: Ein eingelesener Wettbewerb soll nicht unbemerkt den
        # laufenden ablösen. Aktivieren geht wie bei jedem anderen.
        active=False,
        paused=bool(wettbewerb.get("pausiert")),
        paused_at=_datum(wettbewerb.get("pausiert_seit")),
        # Fehlen die Angaben, stammt die Sicherung aus der Zeit vor dem
        # Einfrieren - dann friert nichts ein, wie damals.
        freeze_enabled=bool(wettbewerb.get("rangliste_einfrieren")),
        freeze_minutes=_einfrierminuten(wettbewerb.get("einfrieren_minuten")),
        frozen_since=_datum(wettbewerb.get("eingefroren_seit")),
        scoreboard_revealed=bool(wettbewerb.get("rangliste_aufgeloest")),
        announcements_enabled=bool(wettbewerb.get("durchsagen")),
        # Fehlt die Angabe, gilt der Standard für neue Wettbewerbe.
        self_correction=bool(wettbewerb.get("korrektur_ohne_freigabe", True)),
        files_folder=str(wettbewerb.get("startdateien_ordner") or "").strip()[:MAX_ORDNER],
    )
    if challenge.paused and not challenge.paused_at:
        challenge.paused = False
    db.session.add(challenge)
    db.session.flush()

    namen_in_zip = set(zf.namelist())
    task_zu = {}
    for eintrag in aufgaben:
        werte, meldungen, problem = clean_task_values(
            eintrag.get("titel"), eintrag.get("beschreibung"),
            eintrag.get("punkte", 0), eintrag.get("dateiformat"),
            eintrag.get("hinweis"), eintrag.get("schwierigkeit"))
        if problem:
            hinweise.append(f"Aufgabe {eintrag.get('nr')}: übersprungen")
            continue
        hinweise.extend(meldungen)
        # Die Reihenfolge der Datei ist die des gesicherten Wettbewerbs.
        task = Task(challenge_id=challenge.id, position=len(task_zu) + 1,
                    hint_visible=bool(eintrag.get("hinweis_sichtbar")), **werte)
        db.session.add(task)
        task_zu[_ganzzahl(eintrag.get("nr"))] = task

        startdatei = eintrag.get("startdatei")
        if isinstance(startdatei, str) and startdatei in namen_in_zip:
            info = zf.getinfo(startdatei)
            if not info.is_dir() and info.file_size <= MAX_DATEI_BYTES:
                # Die Nummer der Aufgabe bestimmt den Ordner. Der Name aus der
                # ZIP zählt nur als Dateiname, nie als Pfad.
                db.session.flush()
                with zf.open(info) as quelle:
                    daten = quelle.read(MAX_DATEI_BYTES + 1)[:MAX_DATEI_BYTES]
                geschrieben.append(startdatei_ablegen(task, os.path.basename(startdatei), daten))

    team_zu = {}
    vergeben = set()
    for eintrag in teams:
        name = " ".join(str(eintrag.get("name") or "").split())[:MAX_TEAMNAME]
        if not name or name in vergeben:
            hinweise.append(f"Team {eintrag.get('nr')}: ohne Namen oder doppelt, übersprungen")
            continue
        vergeben.add(name)

        team = Team(challenge_id=challenge.id, name=name)
        namen = eintrag.get("namen")
        if isinstance(namen, list):
            liste = parse_member_names("\n".join(str(n) for n in namen))[:MAX_MEMBERS]
            team.member_names = format_member_names(liste) or None
            team.members_approved = bool(eintrag.get("namen_freigegeben")) and bool(liste)
        team.password_hash = _passwort_hash(eintrag.get("passwort_hash"))
        db.session.add(team)
        team_zu[_ganzzahl(eintrag.get("nr"))] = team

    # Die Nummern braucht der Ablageort der Dateien.
    db.session.flush()

    belegt = set()
    zahlen = {"teams": len(team_zu), "aufgaben": len(task_zu), "abgaben": 0,
              "ohne_datei": 0,
              "mit_passwort": sum(1 for t in team_zu.values() if t.password_hash)}

    for eintrag in abgaben:
        team = team_zu.get(_ganzzahl(eintrag.get("team")))
        task = task_zu.get(_ganzzahl(eintrag.get("aufgabe")))
        if team is None or task is None or (team.id, task.id) in belegt:
            continue
        belegt.add((team.id, task.id))

        pfad = _datei_auspacken(zf, eintrag.get("datei"), namen_in_zip,
                                upload_ordner, team, task, geschrieben)
        if pfad is None:
            zahlen["ohne_datei"] += 1
            # Die Spalte darf nicht leer sein. Ein Pfad, unter dem nichts
            # liegt, verhält sich wie eine Abgabe, deren Datei verloren ging:
            # Punkte und Feedback bleiben, der Download meldet „nicht da“.
            pfad = os.path.join(upload_ordner, WETTBEWERBSORDNER, str(team.challenge_id), str(team.id),
                                f"task_{task.id}_fehlt{task.allowed_extension}")

        punkte = _ganzzahl(eintrag.get("punkte"))
        if punkte is not None:
            punkte = max(0, min(punkte, task.max_points or 0))

        db.session.add(Submission(
            team_id=team.id,
            task_id=task.id,
            filename=ablage_von(pfad),
            timestamp=_datum(eintrag.get("zeit")) or datetime.now(),
            points=punkte,
            feedback=str(eintrag.get("feedback") or "")[:MAX_FEEDBACK] or None,
            resubmit_allowed=bool(eintrag.get("nachreichen_erlaubt")),
            corrected=bool(eintrag.get("korrektur")),
        ))
        zahlen["abgaben"] += 1

    return challenge, zahlen, hinweise


def _datei_auspacken(zf, name, namen_in_zip, upload_ordner, team, task, geschrieben):
    """Schreibt eine Abgabe aus der ZIP an ihren Platz und gibt den Pfad zurück.

    Der Name aus der ZIP bestimmt nur, welcher Eintrag gelesen wird. Wohin
    geschrieben wird, steht hier: in den Ordner des Teams, benannt wie beim
    Hochladen. So kann keine Datei aus der Sicherung anderswo landen.
    """
    if not isinstance(name, str) or name not in namen_in_zip:
        return None

    info = zf.getinfo(name)
    if info.is_dir() or info.file_size > MAX_DATEI_BYTES:
        return None

    dateiname = os.path.basename(name)
    # Beim Sichern trägt der Name schon das „task_<alte Nummer>_“ vom
    # Hochladen. Das fällt weg, die neue Nummer kommt davor.
    if dateiname.startswith("task_"):
        dateiname = dateiname.split("_", 2)[-1]
    # Benannt wie beim Hochladen, also auch mit der Endung der Aufgabe -
    # eine Abgabe, die sie früher verloren hatte, bekommt sie hier zurück.
    dateiname = abgelegter_dateiname(dateiname, task.allowed_extension)

    ordner = os.path.join(upload_ordner, WETTBEWERBSORDNER, str(team.challenge_id), str(team.id))
    os.makedirs(ordner, exist_ok=True)
    pfad = os.path.join(ordner, f"task_{task.id}_{dateiname}")

    with zf.open(info) as quelle, open(pfad, "wb") as ziel:
        geschrieben.append(pfad)
        ziel.write(quelle.read(MAX_DATEI_BYTES + 1)[:MAX_DATEI_BYTES])

    return pfad
