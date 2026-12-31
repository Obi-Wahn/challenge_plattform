"""Hilfsmittel, die mehrere Testdateien brauchen.

Bewusst nicht in conftest.py: Die lädt pytest selbst, und ein zusätzliches
"from tests.conftest import ..." würde sie ein zweites Mal als eigenes Modul
laden - mit eigenem temporärem Verzeichnis und doppelt gesetzten
Umgebungsvariablen.
"""

import os
import re
import tempfile
from html.parser import HTMLParser

# Muss gesetzt sein, bevor plattform/config.py geladen wird: Die Datei verlangt diese
# Werte beim Import. load_dotenv() überschreibt vorhandene Variablen nicht,
# eine .env der Entwicklerin kann also nicht dazwischenfunken.
os.environ.setdefault("SECRET_KEY", "test-secret")
os.environ.setdefault("ADMIN_PASSWORD", "test-admin")

ADMIN_PASSWORD = os.environ["ADMIN_PASSWORD"]

# Eigene Datenbank in einem temporären Verzeichnis: data/challenge.db wird
# von den Tests nie angefasst.
TMP_DIR = tempfile.mkdtemp(prefix="challenge-tests-")
os.environ["DATABASE_URL"] = "sqlite:///" + os.path.join(TMP_DIR, "test.db")

# Auch die Protokolldatei gehört ins temporäre Verzeichnis: Die Tests
# dürfen nicht in logs/ der laufenden Installation schreiben.
os.environ["LOG_DIR"] = os.path.join(TMP_DIR, "logs")

# Eine von Hand gesetzte Netzwerkadresse würde die Tests zur Startseite
# unbemerkt umlenken - je nachdem, auf welchem Rechner sie laufen. Wer sie
# braucht, setzt sie im Test selbst.
os.environ.pop("LAN_ADRESSE", None)

# Dasselbe für den Port: Die Tests sollen vom Standard ausgehen.
os.environ.pop("PORT", None)

# Ohne Schulapp-Zentrale, wie beim Start von Hand. Wer sie braucht
# (test_zentrale.py), setzt das Geheimnis im Test selbst.
os.environ.pop("ZENTRALE_SCHLUESSEL", None)
os.environ.pop("WETTBEWERB_ZENTRALE_SCHLUESSEL", None)


def csrf_token(client, path):
    """Holt ein CSRF-Token von einer Seite, die ein Formular enthält.

    Ohne Token weist Flask-WTF jedes POST mit 400 ab - dann testet man nicht
    die Anwendung, sondern den Schutzmechanismus.

    Das g.csrf_token muss vorher weg: Flask-WTF merkt sich das Token im
    App-Kontext, und die Tests halten einen offen. Sonst bekäme ein zweiter
    Testclient im selben Test kein eigenes Session-Cookie. Im echten Betrieb
    gibt es diesen Fall nicht - dort lebt der Kontext nur für eine Anfrage.
    """
    from flask import g

    g.pop("csrf_token", None)
    html = client.get(path).get_data(as_text=True)
    match = re.search(r'name="csrf_token" value="([^"]+)"', html)
    assert match, f"Auf {path} steht kein CSRF-Token - falsche Seite gewählt?"
    return match.group(1)


class _Formulare(HTMLParser):
    """Merkt sich zu jedem Feld und jedem Absendeknopf das Formular."""

    def __init__(self):
        super().__init__()
        self.offen = None       # das Formular, in dem der Parser gerade steht
        self.anzahl = 0
        self.felder = {}        # Feldname -> Formular (das erste mit dem Namen)
        self.knoepfe = []       # (Formular, Attribute) in Seitenreihenfolge

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        formular = attrs.get("form", self.offen)
        if tag == "form":
            self.anzahl += 1
            self.offen = attrs.get("id", f"formular-{self.anzahl}")
        elif tag == "button" and attrs.get("type", "submit") == "submit":
            self.knoepfe.append((formular, attrs))
        elif tag == "input" and "name" in attrs:
            self.felder.setdefault(attrs["name"], formular)

    def handle_endtag(self, tag):
        if tag == "form":
            self.offen = None


def knopf_bei_enter(html, feld):
    """Die Attribute des Knopfs, den der Browser bei Enter im Feld auslöst.

    Das ist der erste Absendeknopf des Formulars, zu dem das Feld gehört -
    egal, wo er auf der Seite steht und was er tut. Der Test-Client drückt
    kein Enter, deshalb wird es hier nachgerechnet.
    """
    seite = _Formulare()
    seite.feed(html)
    formular = seite.felder[feld]
    return next(attrs for besitzer, attrs in seite.knoepfe if besitzer == formular)
