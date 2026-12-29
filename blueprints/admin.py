from flask import (Blueprint, render_template, request, redirect, url_for,
                   send_from_directory, send_file, flash, jsonify, current_app, abort)
from plattform.extensions import db
from plattform.models import (Team, Challenge, Task, Submission, Settings, TASK_FORMATS,
                    MAX_DAUER_MINUTEN, MAX_GRUSS, MAX_SEITENNAME, MAX_TITEL,
                    MAX_UNTERTITEL, MAX_ORDNER, MIN_TEAMPASSWORT,
                    TEXT_FORMATS, TASK_DIFFICULTIES, MAX_MEMBERS,
                    MAX_MEMBER_TEXT_LENGTH, format_member_names,
                    parse_member_names, event_branding)
from plattform.scoring import get_standings
from plattform.task_rules import KEIN_TITEL, PUNKTE_KEINE_ZAHL, clean_task_values
from plattform.certificates import (build_certificates_for, certificate_entry, signature_font,
                          urkundendatum,
                          SIGNATURE_FONTS, DEFAULT_SIGNATURE_FONT,
                          certificate_orientation, CERTIFICATE_ORIENTATIONS,
                          DEFAULT_ORIENTATION, names_line, pdf_abweichungen)
from plattform.task_exchange import export_bytes, parse_tasks, ImportError_
from plattform.wettbewerb_sicherung import (sicherung_bauen, sicherung_einlesen,
                                  SicherungFehler)
from plattform.protokoll import ereignis, stoerung
from plattform.sitzung import admin_angemeldet, bewertung_angemeldet, bewertungs_wettbewerb
from plattform.beteiligung import (besitzer_eintragen, darf_alles, erlaubt,
                                   ist_besitzer, namen, notzugang, sichtbare_wettbewerbe,
                                   verwaltung_angemeldet, wer_ist_angemeldet)
from plattform.models import Beteiligung, Lehrkraft
from plattform.zentrale import aktiv as zentrale_aktiv, angemeldetes_konto
from flask import session
from plattform.uploads import safe_name, startdatei_ablegen, startdatei_entfernen
from plattform.skripte import als_bloecke, skripte_antwort
from plattform.datenschutz import (groesse_text, protokoll_leeren, protokolldateien,
                         sicherungskopien, sicherungskopien_loeschen,
                         wettbewerb_aufraeumen)
from datetime import datetime, timedelta
import io
import os

admin_bp = Blueprint('admin', __name__, url_prefix='/admin')

# Eine Schulstunde. Die Grenzen für Dauer, Namen und Texte stehen in
# plattform/models.py neben den Spalten.
STANDARD_DAUER_MINUTEN = 45

# Eine Durchsage ist ein Satz, kein Aufsatz - so lang wie die Spalte.
MAX_DURCHSAGE = 200

def gelesene_dauer(value):
    """Die eingetippte Dauer in Minuten, als (Minuten, Fehlermeldung).

    Leer heißt: keine Dauer angegeben, die Endzeit gilt unverändert. Beides
    ist None-frei zu haben - (0, None) für "nichts angegeben".
    """
    value = (value or "").strip()
    if not value:
        return 0, None

    try:
        minuten = int(value)
    except ValueError:
        return 0, "Die Dauer muss eine Zahl in Minuten sein."

    if minuten <= 0:
        return 0, "Die Dauer muss größer als null sein."
    if minuten > MAX_DAUER_MINUTEN:
        return 0, f"Die Dauer darf höchstens {MAX_DAUER_MINUTEN} Minuten betragen."

    return minuten, None

def gelesene_einfrierminuten(value):
    """Die Minuten vor Schluss, ab denen die Rangliste einfriert.

    Als (Minuten, Fehlermeldung). Anders als bei der Dauer ist ein leeres Feld
    kein „nichts angegeben“, sondern ein Versehen - das Feld ist vorbefüllt.
    """
    try:
        minuten = int((value or "").strip())
    except ValueError:
        return 0, "Die Minuten vor Schluss müssen eine Zahl sein."
    if minuten <= 0:
        return 0, "Die Minuten vor Schluss müssen größer als null sein."
    if minuten > MAX_DAUER_MINUTEN:
        return 0, f"Mehr als {MAX_DAUER_MINUTEN} Minuten vor Schluss gehen nicht."
    return minuten, None

def zeitpunkt_text(zeitpunkt, bezug):
    """„14:35 Uhr", und mit dem Datum davor, wenn es ein anderer Tag ist."""
    if zeitpunkt.date() == bezug.date():
        return zeitpunkt.strftime("%H:%M") + " Uhr"
    return zeitpunkt.strftime("%d.%m., %H:%M") + " Uhr"

# Was der Bewertungszugang darf: die Bewertungsseite samt Code, Skripten
# und Download. Alles andere unter /admin bleibt beim Admin - auch Abgaben
# löschen und zum Korrigieren freigeben, obwohl beides auf derselben Seite
# steht.
NUR_BEWERTUNG = {
    "admin.submissions",
    "admin.submission_code",
    "admin.submission_skripte",
    "admin.download_submission",
}

# Was nur der Admin darf: die Einstellungen der ganzen Installation. Eine
# Lehrkraft mit eigenem Konto aus der Zentrale kommt hier nicht hinein.
NUR_ADMIN = {
    "admin.settings",
    "admin.review_access_off",
    "admin.protocol_clear",
    "admin.backups_delete",
}


def wettbewerb_aus_adresse():
    """Der Wettbewerb, den die Adresse meint - über Wettbewerb, Aufgabe, Abgabe
    oder Team. None, wenn die Adresse keinen nennt; False, wenn es das
    Genannte nicht gibt (dann antwortet die Route selbst mit 404)."""
    werte = request.view_args or {}
    if "cid" in werte:
        return db.session.get(Challenge, werte["cid"]) or False
    if "tid" in werte:
        task = db.session.get(Task, werte["tid"])
        return task.challenge if task else False
    if "submission_id" in werte:
        submission = db.session.get(Submission, werte["submission_id"])
        return submission.task.challenge if submission else False
    if "team_id" in werte:
        team = db.session.get(Team, werte["team_id"])
        return (team.challenge or False) if team else False
    return None


@admin_bp.before_request
def restrict_admin():
    # Gilt für alles unter /admin außer der Anmeldung selbst: Die liegt in
    # auth_bp, und diese Prüfung läuft nur für die Seiten dieses Blueprints.
    #
    # Jede Seite, die einen bestimmten Wettbewerb meint, prüft hier, ob die
    # angemeldete Person an ihm beteiligt ist. Ein fremder Wettbewerb gibt
    # es für sie so wenig wie einer, den es nicht gibt: 404. Ohne Zentrale
    # gibt es nur das Admin-Passwort, und das darf alles - wie bisher.
    if verwaltung_angemeldet():
        gemeint = wettbewerb_aus_adresse()
        if gemeint and not erlaubt(gemeint):
            abort(404)
        if request.endpoint in NUR_ADMIN and not darf_alles():
            abort(403)
        return None
    if bewertung_angemeldet():
        if request.endpoint in NUR_BEWERTUNG:
            gemeint = wettbewerb_aus_adresse()
            if gemeint and not erlaubt(gemeint):
                abort(404)
            return None
        # Auch ein von Hand abgeschicktes Formular kommt hier nicht weiter.
        # Ein Link aus Gewohnheit, etwa /admin, führt zurück zu den Abgaben.
        if request.method == "POST":
            abort(403)
        return redirect(url_for('admin.submissions'))
    return redirect(url_for('auth.admin_login'))


# Unter diesem Schlüssel merkt sich die Sitzung, an welchem Wettbewerb in der
# Verwaltung gerade gearbeitet wird - siehe arbeitswettbewerb().
ARBEIT = "arbeitswettbewerb"


def arbeitswettbewerb():
    """Der Wettbewerb, um den es auf Steuerzentrale, Teams, Bewertung und
    Urkunden geht.

    Früher war das immer der eine aktive. Seit mehrere zugleich aktiv sein
    dürfen, gilt: Mit „?wettbewerb=<Nummer>“ ein bestimmter (er bleibt dann
    gemerkt), sonst der zuletzt gewählte, solange er aktiv ist, sonst der
    erste aktive, den die angemeldete Person sehen darf. Zum Bewerten gibt
    es nur den einen Wettbewerb des Zugangs.
    """
    if not verwaltung_angemeldet():
        return bewertungs_wettbewerb()

    nummer = request.args.get("wettbewerb", type=int)
    if nummer:
        gewaehlt = db.session.get(Challenge, nummer)
        if gewaehlt is None or not erlaubt(gewaehlt):
            abort(404)
        session[ARBEIT] = gewaehlt.id
        return gewaehlt

    gemerkt = session.get(ARBEIT)
    if isinstance(gemerkt, int):
        challenge = db.session.get(Challenge, gemerkt)
        if challenge is not None and challenge.active and erlaubt(challenge):
            return challenge

    for challenge in Challenge.aktive():
        if erlaubt(challenge):
            return challenge
    return None


def bewertbare_abgabe(submission_id):
    """Die Abgabe zu einer Nummer, wenn die angemeldete Person sie sehen darf.

    Der Admin darf jede, auch aus einem längst beendeten Wettbewerb, eine
    Lehrkraft jede aus ihren Wettbewerben. Mit dem Bewertungszugang gibt es
    nur die seines Wettbewerbs - die zeigt die Bewertungsseite. Ohne diese
    Prüfung ließen sich über hochgezählte Nummern auch die Abgaben anderer
    Klassen herunterladen, lesen und bewerten. Eine fremde Abgabe gibt es
    so wenig wie eine, die es nicht gibt: beides None.
    """
    submission = db.session.get(Submission, submission_id)
    if submission is None:
        return None
    return submission if erlaubt(submission.task.challenge) else None


def bewertbare_abgabe_or_404(submission_id):
    submission = bewertbare_abgabe(submission_id)
    if submission is None:
        abort(404)
    return submission

# Was der Lehrkraft angezeigt wird, wenn aus dem Formular keine Aufgabe wird.
PROBLEM_MELDUNG = {
    KEIN_TITEL: "Die Aufgabe braucht einen Titel - nichts gespeichert.",
    PUNKTE_KEINE_ZAHL: "Die Punktzahl muss eine Zahl sein - nichts gespeichert.",
}


def geprüfte_aufgabenwerte(form):
    """Die Werte aus dem Aufgabenformular, nach denselben Regeln wie beim Einlesen."""
    return clean_task_values(
        form.get("title"),
        form.get("description"),
        form.get("max_points"),
        form.get("allowed_extension"),
        form.get("hint"),
        form.get("difficulty"),
    )


def startdatei_aus_formular(task):
    """Übernimmt Startdatei oder „Startdatei entfernen“ aus dem Aufgabenformular.

    Gibt zurück, was ins Protokoll gehört: "neu", "entfernt" oder None.
    Eine neue Datei sticht das Häkchen - wer beides tut, will tauschen.
    """
    upload = request.files.get("start_file")
    if upload and upload.filename:
        startdatei_ablegen(task, upload.filename, upload.read())
        return "neu"
    if request.form.get("remove_start_file") and task.start_file:
        startdatei_entfernen(task)
        return "entfernt"
    return None


def challenge_overview(challenge):
    """The numbers both the control centre and the competition page show."""
    if not challenge:
        return {"teams": 0, "tasks": 0, "submissions": 0, "open_reviews": 0}

    submissions = Submission.query.join(Task).filter(Task.challenge_id == challenge.id)
    return {
        "teams": Team.query.filter_by(challenge_id=challenge.id).count(),
        "tasks": Task.query.filter_by(challenge_id=challenge.id).count(),
        "submissions": submissions.count(),
        "open_reviews": submissions.filter(Submission.points.is_(None)).count(),
    }

def safe_redirect_target(default):
    """A "next" value from a form, but only if it stays on this site.

    Der Backslash zählt dabei wie ein Schrägstrich: Browser machen aus
    „/\\fremd.de" das Ziel „//fremd.de", also eine andere Seite.
    """
    target = (request.form.get("next") or "").strip()
    if target.startswith("/") and not target.startswith("//") and "\\" not in target:
        return target
    return default

@admin_bp.route("/")
def index():
    """/admin ist die Adresse, die man eintippt - von dort geht es weiter.

    Wer nicht angemeldet ist, landet über restrict_admin auf der Anmeldung.
    """
    return redirect(url_for('admin.dashboard'))

@admin_bp.route("/dashboard")
def dashboard():
    # Die Steuerzentrale ist die eine Adminseite: oben der Wettbewerb, an
    # dem gerade gearbeitet wird, unten alle anderen. Getrennt wird nach dem,
    # was man mit ihnen noch vorhat - einen offenen aktiviert man weiter,
    # einen beendeten holt man nur noch für Urkunden und Rangliste hervor.
    # Mit Zentrale stehen hier nur die eigenen und die geteilten.
    challenge = arbeitswettbewerb()
    andere = [c for c in sichtbare_wettbewerbe()
              if not challenge or c.id != challenge.id]
    return render_template(
        "admin/dashboard.html",
        challenge=challenge,
        overview=challenge_overview(challenge),
        offene=[c for c in andere if c.status() != "finished"],
        beendete=[c for c in andere if c.status() == "finished"],
        darf_alles=darf_alles(),
        angemeldet_als=wer_ist_angemeldet(),
    )

@admin_bp.route("/challenges")
def challenges_list():
    """Die eigene Übersichtsseite gibt es nicht mehr - ihr Inhalt steht in der
    Steuerzentrale. Die Adresse bleibt für alte Lesezeichen."""
    return redirect(url_for('admin.dashboard'))

@admin_bp.route("/wettbewerb/<int:cid>")
def challenge_detail(cid):
    """Everything about one competition on a single page."""
    challenge = db.get_or_404(Challenge, cid)

    tasks = Task.geordnet(cid).all()
    teams = Team.query.filter_by(challenge_id=cid).order_by(Team.name).all()

    # Rangliste, Siegerehrung und Urkunden gibt es öffentlich nur für einen
    # aktiven Wettbewerb.
    is_current = challenge.active
    session[ARBEIT] = challenge.id

    return render_template(
        "admin/challenge_detail.html",
        challenge=challenge,
        tasks=tasks,
        teams=teams,
        overview=challenge_overview(challenge),
        is_current=is_current,
        adresse=wettbewerbsadresse(challenge),
        mehrere_aktiv=len(Challenge.aktive()) > 1,
        zentrale=zentrale_aktiv(),
        betreuende=betreuende_liste(challenge),
        teilbar=teilbare_lehrkraefte(challenge),
        besitzer=ist_besitzer(challenge),
        # Vorschlag für „Jetzt starten“: die Dauer, die zuletzt galt, sonst
        # eine Schulstunde.
        dauer_vorschlag=challenge.duration_minutes or STANDARD_DAUER_MINUTEN,
        max_dauer=MAX_DAUER_MINUTEN
    )

def einstellung(challenge, feld):
    """Eine Einstellung, wie sie für diesen Wettbewerb gilt (ohne Wettbewerb: Standard)."""
    return challenge.einstellung(feld) if challenge else getattr(Settings.get(), feld)


def wettbewerbsadresse(challenge):
    """Die eigene Adresse eines Wettbewerbs und ihr QR-Code, für den Beamer."""
    from plattform.network import abtipp_adresse, join_url
    from blueprints.public import generate_qr_code
    url = join_url(request.host_url).rstrip("/") + url_for("public.wettbewerb_adresse",
                                                            code=challenge.code)
    return {"url": url, "text": abtipp_adresse(url), "qr": generate_qr_code(url)}


def betreuende_liste(challenge):
    """Wer den Wettbewerb betreut, für die Wettbewerbsseite: (Konto, Name, Besitzer)."""
    bekannt = namen()
    reihe = sorted(challenge.beteiligungen, key=lambda b: (not b.besitzer, bekannt.get(b.konto, "")))
    return [(b.konto, bekannt.get(b.konto) or b.konto, b.besitzer) for b in reihe]


def teilbare_lehrkraefte(challenge):
    """Bekannte Lehrkräfte, die den Wettbewerb noch nicht betreuen."""
    dabei = {b.konto for b in challenge.beteiligungen}
    return [(l.konto, l.name) for l in Lehrkraft.query.order_by(Lehrkraft.name).all()
            if l.konto not in dabei]


def parse_datetime_local(value):
    # Parses the value of an <input type="datetime-local">, e.g. "2026-09-19T14:30".
    # Empty or malformed input means "not scheduled" rather than an error.
    value = (value or "").strip()
    if not value:
        return None
    for fmt in ("%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(value, fmt)
        except ValueError:
            continue
    return None

def unveraenderte_zeit(alt, neu):
    """Behält die gespeicherte Zeit, wenn das Formular dieselbe Minute zurückgibt.

    Das Feld im Formular kennt nur Stunden und Minuten. Nach „Jetzt starten
    für 45 Minuten" hat die Endzeit aber Sekunden, und ein Speichern im
    Formular „Name & Zeiten" schnitt sie bisher auf die volle Minute ab -
    ohne dass jemand die Zeit angefasst hätte.
    """
    if alt and neu and alt.replace(second=0, microsecond=0) == neu:
        return alt
    return neu


def latest_challenge_with_teams():
    """The most recent competition that has teams, as a source for a carry-over."""
    return (Challenge.query.filter(Challenge.teams.any())
            .order_by(Challenge.id.desc()).first())

@admin_bp.route("/challenges/new", methods=["GET", "POST"])
def challenge_new():
    previous = latest_challenge_with_teams()

    if request.method == "POST":
        # Geprüft wie beim Bearbeiten: Ein Name aus lauter Leerzeichen kam
        # vorher durch - das HTML-„required" lässt ein Leerzeichen gelten -
        # und stand danach als leere Zeile auf der Startseite, der
        # Beamerseite und auf jeder Urkunde dieses Wettbewerbs.
        title = request.form.get("title", "").strip()[:MAX_TITEL]
        if not title:
            flash("Der Wettbewerb braucht einen Namen - nichts angelegt.", "warning")
            return redirect(url_for('admin.challenge_new'))

        # Ist gerade keiner aktiv - auf einer frischen Installation oder nach
        # dem Löschen des aktiven -, wird der neue es. Sonst bliebe die
        # Startseite leer, bis jemand „Aktivieren“ findet. Läuft schon einer,
        # löst ihn der neue nicht ab.
        wird_aktiv = not Challenge.aktive()
        challenge = Challenge(
            title=title,
            tagline=request.form.get("tagline", "").strip()[:MAX_UNTERTITEL],
            greeting=request.form.get("greeting", "").strip()[:MAX_GRUSS],
            start_time=parse_datetime_local(request.form.get("start_time")),
            end_time=parse_datetime_local(request.form.get("end_time")),
            active=wird_aktiv
        )
        db.session.add(challenge)
        db.session.flush() # assigns the id the copied teams are bound to
        besitzer_eintragen(challenge)
        # Kommt die Lehrkraft über die Zentrale, steht ihr Name gleich unter
        # der Unterschrift auf den Urkunden. Ändern lässt er sich bei den
        # Einstellungen des Wettbewerbs.
        konto = None if notzugang() else angemeldetes_konto()
        if konto and konto["name"]:
            challenge.signature_name = konto["name"][:MAX_SEITENNAME]

        # Optionally take the teams of the previous competition along, keeping
        # their passwords so the same groups can log in as before.
        if previous and request.form.get("copy_teams"):
            for source in sorted(previous.teams, key=lambda t: t.name.lower()):
                copy = Team(name=source.name, challenge_id=challenge.id)
                copy.password_hash = source.password_hash
                # Die Namen für die Urkunde kommen mit, ihre Freigabe nicht:
                # Wer mitmacht, kann sich zwischen zwei Wettbewerben ändern,
                # und die Kontrolle gehört vor die neue Urkunde, nicht hinter
                # die alte. Das Team ändert die Namen wie gewohnt selbst.
                copy.member_names = source.member_names
                copy.members_approved = False
                db.session.add(copy)

        db.session.commit()

        ereignis("Wettbewerb angelegt: „%s“ (#%s)%s", challenge.title, challenge.id,
                 ", aktiv geschaltet" if wird_aktiv else "")
        if wird_aktiv:
            flash(f"„{challenge.title}“ ist angelegt und der aktive Wettbewerb - "
                  "es war gerade keiner aktiv.", "success")

        if previous and request.form.get("copy_teams"):
            ereignis("Teams übernommen aus „%s“: %s Team(s) nach „%s“ (#%s)",
                     previous.title, len(previous.teams), challenge.title,
                     challenge.id)
            flash(
                f"Wettbewerb angelegt und {len(previous.teams)} Team(s) aus "
                f"„{previous.title}“ übernommen.",
                "success"
            )

        return redirect(url_for('admin.challenge_detail', cid=challenge.id))

    return render_template("admin/challenge_new.html", previous=previous)

@admin_bp.route("/challenges/<int:cid>/edit", methods=["GET", "POST"])
def challenge_edit(cid):
    challenge = db.get_or_404(Challenge, cid)

    if request.method == "POST":
        # Erst prüfen, dann verstellen - wie bei der Dauer weiter unten.
        einfrieren = bool(request.form.get("freeze_enabled"))
        einfrieren_minuten = challenge.freeze_minutes or 15
        if einfrieren:
            einfrieren_minuten, fehler = gelesene_einfrierminuten(
                request.form.get("freeze_minutes"))
            if fehler:
                flash(fehler, "warning")
                return redirect(url_for('admin.challenge_edit', cid=cid))

        title = request.form.get("title", "").strip()[:MAX_TITEL]
        if title:
            challenge.title = title
        # Anders als der Name darf der Untertitel leer bleiben: Leer ist die
        # Antwort "nimm den aus den Einstellungen", nicht ein Versehen.
        challenge.tagline = request.form.get("tagline", "").strip()[:MAX_UNTERTITEL]
        challenge.greeting = request.form.get("greeting", "").strip()[:MAX_GRUSS]
        challenge.files_folder = request.form.get("files_folder", "").strip()[:MAX_ORDNER]
        # Erst prüfen, dann verstellen: Eine unbrauchbare Dauer soll die
        # Eingabe abweisen, ohne unterwegs schon die Zeiten verstellt zu haben.
        dauer, dauer_fehler = gelesene_dauer(request.form.get("duration_minutes"))
        if dauer_fehler:
            flash(dauer_fehler, "warning")
            return redirect(url_for('admin.challenge_edit', cid=cid))

        vorher = (challenge.start_time, challenge.end_time,
                  challenge.freeze_enabled, challenge.freeze_minutes)

        challenge.start_time = unveraenderte_zeit(
            challenge.start_time, parse_datetime_local(request.form.get("start_time")))
        challenge.end_time = unveraenderte_zeit(
            challenge.end_time, parse_datetime_local(request.form.get("end_time")))

        # Die Dauer ist nur eine andere Art, dieselbe Endzeit einzutragen:
        # Sie rechnet sie aus und sticht dabei ein ausgefülltes Endzeit-Feld.
        # Gespeichert wird weiterhin allein die Endzeit.
        war_pausiert = challenge.paused
        if dauer:
            beginn = challenge.start_time or datetime.now()
            challenge.start_time = beginn
            challenge.end_time = beginn + timedelta(minutes=dauer)
            # Eine neue Dauer hebt die Pause auf - genau wie „Jetzt starten“.
            # Sonst rechnete der Wettbewerb weiter ab dem Zeitpunkt der Pause:
            # Die Teams sähen „Startet in …“ für einen Wettbewerb, der laufen
            # soll, und eine Restzeit, die um die Pause zu lang ist.
            challenge.paused = False
            challenge.paused_at = None

        challenge.freeze_enabled = einfrieren
        challenge.freeze_minutes = einfrieren_minuten
        # Neue Zeiten oder ein anderes Einfrieren fangen von vorn an. Ein
        # geänderter Name dagegen darf eine aufgelöste Rangliste nicht wieder
        # einfrieren - daher der Vergleich statt eines festen Zurücksetzens.
        if vorher != (challenge.start_time, challenge.end_time,
                      challenge.freeze_enabled, challenge.freeze_minutes):
            challenge.reset_freeze()
        challenge.announcements_enabled = bool(request.form.get("announcements_enabled"))
        # Ausgeschaltet bleibt auch keine alte Durchsage liegen, die beim
        # nächsten Einschalten unverhofft wieder auftauchte.
        if not challenge.announcements_enabled:
            challenge.clear_announcement()
        challenge.self_correction = bool(request.form.get("self_correction"))

        db.session.commit()

        ereignis("Wettbewerb bearbeitet: „%s“ (#%s), Start %s, Ende %s, Rangliste %s",
                 challenge.title, challenge.id, challenge.start_time,
                 challenge.end_time,
                 f"friert {challenge.freeze_minutes} Minuten vor Schluss ein"
                 if challenge.freeze_enabled else "friert nicht ein")

        if dauer:
            meldung = (f"Gespeichert. {dauer} Minuten ab "
                       f"{zeitpunkt_text(challenge.start_time, datetime.now())}, also bis "
                       f"{zeitpunkt_text(challenge.end_time, challenge.start_time)}.")
            if war_pausiert:
                meldung += " Die Pause ist damit beendet."
            flash(meldung, "success")
        else:
            flash("Name, Untertitel und Zeiten gespeichert.", "success")
        return redirect(url_for('admin.challenge_detail', cid=cid))

    return render_template("admin/challenge_edit.html", challenge=challenge,
                           max_dauer=MAX_DAUER_MINUTEN)

@admin_bp.route("/challenges/<int:cid>/rangliste-aufloesen", methods=["POST"])
def challenge_reveal(cid):
    """Die eingefrorene Rangliste zeigt wieder den echten Stand.

    Der Schritt nach der Siegerehrung. Danach bekommen die Teams auch ihre
    Urkunden - auf denen steht der Platz.
    """
    challenge = db.get_or_404(Challenge, cid)
    challenge.scoreboard_revealed = True
    db.session.commit()
    flash("Die Rangliste ist aufgelöst und zeigt den echten Stand.", "success")
    return redirect(safe_redirect_target(url_for('admin.challenge_detail', cid=cid)))

@admin_bp.route("/challenges/<int:cid>/jetzt-starten", methods=["POST"])
def challenge_start_now(cid):
    """Startet jetzt, für die angegebene Zahl von Minuten.

    Der Weg für die Schulstunde: Man weiß, dass 45 Minuten zur Verfügung
    stehen, nicht, wann genau es losgeht. Ein Klick setzt beides.
    """
    challenge = db.get_or_404(Challenge, cid)
    dauer, dauer_fehler = gelesene_dauer(request.form.get("duration_minutes"))

    if dauer_fehler or not dauer:
        flash(dauer_fehler or "Bitte eine Dauer in Minuten angeben.", "warning")
        return redirect(safe_redirect_target(url_for('admin.challenge_detail', cid=cid)))

    jetzt = datetime.now()
    challenge.start_time = jetzt
    challenge.end_time = jetzt + timedelta(minutes=dauer)
    # Ein frischer Start hebt eine Pause auf, auch eine aus dem letzten Lauf.
    challenge.paused = False
    challenge.paused_at = None
    challenge.reset_freeze()
    db.session.commit()

    if challenge.active:
        flash(
            f"„{challenge.title}“ läuft – {dauer} Minuten, bis "
            f"{zeitpunkt_text(challenge.end_time, jetzt)}. Die Teams sehen die "
            "neue Zeit innerhalb von etwa 15 Sekunden von selbst.",
            "success"
        )
    else:
        # Die Uhr läuft, aber für einen Wettbewerb, den kein Team erreicht.
        # Das soll niemand erst merken, wenn die Klasse wartet.
        flash(
            f"Die Zeit von „{challenge.title}“ läuft – {dauer} Minuten, bis "
            f"{zeitpunkt_text(challenge.end_time, jetzt)}. Er ist aber nicht der "
            "aktive Wettbewerb: Die Teams sehen ihn erst, wenn er aktiviert ist.",
            "warning"
        )
    return redirect(safe_redirect_target(url_for('admin.challenge_detail', cid=cid)))

# Activating changes which competition everything refers to, so it is a POST
# with a CSRF token rather than a plain link.
@admin_bp.route("/challenge/<int:cid>/activate", methods=["POST"])
def challenge_activate(cid):
    """Schaltet den Wettbewerb für die Teams frei.

    Andere aktive Wettbewerbe bleiben aktiv: Mehrere Lehrkräfte können je
    einen eigenen laufen lassen. Die Teams finden ihren dann über seine
    Adresse, den QR-Code oder die Auswahl auf der Startseite.
    """
    challenge = db.get_or_404(Challenge, cid)
    challenge.active = True
    db.session.commit()
    session[ARBEIT] = challenge.id
    ereignis("Wettbewerb aktiv geschaltet: „%s“ (#%s)", challenge.title, challenge.id)
    andere = len(Challenge.aktive()) - 1
    if andere:
        wie_viele = "ein weiterer Wettbewerb" if andere == 1 else f"{andere} weitere Wettbewerbe"
        flash(f"„{challenge.title}“ ist jetzt aktiv. Gleichzeitig läuft noch {wie_viele}. "
              f"Die Teams kommen über die Adresse mit dem Code {challenge.code} oder die "
              "Auswahl auf der Startseite hinein.", "success")
    else:
        flash(f"„{challenge.title}“ ist jetzt der aktive Wettbewerb. Teams melden sich "
              "ab sofort für ihn an.", "success")
    return redirect(safe_redirect_target(url_for('admin.challenge_detail', cid=cid)))

@admin_bp.route("/challenge/<int:cid>/deactivate", methods=["POST"])
def challenge_deactivate(cid):
    """Nimmt den Wettbewerb von Startseite und Auswahl. Nichts wird gelöscht."""
    challenge = db.get_or_404(Challenge, cid)
    challenge.active = False
    db.session.commit()
    ereignis("Wettbewerb deaktiviert: „%s“ (#%s)", challenge.title, challenge.id)
    flash(f"„{challenge.title}“ ist nicht mehr aktiv. Teams sehen ihn nicht mehr; "
          "alle Daten bleiben.", "success")
    return redirect(safe_redirect_target(url_for('admin.challenge_detail', cid=cid)))

@admin_bp.route("/challenges/<int:cid>/tasks", methods=["GET", "POST"])
def challenge_tasks(cid):
    challenge = db.get_or_404(Challenge, cid)

    if request.method == "POST":
        werte, hinweise, problem = geprüfte_aufgabenwerte(request.form)

        if problem:
            flash(PROBLEM_MELDUNG[problem], "warning")
            return redirect(url_for('admin.challenge_tasks', cid=cid))

        task = Task(challenge_id=cid, position=Task.naechste_position(cid), **werte)
        db.session.add(task)
        # Die Startdatei kommt in den Ordner mit der Nummer der Aufgabe.
        db.session.flush()
        startdatei = startdatei_aus_formular(task)
        db.session.commit()
        ereignis("Aufgabe angelegt: „%s“ (#%s) in Wettbewerb „%s“ (#%s)%s",
                 task.title, task.id, challenge.title, cid,
                 f", mit Startdatei {task.start_file_name}" if startdatei else "")

        for hinweis in hinweise:
            flash(hinweis, "warning")
        return redirect(url_for('admin.challenge_tasks', cid=cid))

    tasks = Task.geordnet(cid).all()
    return render_template(
        "admin/challenge_tasks.html",
        challenge=challenge,
        tasks=tasks,
        task_formats=TASK_FORMATS,
        task_difficulties=TASK_DIFFICULTIES,
        verschoben=request.args.get("verschoben", type=int),
    )

@admin_bp.route("/challenges/<int:cid>/tasks/export")
def tasks_export(cid):
    """Downloads the tasks of this competition as a reusable JSON file."""
    challenge = db.get_or_404(Challenge, cid)
    tasks = Task.geordnet(cid).all()

    if not tasks:
        flash("Dieser Wettbewerb hat noch keine Aufgaben zum Sichern.", "warning")
        return redirect(url_for('admin.challenge_tasks', cid=cid))

    ereignis("Aufgaben gesichert: %s aus Wettbewerb „%s“ (#%s)",
             len(tasks), challenge.title, cid)

    return send_file(
        io.BytesIO(export_bytes(challenge, tasks)),
        mimetype="application/json",
        as_attachment=True,
        download_name=f"Aufgaben_{safe_name(challenge.title)}.json"
    )

@admin_bp.route("/tasks/<int:tid>/export")
def task_export(tid):
    """Downloads a single task, in the same format as a whole set."""
    task = db.get_or_404(Task, tid)

    ereignis("Aufgabe gesichert: „%s“ (#%s)", task.title, task.id)

    return send_file(
        io.BytesIO(export_bytes(task.challenge, [task])),
        mimetype="application/json",
        as_attachment=True,
        download_name=f"Aufgabe_{safe_name(task.title)}.json"
    )

@admin_bp.route("/challenges/<int:cid>/tasks/import", methods=["POST"])
def tasks_import(cid):
    """Adds the tasks from an export file to this competition."""
    challenge = db.get_or_404(Challenge, cid)
    upload = request.files.get("file")

    if not upload or not upload.filename:
        flash("Es wurde keine Datei ausgewählt.", "warning")
        return redirect(url_for('admin.challenge_tasks', cid=cid))

    try:
        tasks, skipped = parse_tasks(upload.read())
    except ImportError_ as error:
        flash(f"Import nicht möglich: {error}", "danger")
        return redirect(url_for('admin.challenge_tasks', cid=cid))

    # Eingelesene Aufgaben kommen hinten an, in der Reihenfolge der Datei.
    position = Task.naechste_position(cid)
    for nummer, values in enumerate(tasks):
        # Hints always start hidden, whatever the source competition did.
        db.session.add(Task(challenge_id=cid, position=position + nummer, **values))
    db.session.commit()

    ereignis("Aufgaben eingelesen: %s in Wettbewerb „%s“ (#%s), %s übersprungen "
             "bzw. angepasst", len(tasks), challenge.title, cid, len(skipped))

    message = f"{len(tasks)} Aufgabe(n) zu „{challenge.title}“ hinzugefügt."
    if skipped:
        message += " Übersprungen bzw. angepasst: " + " · ".join(skipped[:5])
        if len(skipped) > 5:
            message += f" (und {len(skipped) - 5} weitere)"
    flash(message, "warning" if skipped else "success")

    return redirect(url_for('admin.challenge_tasks', cid=cid))

@admin_bp.route("/challenges/<int:cid>/sichern")
def challenge_backup(cid):
    """Lädt den ganzen Wettbewerb als ZIP herunter, mit allen Abgaben.

    Die Namen der Teammitglieder und die Passwörter der Teams kommen nur
    mit, wenn sie ausdrücklich gewählt sind - voreingestellt ist beides
    „ohne“. Mehr dazu in plattform/wettbewerb_sicherung.py.
    """
    challenge = db.get_or_404(Challenge, cid)
    mit_namen = request.args.get("namen") == "mit"
    mit_passwoertern = request.args.get("passwoerter") == "mit"

    datei, zahlen = sicherung_bauen(challenge, mit_namen, mit_passwoertern)

    ereignis("Wettbewerb gesichert: „%s“ (#%s), %s Team(s), %s Aufgabe(n), "
             "%s Abgabe(n), %s, %s", challenge.title, cid, zahlen["teams"],
             zahlen["aufgaben"], zahlen["abgaben"],
             "mit Namen" if mit_namen else "ohne Namen",
             "mit Passwörtern" if mit_passwoertern else "ohne Passwörter")
    if zahlen["fehlend"]:
        stoerung("Beim Sichern von „%s“ (#%s) fehlten %s Datei(en) von Abgaben",
                 challenge.title, cid, zahlen["fehlend"])

    stempel = datetime.now().strftime("%Y-%m-%d")
    return send_file(
        datei,
        mimetype="application/zip",
        as_attachment=True,
        download_name=f"Wettbewerb_{safe_name(challenge.title)}_{stempel}.zip"
    )

@admin_bp.route("/challenges/einlesen", methods=["POST"])
def challenge_restore():
    """Legt aus einer Sicherung einen neuen, inaktiven Wettbewerb an."""
    # Die höhere Grenze für die Datei setzt app.grenze_fuer_sicherung.
    upload = request.files.get("file")

    if not upload or not upload.filename:
        flash("Es wurde keine Datei ausgewählt.", "warning")
        return redirect(url_for('admin.challenge_new'))

    try:
        challenge, zahlen, hinweise = sicherung_einlesen(
            upload.stream, current_app.config["UPLOAD_FOLDER"])
    except SicherungFehler as fehler:
        flash(f"Einlesen nicht möglich: {fehler}", "danger")
        return redirect(url_for('admin.challenge_new'))

    besitzer_eintragen(challenge)
    db.session.commit()

    ereignis("Wettbewerb eingelesen: „%s“ (#%s), %s Team(s), %s Aufgabe(n), "
             "%s Abgabe(n)", challenge.title, challenge.id, zahlen["teams"],
             zahlen["aufgaben"], zahlen["abgaben"])

    meldung = (f"„{challenge.title}“ eingelesen: {zahlen['teams']} Team(s), "
               f"{zahlen['aufgaben']} Aufgabe(n), {zahlen['abgaben']} Abgabe(n). "
               "Der Wettbewerb ist nicht aktiv – soll er weiterlaufen, aktiviere ihn.")
    ohne_passwort = zahlen["teams"] - zahlen["mit_passwort"]
    # Neue Passwörter gibt es auf der Teamseite, und die zeigt nur den
    # aktiven Wettbewerb - deshalb steht die Reihenfolge mit in der Meldung.
    if zahlen["teams"] and ohne_passwort:
        wer = ("Die Teams haben" if not zahlen["mit_passwort"]
               else f"{ohne_passwort} Team(s) haben")
        meldung += (f" {wer} kein Passwort; neue gibt es nach dem Aktivieren "
                    "unter Teams.")
    if zahlen["ohne_datei"]:
        meldung += f" Bei {zahlen['ohne_datei']} Abgabe(n) fehlte die Datei."
    if hinweise:
        meldung += " Angepasst: " + " · ".join(hinweise[:5])
    flash(meldung, "warning" if hinweise or zahlen["ohne_datei"] else "success")

    return redirect(url_for('admin.challenge_detail', cid=challenge.id))

@admin_bp.route("/challenges/<int:cid>/pause", methods=["POST"])
def challenge_pause(cid):
    """Hält den Wettbewerb an - und mit ihm die Uhr.

    Der Zeitpunkt ist das Entscheidende: Von ihm aus rechnet der Wettbewerb,
    solange die Pause läuft, und um ihn herum rückt beim Fortsetzen die
    Endzeit nach hinten.
    """
    challenge = db.get_or_404(Challenge, cid)
    # Schon pausiert - ein Doppelklick oder ein zweiter offener Tab. Der
    # Zeitpunkt bleibt, wie er ist: Neu gesetzt, rückte die Endzeit beim
    # Fortsetzen um weniger nach hinten, als die Uhr stand.
    if challenge.paused and challenge.paused_at:
        return redirect(safe_redirect_target(url_for('admin.challenge_detail', cid=cid)))
    challenge.paused = True
    challenge.paused_at = datetime.now()
    db.session.commit()
    flash(
        f"„{challenge.title}“ ist pausiert – Abgaben sind vorübergehend gesperrt. "
        "Die Restzeit steht still.",
        "warning"
    )
    return redirect(safe_redirect_target(url_for('admin.challenge_detail', cid=cid)))

@admin_bp.route("/challenges/<int:cid>/resume", methods=["POST"])
def challenge_resume(cid):
    """Lässt weiterlaufen und schiebt die Endzeit um die Dauer der Pause."""
    challenge = db.get_or_404(Challenge, cid)
    pause_sekunden = challenge.paused_seconds

    # Wurde erst nach dem Einfrieren pausiert, bleibt der Zeitpunkt, wo er
    # war. Rückte er mit der Endzeit nach hinten, tauchten Abgaben kurz vor
    # der Pause wieder am Beamer auf.
    if challenge.paused_at:
        challenge.pin_freeze(challenge.paused_at)

    if challenge.end_time and pause_sekunden:
        challenge.end_time += timedelta(seconds=pause_sekunden)

    challenge.paused = False
    challenge.paused_at = None
    db.session.commit()

    meldung = f"„{challenge.title}“ läuft weiter – Abgaben sind wieder möglich."
    if challenge.end_time and pause_sekunden >= 60:
        # Unter einer Minute bleibt es unerwähnt: Verschoben wird sekundengenau,
        # aber die angezeigte Endzeit kennt nur Minuten. „1 Minute“ zu melden,
        # wo sich in der Anzeige nichts tut, verwirrt mehr, als es erklärt.
        minuten = round(pause_sekunden / 60)
        meldung += (f" Die Endzeit ist um {minuten} Minute(n) nach hinten gerückt, "
                    f"auf {zeitpunkt_text(challenge.end_time, datetime.now())}.")
    flash(meldung, "success")
    return redirect(safe_redirect_target(url_for('admin.challenge_detail', cid=cid)))

@admin_bp.route("/challenges/<int:cid>/finish", methods=["POST"])
def challenge_finish(cid):
    """Ends the competition now: no more submissions, ready for the ceremony."""
    challenge = db.get_or_404(Challenge, cid)
    # The end time is what makes a competition finished, so setting it to now
    # is the whole action - nothing is deleted.
    #
    # Eine laufende Pause endet hier mit: Ihr Zeitpunkt würde sonst die
    # Rechnung bestimmen und den Wettbewerb trotz gesetzter Endzeit
    # weiterlaufen lassen. Beendet sticht pausiert.
    challenge.freeze_on_finish(challenge.reference_time)
    challenge.end_time = datetime.now()
    challenge.paused = False
    challenge.paused_at = None
    db.session.commit()
    flash(
        f"„{challenge.title}“ ist beendet. Abgaben sind gesperrt – "
        "Rangliste, Siegerehrung und Urkunden können jetzt gezeigt werden.",
        "success"
    )
    return redirect(safe_redirect_target(url_for('admin.challenge_detail', cid=cid)))

@admin_bp.route("/challenges/<int:cid>/durchsage", methods=["POST"])
def challenge_announce(cid):
    """Schickt eine Durchsage an alle Teams - und ersetzt damit die alte.

    Die Teamseiten holen sie über die Standabfrage, die Rangliste beim
    nächsten Neuladen. Ins Protokoll kommt nur, dass es eine gab, nicht der
    Text: Der kann Namen enthalten, und die Datei lebt länger als der Tag.
    """
    challenge = db.get_or_404(Challenge, cid)
    ziel = safe_redirect_target(url_for('admin.challenge_detail', cid=cid))
    if not challenge.announcements_enabled:
        flash("Durchsagen sind für diesen Wettbewerb ausgeschaltet – "
              "einschalten lassen sie sich unter „Name & Zeiten“.", "warning")
        return redirect(ziel)

    text = " ".join(request.form.get("text", "").split())
    if not text:
        flash("Die Durchsage ist leer.", "warning")
        return redirect(ziel)

    challenge.announcement_text = text[:MAX_DURCHSAGE]
    challenge.announcement_at = datetime.now()
    db.session.commit()
    ereignis("Durchsage gesendet in „%s“ (#%s)", challenge.title, challenge.id)

    meldung = "Die Durchsage ist unterwegs – die Teams sehen sie innerhalb von etwa 15 Sekunden."
    if len(text) > MAX_DURCHSAGE:
        meldung += f" Sie war zu lang und wurde auf {MAX_DURCHSAGE} Zeichen gekürzt."
    flash(meldung, "success")
    return redirect(ziel)

@admin_bp.route("/challenges/<int:cid>/durchsage/entfernen", methods=["POST"])
def challenge_announce_clear(cid):
    challenge = db.get_or_404(Challenge, cid)
    if challenge.announcement_text:
        challenge.clear_announcement()
        db.session.commit()
        ereignis("Durchsage entfernt in „%s“ (#%s)", challenge.title, challenge.id)
    flash("Die Durchsage ist entfernt.", "success")
    return redirect(safe_redirect_target(url_for('admin.challenge_detail', cid=cid)))

@admin_bp.route("/challenges/<int:cid>/reopen", methods=["POST"])
def challenge_reopen(cid):
    """Undoes "beenden", e.g. when a team still needs to hand something in."""
    challenge = db.get_or_404(Challenge, cid)
    challenge.end_time = None
    challenge.paused = False
    challenge.paused_at = None
    challenge.reset_freeze()
    db.session.commit()
    flash(
        f"„{challenge.title}“ ist wieder geöffnet. Es gibt jetzt keine Endzeit – "
        "die lässt sich unter „Zeiten“ wieder setzen.",
        "success"
    )
    return redirect(safe_redirect_target(url_for('admin.challenge_detail', cid=cid)))

@admin_bp.route("/challenges/<int:cid>/aufraeumen", methods=["POST"])
def challenge_cleanup(cid):
    """Löscht Teams und Abgaben eines beendeten Wettbewerbs.

    Nur beendet: Mitten im Wettbewerb wäre das ein Unfall, keine
    Datensparsamkeit. Wettbewerb, Einstellungen und Aufgaben bleiben.
    """
    challenge = db.get_or_404(Challenge, cid)
    ziel = url_for('admin.challenge_detail', cid=cid)
    if challenge.status() != "finished":
        flash("Aufräumen geht erst, wenn der Wettbewerb beendet ist.", "warning")
        return redirect(ziel)

    teams, abgaben = wettbewerb_aufraeumen(challenge)
    ereignis("Wettbewerb aufgeräumt: „%s“ (#%s), %s Team(s) und %s Abgabe(n) gelöscht",
             challenge.title, cid, teams, abgaben)
    flash(f"Aufgeräumt: {teams} Team(s) und {abgaben} Abgabe(n) sind gelöscht. "
          "Wettbewerb, Einstellungen und Aufgaben sind geblieben.", "success")
    return redirect(ziel)

@admin_bp.route("/challenges/<int:cid>/delete", methods=["POST"])
def challenge_delete(cid):
    challenge = db.get_or_404(Challenge, cid)
    # Mit Zentrale darf nur der Besitzer löschen, nicht wer mitbetreut.
    if not ist_besitzer(challenge):
        abort(403)
    # Name und Zahl der Teams vor dem Löschen merken: Danach sind sie weg, und
    # gerade sie sagen im Nachhinein, was da verschwunden ist.
    titel, teams, aufgaben = challenge.title, len(challenge.teams), len(challenge.tasks)
    war_aktiv = challenge.active
    db.session.delete(challenge)
    db.session.commit()
    ereignis("Wettbewerb gelöscht: „%s“ (#%s), mit %s Team(s) und %s Aufgabe(n)",
             titel, cid, teams, aufgaben)
    # Welcher an seine Stelle tritt, sucht die Lehrkraft aus - die
    # Steuerzentrale zeigt dafür die übrigen mit „Aktivieren“.
    if war_aktiv and not Challenge.aktive() and Challenge.query.first():
        flash(f"„{titel}“ ist gelöscht. Jetzt ist kein Wettbewerb aktiv – wähle unten, "
              "welcher gelten soll.", "warning")
    else:
        flash(f"„{titel}“ ist gelöscht.", "success")
    return redirect(url_for('admin.dashboard'))

# ------------------------------------------------------------- Einstellungen
# Was je Wettbewerb gilt: Rangliste, Urkunden und der Zugang zum Bewerten.
# Steht im Wettbewerb nichts, gilt der Wert aus den Einstellungen.

@admin_bp.route("/challenges/<int:cid>/einstellungen", methods=["GET", "POST"])
def challenge_settings(cid):
    challenge = db.get_or_404(Challenge, cid)

    if request.method == "POST":
        challenge.signature_name = " ".join(
            request.form.get("signature_name", "").split())[:MAX_SEITENNAME]
        font = request.form.get("signature_font", "")
        challenge.signature_font = font if font in SIGNATURE_FONTS else DEFAULT_SIGNATURE_FONT
        ausrichtung = request.form.get("certificate_orientation", "")
        challenge.certificate_orientation = (
            ausrichtung if ausrichtung in CERTIFICATE_ORIENTATIONS else DEFAULT_ORIENTATION)
        challenge.member_names_enabled = bool(request.form.get("member_names_enabled"))
        challenge.scoreboard_task_titles = bool(request.form.get("scoreboard_task_titles"))

        # Leer heißt: Das Passwort bleibt, wie es ist - wie in den
        # Einstellungen. Abschalten geht über einen eigenen Knopf.
        neues_passwort = request.form.get("review_password", "")
        passwort_fehler = None
        if neues_passwort.strip():
            passwort_fehler = bewertungspasswort_fehler(neues_passwort)
            if not passwort_fehler:
                challenge.set_review_password(neues_passwort)
        db.session.commit()

        ereignis("Einstellungen von Wettbewerb „%s“ (#%s) geändert", challenge.title, challenge.id)
        if neues_passwort.strip() and not passwort_fehler:
            ereignis("Passwort für die Bewertung von Wettbewerb „%s“ (#%s) gesetzt",
                     challenge.title, challenge.id)
        if passwort_fehler:
            flash("Gespeichert, das Passwort für die Bewertung aber nicht: "
                  f"{passwort_fehler}", "warning")
        else:
            flash("Gespeichert.", "success")
        return redirect(url_for('admin.challenge_settings', cid=cid))

    return render_template(
        "admin/challenge_settings.html",
        challenge=challenge,
        werte={feld: challenge.einstellung(feld) for feld in (
            "signature_name", "signature_font", "certificate_orientation",
            "member_names_enabled", "scoreboard_task_titles")},
        signature_fonts=SIGNATURE_FONTS,
        certificate_orientations=CERTIFICATE_ORIENTATIONS,
        gemeinsamer_zugang=challenge.review_password_hash is None and Settings.get().review_access,
    )


@admin_bp.route("/challenges/<int:cid>/bewertungszugang-abschalten", methods=["POST"])
def challenge_review_off(cid):
    """Für diesen Wettbewerb gibt es dann keinen Zugang zum Bewerten mehr.

    Das gilt auch für das gemeinsame Passwort aus den Einstellungen.
    """
    challenge = db.get_or_404(Challenge, cid)
    challenge.set_review_password(None)
    db.session.commit()
    ereignis("Bewertungszugang von Wettbewerb „%s“ (#%s) abgeschaltet",
             challenge.title, challenge.id)
    flash("Für diesen Wettbewerb gibt es keinen Zugang zum Bewerten mehr.", "success")
    return redirect(url_for('admin.challenge_settings', cid=cid) + "#bewertungszugang")


# ------------------------------------------------------------------ Teilen
# Nur mit Schulapp-Zentrale: Der Besitzer nimmt andere Lehrkräfte dazu,
# nimmt sie wieder heraus oder gibt den Wettbewerb ganz ab.

def _lehrkraft_aus_formular():
    konto = (request.form.get("konto") or "").strip()
    lehrkraft = db.session.get(Lehrkraft, konto) if konto else None
    if lehrkraft is None:
        abort(404)
    return lehrkraft


@admin_bp.route("/challenges/<int:cid>/teilen", methods=["POST"])
def challenge_share(cid):
    challenge = db.get_or_404(Challenge, cid)
    if not ist_besitzer(challenge):
        abort(403)
    lehrkraft = _lehrkraft_aus_formular()
    if not Beteiligung.query.filter_by(challenge_id=cid, konto=lehrkraft.konto).first():
        db.session.add(Beteiligung(challenge_id=cid, konto=lehrkraft.konto, besitzer=False))
        db.session.commit()
        ereignis("Wettbewerb „%s“ (#%s) geteilt mit %s", challenge.title, cid, lehrkraft.name)
    flash(f"{lehrkraft.name} betreut „{challenge.title}“ jetzt mit.", "success")
    return redirect(url_for('admin.challenge_detail', cid=cid) + "#lehrkraefte")


@admin_bp.route("/challenges/<int:cid>/teilen-beenden", methods=["POST"])
def challenge_unshare(cid):
    challenge = db.get_or_404(Challenge, cid)
    if not ist_besitzer(challenge):
        abort(403)
    lehrkraft = _lehrkraft_aus_formular()
    eintrag = Beteiligung.query.filter_by(challenge_id=cid, konto=lehrkraft.konto).first()
    if eintrag and not eintrag.besitzer:
        db.session.delete(eintrag)
        db.session.commit()
        ereignis("Wettbewerb „%s“ (#%s) nicht mehr geteilt mit %s", challenge.title, cid,
                 lehrkraft.name)
    flash(f"{lehrkraft.name} betreut „{challenge.title}“ nicht mehr mit.", "success")
    return redirect(url_for('admin.challenge_detail', cid=cid) + "#lehrkraefte")


@admin_bp.route("/challenges/<int:cid>/uebergeben", methods=["POST"])
def challenge_transfer(cid):
    """Gibt den Wettbewerb an eine andere Lehrkraft ab; man selbst betreut ihn weiter mit."""
    challenge = db.get_or_404(Challenge, cid)
    if not ist_besitzer(challenge):
        abort(403)
    lehrkraft = _lehrkraft_aus_formular()
    for eintrag in challenge.beteiligungen:
        eintrag.besitzer = False
    neu = Beteiligung.query.filter_by(challenge_id=cid, konto=lehrkraft.konto).first()
    if neu is None:
        neu = Beteiligung(challenge_id=cid, konto=lehrkraft.konto)
        db.session.add(neu)
    neu.besitzer = True
    db.session.commit()
    ereignis("Wettbewerb „%s“ (#%s) übergeben an %s", challenge.title, cid, lehrkraft.name)
    flash(f"„{challenge.title}“ gehört jetzt {lehrkraft.name}.", "success")
    return redirect(url_for('admin.challenge_detail', cid=cid) + "#lehrkraefte")


@admin_bp.route("/tasks/<int:tid>/delete", methods=["POST"])
def task_delete(tid):
    task = db.get_or_404(Task, tid)
    cid = task.challenge_id
    titel, abgaben = task.title, len(task.submissions)
    db.session.delete(task)
    db.session.commit()
    ereignis("Aufgabe gelöscht: „%s“ (#%s) aus Wettbewerb #%s, mit %s Abgabe(n)",
             titel, tid, cid, abgaben)
    # Redirect back to tasks list
    return redirect(url_for('admin.challenge_tasks', cid=cid))

@admin_bp.route("/tasks/<int:tid>/edit", methods=["GET", "POST"])
def task_edit(tid):
    task = db.get_or_404(Task, tid)
    cid = task.challenge_id
    
    if request.method == "POST":
        werte, hinweise, problem = geprüfte_aufgabenwerte(request.form)

        if problem:
            flash(PROBLEM_MELDUNG[problem], "warning")
            return redirect(url_for('admin.task_edit', tid=tid))

        for feld, wert in werte.items():
            setattr(task, feld, wert)
        startdatei = startdatei_aus_formular(task)
        db.session.commit()
        ereignis("Aufgabe bearbeitet: „%s“ (#%s)%s", task.title, task.id,
                 {"neu": f", neue Startdatei {task.start_file_name}",
                  "entfernt": ", Startdatei entfernt"}.get(startdatei, ""))

        for hinweis in hinweise:
            flash(hinweis, "warning")
        return redirect(url_for('admin.challenge_tasks', cid=cid))

    return render_template(
        "admin/task_edit.html",
        task=task,
        task_formats=TASK_FORMATS,
        task_difficulties=TASK_DIFFICULTIES,
    )

@admin_bp.route("/tasks/<int:tid>/startdatei")
def task_start_file(tid):
    """Die Startdatei einer Aufgabe, zum Nachsehen für die Lehrkraft."""
    task = db.get_or_404(Task, tid)
    pfad = task.start_file_path
    if not pfad or not os.path.isfile(pfad):
        flash(f"Zu „{task.title}“ liegt keine Startdatei auf dem Server.", "warning")
        return redirect(url_for('admin.task_edit', tid=tid))
    return send_file(pfad, as_attachment=True, download_name=task.start_file_name)

@admin_bp.route("/tasks/<int:tid>/toggle_hint", methods=["POST"])
def task_toggle_hint(tid):
    task = db.get_or_404(Task, tid)
    task.hint_visible = not task.hint_visible
    db.session.commit()
    # Ein freigeschalteter Tipp ändert, was die Teams auf ihrer Seite sehen -
    # deshalb steht er im Protokoll. Danach ist im Nachhinein zu sehen, wann
    # die Hilfe kam; das ist die Frage, wenn ein Team am Ende sagt, es habe
    # den Tipp nie gesehen.
    ereignis("Tipp %s: Aufgabe „%s“ (#%s)",
             "freigeschaltet" if task.hint_visible else "verborgen",
             task.title, task.id)
    return redirect(url_for('admin.challenge_tasks', cid=task.challenge_id))

@admin_bp.route("/tasks/<int:tid>/move", methods=["POST"])
def task_move(tid):
    """Rückt eine Aufgabe um einen Platz nach oben oder unten.

    Danach bekommen alle Aufgaben des Wettbewerbs frische Positionen 1, 2, 3 …
    So gibt es keine Lücken und keine gleichen Werte, auch nicht bei
    Aufgaben, die noch aus der Zeit vor der Reihenfolge stammen.

    Kein Eintrag im Protokoll (Tobias): Die Reihenfolge legt nichts an und
    nimmt nichts weg.
    """
    task = db.get_or_404(Task, tid)
    cid = task.challenge_id
    aufgaben = Task.geordnet(cid).all()

    platz = aufgaben.index(task)
    ziel = platz - 1 if request.form.get("richtung") == "hoch" else platz + 1
    if 0 <= ziel < len(aufgaben):
        aufgaben[platz], aufgaben[ziel] = aufgaben[ziel], aufgaben[platz]
        for position, aufgabe in enumerate(aufgaben, start=1):
            aufgabe.position = position
        db.session.commit()

    # Die Liste hebt die verschobene Aufgabe kurz hervor.
    return redirect(url_for('admin.challenge_tasks', cid=cid, verschoben=tid))

# Wie viel von einer Abgabe im Anzeigefeld steht. Mehr liest niemand am
# Bildschirm, und die Seite soll auch bei einer versehentlich riesigen Datei
# schnell bleiben.
MAX_CODE_ZEICHEN = 200_000


def gelesene_punkte(wert, maximum):
    """Die eingetippte Punktzahl, als (Punkte, Fehlermeldung).

    Über das Formular kommt hier immer eine Zahl an - das Feld ist ein
    Zahlenfeld. Ein von Hand abgeschicktes Formular beendete die Bewertung
    vorher aber mit einem Serverfehler, und dieselbe Prüfung gibt es für
    Aufgaben längst (clean_task_values). Zu große und negative Werte werden
    wie bisher auf den erlaubten Bereich gebracht.
    """
    try:
        punkte = int(str(wert).strip())
    except (TypeError, ValueError):
        return None, "Die Punktzahl muss eine Zahl sein - nichts gespeichert."

    return max(0, min(punkte, maximum or 0)), None


def dateigroesse(pfad):
    """Die Größe einer Abgabe als lesbarer Text, oder None, wenn sie fehlt."""
    try:
        return groesse_text(os.path.getsize(pfad))
    except OSError:
        return None


def code_der_abgabe(submission):
    """Der Inhalt einer Abgabe zum Anzeigen, als (Text, Hinweis).

    Gelesen wird erst hier, also wenn jemand den Code wirklich sehen will.
    Vorher las die Bewertungsseite jede Abgabe des Wettbewerbs beim Öffnen
    komplett ein und schrieb sie ins HTML - zehn Scratch-Projekte von je 2 MB
    ergaben so eine Seite von 35 MB, in der nichts Lesbares stand.
    """
    endung = os.path.splitext(submission.filename)[1].lower()
    pfad = submission.pfad
    if endung not in TEXT_FORMATS:
        bezeichnung = TASK_FORMATS.get(endung)
        was = f"Eine {bezeichnung}-Datei" if bezeichnung else "Diese Art von Datei"
        return "", f"{was} lässt sich nicht als Text anzeigen - zum Ansehen herunterladen."

    if not os.path.exists(pfad):
        return "", "Die Datei liegt nicht mehr an ihrem Platz."

    try:
        with open(pfad, "r", encoding="utf-8", errors="replace") as datei:
            text = datei.read(MAX_CODE_ZEICHEN + 1)
    except OSError as fehler:
        return "", f"Die Datei konnte nicht gelesen werden: {fehler}"

    if len(text) > MAX_CODE_ZEICHEN:
        return text[:MAX_CODE_ZEICHEN], ("Nur der Anfang wird angezeigt - die "
                                         "ganze Datei steckt im Download.")

    return text, ""


@admin_bp.route("/submissions/<int:submission_id>/code")
def submission_code(submission_id):
    """Der Inhalt einer Abgabe, nachgeladen beim Aufklappen.

    Als JSON und nicht als Seite: So kann der Browser den Inhalt einer
    fremden Datei unter keinen Umständen als HTML auffassen.
    """
    submission = bewertbare_abgabe_or_404(submission_id)
    text, hinweis = code_der_abgabe(submission)

    antwort = jsonify({"code": text, "hinweis": hinweis})
    # Der Browser soll den Inhalt auch dann nicht als HTML auffassen, wenn er
    # zu raten versucht, was er da bekommt.
    antwort.headers["X-Content-Type-Options"] = "nosniff"
    return antwort


@admin_bp.route("/submissions/<int:submission_id>/skripte")
def submission_skripte(submission_id):
    """Die Skripte einer Scratch- oder Snap!-Abgabe, nachgeladen beim Aufklappen.

    Dieselben Skripte sieht ein Team auf seiner Seite, siehe
    challenge.abgabe_skripte(); gelesen werden sie in plattform/skripte.py.
    """
    submission = bewertbare_abgabe_or_404(submission_id)
    return skripte_antwort(submission)


def zurueck_zur_abgabe(submission):
    """Zurück auf die Bewertungsseite, an die Zeile der Abgabe.

    Bisher ging es nach jedem Speichern an den Anfang der Seite, und wer
    eine Aufgabe nach der anderen bewertete, musste die Stelle neu suchen.
    Gibt es etwas zu melden, bleibt es beim Anfang: Dort steht die Meldung.
    """
    if submission is None:
        return redirect(url_for('admin.submissions'))
    return redirect(url_for('admin.submissions', _anchor=f"abgabe-{submission.id}"))


@admin_bp.route("/submissions", methods=["GET", "POST"])
def submissions():
    if request.method == "POST":
        submission = bewertbare_abgabe(request.form.get("submission_id"))

        # Das Formular nennt die Fassung, die beim Laden der Seite zu sehen
        # war. Hat das Team inzwischen korrigiert, gälten die Punkte sonst für
        # eine Datei, die niemand angesehen hat - und die Abgabe stünde als
        # bewertet da, obwohl sie gerade wieder offen geworden ist. Fehlt das
        # Feld, kommt das Formular von einer Seite aus der Zeit davor.
        gesehen = request.form.get("fassung")
        if submission and gesehen is not None and gesehen != submission.fassung:
            flash(f"Team „{submission.team.name}“ hat zu „{submission.task.title}“ "
                  "inzwischen eine neue Fassung abgegeben - nichts gespeichert. "
                  "Bitte die neue Fassung ansehen und dann bewerten.", "warning")
            return redirect(url_for('admin.submissions'))

        if "soft_reset" in request.form:
            if submission:
                submission.points = None
                submission.feedback = None
                db.session.commit()
        else:
            points = request.form.get("points")
            feedback = request.form.get("feedback", "")
            if submission and points: # Check if points is not empty string
                punkte, fehler = gelesene_punkte(points, submission.task.max_points)
                if fehler:
                    flash(fehler, "warning")
                    return redirect(url_for('admin.submissions'))
                submission.points = punkte
                submission.feedback = feedback
                db.session.commit()
        return zurueck_zur_abgabe(submission)

    # Only the submissions of the current competition - older events stay in the
    # database but must not clutter the review list.
    challenge = arbeitswettbewerb()
    if not challenge:
        return render_template("admin/review.html", gruppen=[], challenge=None,
                               nur_bewertung=not admin_angemeldet())

    raw_submissions = Submission.query.join(Team).join(Task).filter(
        Task.challenge_id == challenge.id
    ).order_by(
        Submission.points.isnot(None),
        Team.name
    ).all()

    # Die Abgaben stehen nach Aufgaben gruppiert, in der Reihenfolge, die
    # auch Teamseite und Rangliste zeigen. Innerhalb einer Aufgabe zuerst
    # die offenen, dann nach Teamname. Aufgaben ohne Abgabe fallen weg.
    gruppe_der_aufgabe = {
        task.id: {"nummer": nummer, "titel": task.title,
                  "beschreibung": task.description, "abgaben": []}
        for nummer, task in enumerate(Task.geordnet(challenge.id), start=1)
    }

    for s in raw_submissions:
        # Der Inhalt wird hier nicht mehr gelesen; das erledigt
        # submission_code() beim Aufklappen. Angezeigt wird nur, was die
        # Entscheidung trägt: ob sich die Datei überhaupt als Text lesen
        # lässt und wie groß sie ist.
        endung = os.path.splitext(s.filename)[1].lower()
        gruppe = gruppe_der_aufgabe[s.task_id]
        gruppe["abgaben"].append({
            "id": s.id,
            "team_name": s.team.name,
            "max_points": s.task.max_points,
            "points": s.points,
            "feedback": s.feedback,
            "resubmit_allowed": s.resubmit_allowed,
            "corrected": s.corrected,
            "fassung": s.fassung,
            "abgegeben": s.timestamp,
            "endung": endung,
            "als_text_lesbar": endung in TEXT_FORMATS,
            "als_bloecke": als_bloecke(s.filename),
            "groesse": dateigroesse(s.pfad),
        })

    gruppen = [gruppe for gruppe in gruppe_der_aufgabe.values() if gruppe["abgaben"]]
    for gruppe in gruppen:
        gruppe["offen"] = sum(1 for abgabe in gruppe["abgaben"] if abgabe["points"] is None)
    hat_bloecke = any(abgabe["als_bloecke"] for gruppe in gruppen for abgabe in gruppe["abgaben"])
    # Mit dem Bewertungszugang fehlen die Knöpfe zum Löschen und Freigeben
    # und der Weg zur Steuerzentrale; restrict_admin() hält die Adressen zu.
    return render_template("admin/review.html", gruppen=gruppen, challenge=challenge,
                           hat_bloecke=hat_bloecke,
                           nur_bewertung=not admin_angemeldet())

@admin_bp.route("/submissions/<int:submission_id>/allow_resubmit", methods=["POST"])
def submission_allow_resubmit(submission_id):
    submission = db.get_or_404(Submission, submission_id)
    submission.resubmit_allowed = not submission.resubmit_allowed
    db.session.commit()

    if submission.resubmit_allowed:
        flash(
            f"Team „{submission.team.name}“ kann die Aufgabe „{submission.task.title}“ "
            "jetzt noch einmal abgeben.",
            "success"
        )
    else:
        flash(
            f"Erneutes Abgeben für Team „{submission.team.name}“ wurde wieder gesperrt.",
            "warning"
        )

    return redirect(url_for('admin.submissions'))

def nummer_der_aufgabe(task):
    """Die Nummer, unter der die Aufgabe in der Rangliste steht (A1, A2 …),
    nicht die der Datenbank - die zählt über alle Wettbewerbe weiter."""
    return [t.id for t in Task.geordnet(task.challenge_id)].index(task.id) + 1


@admin_bp.route("/reset/<int:submission_id>", methods=["POST"])
def submission_reset(submission_id):
    submission = db.get_or_404(Submission, submission_id)
    team, aufgabe = submission.team.name, submission.task.title
    # Zurück zur Aufgabe, nicht an den Anfang der Seite - die Abgabe gibt es
    # ja nicht mehr. War es die letzte der Aufgabe, bleibt es beim Anfang.
    nummer = nummer_der_aufgabe(submission.task)
    db.session.delete(submission)
    db.session.commit()
    ereignis("Abgabe zurückgesetzt: Team „%s“, Aufgabe „%s“", team, aufgabe)
    return redirect(url_for('admin.submissions', _anchor=f"aufgabe-{nummer}"))

@admin_bp.route("/download/<int:submission_id>")
def download_submission(submission_id):
    submission = bewertbare_abgabe_or_404(submission_id)
    
    filepath = submission.pfad
    directory = os.path.dirname(filepath)
    original_filename = os.path.basename(filepath)

    # Fehlt die Datei - eine eingelesene Sicherung ohne sie, ein verlorenes
    # uploads/ -, sagt das die Bewertungsseite. Die 404-Seite spräche von
    # einem Tippfehler in der Adresse.
    if not os.path.isfile(filepath):
        flash(f"Die Datei der Abgabe von Team „{submission.team.name}“ zu "
              f"„{submission.task.title}“ liegt nicht mehr auf dem Server.", "warning")
        return redirect(url_for('admin.submissions'))

    team_clean = safe_name(submission.team.name)
    # Die Endung aus dem abgelegten Namen, etwa ".sb3" oder ".pde". Fehlt
    # sie - bis v1.22 wurde aus „Кот.sb3“ ein „sb3“ ohne Punkt -, die der
    # Aufgabe: Ohne Endung lässt sich die Datei nicht per Doppelklick öffnen.
    ext = os.path.splitext(original_filename)[1] or submission.task.allowed_extension
    download_name = f"{team_clean}_A{nummer_der_aufgabe(submission.task)}{ext}"
    
    return send_from_directory(
        directory,
        original_filename,
        as_attachment=True,
        download_name=download_name
    )

@admin_bp.route("/teams")
def teams():
    # Teams belong to the competition they registered for, so only the current
    # one is listed here.
    challenge = arbeitswettbewerb()
    teams = (Team.query.filter_by(challenge_id=challenge.id).order_by(Team.name).all()
             if challenge else [])

    # Wie viele Teams auf die Kontrolle ihrer Namen warten - das ist die
    # Arbeit, die auf dieser Seite liegen bleibt.
    offen = sum(1 for team in teams if team.member_list and not team.members_approved)

    return render_template(
        "admin/teams.html",
        teams=teams,
        challenge=challenge,
        member_names_enabled=einstellung(challenge, "member_names_enabled"),
        offene_namen=offen,
        max_members=MAX_MEMBERS
    )

@admin_bp.route("/team/<int:team_id>/namen", methods=["POST"])
def team_members(team_id):
    """Die Kontrolle der Namen: ändern, freigeben, Freigabe zurücknehmen.

    Der Admin darf die Namen dabei auch berichtigen - ein Tippfehler im
    eigenen Namen soll nicht bedeuten, dass das Team noch einmal antreten
    muss. Das Speichern allein gibt aber nichts frei; dafür gibt es den
    eigenen Knopf.
    """
    team = db.get_or_404(Team, team_id)

    namen = parse_member_names(request.form.get("member_names"))[:MAX_MEMBERS]

    # Dieselbe Grenze wie für die Teams: Was nicht auf die Urkunde passt, wird
    # auch hier nicht gespeichert.
    if len(names_line(namen)) > MAX_MEMBER_TEXT_LENGTH:
        flash(
            f"So viele Zeichen passen nicht auf eine Urkunde - bei Team "
            f"„{team.name}“ wurde nichts geändert.",
            "warning"
        )
        return redirect(url_for('admin.teams'))

    team.member_names = format_member_names(namen)

    if "freigeben" in request.form:
        if namen:
            team.members_approved = True
            flash(
                f"Die Namen von Team „{team.name}“ stehen jetzt auf der Urkunde: "
                f"{names_line(namen)}.",
                "success"
            )
        else:
            # Nichts freizugeben - und ein gesetztes Häkchen ohne Namen würde
            # später nur verwirren.
            team.members_approved = False
            flash(f"Team „{team.name}“ hat keine Namen eingetragen.", "warning")
    elif "sperren" in request.form:
        team.members_approved = False
        flash(
            f"Die Namen von Team „{team.name}“ stehen nicht mehr auf der Urkunde.",
            "warning"
        )
    else:
        # Geändert heißt wieder ungeprüft - dieselbe Regel wie beim Team.
        team.members_approved = False
        flash(f"Namen von Team „{team.name}“ gespeichert, noch nicht freigegeben.", "success")

    db.session.commit()
    return redirect(url_for('admin.teams'))

@admin_bp.route("/team/<int:team_id>/reset_password", methods=["POST"])
def team_reset_password(team_id):
    team = db.get_or_404(Team, team_id)
    new_password = request.form.get("new_password", "").strip()

    if not new_password:
        flash(f"Kein Passwort eingegeben – das Passwort von Team „{team.name}“ wurde nicht geändert.", "warning")
    elif len(new_password) < MIN_TEAMPASSWORT:
        flash(f"Das Passwort braucht mindestens {MIN_TEAMPASSWORT} Zeichen – das Passwort "
              f"von Team „{team.name}“ wurde nicht geändert.", "warning")
    else:
        team.set_password(new_password)
        db.session.commit()
        # The password is deliberately not echoed back: the admin screen may be
        # projected during an event, and whoever typed it already knows it.
        # Das Passwort selbst gehört nicht ins Protokoll - die Datei liegt
        # offen im Installationsverzeichnis.
        ereignis("Passwort von Team „%s“ (#%s) zurückgesetzt", team.name, team.id)
        flash(f"Neues Passwort für Team „{team.name}“ gespeichert.", "success")

    return redirect(url_for('admin.teams'))

@admin_bp.route("/team/delete/<int:team_id>", methods=["POST"])
def team_delete(team_id):
    team = db.get_or_404(Team, team_id)
    # Alles vor dem Löschen merken: Danach gibt das Objekt nichts mehr her.
    name, cid, abgaben = team.name, team.challenge_id, len(team.submissions)
    db.session.delete(team)
    db.session.commit()
    ereignis("Team gelöscht: „%s“ (#%s) aus Wettbewerb #%s, mit %s Abgabe(n)",
             name, team_id, cid, abgaben)
    return redirect(url_for('admin.teams'))

def _certificate_challenge():
    """Der Wettbewerb, dessen Urkunden gemeint sind.

    Ohne Angabe der aktive, mit "?wettbewerb=<id>" ein bestimmter. Letzteres
    gibt es, damit eine Urkunde auch dann noch nachgereicht werden kann, wenn
    längst der nächste Wettbewerb läuft - etwa für ein Team, das am Tag der
    Siegerehrung gefehlt hat.
    """
    return arbeitswettbewerb()

def _certificate_data(challenge):
    """Collects everything the certificates need, for one competition."""
    if not challenge:
        return None, [], 0

    tasks, standings = get_standings(challenge)
    return challenge, standings, len(tasks)

def erzeugte_urkunden(challenge, entries, task_count, wer, ausrichtung):
    """Das PDF - und bei einem Fehlschlag eine brauchbare Zeile im Protokoll.

    Der Traceback allein sagt nicht, für wen gedruckt werden sollte. Gerade
    das ist aber die Frage, wenn am Tag der Siegerehrung ein Team kein Blatt
    bekommt: An welchem Namen scheitert es?
    """
    try:
        return build_certificates_for(challenge, entries, task_count)
    except Exception as fehler:
        stoerung("Urkunde konnte nicht erzeugt werden: %s, Wettbewerb „%s“, %s - %s",
                 wer, challenge.title if challenge else "-", ausrichtung, fehler)
        raise


@admin_bp.route("/urkunden")
def certificates_print():
    challenge, standings, task_count = _certificate_data(_certificate_challenge())
    return render_template(
        "admin/urkunden.html",
        challenge=challenge,
        entries=standings,
        task_count=task_count,
        today=urkundendatum(challenge),
        signature_css=signature_font(einstellung(challenge, "signature_font"))["css"],
        signature_name=einstellung(challenge, "signature_name"),
        orientation=certificate_orientation(einstellung(challenge, "certificate_orientation")),
        # Der Veranstaltungsname dieses Wettbewerbs, nicht der des aktiven -
        # sonst trüge die Vorschau eines alten Wettbewerbs den heutigen Namen
        # und das PDF daneben den richtigen.
        event=event_branding(challenge),
        is_current=bool(challenge) and challenge.active,
        # Dieselbe Aufzählung wie im PDF, damit Druckansicht und Datei
        # nicht auseinanderlaufen.
        names_line=names_line,
        # Wo sie es doch tun, weil die Schrift im PDF ein Zeichen nicht
        # kennt - siehe certificates.pdf_weicht_ab().
        abweichungen=pdf_abweichungen(event_branding(challenge)["name"], standings)
    )

@admin_bp.route("/urkunden.pdf")
def certificates_pdf():
    challenge, standings, task_count = _certificate_data(_certificate_challenge())
    if not standings:
        flash("Es sind noch keine Teams registriert – es gibt nichts zu drucken.", "warning")
        return redirect(url_for('admin.certificates_print'))

    ausrichtung = certificate_orientation(einstellung(challenge, "certificate_orientation"))["kurz"]
    pdf_bytes = erzeugte_urkunden(challenge, standings, task_count,
                                  f"{len(standings)} Team(s)", ausrichtung)

    ereignis("Urkunden erzeugt: %s Team(s), Wettbewerb „%s“ (#%s), %s",
             len(standings), challenge.title, challenge.id, ausrichtung)

    return send_file(
        io.BytesIO(pdf_bytes),
        mimetype="application/pdf",
        as_attachment=True,
        download_name=f"Urkunden_{safe_name(challenge.title if challenge else 'Wettbewerb')}.pdf"
    )

@admin_bp.route("/urkunden/<int:team_id>.pdf")
def certificate_pdf_single(team_id):
    team = db.get_or_404(Team, team_id)
    # Die Urkunde eines Teams gehört zu dem Wettbewerb, für den es angetreten
    # ist. Früher war hier immer der aktive gemeint; ein Team von damals kam
    # in dessen Rangliste nicht vor und bekam eine Urkunde über null Punkte
    # mit dem falschen Wettbewerbstitel.
    challenge, standings, task_count = _certificate_data(team.challenge or arbeitswettbewerb())

    entry = certificate_entry(team, standings)
    ausrichtung = certificate_orientation(einstellung(challenge, "certificate_orientation"))["kurz"]
    pdf_bytes = erzeugte_urkunden(challenge, [entry], task_count,
                                  f"Team „{team.name}“", ausrichtung)

    ereignis("Urkunde erzeugt: Team „%s“ (#%s), Wettbewerb „%s“, %s",
             team.name, team.id, challenge.title if challenge else "-", ausrichtung)

    return send_file(
        io.BytesIO(pdf_bytes),
        mimetype="application/pdf",
        as_attachment=True,
        download_name=f"Urkunde_{safe_name(team.name)}.pdf"
    )

# Die Felder der Einstellungen, mit dem Namen, den sie auf der Seite tragen.
# Ins Protokoll geht nur, was sich wirklich geändert hat: „Einstellungen
# gespeichert“ allein sagt im Nachhinein nichts, und die Werte selbst - der
# Name auf der Unterschrift etwa - haben dort nichts zu suchen.
EINSTELLUNGSFELDER = {
    "site_name": "Standardname",
    "tagline": "Untertitel",
    "greeting": "Gruß",
    "signature_name": "Unterschrift",
    "signature_font": "Schrift der Unterschrift",
    "member_names_enabled": "Namen der Teammitglieder",
    "scoreboard_task_titles": "Aufgabentitel in der Rangliste",
    "certificate_orientation": "Ausrichtung der Urkunden",
}


# Gemeinsam benutzt und im Schul-LAN bei fünf Versuchen pro Minute zu
# erraten - ein paar Zeichen muss das Passwort für die Bewertung haben.
MIN_BEWERTUNGSPASSWORT = 6
MAX_BEWERTUNGSPASSWORT = 128


def bewertungspasswort_fehler(passwort):
    """Was gegen das neue Passwort für die Bewertung spricht, oder None."""
    if len(passwort) < MIN_BEWERTUNGSPASSWORT:
        return f"Es braucht mindestens {MIN_BEWERTUNGSPASSWORT} Zeichen."
    if len(passwort) > MAX_BEWERTUNGSPASSWORT:
        return f"Es darf höchstens {MAX_BEWERTUNGSPASSWORT} Zeichen haben."
    # Sonst entschiede die Anmeldeseite immer für den Admin, und wer nur
    # bewerten soll, säße mit dem Passwort in der Steuerzentrale.
    if passwort == current_app.config["ADMIN_PASSWORD"]:
        return "Es darf nicht dasselbe sein wie das Admin-Passwort."
    return None


@admin_bp.route("/settings", methods=["GET", "POST"])
def settings():
    site_settings = Settings.get()

    if request.method == "POST":
        vorher = {feld: getattr(site_settings, feld) for feld in EINSTELLUNGSFELDER}
        site_name = request.form.get("site_name", "").strip()[:MAX_SEITENNAME]
        tagline = request.form.get("tagline", "").strip()[:MAX_UNTERTITEL]
        if site_name:
            site_settings.site_name = site_name
        if tagline:
            site_settings.tagline = tagline
        greeting = request.form.get("greeting", "").strip()[:MAX_GRUSS]
        if greeting:
            site_settings.greeting = greeting

        # The signature may deliberately be emptied again, so it is stored as
        # given instead of only when something was typed.
        site_settings.signature_name = request.form.get("signature_name", "").strip()[:MAX_SEITENNAME]
        font = request.form.get("signature_font", "")
        site_settings.signature_font = font if font in SIGNATURE_FONTS else DEFAULT_SIGNATURE_FONT

        # Ein Häkchen schickt nichts mit, wenn es nicht gesetzt ist - das
        # Fehlen des Feldes ist also die Antwort "nein".
        site_settings.member_names_enabled = bool(request.form.get("member_names_enabled"))
        site_settings.scoreboard_task_titles = bool(request.form.get("scoreboard_task_titles"))

        ausrichtung = request.form.get("certificate_orientation", "")
        site_settings.certificate_orientation = (
            ausrichtung if ausrichtung in CERTIFICATE_ORIENTATIONS else DEFAULT_ORIENTATION
        )

        # Leer heißt hier: Das Passwort bleibt, wie es ist. Sonst nähme jedes
        # Speichern der Seite den Bewertungszugang wieder weg - im Feld steht
        # das gesetzte Passwort ja nicht. Abschalten geht über einen eigenen
        # Knopf (review_access_off).
        neues_passwort = request.form.get("review_password", "")
        passwort_fehler = None
        bewertung_vorher = site_settings.review_access
        if neues_passwort.strip():
            passwort_fehler = bewertungspasswort_fehler(neues_passwort)
            if not passwort_fehler:
                site_settings.set_review_password(neues_passwort)

        db.session.commit()

        geaendert = [name for feld, name in EINSTELLUNGSFELDER.items()
                     if getattr(site_settings, feld) != vorher[feld]]
        if geaendert:
            ereignis("Einstellungen geändert: %s", ", ".join(geaendert))
        # Nur dass, nie womit: Das Passwort kommt nicht ins Protokoll.
        if neues_passwort.strip() and not passwort_fehler:
            ereignis("Passwort für die Bewertung geändert" if bewertung_vorher
                     else "Bewertungszugang eingerichtet")

        if passwort_fehler:
            flash("Einstellungen gespeichert, das Passwort für die Bewertung aber "
                  f"nicht: {passwort_fehler}", "warning")
        else:
            flash("Einstellungen gespeichert.", "success")
        return redirect(url_for('admin.settings'))

    protokoll = protokolldateien()
    kopien = sicherungskopien()
    return render_template(
        "admin/settings.html",
        settings=site_settings,
        signature_fonts=SIGNATURE_FONTS,
        certificate_orientations=CERTIFICATE_ORIENTATIONS,
        protokoll_groesse=groesse_text(sum(g for _n, g in protokoll)) if protokoll else None,
        kopien=[(name, groesse_text(groesse)) for name, groesse in kopien],
    )

@admin_bp.route("/bewertungszugang-abschalten", methods=["POST"])
def review_access_off():
    """Nimmt das Passwort für die Bewertung weg.

    Wer damit angemeldet war, ist beim nächsten Klick draußen: Das Kennzeichen
    in der Sitzung passt zu keinem Passwort mehr (bewertung_angemeldet).
    """
    site_settings = Settings.get()
    if site_settings.review_access:
        site_settings.set_review_password(None)
        db.session.commit()
        ereignis("Bewertungszugang abgeschaltet")
    flash("Der Bewertungszugang ist abgeschaltet.", "success")
    return redirect(url_for('admin.settings') + "#bewertungszugang")

@admin_bp.route("/protokoll-leeren", methods=["POST"])
def protocol_clear():
    """Leert logs/anwendung.log samt älteren Ständen.

    Darin stehen Teamnamen und bei fehlgeschlagenen Admin-Anmeldungen
    IP-Adressen - auch nach dem Löschen eines Wettbewerbs noch.
    """
    fehler = protokoll_leeren()
    # Die erste Zeile der frischen Datei: Wer später hineinschaut, sieht,
    # dass hier bewusst geleert wurde und nicht etwas verloren ging.
    ereignis("Protokolldatei geleert")
    if fehler:
        flash(f"Die Protokolldatei ist geleert, {fehler} ältere Datei(en) in logs/ "
              "ließen sich aber nicht löschen.", "warning")
    else:
        flash("Die Protokolldatei ist geleert.", "success")
    return redirect(url_for('admin.settings') + "#aufraeumen")

@admin_bp.route("/sicherungskopien-loeschen", methods=["POST"])
def backups_delete():
    """Löscht die Kopien, die der Start vor einem Umbau der Datenbank anlegt."""
    geloescht, fehler = sicherungskopien_loeschen()
    ereignis("Sicherungskopien gelöscht: %s", geloescht)
    if fehler:
        flash(f"{geloescht} Sicherungskopie(n) gelöscht, {fehler} ließen sich nicht "
              "löschen.", "warning")
    else:
        flash(f"{geloescht} Sicherungskopie(n) gelöscht.", "success")
    return redirect(url_for('admin.settings') + "#aufraeumen")
