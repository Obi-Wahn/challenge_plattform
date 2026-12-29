"""Mehrere Wettbewerbe gleichzeitig.

Gewünscht von Tobias am 29.12.2026: Mehrere Lehrkräfte lassen je einen
eigenen Wettbewerb laufen. Jeder hat eine eigene Adresse mit kurzem Code
(/w/<Code>), die die Lehrkraft als QR-Code zeigt. Laufen mehrere und hat ein
Browser noch keinen gewählt, fragt die Startseite, welcher es sein soll.
Läuft nur einer, bleibt alles wie bisher.
"""

import io
import re

import pytest

from tests.helpers import csrf_token


def zwei(make_challenge):
    a = make_challenge(title="Scratch-Rallye", active=True)
    b = make_challenge(title="Calliope-Cup", active=True)
    return a, b


class TestCode:
    def test_jeder_wettbewerb_bekommt_einen(self, make_challenge):
        from plattform.models import CODE_LAENGE, CODE_ZEICHEN

        a, b = zwei(make_challenge)
        for c in (a, b):
            assert len(c.code) == CODE_LAENGE
            assert set(c.code) <= set(CODE_ZEICHEN)
        assert a.code != b.code

    def test_klein_geschrieben_passt_er_auch(self, client, make_challenge):
        a, b = zwei(make_challenge)
        client.get(f"/w/{b.code.lower()}")
        assert "Calliope-Cup" in client.get("/").get_data(as_text=True)

    def test_der_start_traegt_fehlende_nach(self, database, make_challenge):
        from sqlalchemy import text

        from plattform.migrationen import ensure_challenge_codes
        from plattform.models import Challenge

        a = make_challenge()
        database.session.execute(text("UPDATE challenges SET code = NULL"))
        database.session.commit()
        ensure_challenge_codes()
        database.session.expire_all()
        assert database.session.get(Challenge, a.id).code


class TestStartseite:
    def test_ein_wettbewerb_wie_bisher(self, client, make_challenge):
        make_challenge(title="Scratch-Rallye")
        html = client.get("/").get_data(as_text=True)
        assert "Neues Team registrieren" in html
        assert "Welcher Wettbewerb?" not in html
        assert "/w/" not in html

    def test_mehrere_zeigen_die_auswahl(self, client, make_challenge):
        a, b = zwei(make_challenge)
        html = client.get("/").get_data(as_text=True)
        assert "Welcher Wettbewerb?" in html
        assert f'href="/w/{a.code}"' in html and f'href="/w/{b.code}"' in html
        assert "Neues Team registrieren" not in html

    def test_die_adresse_waehlt_ihn(self, client, make_challenge):
        a, b = zwei(make_challenge)
        antwort = client.get(f"/w/{b.code}")
        assert antwort.status_code == 302
        html = client.get("/").get_data(as_text=True)
        assert "Calliope-Cup" in html and "Neues Team registrieren" in html
        # Abtippen und QR-Code führen dann direkt in diesen Wettbewerb.
        assert f"/w/{b.code}" in html
        assert "Anderen Wettbewerb wählen" in html

    def test_unbekannter_code(self, client, make_challenge):
        zwei(make_challenge)
        antwort = client.get("/w/ZZZZ")
        assert antwort.status_code == 404
        assert "gibt es nicht" in antwort.get_data(as_text=True)

    def test_nicht_aktiver_wettbewerb_ist_nicht_zu_waehlen(self, client, make_challenge):
        make_challenge(title="Läuft")
        alt = make_challenge(title="Von damals", active=False)
        assert client.get(f"/w/{alt.code}").status_code == 404

    def test_deaktiviert_faellt_die_wahl_weg(self, client, make_challenge, database):
        a, b = zwei(make_challenge)
        c = make_challenge(title="Dritter", active=True)
        client.get(f"/w/{b.code}")
        b.active = False
        database.session.commit()
        assert "Welcher Wettbewerb?" in client.get("/").get_data(as_text=True)
        assert c.title in client.get("/wettbewerbe").get_data(as_text=True)


class TestTeams:
    def test_registrieren_im_gewaehlten(self, client, make_challenge):
        from plattform.models import Team

        a, b = zwei(make_challenge)
        client.get(f"/w/{b.code}")
        client.post("/", data={"csrf_token": csrf_token(client, "/"),
                               "team": "Die Füchse", "password": "geheim1"})
        assert Team.query.one().challenge_id == b.id
        assert "Calliope-Cup" in client.get("/challenge").get_data(as_text=True)

    def test_gleicher_teamname_in_beiden(self, client, flask_app, make_challenge):
        from plattform.models import Team

        a, b = zwei(make_challenge)
        for c in (a, b):
            browser = flask_app.test_client()
            browser.get(f"/w/{c.code}")
            browser.post("/", data={"csrf_token": csrf_token(browser, "/"),
                                    "team": "Die Füchse", "password": "geheim1"})
        assert sorted(t.challenge_id for t in Team.query.all()) == [a.id, b.id]

    def test_anmelden_fragt_erst_nach_dem_wettbewerb(self, client, make_challenge):
        a, b = zwei(make_challenge)
        html = client.get("/login").get_data(as_text=True)
        assert "Welcher Wettbewerb?" in html
        assert f"/w/{a.code}?weiter=anmelden" in html

    def test_angemeldetes_team_bleibt_in_seinem(self, logged_in_team, make_challenge):
        a, b = zwei(make_challenge)
        client, _team = logged_in_team(a)
        # Ohne gewählten Wettbewerb gälte keiner - das Team gehört aber zu a.
        with client.session_transaction() as sitzung:
            sitzung.pop("wettbewerb", None)
        assert "Scratch-Rallye" in client.get("/challenge").get_data(as_text=True)

    def test_andere_adresse_meldet_das_team_ab(self, logged_in_team, make_challenge):
        a, b = zwei(make_challenge)
        client, _team = logged_in_team(a)
        client.get(f"/w/{b.code}")
        assert client.get("/challenge").status_code == 302


class TestRangliste:
    def test_je_wettbewerb(self, client, make_challenge, make_team):
        a, b = zwei(make_challenge)
        make_team(a, name="Team Ahorn")
        make_team(b, name="Team Birke")
        client.get(f"/w/{a.code}/rangliste", follow_redirects=True)
        html = client.get("/scoreboard").get_data(as_text=True)
        assert "Team Ahorn" in html and "Team Birke" not in html

    def test_ohne_wahl_die_auswahl(self, client, make_challenge):
        a, b = zwei(make_challenge)
        html = client.get("/scoreboard").get_data(as_text=True)
        assert f"/w/{a.code}?weiter=rangliste" in html


class TestVerwaltung:
    def test_aktivieren_laesst_den_anderen_laufen(self, admin, make_challenge, database):
        from plattform.models import Challenge

        a = make_challenge(title="A")
        b = make_challenge(title="B", active=False)
        admin.post(f"/admin/challenge/{b.id}/activate",
                   data={"csrf_token": csrf_token(admin, "/admin/dashboard")})
        assert {c.id for c in Challenge.aktive()} == {a.id, b.id}

    def test_wettbewerbsseite_zeigt_adresse_und_qr(self, admin, make_challenge):
        a, b = zwei(make_challenge)
        html = admin.get(f"/admin/wettbewerb/{b.id}").get_data(as_text=True)
        assert f"/w/{b.code}" in html
        assert "QR-Code zeigen" in html
        assert "data:image/png;base64," in html

    def test_steuerzentrale_folgt_der_wahl(self, admin, make_challenge):
        a, b = zwei(make_challenge)
        html = admin.get(f"/admin/dashboard?wettbewerb={b.id}").get_data(as_text=True)
        kopf = html.split("wettbewerb-bereich", 1)[0]
        assert "Calliope-Cup" in kopf
        # Gemerkt: Ohne Angabe bleibt es bei b.
        html = admin.get("/admin/dashboard").get_data(as_text=True)
        assert "Calliope-Cup" in html.split("wettbewerb-bereich", 1)[0]
        assert "Hier steuern" in html

    def test_teams_und_bewertung_je_wettbewerb(self, admin, make_challenge, make_team):
        a, b = zwei(make_challenge)
        make_team(a, name="Team Ahorn")
        make_team(b, name="Team Birke")
        html = admin.get(f"/admin/teams?wettbewerb={b.id}").get_data(as_text=True)
        assert "Team Birke" in html and "Team Ahorn" not in html


class TestEinstellungenJeWettbewerb:
    def speichern(self, admin, challenge, **felder):
        pfad = f"/admin/challenges/{challenge.id}/einstellungen"
        daten = {"csrf_token": csrf_token(admin, pfad), "signature_font": "caveat",
                 "certificate_orientation": "landscape", **felder}
        return admin.post(pfad, data=daten)

    def test_ohne_eigene_gelten_die_einstellungen(self, make_challenge):
        from plattform.models import Settings

        a = make_challenge()
        Settings.get().signature_name = "Herr Wagner"
        assert a.einstellung("signature_name") == "Herr Wagner"

    def test_aufgabentitel_nur_in_diesem(self, admin, client, make_challenge, make_task,
                                         make_team):
        a, b = zwei(make_challenge)
        make_task(a, title="Katze")
        make_task(b, title="Rakete")
        make_team(a, name="Team Ahorn")
        make_team(b, name="Team Birke")
        self.speichern(admin, a)  # ohne Häkchen: nur die Nummer
        client.get(f"/w/{a.code}")
        assert "<span class=\"ranglisten-aufgabe\">A1: Katze" not in client.get("/scoreboard").get_data(as_text=True)
        client.get(f"/w/{b.code}")
        assert "A1: Rakete" in client.get("/scoreboard").get_data(as_text=True)

    def test_namen_eintragen_nur_in_diesem(self, admin, make_challenge, logged_in_team):
        a, b = zwei(make_challenge)
        self.speichern(admin, a, member_names_enabled="1", scoreboard_task_titles="1")
        team_a, _ = logged_in_team(a, name="Team Ahorn")
        team_b, _ = logged_in_team(b, name="Team Birke")
        assert 'name="member_names"' in team_a.get("/challenge").get_data(as_text=True)
        assert 'name="member_names"' not in team_b.get("/challenge").get_data(as_text=True)

    def test_unterschrift_je_wettbewerb(self, admin, make_challenge, make_team, database):
        a, b = zwei(make_challenge)
        make_team(a, name="Team Ahorn")
        self.speichern(admin, a, signature_name="Frau Müller", signature_font="print")
        database.session.refresh(a)
        assert a.signature_name == "Frau Müller"
        assert b.einstellung("signature_name") == ""
        html = admin.get(f"/admin/urkunden?wettbewerb={a.id}").get_data(as_text=True)
        assert "Frau Müller" in html


class TestBewertungJeWettbewerb:
    PASSWORT = "nur-rallye-26"

    @pytest.fixture
    def zwei_mit_abgaben(self, make_challenge, make_task, logged_in_team):
        from plattform.models import Submission

        a, b = zwei(make_challenge)
        abgaben = []
        for c, name in ((a, "Team Ahorn"), (b, "Team Birke")):
            task = make_task(c, title="Aufgabe", allowed_extension=".py")
            client, _ = logged_in_team(c, name=name)
            client.post(f"/submit/{task.id}", data={
                "csrf_token": csrf_token(client, "/"),
                "file": (io.BytesIO(b"print(1)"), "loesung.py"),
            }, content_type="multipart/form-data")
            abgaben.append(Submission.query.filter(Submission.task_id == task.id).one())
        return a, b, abgaben

    def test_eigenes_passwort_zeigt_nur_diesen(self, admin, flask_app, zwei_mit_abgaben):
        a, b, (abgabe_a, abgabe_b) = zwei_mit_abgaben
        pfad = f"/admin/challenges/{a.id}/einstellungen"
        admin.post(pfad, data={"csrf_token": csrf_token(admin, pfad),
                               "review_password": self.PASSWORT})

        bewerter = flask_app.test_client()
        antwort = bewerter.post("/admin/login", data={
            "csrf_token": csrf_token(bewerter, "/admin/login"), "password": self.PASSWORT})
        assert antwort.headers["Location"].endswith("/admin/submissions")

        html = bewerter.get("/admin/submissions").get_data(as_text=True)
        assert "Team Ahorn" in html and "Team Birke" not in html
        assert bewerter.get(f"/admin/download/{abgabe_a.id}").status_code == 200
        assert bewerter.get(f"/admin/download/{abgabe_b.id}").status_code == 404

    def test_abschalten_meldet_ab(self, admin, flask_app, zwei_mit_abgaben):
        a, _b, _ = zwei_mit_abgaben
        pfad = f"/admin/challenges/{a.id}/einstellungen"
        admin.post(pfad, data={"csrf_token": csrf_token(admin, pfad),
                               "review_password": self.PASSWORT})
        bewerter = flask_app.test_client()
        bewerter.post("/admin/login", data={
            "csrf_token": csrf_token(bewerter, "/admin/login"), "password": self.PASSWORT})
        admin.post(f"/admin/challenges/{a.id}/bewertungszugang-abschalten",
                   data={"csrf_token": csrf_token(admin, pfad)})
        assert bewerter.get("/admin/submissions").status_code == 302


class TestOrdnerJeWettbewerb:
    def test_abgabe_liegt_im_ordner_des_wettbewerbs(self, make_challenge, make_task,
                                                     logged_in_team, flask_app):
        from plattform.models import Submission

        a, b = zwei(make_challenge)
        task = make_task(b, allowed_extension=".py")
        client, team = logged_in_team(b)
        client.post(f"/submit/{task.id}", data={
            "csrf_token": csrf_token(client, "/"),
            "file": (io.BytesIO(b"print(1)"), "x.py"),
        }, content_type="multipart/form-data")
        abgabe = Submission.query.one()
        assert re.fullmatch(rf"wettbewerbe/{b.id}/{team.id}/task_{task.id}_x\.py", abgabe.filename)

    def test_der_start_laesst_den_ordner_in_ruhe(self):
        from plattform.migrationen import gedeuteter_ablageort
        assert gedeuteter_ablageort("wettbewerbe/2/7/task_3_x.py") is None
