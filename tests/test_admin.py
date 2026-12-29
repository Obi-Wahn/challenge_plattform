"""Der Admin-Bereich: Steuerzentrale, Wettbewerbs-Seite und die Knöpfe darauf."""

import re
from datetime import datetime, timedelta

from tests.helpers import csrf_token


def aktion(admin, pfad, quelle="/admin/dashboard", **felder):
    return admin.post(pfad, data={
        "csrf_token": csrf_token(admin, quelle),
        **felder,
    })


class TestZugriffsschutz:
    def test_jede_admin_adresse_verlangt_eine_anmeldung(
            self, flask_app, client, make_challenge):
        """Alle Adressen unter /admin, so wie Flask sie kennt - auch künftige.

        Formulare gehen mit gültigem CSRF-Token hinaus: Ohne Token scheiterte
        die Anfrage schon an CSRF, und die Anmeldung würde gar nicht gefragt.
        """
        challenge = make_challenge()
        token = csrf_token(client, "/login")

        geprueft = []
        for regel in flask_app.url_map.iter_rules():
            if not regel.endpoint.startswith("admin."):
                continue
            pfad = re.sub(r"<[^>]+>", str(challenge.id), regel.rule)
            for methode in sorted(regel.methods - {"HEAD", "OPTIONS"}):
                if methode == "GET":
                    antwort = client.get(pfad)
                else:
                    antwort = client.post(pfad, data={"csrf_token": token})
                anfrage = f"{methode} {pfad}"
                assert antwort.status_code == 302, anfrage
                assert "/admin/login" in antwort.headers["Location"], anfrage
                geprueft.append(anfrage)

        # Steuerzentrale, Formulare, Bewertung, Urkunden, Einstellungen: Die
        # Liste darf nicht still leer bleiben, etwa nach einer Umbenennung.
        assert len(geprueft) >= 40, geprueft
        assert "GET /admin/dashboard" in geprueft
        assert "POST /admin/settings" in geprueft

    def test_das_passwort_wird_zeichenweise_gleich_lang_geprueft(self):
        """secrets.compare_digest statt „==" - dieselbe Zeile, ohne Zeitverrat."""
        from blueprints.auth import passwort_stimmt

        assert passwort_stimmt("geheim", "geheim") is True
        assert passwort_stimmt("geheim", "geheiN") is False
        assert passwort_stimmt("", "geheim") is False
        assert passwort_stimmt(None, "geheim") is False

    def test_falsches_passwort_meldet_nicht_an(self, client):
        antwort = client.post("/admin/login", data={
            "csrf_token": csrf_token(client, "/admin/login"),
            "password": "falsch",
        })

        assert antwort.status_code == 200
        assert "Falsches Passwort" in antwort.get_data(as_text=True)
        assert client.get("/admin/dashboard").status_code == 302

    def test_umlaute_im_passwort_vergleichen_ohne_fehler(self):
        """compare_digest nimmt Zeichenketten nur aus ASCII - verglichen wird in Bytes."""
        from blueprints.auth import passwort_stimmt

        assert passwort_stimmt("Größe2026", "Größe2026") is True
        assert passwort_stimmt("Grösse2026", "Größe2026") is False
        assert passwort_stimmt("äöü", "geheim") is False
        assert passwort_stimmt("🦊", "🦊") is True

    def test_vertippter_umlaut_meldet_falsches_passwort(self, client):
        antwort = client.post("/admin/login", data={
            "csrf_token": csrf_token(client, "/admin/login"),
            "password": "äöü",
        })

        assert antwort.status_code == 200
        assert "Falsches Passwort" in antwort.get_data(as_text=True)

    def test_admin_passwort_mit_umlaut_meldet_an(self, flask_app, client, monkeypatch):
        """Der Starter nimmt beim ersten Start auch „Größe2026“ an."""
        monkeypatch.setitem(flask_app.config, "ADMIN_PASSWORD", "Größe2026")

        antwort = client.post("/admin/login", data={
            "csrf_token": csrf_token(client, "/admin/login"),
            "password": "Größe2026",
        })

        assert antwort.status_code == 302
        assert client.get("/admin/dashboard").status_code == 200


class TestSteuerzentrale:
    def test_zeigt_den_aktuellen_wettbewerb_mit_kennzahlen(
            self, admin, make_challenge, make_task, make_team):
        challenge = make_challenge(title="Scratch-Wettbewerb")
        make_task(challenge)
        make_team(challenge, name="Team Blitz")

        html = admin.get("/admin/dashboard").get_data(as_text=True)

        assert "Scratch-Wettbewerb" in html
        assert "1 Teams" in html
        assert "1 Aufgaben" in html

    def test_zeigt_die_zahl_offener_bewertungen(
            self, admin, make_challenge, make_task, make_team, database):
        from plattform.models import Submission

        challenge = make_challenge()
        task = make_task(challenge)
        team = make_team(challenge, name="Team Blitz")
        database.session.add(Submission(team_id=team.id, task_id=task.id, filename="x.sb3"))
        database.session.commit()

        html = admin.get("/admin/dashboard").get_data(as_text=True)

        assert "1 Bewertungen offen" in html

    def test_ohne_wettbewerb_wird_das_anlegen_angeboten(self, admin, database):
        html = admin.get("/admin/dashboard").get_data(as_text=True)

        assert "Noch kein Wettbewerb angelegt" in html
        assert "Ersten Wettbewerb anlegen" in html

    def test_listet_die_anderen_wettbewerbe_auf(self, admin, make_challenge):
        """Die anderen Wettbewerbe stehen unten - der aktive nur oben.

        Bis September 2026 gab es dafür eine eigene Seite unter
        /admin/challenges. Sie trug nichts, was hier nicht auch Platz hat.
        """
        make_challenge(title="Alter Wettbewerb", active=False)
        make_challenge(title="Aktueller Wettbewerb", active=True)

        html = admin.get("/admin/dashboard").get_data(as_text=True)

        assert "Weitere Wettbewerbe" in html

        unten = html.split("Weitere Wettbewerbe", 1)[1]
        assert "Alter Wettbewerb" in unten
        # Der aktive steht in der Statuszeile oben, nicht noch einmal unten.
        assert "Aktueller Wettbewerb" not in unten.split("Abmelden", 1)[0]

    def test_beendete_stehen_zugeklappt_fuer_sich(self, admin, make_challenge):
        vergangen = datetime.now() - timedelta(days=7)
        make_challenge(title="Alter Wettbewerb", active=False,
                       start_time=vergangen, end_time=vergangen + timedelta(hours=1))
        make_challenge(title="Aktueller Wettbewerb", active=True)

        html = admin.get("/admin/dashboard").get_data(as_text=True)

        assert "Beendet (1)" in html
        # Ein beendeter Wettbewerb lässt sich nicht mehr aktivieren.
        assert "Weitere Wettbewerbe" not in html

    def test_nur_der_aktive_wettbewerb_laeuft(self, admin, make_challenge):
        """„läuft" steht genau einmal auf der Seite: oben in der Statuszeile.

        Ein Wettbewerb ohne Zeiten trug in der Liste dasselbe grüne Abzeichen
        wie der aktive und las sich wie ein zweiter laufender.
        """
        make_challenge(title="Test 2", active=False)
        make_challenge(title="Aktueller Wettbewerb", active=True)

        html = admin.get("/admin/dashboard").get_data(as_text=True)

        assert html.count("🟢 läuft") == 1
        assert "Test 2" in html.split("Weitere Wettbewerbe", 1)[1]

    def test_pausierte_und_geplante_behalten_ihr_abzeichen(
            self, admin, make_challenge):
        """Beides will man wissen, bevor man so einen aktiviert."""
        kuenftig = datetime.now() + timedelta(days=1)
        make_challenge(title="Probelauf", active=False, paused=True)
        make_challenge(title="Nächste Woche", active=False,
                       start_time=kuenftig, end_time=kuenftig + timedelta(hours=1))
        make_challenge(title="Aktueller Wettbewerb", active=True)

        html = admin.get("/admin/dashboard").get_data(as_text=True)

        unten = html.split("Weitere Wettbewerbe", 1)[1]
        assert "⏸ pausiert" in unten
        assert "🕒 geplant" in unten

    def test_wettbewerbs_kachel_nennt_was_dahinter_liegt(self, admin, make_challenge):
        """„Alles auf einen Blick" sagte nicht, wo man den Wettbewerb löscht.

        Name, Zeiten und das Löschen gibt es nur auf der Wettbewerbsseite.
        Wer löschen wollte, musste raten - der Untertitel nennt sie deshalb.
        """
        make_challenge(title="Aktueller Wettbewerb", active=True)

        html = admin.get("/admin/dashboard").get_data(as_text=True)

        assert "Name, Zeiten, Löschen" in html
        assert "alles auf einen Blick" not in html

    def test_einstellungen_stehen_unter_allgemein(self, admin, make_challenge):
        """Die Einstellungen gelten der Installation, nicht diesem Wettbewerb.

        In der Reihe mit Wettbewerb, Teams und Aufgaben las sich die Kachel,
        als gehörte sie zum laufenden Wettbewerb.
        """
        make_challenge(title="Aktueller Wettbewerb", active=True)

        html = admin.get("/admin/dashboard").get_data(as_text=True)

        oben, unten = html.split("Allgemein", 1)
        assert "/admin/settings" not in oben.split("Vorbereitung", 1)[1]
        assert "/admin/settings" in unten

    def test_neuer_wettbewerb_steht_ueber_dem_laufenden(self, admin, make_challenge):
        """Der Knopf gilt allgemein und steht deshalb in der Kopfzeile."""
        make_challenge(title="Aktueller Wettbewerb", active=True)

        html = admin.get("/admin/dashboard").get_data(as_text=True)

        # Die erste event-card auf der Seite ist die Statuszeile.
        assert html.index("/admin/challenges/new") < html.index("event-card")

    def test_alte_uebersichtsseite_leitet_auf_die_steuerzentrale(self, admin):
        antwort = admin.get("/admin/challenges")

        assert antwort.status_code == 302
        assert antwort.headers["Location"].endswith("/admin/dashboard")


class TestWettbewerbsSeite:
    def test_zeigt_aufgaben_und_teams(self, admin, make_challenge, make_task, make_team):
        challenge = make_challenge()
        make_task(challenge, title="Katze läuft im Kreis")
        make_team(challenge, name="Die Pixelpiraten")

        html = admin.get(f"/admin/wettbewerb/{challenge.id}").get_data(as_text=True)

        assert "Katze läuft im Kreis" in html
        assert "Die Pixelpiraten" in html

    def test_nicht_aktiver_wettbewerb_wird_gekennzeichnet(self, admin, make_challenge):
        make_challenge(title="Aktuell", active=True)
        alt = make_challenge(title="Alt", active=False)

        html = admin.get(f"/admin/wettbewerb/{alt.id}").get_data(as_text=True)

        assert "nicht aktiv" in html
        assert "aktivieren" in html.lower()

    def test_unbekannter_wettbewerb_ergibt_404(self, admin, database):
        assert admin.get("/admin/wettbewerb/9999").status_code == 404


class TestWettbewerbBeenden:
    def test_beenden_setzt_die_endzeit(self, admin, make_challenge, database):
        challenge = make_challenge()

        aktion(admin, f"/admin/challenges/{challenge.id}/finish")

        database.session.refresh(challenge)
        assert challenge.end_time is not None
        assert challenge.status() == "finished"
        assert challenge.accepts_submissions is False

    def test_wieder_oeffnen_nimmt_die_endzeit_zurueck(
            self, admin, make_challenge, database):
        challenge = make_challenge(end_time=datetime.now() - timedelta(minutes=1))

        aktion(admin, f"/admin/challenges/{challenge.id}/reopen")

        database.session.refresh(challenge)
        assert challenge.end_time is None
        assert challenge.accepts_submissions is True

    def test_wieder_oeffnen_hebt_auch_eine_pause_auf(
            self, admin, make_challenge, database):
        challenge = make_challenge(end_time=datetime.now() - timedelta(minutes=1),
                                   paused=True)

        aktion(admin, f"/admin/challenges/{challenge.id}/reopen")

        database.session.refresh(challenge)
        assert challenge.paused is False

    def test_beendeter_wettbewerb_zeigt_wieder_oeffnen_statt_beenden(
            self, admin, make_challenge):
        make_challenge(end_time=datetime.now() - timedelta(minutes=1))

        html = admin.get("/admin/dashboard").get_data(as_text=True)

        assert "Wieder öffnen" in html
        assert "Wettbewerb beenden" not in html


class TestPause:
    def test_pausieren_und_fortsetzen(self, admin, make_challenge, database):
        challenge = make_challenge()

        aktion(admin, f"/admin/challenges/{challenge.id}/pause")
        database.session.refresh(challenge)
        assert challenge.paused is True

        aktion(admin, f"/admin/challenges/{challenge.id}/resume")
        database.session.refresh(challenge)
        assert challenge.paused is False


class TestAktivieren:
    def test_aktivieren_braucht_ein_post(self, admin, make_challenge):
        challenge = make_challenge(active=False)

        assert admin.get(f"/admin/challenge/{challenge.id}/activate").status_code == 405

    def test_aktivieren_laesst_den_anderen_aktiv(self, admin, make_challenge, database):
        # Mehrere Lehrkräfte können je einen eigenen Wettbewerb laufen lassen:
        # Aktivieren nimmt den anderen nicht mehr vom Netz.
        from plattform.models import Challenge

        alt = make_challenge(title="Alt", active=True)
        neu = make_challenge(title="Neu", active=False)

        aktion(admin, f"/admin/challenge/{neu.id}/activate")

        assert [c.id for c in Challenge.aktive()] == [alt.id, neu.id]

    def test_aktivieren_ohne_anderen_macht_ihn_zum_aktuellen(self, admin, make_challenge):
        from plattform.models import Challenge

        neu = make_challenge(title="Neu", active=False)
        aktion(admin, f"/admin/challenge/{neu.id}/activate")
        assert Challenge.current().id == neu.id

    def test_deaktivieren(self, admin, make_challenge, database):
        challenge = make_challenge(title="Weg", active=True)
        aktion(admin, f"/admin/challenge/{challenge.id}/deactivate")
        database.session.refresh(challenge)
        assert challenge.active is False


class TestRuecksprung:
    def test_aktion_kehrt_zur_aufrufenden_seite_zurueck(self, admin, make_challenge):
        challenge = make_challenge()

        antwort = aktion(admin, f"/admin/challenges/{challenge.id}/pause",
                         next="/admin/dashboard")

        assert antwort.headers["Location"].endswith("/admin/dashboard")

    def test_umleitung_auf_fremde_adressen_wird_ignoriert(self, admin, make_challenge):
        challenge = make_challenge()

        antwort = aktion(admin, f"/admin/challenges/{challenge.id}/pause",
                         next="https://boese.example/")

        assert "boese.example" not in antwort.headers["Location"]

    def test_protokollloses_ziel_wird_ignoriert(self, admin, make_challenge):
        """//example.com ist für den Browser ebenfalls eine fremde Adresse."""
        challenge = make_challenge()

        antwort = aktion(admin, f"/admin/challenges/{challenge.id}/pause",
                         next="//boese.example/")

        assert "boese.example" not in antwort.headers["Location"]

    def test_der_backslash_zaehlt_wie_ein_schraegstrich(self, admin, make_challenge):
        """Browser machen aus „/\\boese.example" das Ziel „//boese.example"."""
        challenge = make_challenge()

        antwort = aktion(admin, f"/admin/challenges/{challenge.id}/pause",
                         next="/\\boese.example/")

        assert "boese.example" not in antwort.headers["Location"]


class TestWettbewerbAnlegen:
    def test_anlegen_fuehrt_zur_neuen_wettbewerbs_seite(self, admin, database):
        from plattform.models import Challenge

        antwort = admin.post("/admin/challenges/new", data={
            "csrf_token": csrf_token(admin, "/admin/challenges/new"),
            "title": "Neuer Wettbewerb",
        })

        challenge = Challenge.query.filter_by(title="Neuer Wettbewerb").one()
        assert antwort.headers["Location"].endswith(f"/admin/wettbewerb/{challenge.id}")

    def test_zeiten_werden_uebernommen(self, admin, database):
        from plattform.models import Challenge

        admin.post("/admin/challenges/new", data={
            "csrf_token": csrf_token(admin, "/admin/challenges/new"),
            "title": "Mit Zeiten",
            "start_time": "2026-09-20T14:00",
            "end_time": "2026-09-20T16:00",
        })

        challenge = Challenge.query.filter_by(title="Mit Zeiten").one()
        assert challenge.start_time == datetime(2026, 9, 20, 14, 0)
        assert challenge.end_time == datetime(2026, 9, 20, 16, 0)

    def test_unlesbare_zeit_bedeutet_keine_zeit(self, admin, database):
        from plattform.models import Challenge

        admin.post("/admin/challenges/new", data={
            "csrf_token": csrf_token(admin, "/admin/challenges/new"),
            "title": "Krumme Zeit",
            "start_time": "gestern",
        })

        assert Challenge.query.filter_by(title="Krumme Zeit").one().start_time is None

    def test_teams_lassen_sich_uebernehmen(self, admin, make_challenge, make_team, database):
        from plattform.models import Challenge, Team

        alt = make_challenge(title="Alt")
        make_team(alt, name="Die Pixelpiraten", password="geheim")

        admin.post("/admin/challenges/new", data={
            "csrf_token": csrf_token(admin, "/admin/challenges/new"),
            "title": "Neu",
            "copy_teams": "1",
        })

        neu = Challenge.query.filter_by(title="Neu").one()
        uebernommen = Team.query.filter_by(challenge_id=neu.id).all()
        assert [t.name for t in uebernommen] == ["Die Pixelpiraten"]
        assert uebernommen[0].check_password("geheim"), "Passwort ging verloren"
        assert uebernommen[0].id != Team.query.filter_by(challenge_id=alt.id).one().id

    def test_die_namen_fuer_die_urkunde_kommen_mit(
            self, admin, make_challenge, make_team, database):
        """Die Teams sollen sie nicht jedes Mal neu eintippen müssen."""
        from plattform.models import Challenge, Team

        alt = make_challenge(title="Alt")
        team = make_team(alt, name="Die Pixelpiraten")
        team.member_names = "Anna Beispiel\nBen Beispiel"
        team.members_approved = True
        database.session.commit()

        admin.post("/admin/challenges/new", data={
            "csrf_token": csrf_token(admin, "/admin/challenges/new"),
            "title": "Neu",
            "copy_teams": "1",
        })

        neu = Challenge.query.filter_by(title="Neu").one()
        uebernommen = Team.query.filter_by(challenge_id=neu.id).one()
        assert uebernommen.member_list == ["Anna Beispiel", "Ben Beispiel"]

    def test_die_freigabe_der_namen_kommt_nicht_mit(
            self, admin, make_challenge, make_team, database):
        """Wer mitmacht, kann sich geändert haben - also noch einmal ansehen."""
        from plattform.models import Challenge, Team

        alt = make_challenge(title="Alt")
        team = make_team(alt, name="Die Pixelpiraten")
        team.member_names = "Anna Beispiel"
        team.members_approved = True
        database.session.commit()

        admin.post("/admin/challenges/new", data={
            "csrf_token": csrf_token(admin, "/admin/challenges/new"),
            "title": "Neu",
            "copy_teams": "1",
        })

        neu = Challenge.query.filter_by(title="Neu").one()
        assert Team.query.filter_by(challenge_id=neu.id).one().members_approved is False
        assert Team.query.filter_by(challenge_id=alt.id).one().members_approved is True, \
            "Am alten Wettbewerb ändert die Übernahme nichts"

    def test_ohne_haekchen_bleibt_der_wettbewerb_leer(
            self, admin, make_challenge, make_team, database):
        from plattform.models import Challenge, Team

        alt = make_challenge(title="Alt")
        make_team(alt, name="Die Pixelpiraten")

        admin.post("/admin/challenges/new", data={
            "csrf_token": csrf_token(admin, "/admin/challenges/new"),
            "title": "Neu",
        })

        neu = Challenge.query.filter_by(title="Neu").one()
        assert Team.query.filter_by(challenge_id=neu.id).count() == 0


class TestNameDesWettbewerbs:
    def test_ein_name_aus_leerzeichen_legt_keinen_wettbewerb_an(self, admin, database):
        """Das HTML-„required" lässt ein Leerzeichen als Eingabe gelten."""
        from plattform.models import Challenge

        antwort = admin.post("/admin/challenges/new", data={
            "csrf_token": csrf_token(admin, "/admin/challenges/new"),
            "title": "   ",
        }, follow_redirects=True)

        assert Challenge.query.count() == 0
        assert "braucht einen Namen" in antwort.get_data(as_text=True)

    def test_leerzeichen_am_rand_fallen_weg(self, admin, database):
        from plattform.models import Challenge

        admin.post("/admin/challenges/new", data={
            "csrf_token": csrf_token(admin, "/admin/challenges/new"),
            "title": "  Scratch-Wettbewerb  ",
        })

        assert Challenge.query.one().title == "Scratch-Wettbewerb"

    def test_ein_absurd_langer_name_wird_gekuerzt(self, admin, database):
        """SQLite setzt die Spaltenbreite nicht selbst durch."""
        from blueprints.admin import MAX_TITEL
        from plattform.models import Challenge

        admin.post("/admin/challenges/new", data={
            "csrf_token": csrf_token(admin, "/admin/challenges/new"),
            "title": "W" * 5000,
        })

        assert len(Challenge.query.one().title) == MAX_TITEL


class TestWettbewerbLoeschen:
    def test_die_rueckfrage_uebersteht_einen_apostroph_im_namen(
            self, admin, make_challenge):
        """Sonst zerbricht der JavaScript-Text, und es wird ohne Frage gelöscht.

        Der Name gehört deshalb in ein data-Attribut: Dort ist er für den
        Browser immer nur Text und niemals Code.
        """
        challenge = make_challenge(title="Robo's Cup")

        html = admin.get(f"/admin/wettbewerb/{challenge.id}").get_data(as_text=True)

        assert 'data-wettbewerb="Robo&#39;s Cup"' in html
        assert "confirm('Wettbewerb „Robo" not in html

    def test_loeschen_nimmt_aufgaben_teams_und_abgaben_mit(
            self, admin, make_challenge, make_task, make_team, database):
        from plattform.models import Submission, Task, Team

        challenge = make_challenge()
        task = make_task(challenge)
        team = make_team(challenge, name="Team Blitz")
        database.session.add(Submission(team_id=team.id, task_id=task.id, filename="x.sb3"))
        database.session.commit()

        # Token von der Wettbewerbs-Seite: die Liste zeigt für den aktiven
        # Wettbewerb kein Formular und damit kein Token.
        aktion(admin, f"/admin/challenges/{challenge.id}/delete",
               quelle=f"/admin/wettbewerb/{challenge.id}")

        assert Task.query.count() == 0
        assert Team.query.count() == 0
        assert Submission.query.count() == 0


class TestHinweise:
    def test_hinweis_laesst_sich_umschalten(
            self, admin, make_challenge, make_task, database):
        challenge = make_challenge()
        task = make_task(challenge, hint="Nutzt „wiederhole“.")

        assert task.hint_visible in (False, None)

        aktion(admin, f"/admin/tasks/{task.id}/toggle_hint",
               quelle=f"/admin/challenges/{challenge.id}/tasks")

        database.session.refresh(task)
        assert task.hint_visible is True

    def test_verborgener_hinweis_steht_nicht_auf_der_teamseite(
            self, make_challenge, make_task, logged_in_team):
        challenge = make_challenge()
        make_task(challenge, hint="Geheimtipp")
        client, _team = logged_in_team(challenge)

        assert "Geheimtipp" not in client.get("/challenge").get_data(as_text=True)

    def test_freigeschalteter_hinweis_steht_auf_der_teamseite(
            self, make_challenge, make_task, logged_in_team):
        challenge = make_challenge()
        make_task(challenge, hint="Geheimtipp", hint_visible=True)
        client, _team = logged_in_team(challenge)

        assert "Geheimtipp" in client.get("/challenge").get_data(as_text=True)

    def test_knopfreihe_fluchtet_auch_ohne_hinweis(
            self, admin, make_challenge, make_task):
        challenge = make_challenge()
        make_task(challenge, title="Mit Tipp", hint="Nutzt „wiederhole“.")
        make_task(challenge, title="Ohne Tipp")

        seite = admin.get(
            f"/admin/challenges/{challenge.id}/tasks").get_data(as_text=True)

        # Der Umschalter ist in beiden Zuständen gleich breit (das längere
        # Wort hält unsichtbar die Breite), und wo es nichts umzuschalten
        # gibt, hält ein Platzhalter die Lücke. Sonst stünden Bearbeiten,
        # Sichern und Löschen von Zeile zu Zeile an anderer Stelle.
        assert seite.count("aufgaben-tipp-platz") == 1
        assert seite.count("aufgaben-tipp-luecke") == 1


class TestEinstellungen:
    def test_name_und_untertitel_werden_gespeichert(self, admin, client, database):
        from plattform.models import Settings

        admin.post("/admin/settings", data={
            "csrf_token": csrf_token(admin, "/admin/settings"),
            "site_name": "Calliope-Wettbewerb",
            "tagline": "Wir programmieren den Calliope",
        })

        settings = Settings.get()
        assert settings.site_name == "Calliope-Wettbewerb"
        assert settings.tagline == "Wir programmieren den Calliope"
        assert "Calliope-Wettbewerb" in client.get("/").get_data(as_text=True)


class TestAdminEinstieg:
    """/admin ist die Adresse, die in der Anleitung steht."""

    def test_ohne_anmeldung_fuehrt_admin_zur_anmeldung(self, client, database):
        antwort = client.get("/admin", follow_redirects=True)

        assert antwort.status_code == 200
        assert ("Anmeldung für Admin und Bewertungszugang"
                in antwort.get_data(as_text=True))
        assert 'name="password"' in antwort.get_data(as_text=True)

    def test_angemeldet_fuehrt_admin_zur_steuerzentrale(self, admin, make_challenge):
        make_challenge(title="Scratch-Wettbewerb")

        antwort = admin.get("/admin", follow_redirects=True)

        assert antwort.status_code == 200
        assert "Steuerzentrale" in antwort.get_data(as_text=True)

    def test_auch_mit_schraegstrich(self, admin, make_challenge):
        make_challenge()

        antwort = admin.get("/admin/", follow_redirects=True)

        assert "Steuerzentrale" in antwort.get_data(as_text=True)


class TestKeineCountdownSeite:
    """Kein Text im Adminbereich darf eine Seite nennen, die es nicht gibt.

    Die eigene Countdown-Seite ist entfallen; die Restzeit steht als Leiste auf
    der Teamseite und über der Rangliste. Die Hinweistexte der Formulare
    erklärten sie aber weiter - und schickten die Lehrkraft damit auf die Suche
    nach einer Seite, die sie nicht findet.
    """

    # Jede Seite, auf der die Lehrkraft einen Wettbewerb einrichtet oder
    # ansieht: Dort standen die vier Sätze.
    def seiten(self, challenge):
        return [
            "/admin/dashboard",
            "/admin/challenges",
            "/admin/challenges/new",
            f"/admin/wettbewerb/{challenge.id}",
            f"/admin/challenges/{challenge.id}/edit",
            f"/admin/challenges/{challenge.id}/tasks",
        ]

    def test_keine_seite_nennt_sie(self, admin, make_challenge):
        challenge = make_challenge(title="Scratch-Wettbewerb")

        for pfad in self.seiten(challenge):
            html = admin.get(pfad).get_data(as_text=True)
            assert "Countdown" not in html, f"{pfad} nennt die Countdown-Seite noch"

    def test_auch_der_hinweis_beim_nicht_aktiven_wettbewerb_nicht(
            self, admin, make_challenge):
        """Der Hinweis zählt auf, was immer den aktiven Wettbewerb zeigt."""
        alt = make_challenge(title="Wettbewerb von damals", active=False)
        make_challenge(title="Der aktive")

        html = admin.get(f"/admin/wettbewerb/{alt.id}").get_data(as_text=True)

        assert "Dieser Wettbewerb ist nicht aktiv" in html
        assert "Countdown" not in html

    def test_das_formular_erklaert_die_startzeit_ueber_die_restzeit_leiste(
            self, admin, database):
        html = admin.get("/admin/challenges/new").get_data(as_text=True)

        assert "Restzeit-Leiste" in html

    def test_der_hinweis_zum_namen_nennt_die_heutigen_stellen(
            self, admin, make_challenge):
        """Seit dem eigenen Namen je Wettbewerb sind es mehr als vier Stellen."""
        challenge = make_challenge()

        for pfad in ("/admin/challenges/new",
                     f"/admin/challenges/{challenge.id}/edit"):
            html = admin.get(pfad).get_data(as_text=True)
            for stelle in ("Startseite", "Teamseite", "Rangliste", "Urkunden",
                           "Browsertitel", "Fußzeile"):
                assert stelle in html, f"{pfad} nennt {stelle} nicht"
