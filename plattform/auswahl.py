"""Welcher Wettbewerb auf den Seiten der Teams gemeint ist.

Es dürfen mehrere Wettbewerbe zugleich aktiv sein, etwa wenn zwei Lehrkräfte
am selben Vormittag je einen eigenen laufen lassen. Startseite, Anmeldung,
Teamseite und Rangliste müssen dann wissen, welcher gemeint ist. Das
entscheidet diese eine Stelle, der Reihe nach:

1. Ein angemeldetes Team gehört zu seinem Wettbewerb.
2. Sonst gilt der Wettbewerb, den dieser Browser gewählt hat - über seine
   Adresse /w/<Code>, den QR-Code oder die Auswahl auf der Startseite.
3. Läuft nur ein Wettbewerb, ist es dieser - wie bisher.
4. Laufen mehrere und ist keiner gewählt, gibt es keinen. Die Startseite
   bietet dann die Auswahl an.

Gewählt wird nur unter den aktiven: Wird ein Wettbewerb deaktiviert, fällt
die Wahl weg, und es gilt wieder Schritt 3 oder 4.
"""

from flask import request, session

from plattform.extensions import db

# Unter diesem Schlüssel merkt sich die Sitzung den gewählten Wettbewerb.
GEWAEHLT = "wettbewerb"


def wettbewerb_waehlen(challenge):
    session[GEWAEHLT] = challenge.id
    _vergessen()


def wahl_vergessen():
    session.pop(GEWAEHLT, None)
    _vergessen()


# Gemerkt wird am Objekt der Anfrage, nicht in flask.g: g gehört zum
# App-Kontext, und der kann mehrere Anfragen überdauern (in den Tests tut er
# das). Die Antwort von gestern gälte sonst noch heute.
_MERKER = "_wettbewerb_der_anfrage"


def _vergessen():
    request.__dict__.pop(_MERKER, None)


def _ermitteln():
    from plattform.models import Challenge, Team

    aktive = Challenge.aktive()
    nach_nummer = {c.id: c for c in aktive}

    team_id = session.get("team_id")
    if team_id:
        team = db.session.get(Team, team_id)
        if team is not None and team.uid == session.get("team_uid") and team.challenge_id in nach_nummer:
            return nach_nummer[team.challenge_id]

    gewaehlt = session.get(GEWAEHLT)
    if isinstance(gewaehlt, int) and gewaehlt in nach_nummer:
        return nach_nummer[gewaehlt]

    return aktive[0] if len(aktive) == 1 else None


def wettbewerb_der_anfrage():
    """Der Wettbewerb dieser Anfrage oder None (einmal je Anfrage ermittelt)."""
    if _MERKER not in request.__dict__:
        request.__dict__[_MERKER] = _ermitteln()
    return request.__dict__[_MERKER]


def auswahl_noetig():
    """Ob die Startseite die Auswahl zeigen soll: mehrere aktiv, keiner gewählt."""
    from plattform.models import Challenge
    return wettbewerb_der_anfrage() is None and len(Challenge.aktive()) > 1
