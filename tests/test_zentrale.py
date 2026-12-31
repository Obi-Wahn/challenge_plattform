"""Anmeldung der Lehrkräfte über die Schulapp-Zentrale.

Gewünscht von Tobias am 29.12.2026: Mehrere Lehrkräfte nutzen den Wettbewerb
mit ihrem Konto aus der Zentrale. Jede sieht ihre eigenen und die mit ihr
geteilten Wettbewerbe. Teams melden sich weiter selbst an, Kinder-Konten und
Klassen gibt es hier nicht. Ohne Zentrale läuft alles wie bisher mit dem
Admin-Passwort, und das bleibt auch mit Zentrale als Notzugang.
"""

import base64
import hashlib
import hmac
import json
import secrets
import time

import pytest

from tests.helpers import csrf_token

GEHEIMNIS = "z" * 40


def schluessel(rolle="lehrkraft", kennung="k-mueller", name="Frau Müller", app="challenge-plattform",
               gueltig=60, geheimnis=GEHEIMNIS):
    """Baut einen Einmal-Schlüssel wie die Zentrale (zentrale/einmalschluessel.py)."""
    def b64(daten):
        return base64.urlsafe_b64encode(daten).rstrip(b"=").decode()

    inhalt = {"v": 1, "app": app, "rolle": rolle, "id": kennung, "name": name, "klassen": [],
              "exp": int(time.time()) + gueltig, "n": secrets.token_urlsafe(12)}
    teil = b64(json.dumps(inhalt).encode())
    return teil + "." + b64(hmac.new(geheimnis.encode(), teil.encode(), hashlib.sha256).digest())


@pytest.fixture
def mit_zentrale(flask_app, monkeypatch):
    monkeypatch.setitem(flask_app.config, "ZENTRALE_SCHLUESSEL", GEHEIMNIS)


def ankommen(client, key):
    return client.post("/zentrale", data={"csrf_token": csrf_token(client, "/zentrale"),
                                          "schluessel": key})


@pytest.fixture
def lehrkraft(flask_app, mit_zentrale):
    """Meldet ein Konto über die Zentrale an und gibt den Browser zurück."""
    def _anmelden(rolle="lehrkraft", kennung="k-mueller", name="Frau Müller"):
        client = flask_app.test_client()
        antwort = ankommen(client, schluessel(rolle, kennung, name))
        assert antwort.status_code == 302, antwort.get_data(as_text=True)[:200]
        return client
    return _anmelden


def anlegen(client, titel):
    from plattform.models import Challenge

    client.post("/admin/challenges/new", data={
        "csrf_token": csrf_token(client, "/admin/challenges/new"), "title": titel})
    return Challenge.query.filter_by(title=titel).one()


class TestOhneZentrale:
    def test_info_meldet_nicht_aktiv(self, client):
        info = client.get("/api/info").get_json()
        assert info["zentrale"] == 1 and info["zentraleAktiv"] is False
        assert info["app"] == "challenge-plattform" and info["anmeldung"] == {"lehrkraft": "/zentrale"}

    @pytest.mark.parametrize("neu, alt, aktiv", [
        (GEHEIMNIS, "", True), ("", GEHEIMNIS, True), (" ", GEHEIMNIS, True), ("zu-kurz", "", False), ("", "", False)])
    def test_geheimnis_unter_neuem_oder_frueherem_namen(self, client, monkeypatch, neu, alt, aktiv):
        monkeypatch.setenv("ZENTRALE_SCHLUESSEL", neu)
        monkeypatch.setenv("WETTBEWERB_ZENTRALE_SCHLUESSEL", alt)
        assert client.get("/api/info").get_json()["zentraleAktiv"] is aktiv

    def test_schluessel_wird_abgewiesen(self, client):
        assert ankommen(client, schluessel()).status_code == 410

    def test_admin_passwort_wie_immer(self, admin, make_challenge):
        make_challenge(title="Wie immer")
        assert "Wie immer" in admin.get("/admin/dashboard").get_data(as_text=True)


class TestAnmelden:
    def test_info_meldet_aktiv(self, client, mit_zentrale):
        assert client.get("/api/info").get_json()["zentraleAktiv"] is True

    def test_lehrkraft_kommt_in_die_steuerzentrale(self, lehrkraft):
        client = lehrkraft()
        html = client.get("/admin/dashboard").get_data(as_text=True)
        assert "Angemeldet als Frau Müller, Lehrkraft" in html
        # Am Beamer steht der Name nicht.
        assert "Angemeldet als" not in client.get("/scoreboard").get_data(as_text=True)

    def test_admin_steht_ohne_namen_da(self, lehrkraft):
        html = lehrkraft("admin", "k-admin", "Kim Sommer").get("/admin/dashboard").get_data(as_text=True)
        assert "</svg>Admin</span>" in html
        assert "Kim Sommer" not in html

    def test_schluessel_gilt_nur_einmal(self, client, mit_zentrale):
        key = schluessel()
        assert ankommen(client, key).status_code == 302
        assert ankommen(client, key).status_code == 410

    @pytest.mark.parametrize("key", [
        schluessel(gueltig=-5),
        schluessel(app="netzwerkstatt"),
        schluessel(geheimnis="x" * 40),
        "kaputt",
    ])
    def test_ungueltige_schluessel(self, client, mit_zentrale, key):
        assert ankommen(client, key).status_code == 410
        assert client.get("/admin/dashboard").status_code == 302

    def test_kinder_kommen_auf_die_startseite(self, client, mit_zentrale):
        antwort = ankommen(client, schluessel(rolle="kind"))
        assert antwort.headers["Location"].endswith("/")
        assert client.get("/admin/dashboard").status_code == 302

    def test_neues_geheimnis_meldet_ab(self, lehrkraft, flask_app, monkeypatch):
        client = lehrkraft()
        monkeypatch.setitem(flask_app.config, "ZENTRALE_SCHLUESSEL", "y" * 40)
        assert client.get("/admin/dashboard").status_code == 302

    def test_seite_liest_den_schluessel_hinter_der_raute(self, client, mit_zentrale):
        html = client.get("/zentrale").get_data(as_text=True)
        assert "location.hash" in html and "replaceState" in html


class TestEigeneWettbewerbe:
    def test_admin_uebernimmt_die_bisherigen(self, lehrkraft, make_challenge):
        from plattform.models import Beteiligung

        alt = make_challenge(title="Von früher")
        client = lehrkraft("admin", "k-wagner", "Herr Wagner")
        eintrag = Beteiligung.query.filter_by(challenge_id=alt.id).one()
        assert eintrag.konto == "k-wagner" and eintrag.besitzer
        assert "Von früher" in client.get("/admin/dashboard").get_data(as_text=True)

    def test_lehrkraft_sieht_fremde_nicht(self, lehrkraft, make_challenge):
        alt = make_challenge(title="Von früher")
        lehrkraft("admin", "k-wagner", "Herr Wagner")
        mueller = lehrkraft()
        assert f"/admin/wettbewerb/{alt.id}\"" not in mueller.get("/admin/dashboard").get_data(as_text=True)
        assert mueller.get(f"/admin/wettbewerb/{alt.id}").status_code == 404
        assert mueller.get(f"/admin/challenges/{alt.id}/edit").status_code == 404

    def test_angelegt_gehoert_er_ihr(self, lehrkraft):
        from plattform.models import Beteiligung

        mueller = lehrkraft()
        eigener = anlegen(mueller, "Müllers Rallye")
        eintrag = Beteiligung.query.filter_by(challenge_id=eigener.id).one()
        assert eintrag.konto == "k-mueller" and eintrag.besitzer
        # Ihr Name steht gleich unter der Unterschrift.
        assert eigener.signature_name == "Frau Müller"

    def test_auch_der_admin_sieht_nur_eigene_und_geteilte(self, lehrkraft):
        mueller = lehrkraft()
        eigener = anlegen(mueller, "Müllers Rallye")
        wagner = lehrkraft("admin", "k-wagner", "Herr Wagner")
        assert f"/admin/wettbewerb/{eigener.id}\"" not in wagner.get("/admin/dashboard").get_data(as_text=True)
        assert wagner.get(f"/admin/wettbewerb/{eigener.id}").status_code == 404

    def test_notzugang_sieht_alle(self, lehrkraft, admin):
        mueller = lehrkraft()
        anlegen(mueller, "Müllers Rallye")
        assert "Müllers Rallye" in admin.get("/admin/dashboard").get_data(as_text=True)

    def test_aufgaben_teams_abgaben_fremder_wettbewerbe(self, lehrkraft, make_challenge,
                                                        make_task, make_team):
        alt = make_challenge(title="Von früher")
        task = make_task(alt)
        team = make_team(alt)
        lehrkraft("admin", "k-wagner", "Herr Wagner")
        mueller = lehrkraft()
        for pfad in (f"/admin/tasks/{task.id}/edit", f"/admin/urkunden/{team.id}.pdf",
                     f"/admin/teams?wettbewerb={alt.id}"):
            assert mueller.get(pfad).status_code == 404, pfad

    def test_einstellungen_nur_fuer_den_admin(self, lehrkraft):
        assert lehrkraft().get("/admin/settings").status_code == 403
        assert lehrkraft("admin", "k-wagner", "Herr Wagner").get("/admin/settings").status_code == 200


class TestTeilen:
    @pytest.fixture
    def beide(self, lehrkraft):
        mueller = lehrkraft()
        becker = lehrkraft("lehrkraft", "k-becker", "Herr Becker")
        return mueller, becker, anlegen(mueller, "Müllers Rallye")

    def test_teilen(self, beide):
        mueller, becker, wettbewerb = beide
        pfad = f"/admin/wettbewerb/{wettbewerb.id}"
        assert "Herr Becker" in mueller.get(pfad).get_data(as_text=True)
        mueller.post(f"/admin/challenges/{wettbewerb.id}/teilen",
                     data={"csrf_token": csrf_token(mueller, pfad), "konto": "k-becker"})
        assert becker.get(pfad).status_code == 200
        # Mitbetreuen ja, löschen und weiterteilen nein.
        assert "Wettbewerb löschen" not in becker.get(pfad).get_data(as_text=True)
        assert becker.post(f"/admin/challenges/{wettbewerb.id}/delete",
                           data={"csrf_token": csrf_token(becker, pfad)}).status_code == 403
        assert becker.post(f"/admin/challenges/{wettbewerb.id}/teilen",
                           data={"csrf_token": csrf_token(becker, pfad),
                                 "konto": "k-becker"}).status_code == 403

    def test_auf_der_auswahl_steht_die_lehrkraft(self, beide, client, make_challenge, database):
        mueller, _becker, wettbewerb = beide
        wettbewerb.active = True
        make_challenge(title="Noch einer")
        database.session.commit()
        assert "Frau Müller" in client.get("/").get_data(as_text=True)

    def test_teilen_beenden(self, beide):
        mueller, becker, wettbewerb = beide
        pfad = f"/admin/wettbewerb/{wettbewerb.id}"
        token = csrf_token(mueller, pfad)
        mueller.post(f"/admin/challenges/{wettbewerb.id}/teilen", data={"csrf_token": token, "konto": "k-becker"})
        mueller.post(f"/admin/challenges/{wettbewerb.id}/teilen-beenden",
                     data={"csrf_token": token, "konto": "k-becker"})
        assert becker.get(pfad).status_code == 404

    def test_uebergeben(self, beide):
        from plattform.models import Beteiligung

        mueller, becker, wettbewerb = beide
        pfad = f"/admin/wettbewerb/{wettbewerb.id}"
        mueller.post(f"/admin/challenges/{wettbewerb.id}/uebergeben",
                     data={"csrf_token": csrf_token(mueller, pfad), "konto": "k-becker"})
        besitzer = Beteiligung.query.filter_by(challenge_id=wettbewerb.id, besitzer=True).one()
        assert besitzer.konto == "k-becker"
        # Frau Müller betreut ihn weiter mit, löschen darf sie nicht mehr.
        assert mueller.get(pfad).status_code == 200
        assert "Wettbewerb löschen" not in mueller.get(pfad).get_data(as_text=True)

    def test_unbekannte_lehrkraft(self, beide):
        mueller, _becker, wettbewerb = beide
        pfad = f"/admin/wettbewerb/{wettbewerb.id}"
        assert mueller.post(f"/admin/challenges/{wettbewerb.id}/teilen",
                            data={"csrf_token": csrf_token(mueller, pfad),
                                  "konto": "k-niemand"}).status_code == 404


class TestKontoGeloescht:
    """Tobias am 29.12.2026: Löscht der Admin ein Lehrerkonto, gehen dessen
    Wettbewerbe wie die Zeitstrahlen an den Admin."""

    def uebergeben(self, client, alt="k-mueller", an="k-wagner", rolle="konto-uebergeben"):
        return client.post("/api/zentrale/konto", json={"key": _mit_an(rolle, alt, an)})

    def test_wettbewerbe_gehen_an_den_admin(self, lehrkraft, client):
        from plattform.models import Beteiligung, Lehrkraft

        mueller = lehrkraft()
        wagner = lehrkraft("admin", "k-wagner", "Herr Wagner")
        becker = lehrkraft("lehrkraft", "k-becker", "Herr Becker")
        eigener = anlegen(mueller, "Müllers Rallye")
        geteilt = anlegen(mueller, "Geteilte Rallye")
        fremder = anlegen(becker, "Beckers Rallye")
        for nr, konto in ((geteilt.id, "k-wagner"), (fremder.id, "k-mueller")):
            pfad = f"/admin/wettbewerb/{nr}"
            besitzer = mueller if konto == "k-wagner" else becker
            besitzer.post(f"/admin/challenges/{nr}/teilen",
                          data={"csrf_token": csrf_token(besitzer, pfad), "konto": konto})

        antwort = self.uebergeben(client)
        assert antwort.status_code == 200
        assert sorted(antwort.get_json()["wettbewerbe"]) == ["Geteilte Rallye", "Müllers Rallye"]
        for nr in (eigener.id, geteilt.id):
            besitzer = Beteiligung.query.filter_by(challenge_id=nr, besitzer=True).one()
            assert besitzer.konto == "k-wagner"
            assert wagner.get(f"/admin/wettbewerb/{nr}").status_code == 200
        # Beckers Wettbewerb bleibt bei ihm, nur die Mitbetreuung fällt weg.
        assert [b.konto for b in Beteiligung.query.filter_by(challenge_id=fremder.id)] == ["k-becker"]
        assert Beteiligung.query.filter_by(konto="k-mueller").count() == 0
        assert Lehrkraft.query.filter_by(konto="k-mueller").count() == 0
        # Die alte Anmeldung gilt nicht mehr.
        assert mueller.get("/admin/dashboard").status_code in (302, 401, 403)

    def test_nur_mit_passendem_schluessel(self, lehrkraft, client):
        from plattform.models import Beteiligung

        anlegen(lehrkraft(), "Müllers Rallye")
        assert self.uebergeben(client, rolle="lehrkraft").status_code == 400
        assert self.uebergeben(client, an="k-mueller").status_code == 400
        assert client.post("/api/zentrale/konto", json={"key": "kaputt"}).status_code == 410
        assert Beteiligung.query.filter_by(konto="k-mueller").count() == 1

    def test_ohne_zentrale_gibt_es_das_nicht(self, client):
        assert client.post("/api/zentrale/konto",
                           json={"key": _mit_an("konto-uebergeben", "k-mueller", "k-wagner")}).status_code == 410


def _mit_an(rolle, alt, an):
    """Schlüssel wie die Zentrale ihn zum Übergeben eines Kontos baut (Feld „an“)."""
    def b64(daten):
        return base64.urlsafe_b64encode(daten).rstrip(b"=").decode()

    inhalt = {"v": 1, "app": "challenge-plattform", "rolle": rolle, "id": alt, "name": "", "klassen": [],
              "an": an, "exp": int(time.time()) + 60, "n": secrets.token_urlsafe(12)}
    teil = b64(json.dumps(inhalt).encode())
    return teil + "." + b64(hmac.new(GEHEIMNIS.encode(), teil.encode(), hashlib.sha256).digest())
