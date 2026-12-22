"""Das Countdown-Finale auf der Rangliste.

In der letzten Minute wird die Uhr auf dem großen Bildschirm groß, die
letzten zehn Sekunden füllen ihn und ticken auf Wunsch hörbar. Das
Herunterzählen selbst geschieht im Browser; hier steht, wann der Server es
mitschickt, und dass ein Neuladen nicht hineinplatzt.
"""

from datetime import datetime, timedelta


def rangliste(client):
    return client.get("/scoreboard").get_data(as_text=True)


def stand(client):
    return client.get("/scoreboard/stand").get_json()["stand"]


def laufend(make_challenge, **werte):
    return make_challenge(start_time=datetime.now() - timedelta(minutes=5),
                          end_time=datetime.now() + timedelta(minutes=40), **werte)


class TestWoEsDasFinaleGibt:
    def test_auf_der_rangliste(self, client, make_challenge):
        laufend(make_challenge)

        html = rangliste(client)

        assert 'id="finale"' in html
        assert 'id="ton-knopf"' in html

    def test_nicht_auf_der_teamseite(self, make_challenge, logged_in_team):
        """Eine wachsende Uhr verschöbe dort kurz vor Schluss den Abgabeknopf,
        und viele Geräte piepten leicht versetzt."""
        client, _team = logged_in_team(laufend(make_challenge))

        html = client.get("/challenge").get_data(as_text=True)

        assert 'id="finale"' not in html
        assert 'id="ton-knopf"' not in html

    def test_ohne_uhr_kein_finale(self, client, make_challenge):
        make_challenge(start_time=datetime.now() - timedelta(minutes=5), end_time=None)

        assert 'id="ton-knopf"' not in rangliste(client)

    def test_nach_dem_ende_nicht_mehr(self, client, make_challenge):
        """Sonst begänne das Neuladen nach „Zeit ist um!“ von vorn."""
        make_challenge(start_time=datetime.now() - timedelta(hours=2),
                       end_time=datetime.now() - timedelta(minutes=1))

        assert 'id="finale"' not in rangliste(client)

    def test_ohne_wettbewerb_laedt_die_seite(self, client, database):
        html = rangliste(client)

        assert 'id="finale"' not in html
        assert "location.reload()" in html


class TestTon:
    def test_aus_bis_ihn_jemand_antippt(self, client, make_challenge):
        laufend(make_challenge)

        assert 'localStorage.getItem("ranglisten-ton") === "an"' in rangliste(client)

    def test_keine_tondatei(self, client, make_challenge):
        """Die Plattform läuft ohne Internet, und nichts wird nachgeladen."""
        laufend(make_challenge)

        html = rangliste(client)

        assert "<audio" not in html
        assert "createOscillator" in html


class TestNachfragenStattNeuladen:
    def test_das_finale_hoert_zu_bevor_die_uhr_zaehlt(self, client, make_challenge):
        """Die Uhr meldet sich sofort beim Laden - wer später zuhört, verpasst
        in der Pause die einzige Meldung."""
        laufend(make_challenge)

        html = rangliste(client)

        assert html.index('addEventListener("restzeit"') < html.index("let rest = ")
        assert html.index("let finaleLaeuft") < html.index('addEventListener("restzeit"')

    def test_die_seite_kennt_den_stand_den_der_server_nennt(self, client, make_challenge):
        laufend(make_challenge)

        assert f'const STAND = "{stand(client)}";' in rangliste(client)

    def test_ohne_anmeldung_und_nie_aus_dem_zwischenspeicher(self, client, make_challenge):
        laufend(make_challenge)

        antwort = client.get("/scoreboard/stand")

        assert antwort.status_code == 200
        assert antwort.headers["Cache-Control"] == "no-store"

    def test_verlaengern_aendert_den_stand(self, client, database, make_challenge):
        challenge = laufend(make_challenge)
        vorher = stand(client)

        challenge.end_time += timedelta(minutes=5)
        database.session.commit()

        assert stand(client) != vorher

    def test_pausieren_aendert_den_stand(self, client, database, make_challenge):
        challenge = laufend(make_challenge)
        vorher = stand(client)

        challenge.paused = True
        challenge.paused_at = datetime.now()
        database.session.commit()

        assert stand(client) != vorher

    def test_der_stand_nennt_kein_team(self, client, make_challenge, make_team):
        challenge = laufend(make_challenge)
        make_team(challenge, name="Die Pixelpiraten")

        assert "Pixelpiraten" not in client.get("/scoreboard/stand").get_data(as_text=True)

    def test_ohne_wettbewerb(self, client, database):
        assert stand(client) is None
