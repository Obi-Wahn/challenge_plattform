"""Anmeldung der Lehrkräfte über die Schulapp-Zentrale.

Startet die Schulapp-Zentrale den Wettbewerb, gibt sie ihm ein Geheimnis mit
(Umgebungsvariable ZENTRALE_SCHLUESSEL, bei einer älteren Zentrale
WETTBEWERB_ZENTRALE_SCHLUESSEL). Öffnet eine Lehrkraft
dort „Admin-Bereich“, kommt sie mit einem Einmal-Schlüssel hierher:

    /zentrale#zentrale=<base64url(JSON)>.<base64url(HMAC-SHA256)>

Der Schlüssel steht hinter dem #, damit er in keinem Protokoll landet. Die
Seite /zentrale schickt ihn per POST zurück; gilt er (richtige Unterschrift,
höchstens 60 Sekunden alt, noch nicht benutzt), ist die Lehrkraft mit ihrem
Konto angemeldet.

Ohne das Geheimnis gibt es das alles nicht: Der Wettbewerb läuft dann wie
immer allein, mit dem Admin-Passwort aus der .env. Auch mit Zentrale bleibt
das Admin-Passwort als Notzugang - wer damit kommt, sieht alles.

Kinder melden sich hier nicht über die Zentrale an: Im Wettbewerb melden
sich Teams selbst an. Schlüssel für Kinder oder Klassen werden abgewiesen.
"""

import base64
import hashlib
import hmac
import json
import os
import threading
import time

from flask import current_app, session

# Zuerst der Name, der für alle Apps gilt, dann der frühere
UMGEBUNGEN = ("ZENTRALE_SCHLUESSEL", "WETTBEWERB_ZENTRALE_SCHLUESSEL")
APP = "challenge-plattform"
VERSION = 1
MIN_GEHEIMNIS = 32
ROLLEN = ("admin", "lehrkraft")

_benutzt = {}
_sperre = threading.Lock()


def geheimnis():
    """Das Geheimnis von der Zentrale, oder "" ohne Zentrale."""
    wert = current_app.config.get("ZENTRALE_SCHLUESSEL")
    if wert is None:
        wert = next((os.environ[n] for n in UMGEBUNGEN if os.environ.get(n, "").strip()), "")
    wert = str(wert or "").strip()
    return wert if len(wert) >= MIN_GEHEIMNIS else ""


def aktiv():
    return bool(geheimnis())


def _b64_lesen(text):
    text = str(text)
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def pruefen(schluessel):
    """Der Inhalt eines gültigen Schlüssels, sonst None.

    Ein Schlüssel gilt nur einmal: Die Zufallsnummer „n“ wird gemerkt, bis
    er ohnehin abgelaufen wäre.
    """
    geheim = geheimnis()
    if not geheim or not isinstance(schluessel, str) or len(schluessel) > 8000:
        return None
    teil, _, unterschrift = schluessel.strip().partition(".")
    if not teil or not unterschrift:
        return None
    erwartet = hmac.new(geheim.encode(), teil.encode(), hashlib.sha256).digest()
    try:
        if not hmac.compare_digest(erwartet, _b64_lesen(unterschrift)):
            return None
        inhalt = json.loads(_b64_lesen(teil).decode("utf-8"))
    except (ValueError, TypeError):
        return None
    if not isinstance(inhalt, dict) or inhalt.get("v") != VERSION or inhalt.get("app") != APP:
        return None
    jetzt = time.time()
    try:
        ablauf = float(inhalt.get("exp"))
    except (TypeError, ValueError):
        return None
    nummer = str(inhalt.get("n") or "")
    if ablauf < jetzt or not nummer:
        return None
    with _sperre:
        for alt in [n for n, bis in _benutzt.items() if bis < jetzt]:
            del _benutzt[alt]
        if nummer in _benutzt:
            return None
        _benutzt[nummer] = ablauf
    return inhalt


# ------------------------------------------------------------------ Sitzung

def _kennzeichen(konto):
    """Bindet die Anmeldung an das Geheimnis der Zentrale.

    Kommt ein neues Geheimnis (neues Gerät, neu eingerichtete Zentrale)
    oder läuft der Wettbewerb ohne Zentrale, gilt eine alte Anmeldung nicht
    mehr.
    """
    schluessel = str(current_app.config["SECRET_KEY"]).encode("utf-8")
    nachricht = f"konto:{konto}:{geheimnis()}".encode("utf-8")
    return hmac.new(schluessel, nachricht, hashlib.sha256).hexdigest()[:32]


def konto_anmelden(inhalt):
    """Meldet die Lehrkraft aus dem Schlüssel an. Gibt das Konto zurück."""
    konto = {"id": str(inhalt.get("id") or "")[:40],
             "name": " ".join(str(inhalt.get("name") or "").split())[:100],
             "rolle": inhalt.get("rolle")}
    session.pop("admin", None)
    session.pop("bewertung", None)
    session["konto"] = dict(konto, k=_kennzeichen(konto["id"]))
    return konto


def konto_abmelden():
    session.pop("konto", None)


def angemeldetes_konto():
    """Das Konto aus der Zentrale ({id, name, rolle}) oder None."""
    eintrag = session.get("konto")
    if not isinstance(eintrag, dict):
        return None
    if (not aktiv() or not eintrag.get("id") or eintrag.get("rolle") not in ROLLEN
            or not hmac.compare_digest(str(eintrag.get("k") or ""), _kennzeichen(eintrag["id"]))):
        konto_abmelden()
        return None
    # Wer bei der Anmeldung festgehalten wurde und nicht mehr in der Liste steht,
    # dessen Konto hat die Zentrale gelöscht.
    from plattform.extensions import db
    from plattform.models import Lehrkraft
    if db.session.get(Lehrkraft, eintrag["id"]) is None:
        konto_abmelden()
        return None
    return {"id": eintrag["id"], "name": eintrag.get("name") or "", "rolle": eintrag["rolle"]}
