"""Wer in der Verwaltung welchen Wettbewerb sehen und ändern darf.

Ohne Schulapp-Zentrale gibt es nur das Admin-Passwort: Wer damit angemeldet
ist, sieht alles, wie immer. Mit Zentrale kommen die Lehrkräfte mit ihrem
eigenen Konto. Dann gilt:

- Jede Lehrkraft sieht nur die Wettbewerbe, an denen sie beteiligt ist:
  ihre eigenen und die, die jemand mit ihr geteilt hat. Das gilt auch für
  Konten mit der Rolle Admin.
- Löschen, Teilen und Weitergeben darf nur der Besitzer.
- Die Einstellungen der ganzen Installation (Standardwerte, Protokoll,
  Sicherungskopien) gehören dem Admin.
- Wettbewerbe aus der Zeit vor der Zentrale haben noch niemanden. Sie gehen
  an das erste Admin-Konto, das den Wettbewerb über die Zentrale öffnet.
- Löscht der Admin in der Zentrale ein Konto, gehen dessen Wettbewerbe an
  das Admin-Konto (konto_uebergeben).
- Das Admin-Passwort bleibt als Notzugang und sieht weiter alles.
- Der Zugang zur Bewertung gilt für genau einen Wettbewerb.
"""

from datetime import datetime

from plattform.extensions import db
from plattform.models import Beteiligung, Challenge, Lehrkraft
from plattform.sitzung import admin_angemeldet, bewertungs_wettbewerb
from plattform.zentrale import angemeldetes_konto


def notzugang():
    """Angemeldet mit dem Admin-Passwort: sieht und darf alles."""
    return admin_angemeldet()


def verwaltung_angemeldet():
    """Ob jemand die Verwaltung benutzen darf (nicht nur zum Bewerten)."""
    return notzugang() or angemeldetes_konto() is not None


def darf_alles():
    """Notzugang oder ein Konto mit der Rolle Admin."""
    if notzugang():
        return True
    konto = angemeldetes_konto()
    return bool(konto and konto["rolle"] == "admin")


def wer_ist_angemeldet():
    """Für die Leiste der Verwaltung: Name des Kontos, oder None."""
    konto = None if notzugang() else angemeldetes_konto()
    return konto["name"] if konto else None


def _beteiligung(challenge, konto):
    return Beteiligung.query.filter_by(challenge_id=challenge.id, konto=konto["id"]).first()


def erlaubt(challenge):
    """Ob die angemeldete Person diesen Wettbewerb sehen und bearbeiten darf."""
    if challenge is None:
        return False
    if notzugang():
        return True
    konto = angemeldetes_konto()
    if konto:
        return _beteiligung(challenge, konto) is not None
    bewertung = bewertungs_wettbewerb()
    return bool(bewertung and bewertung.id == challenge.id)


def ist_besitzer(challenge):
    if notzugang():
        return True
    konto = angemeldetes_konto()
    eintrag = _beteiligung(challenge, konto) if konto else None
    return bool(eintrag and eintrag.besitzer)


def sichtbare_wettbewerbe():
    """Alle Wettbewerbe, die die angemeldete Person sieht, neueste zuerst."""
    abfrage = Challenge.query.order_by(Challenge.id.desc())
    if notzugang():
        return abfrage.all()
    konto = angemeldetes_konto()
    if konto:
        return (abfrage.join(Beteiligung).filter(Beteiligung.konto == konto["id"]).all())
    bewertung = bewertungs_wettbewerb()
    return [bewertung] if bewertung else []


def besitzer_eintragen(challenge):
    """Wer einen Wettbewerb anlegt oder einliest, ist sein Besitzer.

    Mit dem Notzugang bleibt er ohne Besitzer - dann geht er wie die
    bisherigen an das nächste Admin-Konto aus der Zentrale.
    """
    konto = None if notzugang() else angemeldetes_konto()
    if konto:
        db.session.add(Beteiligung(challenge_id=challenge.id, konto=konto["id"], besitzer=True))


def lehrkraft_merken(konto):
    """Hält Konto, Name und Rolle fest; ein Admin übernimmt Wettbewerbe ohne Besitzer.

    Gibt die Titel der übernommenen Wettbewerbe zurück.
    """
    eintrag = db.session.get(Lehrkraft, konto["id"])
    if eintrag is None:
        eintrag = Lehrkraft(konto=konto["id"])
        db.session.add(eintrag)
    eintrag.name = konto["name"] or eintrag.name or konto["id"]
    eintrag.rolle = konto["rolle"]
    eintrag.zuletzt = datetime.now()

    uebernommen = []
    if konto["rolle"] == "admin":
        ohne = Challenge.query.filter(~Challenge.beteiligungen.any()).all()
        for challenge in ohne:
            db.session.add(Beteiligung(challenge_id=challenge.id, konto=konto["id"], besitzer=True))
            uebernommen.append(challenge.title)
    db.session.commit()
    return uebernommen


def namen():
    """Konto → Name aller bekannten Lehrkräfte."""
    return {l.konto: l.name for l in Lehrkraft.query.all()}


def betreuende(challenge):
    """Die Namen der Lehrkräfte eines Wettbewerbs, Besitzer zuerst."""
    if not challenge.beteiligungen:
        return []
    bekannt = namen()
    reihe = sorted(challenge.beteiligungen, key=lambda b: (not b.besitzer, bekannt.get(b.konto, "")))
    return [bekannt.get(b.konto) or b.konto for b in reihe]


def konto_uebergeben(alt, neu):
    """Ein Konto wurde in der Zentrale gelöscht: Seine Wettbewerbe gehen an „neu“ (den Admin).

    - Gehört der Wettbewerb „alt“, wird „neu“ der Besitzer. Hat „neu“ ihn schon
      mitbetreut, wird aus der Mitbetreuung der Besitz.
    - Hat „alt“ nur mitbetreut, fällt die Mitbetreuung weg. Der Besitzer bleibt.
    - Das Konto verschwindet aus der Liste der Lehrkräfte. Ist es noch
      angemeldet, gilt die Anmeldung nicht mehr.

    Gibt die Titel der übergebenen Wettbewerbe zurück.
    """
    uebergeben = []
    for eintrag in Beteiligung.query.filter_by(konto=alt).all():
        if eintrag.besitzer:
            schon = Beteiligung.query.filter_by(challenge_id=eintrag.challenge_id, konto=neu).first()
            if schon:
                schon.besitzer = True
                db.session.delete(eintrag)
            else:
                eintrag.konto = neu
            challenge = db.session.get(Challenge, eintrag.challenge_id)
            uebergeben.append(challenge.title if challenge else str(eintrag.challenge_id))
        else:
            db.session.delete(eintrag)
    lehrkraft = db.session.get(Lehrkraft, alt)
    if lehrkraft is not None:
        db.session.delete(lehrkraft)
    db.session.commit()
    return uebergeben
