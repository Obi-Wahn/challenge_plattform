"""Startdateien je Aufgabe und der Hinweis auf den Ordner im Gruppenlaufwerk.

Nach dem Weihnachts-Wettbewerb 2026 (Tobias): Die Teams fanden die Figuren
in der Scratch-Bibliothek schwer. Eine Startdatei bringt sie mit. Die Teams
laden sie bei der Aufgabe herunter oder holen sie aus dem Gruppenlaufwerk -
auf beides weist die Teamseite hin.
"""

import io
import json
import os
import zipfile

from plattform.models import Challenge, Task
from tests.helpers import csrf_token


def aufgabe_anlegen(admin, challenge, start=None, titel="Rentier Ronja"):
    daten = {
        "csrf_token": csrf_token(admin, f"/admin/challenges/{challenge.id}/tasks"),
        "title": titel, "description": "Text", "max_points": "10",
        "allowed_extension": ".sb3", "difficulty": "einfach", "hint": "",
    }
    if start is not None:
        daten["start_file"] = start
    return admin.post(f"/admin/challenges/{challenge.id}/tasks", data=daten,
                      content_type="multipart/form-data")


def bearbeiten(admin, task, **extra):
    daten = {
        "csrf_token": csrf_token(admin, f"/admin/tasks/{task.id}/edit"),
        "title": task.title, "description": task.description or "",
        "max_points": str(task.max_points), "allowed_extension": task.allowed_extension,
        "difficulty": task.difficulty, "hint": task.hint or "",
    }
    daten.update(extra)
    return admin.post(f"/admin/tasks/{task.id}/edit", data=daten,
                      content_type="multipart/form-data")


class TestAnlegenUndBearbeiten:
    def test_startdatei_beim_anlegen(self, admin, make_challenge):
        wettbewerb = make_challenge()
        aufgabe_anlegen(admin, wettbewerb, (io.BytesIO(b"PROJEKT"), "Ronja Start.sb3"))

        task = Task.query.one()
        assert task.start_file_name == "Ronja_Start.sb3"
        assert task.start_file == (f"wettbewerbe/{wettbewerb.id}/startdateien/"
                                   f"{task.id}/Ronja_Start.sb3")
        with open(task.start_file_path, "rb") as datei:
            assert datei.read() == b"PROJEKT"

    def test_ohne_startdatei_bleibt_das_feld_leer(self, admin, make_challenge):
        aufgabe_anlegen(admin, make_challenge())
        assert Task.query.one().start_file is None

    def test_ersetzen_loescht_die_alte_datei(self, admin, make_challenge):
        aufgabe_anlegen(admin, make_challenge(), (io.BytesIO(b"ALT"), "alt.sb3"))
        task = Task.query.one()
        alt = task.start_file_path

        bearbeiten(admin, task, start_file=(io.BytesIO(b"NEU"), "neu.sb3"))

        task = Task.query.one()
        assert task.start_file_name == "neu.sb3"
        assert not os.path.exists(alt)
        with open(task.start_file_path, "rb") as datei:
            assert datei.read() == b"NEU"

    def test_entfernen(self, admin, make_challenge):
        aufgabe_anlegen(admin, make_challenge(), (io.BytesIO(b"X"), "start.sb3"))
        task = Task.query.one()
        pfad = task.start_file_path

        bearbeiten(admin, task, remove_start_file="on")

        assert Task.query.one().start_file is None
        assert not os.path.exists(pfad)

    def test_bearbeiten_ohne_datei_behaelt_sie(self, admin, make_challenge):
        aufgabe_anlegen(admin, make_challenge(), (io.BytesIO(b"X"), "start.sb3"))
        task = Task.query.one()
        bearbeiten(admin, task, title="Neuer Titel")
        assert Task.query.one().start_file_name == "start.sb3"

    def test_loeschen_der_aufgabe_nimmt_die_datei_mit(self, admin, make_challenge):
        aufgabe_anlegen(admin, make_challenge(), (io.BytesIO(b"X"), "start.sb3"))
        task = Task.query.one()
        pfad = task.start_file_path
        admin.post(f"/admin/tasks/{task.id}/delete", data={
            "csrf_token": csrf_token(admin, f"/admin/challenges/{task.challenge_id}/tasks")})
        assert not os.path.exists(pfad)

    def test_lehrkraft_kann_sie_herunterladen(self, admin, make_challenge):
        aufgabe_anlegen(admin, make_challenge(), (io.BytesIO(b"INHALT"), "start.sb3"))
        task = Task.query.one()
        antwort = admin.get(f"/admin/tasks/{task.id}/startdatei")
        assert antwort.status_code == 200
        assert antwort.data == b"INHALT"
        assert "start.sb3" in antwort.headers["Content-Disposition"]

    def test_name_ohne_brauchbare_zeichen(self, admin, make_challenge):
        aufgabe_anlegen(admin, make_challenge(), (io.BytesIO(b"X"), "🎄.sb3"))
        assert Task.query.one().start_file_name == "startdatei.sb3"


class TestTeamseite:
    def test_knopf_und_ordner(self, admin, make_challenge, logged_in_team):
        wettbewerb = make_challenge(files_folder=r"G:\Informatik-AG\Weihnachten")
        aufgabe_anlegen(admin, wettbewerb, (io.BytesIO(b"X"), "Ronja.sb3"))
        team_client, _ = logged_in_team(wettbewerb)

        seite = team_client.get("/challenge").get_data(as_text=True)
        task = Task.query.one()
        assert f"/challenge/aufgabe/{task.id}/startdatei" in seite
        assert "Startdatei herunterladen" in seite
        assert "Ronja.sb3" in seite
        assert "Gruppenlaufwerk" in seite
        assert r"G:\Informatik-AG\Weihnachten" in seite

    def test_ohne_ordner_kein_hinweis(self, admin, make_challenge, logged_in_team):
        wettbewerb = make_challenge()
        aufgabe_anlegen(admin, wettbewerb, (io.BytesIO(b"X"), "Ronja.sb3"))
        team_client, _ = logged_in_team(wettbewerb)
        seite = team_client.get("/challenge").get_data(as_text=True)
        assert "Startdatei herunterladen" in seite
        assert "Gruppenlaufwerk" not in seite

    def test_ohne_startdatei_kein_knopf(self, admin, make_challenge, logged_in_team):
        wettbewerb = make_challenge(files_folder="G:\\AG")
        aufgabe_anlegen(admin, wettbewerb)
        team_client, _ = logged_in_team(wettbewerb)
        seite = team_client.get("/challenge").get_data(as_text=True)
        assert "Startdatei herunterladen" not in seite
        assert "Gruppenlaufwerk" not in seite

    def test_team_laedt_sie_herunter(self, admin, make_challenge, logged_in_team):
        wettbewerb = make_challenge()
        aufgabe_anlegen(admin, wettbewerb, (io.BytesIO(b"PROJEKT"), "Ronja.sb3"))
        team_client, _ = logged_in_team(wettbewerb)
        task = Task.query.one()

        antwort = team_client.get(f"/challenge/aufgabe/{task.id}/startdatei")
        assert antwort.status_code == 200
        assert antwort.data == b"PROJEKT"
        assert "Ronja.sb3" in antwort.headers["Content-Disposition"]

    def test_ohne_anmeldung_nicht(self, admin, client, make_challenge):
        wettbewerb = make_challenge()
        aufgabe_anlegen(admin, wettbewerb, (io.BytesIO(b"X"), "Ronja.sb3"))
        task = Task.query.one()
        antwort = client.get(f"/challenge/aufgabe/{task.id}/startdatei")
        assert antwort.status_code == 302

    def test_nicht_aus_einem_anderen_wettbewerb(self, admin, make_challenge, logged_in_team):
        anderer = make_challenge(title="Alt", active=False)
        aufgabe_anlegen(admin, anderer, (io.BytesIO(b"X"), "fremd.sb3"))
        fremde = Task.query.one()
        wettbewerb = make_challenge()
        team_client, _ = logged_in_team(wettbewerb)
        assert team_client.get(f"/challenge/aufgabe/{fremde.id}/startdatei").status_code == 403


class TestOrdnerEinstellen:
    def test_ordner_speichern(self, admin, make_challenge):
        wettbewerb = make_challenge()
        admin.post(f"/admin/challenges/{wettbewerb.id}/edit", data={
            "csrf_token": csrf_token(admin, f"/admin/challenges/{wettbewerb.id}/edit"),
            "title": wettbewerb.title, "files_folder": "  G:\\AG\\Weihnachten  ",
        })
        assert Challenge.query.one().files_folder == "G:\\AG\\Weihnachten"


class TestSicherung:
    def test_startdateien_und_ordner_kommen_mit(self, admin, make_challenge, database):
        wettbewerb = make_challenge(files_folder="G:\\AG\\Weihnachten")
        aufgabe_anlegen(admin, wettbewerb, (io.BytesIO(b"PROJEKT"), "Ronja.sb3"))
        aufgabe_anlegen(admin, wettbewerb, titel="Ohne Datei")

        inhalt = admin.get(f"/admin/challenges/{wettbewerb.id}/sichern").data
        zf = zipfile.ZipFile(io.BytesIO(inhalt))
        daten = json.loads(zf.read("wettbewerb.json"))
        assert daten["wettbewerb"]["startdateien_ordner"] == "G:\\AG\\Weihnachten"
        assert daten["aufgaben"][0]["startdatei"] == "startdateien/aufgabe_1/Ronja.sb3"
        assert daten["aufgaben"][1]["startdatei"] is None
        assert zf.read("startdateien/aufgabe_1/Ronja.sb3") == b"PROJEKT"

        # Auf einem anderen Rechner gibt es den alten Wettbewerb nicht.
        database.session.delete(database.session.get(Challenge, wettbewerb.id))
        database.session.commit()

        admin.post("/admin/challenges/einlesen", data={
            "csrf_token": csrf_token(admin, "/admin/challenges/new"),
            "file": (io.BytesIO(inhalt), "Sicherung.zip"),
        }, content_type="multipart/form-data")

        neu = Challenge.query.one()
        assert neu.files_folder == "G:\\AG\\Weihnachten"
        ronja, ohne = Task.geordnet(neu.id).all()
        assert ronja.start_file == f"wettbewerbe/{neu.id}/startdateien/{ronja.id}/Ronja.sb3"
        with open(ronja.start_file_path, "rb") as datei:
            assert datei.read() == b"PROJEKT"
        assert ohne.start_file is None

    def test_pfad_aus_der_zip_wird_nie_ziel(self, admin, flask_app):
        puffer = io.BytesIO()
        with zipfile.ZipFile(puffer, "w") as zf:
            zf.writestr("wettbewerb.json", json.dumps({
                "format": "coding-wettbewerb-sicherung", "version": 1,
                "wettbewerb": {"titel": "W"},
                "aufgaben": [{"nr": 1, "titel": "A", "punkte": 5, "dateiformat": ".sb3",
                              "startdatei": "../../boese.sb3"}],
            }))
            zf.writestr("../../boese.sb3", b"X")
        admin.post("/admin/challenges/einlesen", data={
            "csrf_token": csrf_token(admin, "/admin/challenges/new"),
            "file": (io.BytesIO(puffer.getvalue()), "w.zip"),
        }, content_type="multipart/form-data")

        task = Task.query.one()
        assert task.start_file == (f"wettbewerbe/{task.challenge_id}/startdateien/"
                                   f"{task.id}/boese.sb3")
        ablage = os.path.realpath(flask_app.config["UPLOAD_FOLDER"])
        assert os.path.realpath(task.start_file_path).startswith(ablage + os.sep)

    def test_alte_sicherung_ohne_startdateien(self, admin):
        puffer = io.BytesIO()
        with zipfile.ZipFile(puffer, "w") as zf:
            zf.writestr("wettbewerb.json", json.dumps({
                "format": "coding-wettbewerb-sicherung", "version": 1,
                "wettbewerb": {"titel": "W"},
                "aufgaben": [{"nr": 1, "titel": "A", "punkte": 5, "dateiformat": ".sb3"}],
            }))
        admin.post("/admin/challenges/einlesen", data={
            "csrf_token": csrf_token(admin, "/admin/challenges/new"),
            "file": (io.BytesIO(puffer.getvalue()), "w.zip"),
        }, content_type="multipart/form-data")
        assert Challenge.query.one().files_folder == ""
        assert Task.query.one().start_file is None
