from flask import (Blueprint, render_template, request, redirect, url_for,
                   abort, send_file, flash, jsonify)
from plattform.extensions import db
from plattform.models import (Challenge, Task, Submission, MAX_MEMBERS, ablage_von, wettbewerbsordner,
                    MAX_MEMBER_TEXT_LENGTH, format_member_names, parse_member_names)
from plattform.sitzung import angemeldetes_team
from plattform.uploads import abgelegter_dateiname, safe_name, zum_loeschen_vormerken
from plattform.scoring import get_standings
from plattform.protokoll import ereignis
from plattform.skripte import als_bloecke, skripte_antwort
from plattform.certificates import build_certificates_for, certificate_entry, names_line
from sqlalchemy.exc import IntegrityError
import hashlib
import io
import os
import secrets
from datetime import datetime

challenge_bp = Blueprint('challenge', __name__)

def allowed_file(filename, allowed_ext):
    return "." in filename and filename.lower().endswith(allowed_ext.lower())

def freier_pfad(pfad):
    """Weicht auf einen noch unbelegten Pfad aus, ohne die Endung zu ändern.

    Gebraucht bei der Korrektur: Gibt das Team seiner zweiten Fassung
    denselben Dateinamen wie der ersten, zeigte der berechnete Pfad genau
    auf die noch gültige alte Datei. Die würde beim Speichern
    überschrieben - und zwar bevor feststeht, ob die Umstellung in der
    Datenbank überhaupt gelingt. Scheitert sie danach, wären beide
    Fassungen weg. Mit einem eigenen Pfad für die neue Datei greift
    stattdessen dieselbe Vormerkung wie beim Namenswechsel: Die alte Datei
    geht erst weg, wenn die Umstellung gespeichert ist.

    Das Kennzeichen steht vor der Endung, weil der Download sie aus dem
    abgelegten Namen nimmt. Dem Team fällt nichts davon auf - der Name der
    heruntergeladenen Datei wird in der Verwaltung ohnehin neu gebildet.
    """
    stamm, endung = os.path.splitext(pfad)
    while True:
        kandidat = f"{stamm}-{secrets.token_hex(4)}{endung}"
        if not os.path.exists(kandidat):
            return kandidat

# Wie oft die offene Seite eines Teams nach dem Stand fragt, in Millisekunden.
# 15 Sekunden sind nah genug, dass eine Pause nicht als Stillstand missdeutet
# wird, und selten genug, dass dreißig Tablets im Schul-LAN nichts davon
# merken.
STAND_TAKT_MS = 15000

def seitenstand(challenge):
    """Kurze Kennung dessen, was die Wettbewerbsseite eines Teams zeigt.

    Die Seite bekommt sie beim Ausliefern mit und fragt sie danach im Takt
    beim Server nach. Ist sie eine andere geworden, ist die offene Seite
    veraltet und wird neu geladen.

    Drin steht, was ein Team sofort sehen muss: welcher Wettbewerb läuft, ob
    er pausiert oder beendet ist, wann er anfängt und aufhört, welche Hinweise
    freigeschaltet sind, wie viele Aufgaben es gibt, welche Durchsage gilt,
    ob Teams ihre Abgaben selbst korrigieren dürfen und ob die Urkunde schon
    zu haben ist - nach dem Auflösen der Rangliste erscheint ihr Knopf so,
    ohne dass jemand neu lädt.

    Die Zeiten gehören dazu, weil die Uhr im Browser nichts davon weiß, wenn
    die Lehrkraft die Dauer mitten im Wettbewerb neu setzt - die Seite zeigte
    sonst bis zum nächsten Neuladen eine Restzeit, die es nicht mehr gibt.

    Eine Bewertung gehört bewusst nicht dazu: Sie ändert nichts daran, was ein
    Team gerade tun darf, und ein Neuladen mitten im Arbeiten kostet mehr, als
    die Punkte ein paar Minuten früher zu zeigen. Sie meldet sich stattdessen
    mit einem Knopf unter der Zeitleiste, siehe rueckmeldungen().
    """
    hinweise = (
        db.session.query(Task.id)
        .filter(Task.challenge_id == challenge.id, Task.hint_visible.is_(True))
        .order_by(Task.id)
        .all()
    )
    anzahl = db.session.query(Task.id).filter(Task.challenge_id == challenge.id).count()

    return ":".join([
        str(challenge.id),
        challenge.status(),
        "pause" if challenge.paused else "lauf",
        challenge.start_time.isoformat() if challenge.start_time else "-",
        challenge.end_time.isoformat() if challenge.end_time else "-",
        str(anzahl),
        ",".join(str(nummer) for (nummer,) in hinweise),
        "urkunde" if challenge.certificates_open else "-",
        "korrektur" if challenge.self_correction else "-",
        challenge.announcement_at.isoformat()
        if challenge.announcement and challenge.announcement_at else "-",
    ])


def abgaben_von(team, challenge):
    """Die Abgaben des Teams in diesem Wettbewerb."""
    return Submission.query.filter_by(team_id=team.id).join(Task).filter(
        Task.challenge_id == challenge.id).all()


def rueckmeldungen(abgaben):
    """Was die Lehrkraft zu den Abgaben gesagt hat, als kurze Kennungen.

    Je Aufgabe eine Kennung für die Bewertung (Punkte und Feedback) und eine
    für die freigegebene Korrektur. Kennt die offene Seite eine davon noch
    nicht, meldet sie dem Team eine neue Rückmeldung. Fällt eine weg, etwa
    weil die Freigabe zurückgenommen wurde, ist das keine Meldung wert -
    deshalb zwei Kennungen und nicht eine gemeinsame.

    Die Fassung der Abgabe zählt mit: Bekommt eine Korrektur dieselben Punkte
    wie die Abgabe davor, ist auch das eine neue Rückmeldung. Was ein Team
    schon gesehen hat, weiß nur sein Browser, der Server hält es nicht fest.
    """
    def kennung(*teile):
        return hashlib.sha256(repr(teile).encode("utf-8")).hexdigest()[:12]

    ergebnis = {}
    for abgabe in abgaben:
        kennungen = []
        if abgabe.points is not None or abgabe.feedback:
            kennungen.append(kennung(abgabe.fassung, abgabe.points, abgabe.feedback))
        if abgabe.resubmit_allowed:
            kennungen.append(kennung(abgabe.fassung, "freigegeben"))
        if kennungen:
            ergebnis[str(abgabe.task_id)] = kennungen
    return ergebnis


@challenge_bp.route("/challenge/stand")
def stand():
    """Der Stand als JSON, für die offene Seite eines Teams.

    Bewusst eine schlanke Abfrage und kein zweiter Zustellweg: Es sind ein
    paar Dutzend Geräte in einem Schul-LAN, und eine Anfrage alle 15 Sekunden
    ist billiger zu haben und zu verstehen als WebSockets oder SSE.

    "angemeldet": false heißt, dass die Seite dort nicht mehr hingehört - der
    Wettbewerb ist gelöscht oder das Team abgemeldet.
    """
    challenge = Challenge.current()
    team = angemeldetes_team(challenge)

    if team is None:
        antwort = jsonify({"angemeldet": False})
    else:
        antwort = jsonify({
            "angemeldet": True,
            "stand": seitenstand(challenge),
            "rueckmeldungen": rueckmeldungen(abgaben_von(team, challenge)),
        })

    # Eine zwischengespeicherte Antwort wäre hier das Gegenteil des Zwecks:
    # Die Seite fragt ja gerade, weil sich etwas geändert haben kann.
    antwort.headers["Cache-Control"] = "no-store"
    return antwort


@challenge_bp.route("/challenge/aufgabe/<int:task_id>/startdatei")
def start_file(task_id):
    """Die Startdatei einer Aufgabe, für die Teams des laufenden Wettbewerbs.

    Wie die Aufgaben selbst zu jeder Zeit zu haben, auch in der Pause und
    nach dem Ende - wer die Aufgabe lesen darf, darf auch mit ihr anfangen.
    """
    challenge = Challenge.current()
    team = angemeldetes_team(challenge)
    if team is None:
        return redirect(url_for("public.index"))

    task = db.get_or_404(Task, task_id)
    if task.challenge_id != challenge.id:
        abort(403)

    pfad = task.start_file_path
    if not pfad or not os.path.isfile(pfad):
        abort(404)
    return send_file(pfad, as_attachment=True, download_name=task.start_file_name)


@challenge_bp.route("/challenge")
def view():
    # Teams always see the currently active competition.
    challenge = Challenge.current()

    # Wer hier nicht mehr angemeldet ist, gehört auf die Startseite. Das gilt
    # auch nach dem Löschen des Wettbewerbs: Mit ihm sind seine Teams weg,
    # und angemeldetes_team() räumt die Sitzung dann gleich mit auf.
    team = angemeldetes_team(challenge)
    if team is None:
        return redirect(url_for("public.index"))

    tasks = Task.geordnet(challenge.id).all()

    submissions = abgaben_von(team, challenge)
    submission_map = {s.task_id: s for s in submissions}

    # Dieselbe Restzeit wie auf der Rangliste.
    status = challenge.status()
    seconds = challenge.countdown_seconds

    return render_template(
        "challenge.html",
        challenge=challenge,
        tasks=tasks,
        submission_map=submission_map,
        status=status,
        seconds=seconds,
        team=team.name,
        team_id=team.id,
        member_names_enabled=challenge.einstellung("member_names_enabled"),
        member_names_text=team.member_names or "",
        member_list=team.member_list,
        members_approved=team.members_approved,
        max_members=MAX_MEMBERS,
        # Damit die Seite selbst merkt, wenn sie veraltet ist - siehe
        # seitenstand().
        stand=seitenstand(challenge),
        stand_takt=STAND_TAKT_MS,
        rueckmeldungen=rueckmeldungen(submissions),
        # Welche Abgaben sich als Blöcke zeigen lassen. Die Bibliothek dafür
        # kommt nur mit, wenn es etwas zu zeichnen gibt.
        mit_skripten={s.id for s in submissions if als_bloecke(s.filename)}
    )


@challenge_bp.route("/challenge/abgabe/<int:submission_id>/skripte")
def abgabe_skripte(submission_id):
    """Die Skripte der eigenen Abgabe, nachgeladen beim Aufklappen.

    Ein Team sieht nur, was es selbst abgegeben hat, und nur im aktiven
    Wettbewerb. Eine fremde Abgabe beantwortet der Server genau wie eine,
    die es nicht gibt: Wer die Nummer hochzählt, erfährt so nicht einmal,
    ob es sie gibt. Herunterladen kann das Team die Datei hier nicht, es
    bekommt nur die Blöcke.
    """
    challenge = Challenge.current()
    team = angemeldetes_team(challenge)
    if team is None:
        abort(404)

    submission = db.session.get(Submission, submission_id)
    if (submission is None or submission.team_id != team.id
            or submission.task.challenge_id != challenge.id):
        abort(404)

    return skripte_antwort(submission, fuer_team=True)


@challenge_bp.route("/team/namen", methods=["POST"])
def team_members():
    """Das Team trägt die Namen ein, die auf seine Urkunde sollen.

    Eintragen geht auch noch, wenn der Wettbewerb schon beendet ist: Die
    Urkunde gibt es ja erst danach, und bis dahin soll ein vergessener Name
    noch nachgetragen werden können.
    """
    challenge = Challenge.current()
    team = angemeldetes_team(challenge)
    if team is None:
        return redirect(url_for("public.index"))

    # Ohne Freigabe der Lehrkraft gibt es das Feld gar nicht - dann ist auch
    # ein von Hand abgeschicktes Formular nichts, was hier ankommen soll.
    if not challenge.einstellung("member_names_enabled"):
        abort(403)

    namen = parse_member_names(request.form.get("member_names"))
    zu_viele = len(namen) - MAX_MEMBERS
    namen = namen[:MAX_MEMBERS]

    # Zu lang heißt: nichts speichern. Die Namen von hinten abzuschneiden wäre
    # schlimmer als die Nachfrage - es fehlte dann jemand auf der Urkunde.
    if len(names_line(namen)) > MAX_MEMBER_TEXT_LENGTH:
        flash(
            "So viele Zeichen passen nicht auf eine Urkunde. Schreibt die Namen "
            "kürzer, zum Beispiel nur den Vornamen und den ersten Buchstaben des "
            "Nachnamens - gespeichert wurde nichts.",
            "warning"
        )
        return redirect(url_for("challenge.view"))

    neu = format_member_names(namen)

    if neu != (team.member_names or ""):
        team.member_names = neu
        # Geändert heißt wieder ungeprüft: Was kontrolliert wurde, darf sich
        # danach nicht mehr unbemerkt ändern.
        team.members_approved = False
        db.session.commit()

        if neu:
            flash(
                "Namen gespeichert. Sie kommen auf die Urkunde, sobald die "
                "Lehrkraft sie kontrolliert hat.",
                "success"
            )
        else:
            flash("Die Namen wurden gelöscht - auf der Urkunde steht jetzt keiner.", "warning")

    if zu_viele > 0:
        flash(
            f"Es passen höchstens {MAX_MEMBERS} Namen auf eine Urkunde - "
            f"die letzten {zu_viele} wurden nicht übernommen.",
            "warning"
        )

    return redirect(url_for("challenge.view"))

def zurueck_mit_meldung(text, kategorie="warning"):
    """Sagt dem Team, was schiefging, und bringt es zu seinen Aufgaben zurück.

    Vorher endeten diese Fälle in der nackten Fehlerseite des Webservers -
    englisch, ohne Erklärung und ohne Weg zurück. Es sind aber die
    gewöhnlichen Missgeschicke einer Schulstunde: die falsche Datei erwischt,
    die Seite zu lange offen gehabt. Dafür gehört eine Meldung an die Stelle,
    an der es weitergeht.
    """
    flash(text, kategorie)
    return redirect(url_for("challenge.view"))


def abgabe_abgelehnt(grund, text, team, task):
    """Weist die Abgabe ab und hält den Grund im Protokoll fest.

    Dass eine Abgabe angekommen ist, steht in der Bewertungsliste - dass eine
    **nicht** angekommen ist, stand bisher nirgends. Genau danach wird aber
    gefragt: „Wir haben doch abgegeben.“ Hier ist im Nachhinein zu sehen, wer
    es wann versucht hat und woran es lag.
    """
    ereignis("Abgabe abgelehnt: Team „%s“, Aufgabe „%s“ - %s",
             team.name, task.title, grund)
    return zurueck_mit_meldung(text)


def ist_leer(file):
    """Ob in der hochgeladenen Datei gar nichts steht.

    Etwa nach einem abgebrochenen Speichern. Angenommen verbrauchte sie den
    einen Versuch, den ein Team je Aufgabe hat - und die Lehrkraft fände
    beim Bewerten nichts vor.
    """
    leer = not file.stream.read(1)
    file.stream.seek(0)
    return leer


def doppelt_abgeschickt(filepath, team, task):
    """Verwirft eine Abgabe, die eine zweite Anfrage desselben Teams überholt hat.

    Ein Doppelklick auf „Abgeben“ schickt dieselbe Abgabe zweimal. Beide
    Anfragen sehen anfangs noch keine Abgabe (oder dieselbe Freigabe), beide
    speichern ihre Datei - gespeichert werden darf aber nur eine. Die andere
    ist angekommen, also ist das kein Fehler: Die hier eben geschriebene
    Datei geht wieder weg, und das Team erfährt, dass seine Abgabe da ist.
    """
    db.session.rollback()

    # Trug die Datei beide Male denselben Namen, haben beide Anfragen in
    # dieselbe Datei geschrieben - und die gespeicherte Abgabe zeigt genau
    # darauf. Dann bleibt sie.
    if not Submission.query.filter_by(filename=ablage_von(filepath)).first():
        try:
            os.remove(filepath)
        except OSError:
            pass

    return abgabe_abgelehnt(
        "zweimal kurz hintereinander abgeschickt, eine davon gespeichert",
        f"„{task.title}“ wurde zweimal kurz hintereinander abgeschickt. "
        "Gespeichert ist nur eine der beiden Abgaben.",
        team, task
    )


@challenge_bp.route("/submit/<int:task_id>", methods=["POST"])
def submit_task(task_id):
    # Submissions are only accepted for the active competition,
    # matching what teams see on the challenge page.
    challenge = Challenge.current()

    # A team may only submit for its own competition.
    team = angemeldetes_team(challenge)
    if team is None:
        # Wie auf der Wettbewerbsseite: Wer nicht (mehr) angemeldet ist,
        # gehört auf die Startseite, nicht auf eine Fehlerseite.
        return redirect(url_for("public.index"))

    task = db.get_or_404(Task, task_id)
    if task.challenge_id != challenge.id:
        abort(403) # Task not part of the current challenge

    # Closed means closed: paused, or past the end time.
    if not challenge.accepts_submissions:
        return abgabe_abgelehnt(
            "pausiert oder beendet",
            "Abgaben sind gerade gesperrt - der Wettbewerb ist beendet oder "
            "pausiert. Gespeichert wurde nichts.",
            team, task
        )

    team_id = team.id

    # Ersetzen darf ein Team seine Abgabe, wenn der Wettbewerb Korrekturen
    # ohne Freigabe erlaubt oder die Lehrkraft diese eine Abgabe freigegeben
    # hat. Sonst bleibt es bei einer Abgabe je Aufgabe.
    existing = Submission.query.filter_by(team_id=team_id, task_id=task_id).first()
    if existing and not (challenge.self_correction or existing.resubmit_allowed):
        return abgabe_abgelehnt(
            "schon abgegeben, keine Freigabe zum Ersetzen",
            f"„{task.title}“ habt ihr schon abgegeben. Soll die Abgabe ersetzt "
            "werden, muss die Lehrkraft sie dafür freigeben.",
            team, task
        )

    if "file" not in request.files:
        return abgabe_abgelehnt(
            "keine Datei dabei",
            "Es war keine Datei dabei - gespeichert wurde nichts.", team, task)

    file = request.files["file"]
    if file.filename == "":
        return abgabe_abgelehnt(
            "keine Datei ausgewählt",
            "Es war keine Datei ausgewählt - gespeichert wurde nichts.", team, task)

    if not allowed_file(file.filename, task.allowed_extension):
        return abgabe_abgelehnt(
            f"falsche Endung: „{file.filename}“, erwartet {task.allowed_extension}",
            f"„{task.title}“ nimmt nur Dateien mit der Endung "
            f"{task.allowed_extension} an - gespeichert wurde nichts.",
            team, task
        )

    if ist_leer(file):
        return abgabe_abgelehnt(
            f"leere Datei: „{file.filename}“",
            "Die Datei ist leer, es steht nichts darin - gespeichert wurde "
            "nichts. Speichert euer Projekt noch einmal und gebt es dann ab.",
            team, task
        )

    filename = abgelegter_dateiname(file.filename, task.allowed_extension)
    # Neue Abgaben liegen im Ordner ihres Wettbewerbs, siehe wettbewerbsordner().
    team_folder = os.path.join(wettbewerbsordner(task.challenge_id), str(team_id))
    os.makedirs(team_folder, exist_ok=True)
    
    filepath = os.path.join(team_folder, f"task_{task_id}_{filename}")

    # Eine Korrektur darf die noch gültige Datei nicht überschreiben, auch
    # dann nicht, wenn sie denselben Namen trägt - siehe freier_pfad().
    if existing and existing.pfad == filepath:
        filepath = freier_pfad(filepath)

    file.save(filepath)

    if existing:
        # Correction: replace the file and clear the previous grading, so the
        # submission goes back into the admin's review queue. A release is
        # used up, so a further correction needs a new one - unless the
        # competition allows corrections without one.
        previous_filepath = existing.pfad

        # Umgestellt wird nur, solange die Abgabe noch auf die alte Datei
        # zeigt (und, ohne Korrektur durch die Teams, freigegeben ist). Hat
        # eine zweite Anfrage desselben Teams sie inzwischen ersetzt, gewönne
        # sonst die spätere, und die Datei der früheren bliebe unbemerkt in
        # uploads/ liegen - auch nach dem Aufräumen.
        bedingung = {"id": existing.id, "filename": existing.filename}
        if not challenge.self_correction:
            bedingung["resubmit_allowed"] = True
        jetzt = datetime.now()
        werte = {
            Submission.filename: ablage_von(filepath),
            Submission.timestamp: jetzt,
            Submission.points: None,
            Submission.feedback: None,
            Submission.resubmit_allowed: False,
            Submission.corrected: True,
        }
        werte.update(eingefrorener_stand(existing, challenge.freeze_point, jetzt))
        umgestellt = Submission.query.filter_by(**bedingung).update(werte)
        if not umgestellt:
            return doppelt_abgeschickt(filepath, team, task)

        # Die alte Datei geht erst weg, wenn die Umstellung gespeichert ist -
        # dieselbe Regel wie beim Löschen einer Abgabe. Würde sie vorher
        # gelöscht und das Speichern scheiterte, zeigte die Datenbank auf
        # eine Datei, die es nicht mehr gibt. Dass die neue Datei woanders
        # liegt als die alte, stellt freier_pfad() sicher.
        zum_loeschen_vormerken(db.session, previous_filepath)
    else:
        db.session.add(Submission(
            team_id=team_id,
            task_id=task_id,
            filename=ablage_von(filepath),
            timestamp=datetime.now()
        ))

    try:
        db.session.commit()
    except IntegrityError:
        # Eine Abgabe je Team und Aufgabe (_team_task_uc): Die zweite
        # Anfrage eines Doppelklicks kam hier zu spät.
        return doppelt_abgeschickt(filepath, team, task)
    except Exception:
        # Die gerade geschriebene Datei gehört zu einer Abgabe, die es nun
        # nicht gibt. Sie bliebe sonst als Waise liegen.
        db.session.rollback()
        try:
            os.remove(filepath)
        except OSError:
            pass
        raise

    return redirect(url_for("challenge.view"))


def eingefrorener_stand(abgabe, punkt, jetzt):
    """Was eine Korrektur für die eingefrorene Rangliste festhält.

    Zählte die alte Fassung beim Einfrieren schon, behält die Abgabe ihre
    Punkte und ihren Zeitpunkt; die eingefrorene Rangliste zeigt sie weiter.
    Vor dem Einfrieren gibt es nichts festzuhalten. War die alte Fassung
    selbst schon eine Korrektur nach dem Einfrieren, bleibt der festgehaltene
    Stand, wie er ist.
    """
    if punkt is not None and abgabe.timestamp and abgabe.timestamp <= punkt < jetzt:
        return {Submission.frozen_points: abgabe.points,
                Submission.frozen_timestamp: abgabe.timestamp}
    if punkt is None or jetzt <= punkt:
        return {Submission.frozen_points: None, Submission.frozen_timestamp: None}
    return {}


def certificate_filename(team_name):
    """A file name that survives any team name, including emoji."""
    cleaned = safe_name(team_name).strip("_")
    return f"Urkunde_{cleaned or 'Team'}.pdf"

@challenge_bp.route("/urkunde.pdf")
def certificate():
    """A team downloads its own certificate, once the competition is over."""
    challenge = Challenge.current()
    team = angemeldetes_team(challenge)
    if team is None:
        return redirect(url_for("public.index"))

    # Before the end the result is not final, so there is nothing to hand out.
    # Neither while the scoreboard is frozen: the certificate names the place.
    if not challenge.certificates_open:
        abort(403)

    tasks, standings = get_standings(challenge)
    pdf_bytes = build_certificates_for(
        challenge, [certificate_entry(team, standings)], len(tasks)
    )

    return send_file(
        io.BytesIO(pdf_bytes),
        mimetype="application/pdf",
        as_attachment=True,
        download_name=certificate_filename(team.name)
    )
