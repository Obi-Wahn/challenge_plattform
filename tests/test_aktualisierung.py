"""Die Teamseite merkt von selbst, wenn sie veraltet ist.

Vorher fragte die Wettbewerbsseite den Server nach dem Laden nie wieder etwas:
Der einzige Zeitgeber zeichnete die Uhr. Drückte die Lehrkraft ⏸ Pause, sah ein
Team mit offener Seite davon nichts, bis es selbst neu lud - ohne einen Anlass
dazu zu haben.

Jetzt liefert der Server eine kurze Kennung dessen mit, was die Seite zeigt
(`seitenstand()`), und die Seite fragt sie im Takt nach. Ist sie eine andere
geworden, lädt die Seite neu. Diese Tests prüfen die Kennung und die Route, die
sie ausgibt - was der Browser daraus macht, steht in challenge.html.

Neue Punkte, neues Feedback und eine freigegebene Korrektur laden die Seite
nicht neu, sie melden sich mit einem Knopf. Dafür nennt die Route je Aufgabe
kurze Kennungen (`rueckmeldungen()`).
"""

from datetime import datetime, timedelta

import pytest

from tests.helpers import csrf_token


def frisch(challenge):
    """Den Wettbewerb neu aus der Datenbank holen."""
    from plattform.extensions import db
    from plattform.models import Challenge

    db.session.expire_all()
    return db.session.get(Challenge, challenge.id)


def stand_von(challenge):
    """Die Kennung, wie der Server sie gerade bilden würde."""
    from blueprints.challenge import seitenstand
    from plattform.extensions import db

    db.session.expire_all()
    return seitenstand(challenge)


def geholter_stand(client):
    """Die Kennung, wie ein offener Browser sie über die Route bekommt."""
    antwort = client.get("/challenge/stand")
    assert antwort.status_code == 200
    return antwort.get_json()


class TestDieStandRoute:
    def test_ohne_anmeldung_sagt_sie_es(self, client, make_challenge):
        """Kein angemeldetes Team heißt: Diese Seite gehört auf die Startseite."""
        make_challenge(start_time=datetime.now() - timedelta(minutes=5))

        daten = geholter_stand(client)

        assert daten == {"angemeldet": False}

    def test_ohne_wettbewerb_sagt_sie_es_auch(self, client):
        """Auch ohne jeden Wettbewerb antwortet sie, statt zu scheitern."""
        daten = geholter_stand(client)

        assert daten == {"angemeldet": False}

    def test_ein_angemeldetes_team_bekommt_den_stand(self, make_challenge, logged_in_team):
        challenge = make_challenge(start_time=datetime.now() - timedelta(minutes=5))
        client, _ = logged_in_team(challenge)

        daten = geholter_stand(client)

        assert daten["angemeldet"] is True
        assert daten["stand"] == stand_von(challenge)

    def test_die_antwort_wird_nicht_zwischengespeichert(self, make_challenge, logged_in_team):
        """Eine gecachte Antwort wäre das Gegenteil des Zwecks."""
        challenge = make_challenge(start_time=datetime.now() - timedelta(minutes=5))
        client, _ = logged_in_team(challenge)

        antwort = client.get("/challenge/stand")

        assert antwort.headers["Cache-Control"] == "no-store"

    def test_nach_dem_loeschen_des_wettbewerbs_gilt_die_anmeldung_nicht_mehr(
        self, admin, make_challenge, logged_in_team
    ):
        """Der Fall, in dem die Seite auf die Startseite gehört."""
        challenge = make_challenge(start_time=datetime.now() - timedelta(minutes=5))
        client, _ = logged_in_team(challenge)
        assert geholter_stand(client)["angemeldet"] is True

        admin.post(f"/admin/challenges/{challenge.id}/delete", data={
            "csrf_token": csrf_token(admin, "/admin/challenges/new"),
        })

        assert geholter_stand(client) == {"angemeldet": False}


class TestWasDenStandAendert:
    """Alles hier ist ein Grund, die offene Seite eines Teams neu zu laden."""

    def test_die_pause(self, admin, make_challenge):
        challenge = make_challenge(
            start_time=datetime.now() - timedelta(minutes=5),
            end_time=datetime.now() + timedelta(minutes=30),
        )
        vorher = stand_von(challenge)

        admin.post(f"/admin/challenges/{challenge.id}/pause", data={
            "csrf_token": csrf_token(admin, "/admin/challenges/new"),
        })

        assert frisch(challenge).paused, "Der Wettbewerb wurde gar nicht pausiert"
        assert stand_von(challenge) != vorher

    def test_das_fortsetzen(self, admin, make_challenge):
        challenge = make_challenge(
            start_time=datetime.now() - timedelta(minutes=5),
            end_time=datetime.now() + timedelta(minutes=30),
            paused=True,
            paused_at=datetime.now(),
        )
        pausiert = stand_von(challenge)

        admin.post(f"/admin/challenges/{challenge.id}/resume", data={
            "csrf_token": csrf_token(admin, "/admin/challenges/new"),
        })

        assert not frisch(challenge).paused, "Die Pause läuft noch"
        assert stand_von(challenge) != pausiert

    def test_ein_freigeschalteter_hinweis(self, admin, make_challenge, make_task):
        """Das war bisher die Zeile in der Anleitung, die nicht stimmte."""
        challenge = make_challenge(start_time=datetime.now() - timedelta(minutes=5))
        task = make_task(challenge, hint="Schau dir die Schleife an.")
        vorher = stand_von(challenge)

        admin.post(f"/admin/tasks/{task.id}/toggle_hint", data={
            "csrf_token": csrf_token(admin, "/admin/challenges/new"),
        })

        from plattform.extensions import db
        from plattform.models import Task
        db.session.expire_all()
        assert db.session.get(Task, task.id).hint_visible, "Der Hinweis ist nicht frei"
        assert stand_von(challenge) != vorher

    def test_eine_neue_aufgabe(self, make_challenge, make_task):
        challenge = make_challenge(start_time=datetime.now() - timedelta(minutes=5))
        make_task(challenge, title="Erste")
        vorher = stand_von(challenge)

        make_task(challenge, title="Zweite")

        assert stand_von(challenge) != vorher

    def test_eine_neue_dauer(self, admin, make_challenge):
        """Die Uhr im Browser weiß nichts von einer verschobenen Endzeit."""
        challenge = make_challenge(start_time=datetime.now() - timedelta(minutes=5),
                                   end_time=datetime.now() + timedelta(minutes=10))
        vorher = stand_von(challenge)

        admin.post(f"/admin/challenges/{challenge.id}/jetzt-starten", data={
            "csrf_token": csrf_token(admin, "/admin/challenges/new"),
            "duration_minutes": "45",
        })

        neu = frisch(challenge)
        assert neu.duration_minutes == 45, "Die Dauer wurde nicht gesetzt"
        assert stand_von(challenge) != vorher

    def test_das_ende_des_wettbewerbs(self, admin, make_challenge):
        challenge = make_challenge(start_time=datetime.now() - timedelta(minutes=5),
                                   end_time=datetime.now() + timedelta(minutes=30))
        vorher = stand_von(challenge)

        admin.post(f"/admin/challenges/{challenge.id}/finish", data={
            "csrf_token": csrf_token(admin, "/admin/challenges/new"),
        })

        assert frisch(challenge).status() == "finished", "Der Wettbewerb läuft noch"
        assert stand_von(challenge) != vorher


class TestWasDenStandNichtAendert:
    """Ein Neuladen mitten im Arbeiten kostet mehr, als es hier brächte."""

    def test_eine_bewertung_nicht(self, admin, make_challenge, make_task,
                                  logged_in_team, upload):
        challenge = make_challenge(start_time=datetime.now() - timedelta(minutes=5))
        task = make_task(challenge)
        client, _ = logged_in_team(challenge)
        client.post(f"/submit/{task.id}", data={
            "csrf_token": csrf_token(client, "/challenge"),
            "file": upload(),
        }, content_type="multipart/form-data")

        from plattform.models import Submission
        submission = Submission.query.first()
        vorher = stand_von(challenge)

        admin.post("/admin/submissions", data={
            "csrf_token": csrf_token(admin, "/admin/challenges/new"),
            "submission_id": str(submission.id),
            "points": "8",
            "feedback": "Schön gemacht.",
        })

        from plattform.extensions import db
        db.session.expire_all()
        bewertet = db.session.get(Submission, submission.id)
        assert bewertet.points == 8, "Die Abgabe wurde gar nicht bewertet"
        assert stand_von(challenge) == vorher

    def test_das_bloße_vergehen_von_zeit_nicht(self, make_challenge):
        """Sonst lüde die Seite im Takt neu, ohne dass sich etwas getan hat."""
        challenge = make_challenge(start_time=datetime.now() - timedelta(minutes=5),
                                   end_time=datetime.now() + timedelta(minutes=30))

        assert stand_von(challenge) == stand_von(challenge)

    def test_die_pause_und_das_fortsetzen_heben_sich_auf(self, admin, make_challenge):
        """Nach der Pause steht wieder derselbe Stand wie davor - bis auf die
        verschobene Endzeit, die ja gerade mitzählt."""
        challenge = make_challenge(start_time=datetime.now() - timedelta(minutes=5))
        vorher = stand_von(challenge)

        token = csrf_token(admin, "/admin/challenges/new")
        admin.post(f"/admin/challenges/{challenge.id}/pause", data={"csrf_token": token})
        admin.post(f"/admin/challenges/{challenge.id}/resume", data={"csrf_token": token})

        assert stand_von(challenge) == vorher


class TestDieSeiteBringtDieAbfrageMit:
    def test_der_stand_steht_in_der_seite(self, make_challenge, logged_in_team):
        challenge = make_challenge(start_time=datetime.now() - timedelta(minutes=5))
        client, _ = logged_in_team(challenge)

        html = client.get("/challenge").get_data(as_text=True)

        assert stand_von(challenge) in html
        assert "/challenge/stand" in html

    def test_auch_ohne_gesetzte_zeit(self, make_challenge, logged_in_team):
        """Die Abfrage hängt nicht an der Uhr: Ohne Zeit gibt es keine, die
        Pause muss aber trotzdem ankommen."""
        challenge = make_challenge()
        client, _ = logged_in_team(challenge)

        html = client.get("/challenge").get_data(as_text=True)

        assert "/challenge/stand" in html


class TestDerPausenkasten:
    def test_er_steht_in_der_pause_auf_der_seite(self, make_challenge, logged_in_team):
        challenge = make_challenge(
            start_time=datetime.now() - timedelta(minutes=5),
            end_time=datetime.now() + timedelta(minutes=30),
            paused=True,
            paused_at=datetime.now(),
        )
        client, _ = logged_in_team(challenge)

        html = client.get("/challenge").get_data(as_text=True)

        assert "pause-kasten" in html
        assert "Kurze Pause" in html

    def test_ohne_pause_fehlt_er(self, make_challenge, logged_in_team):
        challenge = make_challenge(start_time=datetime.now() - timedelta(minutes=5))
        client, _ = logged_in_team(challenge)

        html = client.get("/challenge").get_data(as_text=True)

        assert "pause-kasten" not in html

    def test_die_aufgaben_bleiben_in_der_pause_lesbar(self, make_challenge, make_task,
                                                     logged_in_team):
        """Die bewusste Entscheidung gegen einen blockierenden Vollbildschirm:
        nachdenken und nachlesen darf ein Team, nur abgeben nicht."""
        challenge = make_challenge(start_time=datetime.now() - timedelta(minutes=5),
                                   paused=True, paused_at=datetime.now())
        make_task(challenge, title="Hüpfende Katze")
        client, _ = logged_in_team(challenge)

        html = client.get("/challenge").get_data(as_text=True)

        assert "Hüpfende Katze" in html
        assert "pause-kasten" in html


def abgeben(client, task, upload, inhalt=b"projektdatei"):
    client.post(f"/submit/{task.id}", data={
        "csrf_token": csrf_token(client, "/challenge"),
        "file": upload(inhalt),
    }, content_type="multipart/form-data")


def abgabe_zu(task):
    from plattform.extensions import db
    from plattform.models import Submission

    db.session.expire_all()
    return Submission.query.filter_by(task_id=task.id).one()


def bewerten(admin, task, punkte="8", feedback="Fast richtig."):
    admin.post("/admin/submissions", data={
        "csrf_token": csrf_token(admin, "/admin/challenges/new"),
        "submission_id": str(abgabe_zu(task).id),
        "points": punkte,
        "feedback": feedback,
    })
    assert abgabe_zu(task).points == int(punkte), "Die Abgabe wurde gar nicht bewertet"


def freigabe_umschalten(admin, task):
    admin.post(f"/admin/submissions/{abgabe_zu(task).id}/allow_resubmit", data={
        "csrf_token": csrf_token(admin, "/admin/challenges/new"),
    })


class TestNeueRueckmeldungen:
    """Sie laden die Seite nicht neu, sie melden sich."""

    @pytest.fixture
    def aufgabe(self, make_challenge, make_task):
        challenge = make_challenge(start_time=datetime.now() - timedelta(minutes=5))
        return make_task(challenge)

    @pytest.fixture
    def team(self, aufgabe, logged_in_team, upload):
        """Ein Team, das die Aufgabe schon abgegeben hat."""
        client, _ = logged_in_team(aufgabe.challenge)
        abgeben(client, aufgabe, upload)
        return client

    def kennungen(self, client, aufgabe):
        return geholter_stand(client)["rueckmeldungen"].get(str(aufgabe.id), [])

    def test_eine_unbewertete_abgabe_meldet_nichts(self, team):
        assert geholter_stand(team)["rueckmeldungen"] == {}

    def test_eine_bewertung_meldet_sich(self, admin, team, aufgabe):
        bewerten(admin, aufgabe)

        assert len(self.kennungen(team, aufgabe)) == 1

    def test_null_punkte_ohne_feedback_melden_sich_auch(self, admin, team, aufgabe):
        bewerten(admin, aufgabe, punkte="0", feedback="")

        assert len(self.kennungen(team, aufgabe)) == 1

    @pytest.mark.parametrize("neu", [
        {"punkte": "9"}, {"feedback": "Jetzt fehlt nur noch der Ton."},
    ])
    def test_geaenderte_punkte_oder_feedback_melden_sich_neu(
        self, admin, team, aufgabe, neu
    ):
        bewerten(admin, aufgabe)
        vorher = self.kennungen(team, aufgabe)

        bewerten(admin, aufgabe, **neu)

        assert self.kennungen(team, aufgabe) != vorher

    def test_dieselbe_bewertung_noch_einmal_meldet_nichts_neues(self, admin, team, aufgabe):
        bewerten(admin, aufgabe)
        vorher = self.kennungen(team, aufgabe)

        bewerten(admin, aufgabe)

        assert self.kennungen(team, aufgabe) == vorher

    def test_eine_freigegebene_korrektur_kommt_dazu(self, admin, team, aufgabe):
        bewerten(admin, aufgabe)
        vorher = self.kennungen(team, aufgabe)

        freigabe_umschalten(admin, aufgabe)

        jetzt = self.kennungen(team, aufgabe)
        assert len(jetzt) == 2
        assert set(vorher) < set(jetzt)

    def test_eine_zurueckgenommene_freigabe_meldet_nichts_neues(self, admin, team, aufgabe):
        bewerten(admin, aufgabe)
        vorher = self.kennungen(team, aufgabe)

        freigabe_umschalten(admin, aufgabe)
        freigabe_umschalten(admin, aufgabe)

        assert self.kennungen(team, aufgabe) == vorher

    def test_dieselben_punkte_fuer_eine_korrektur_melden_sich_neu(
        self, admin, team, aufgabe, upload
    ):
        """Das Team wartet auf eine Antwort zur neuen Fassung - auch wenn sie
        genauso ausfällt wie die zur alten."""
        bewerten(admin, aufgabe)
        vorher = self.kennungen(team, aufgabe)
        freigabe_umschalten(admin, aufgabe)
        abgeben(team, aufgabe, upload, b"neue Fassung")
        assert self.kennungen(team, aufgabe) == [], "Die alte Bewertung gilt noch"

        bewerten(admin, aufgabe)

        assert set(self.kennungen(team, aufgabe)).isdisjoint(vorher)

    def test_ein_anderes_team_erfaehrt_nichts_davon(self, admin, team, aufgabe,
                                                    logged_in_team):
        bewerten(admin, aufgabe)
        anderes, _ = logged_in_team(aufgabe.challenge, name="Team Donner")

        assert geholter_stand(anderes)["rueckmeldungen"] == {}

    def test_punkte_und_feedback_stehen_nicht_in_der_antwort(self, admin, team, aufgabe):
        """Die Abfrage läuft alle 15 Sekunden - sie sagt nur, dass es etwas
        Neues gibt, nicht was."""
        bewerten(admin, aufgabe, feedback="Streng geheim.")

        assert "geheim" not in team.get("/challenge/stand").get_data(as_text=True)

    def test_die_seite_bringt_kennungen_knopf_und_karten_mit(self, admin, team, aufgabe):
        bewerten(admin, aufgabe)

        html = team.get("/challenge").get_data(as_text=True)

        assert self.kennungen(team, aufgabe)[0] in html
        assert 'id="rueckmeldung-knopf" hidden' in html
        assert f'data-aufgabe="{aufgabe.id}" data-nummer="1"' in html

    def test_die_rangliste_hat_keinen_knopf(self, client, aufgabe):
        """Sie benutzt dieselbe Zeitleiste, gehört aber keinem Team."""
        assert "rueckmeldung-knopf" not in client.get("/scoreboard").get_data(as_text=True)
