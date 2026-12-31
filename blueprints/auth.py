import secrets

from flask import (Blueprint, render_template, request, redirect, url_for, current_app, flash,
                   jsonify)
from plattform.extensions import csrf, limiter
from plattform import zentrale
from plattform.models import Settings
from plattform.protokoll import absender, stoerung
from plattform.sitzung import (admin_abmelden, admin_anmelden, bewertung_abmelden,
                                bewertung_anmelden)

auth_bp = Blueprint('auth', __name__)


def passwort_stimmt(eingabe, erwartet):
    """Vergleicht die beiden Passwörter, ohne die Dauer zu verraten.

    Ein gewöhnlicher Vergleich bricht beim ersten falschen Zeichen ab und
    braucht damit unterschiedlich lange. Im Schul-LAN und hinter der Bremse
    von fünf Versuchen pro Minute ist daraus nichts zu holen - aber richtig
    vergleichen kostet hier nichts.

    Verglichen werden Bytes, keine Zeichenketten: compare_digest nimmt
    Zeichenketten nur aus reinem ASCII und wirft sonst einen TypeError. Ein
    vertipptes „äöü“ endete so auf der Fehlerseite, und wer beim ersten
    Start ein Admin-Passwort mit Umlaut gewählt hatte, kam selbst mit dem
    richtigen nie hinein.
    """
    return secrets.compare_digest(str(eingabe or "").encode("utf-8"),
                                  str(erwartet or "").encode("utf-8"))

def bewertbarer_wettbewerb(passwort):
    """Der Wettbewerb, zu dessen eigenem Passwort für die Bewertung es passt.

    Passt es zu mehreren, gewinnt ein aktiver, dann der neueste. Das
    gemeinsame Passwort aus den Einstellungen prüft admin_login() danach.
    """
    if not passwort:
        return None
    from werkzeug.security import check_password_hash
    from plattform.models import Challenge
    kandidaten = sorted(Challenge.query.all(), key=lambda c: (not c.active, -c.id))
    # Jeder Hash nur einmal prüfen: Viele Wettbewerbe teilen sich das
    # Passwort aus den Einstellungen, und jede Prüfung kostet Zeit.
    geprueft = {}
    for challenge in kandidaten:
        gespeichert = challenge.review_password_hash
        if not gespeichert:
            continue
        if gespeichert not in geprueft:
            geprueft[gespeichert] = check_password_hash(gespeichert, passwort)
        if geprueft[gespeichert]:
            return challenge
    return None


def bewertungszugang_da():
    from plattform.models import Challenge, Settings
    return Settings.get().review_access or any(c.review_access_own for c in Challenge.query.all())


@auth_bp.route("/admin/login", methods=["GET", "POST"])
# Only actual login attempts count towards the limit - merely opening or
# reloading the login page must not lock anyone out.
@limiter.limit("5 per minute", methods=["POST"])
def admin_login():
    """Eine Anmeldeseite für beide Zugänge: Das Passwort entscheidet.

    Mit dem Admin-Passwort geht es in die Steuerzentrale, mit dem Passwort
    für die Bewertung (falls die Lehrkraft eines gesetzt hat) nur auf die
    Bewertungsseite. Beide teilen sich die Bremse von fünf Versuchen.
    """
    if request.method == "POST":
        password = request.form.get("password")
        if passwort_stimmt(password, current_app.config['ADMIN_PASSWORD']):
            admin_anmelden()
            return redirect(url_for('admin.dashboard'))
        challenge = bewertbarer_wettbewerb(password)
        if challenge or Settings.get().check_review_password(password):
            bewertung_anmelden(challenge)
            return redirect(url_for('admin.submissions'))

        # Im Schul-LAN ist das Protokoll der einzige Ort, an dem zu sehen
        # ist, dass jemand das Admin-Passwort ausprobiert hat.
        stoerung("Admin-Anmeldung fehlgeschlagen, von %s", absender())
        return render_template(
            "admin/login.html",
            error="Falsches Passwort",
            bewertungszugang=bewertungszugang_da(),
            mit_zentrale=zentrale.aktiv(),
        )

    return render_template("admin/login.html",
                           bewertungszugang=bewertungszugang_da(),
                           mit_zentrale=zentrale.aktiv())


# ---------------------------------------------------- Schulapp-Zentrale
# Nur aktiv, wenn die Zentrale den Wettbewerb mit ihrem Geheimnis gestartet
# hat - siehe plattform/zentrale.py. Ohne sie bleibt alles wie immer.

@auth_bp.route("/api/info")
def api_info():
    """Damit die Zentrale sieht, ob und wohin sie Einmal-Schlüssel schicken kann.

    Nur Lehrkräfte: Kinder melden sich hier selbst als Team an.
    """
    antwort = jsonify({"app": zentrale.APP, "zentrale": zentrale.VERSION,
                       "zentraleAktiv": zentrale.aktiv(),
                       "anmeldung": {"lehrkraft": "/zentrale"}})
    antwort.headers["Cache-Control"] = "no-store"
    return antwort


@auth_bp.route("/zentrale", methods=["GET", "POST"])
@limiter.limit("20 per minute", methods=["POST"])
def zentrale_anmelden():
    """Hierher schickt die Zentrale eine Lehrkraft mit #zentrale=<Schlüssel>.

    Der Schlüssel steht hinter dem #, der Server sieht ihn also nicht. Die
    Seite liest ihn im Browser und schickt ihn per POST zurück.
    """
    if request.method == "GET":
        return render_template("zentrale.html", mit_zentrale=zentrale.aktiv())

    inhalt = zentrale.pruefen(request.form.get("schluessel", ""))
    if inhalt is None:
        return render_template("zentrale.html", mit_zentrale=zentrale.aktiv(), fehler=True), 410
    if inhalt.get("rolle") not in zentrale.ROLLEN:
        # Kinder und Klassen kommen ohne Anmeldung auf die Startseite: Im
        # Wettbewerb melden sich die Teams selbst an.
        return redirect(url_for("public.index"))

    from plattform.beteiligung import lehrkraft_merken
    from plattform.protokoll import ereignis
    konto = zentrale.konto_anmelden(inhalt)
    uebernommen = lehrkraft_merken(konto)
    ereignis("Anmeldung über die Zentrale: %s (%s)", konto["name"] or konto["id"], konto["rolle"])
    if uebernommen:
        ereignis("Bisherige Wettbewerbe ins Konto %s übernommen: %s", konto["id"], len(uebernommen))
        flash(f"Die bisherigen Wettbewerbe gehören jetzt deinem Konto: {', '.join(uebernommen[:5])}"
              + (" …" if len(uebernommen) > 5 else "") + ".", "success")
    return redirect(url_for("admin.dashboard"))


@auth_bp.route("/api/zentrale/abmelden", methods=["POST"])
@csrf.exempt
def zentrale_abmelden():
    """„Alle abmelden“ aus der Zentrale. Gilt Kindern und Klassen - die gibt es
    hier nicht, also ist nichts zu tun. Die Antwort sagt nur, ob der
    Schlüssel gilt."""
    daten = request.get_json(silent=True) or {}
    inhalt = zentrale.pruefen(daten.get("key", ""))
    return jsonify({"ok": bool(inhalt and inhalt.get("rolle") == "abmelden")}), (200 if inhalt else 410)

@auth_bp.route("/api/zentrale/konto", methods=["POST"])
@csrf.exempt
def zentrale_konto():
    """Die Zentrale hat ein Konto gelöscht: Seine Wettbewerbe gehen an das Admin-Konto.

    Schlüssel mit der Rolle „konto-uebergeben“, „id“ = gelöschtes Konto,
    „an“ = neues Konto. Ohne Zentrale gibt es das nicht.
    """
    daten = request.get_json(silent=True) or {}
    inhalt = zentrale.pruefen(daten.get("key", ""))
    if inhalt is None:
        return jsonify({"ok": False, "fehler": "Schlüssel ungültig oder abgelaufen."}), 410
    alt = str(inhalt.get("id") or "")[:40]
    neu = str(inhalt.get("an") or "")[:40]
    if inhalt.get("rolle") != "konto-uebergeben" or not alt or not neu or alt == neu:
        return jsonify({"ok": False, "fehler": "Falsche Angaben."}), 400

    from plattform.beteiligung import konto_uebergeben
    from plattform.protokoll import ereignis
    uebergeben = konto_uebergeben(alt, neu)
    ereignis("Konto %s in der Zentrale gelöscht, %s Wettbewerbe an %s übergeben", alt, len(uebergeben), neu)
    return jsonify({"ok": True, "wettbewerbe": uebergeben})


@auth_bp.route("/admin/logout")
def admin_logout():
    admin_abmelden()
    bewertung_abmelden()
    zentrale.konto_abmelden()
    return redirect(url_for('public.index'))
