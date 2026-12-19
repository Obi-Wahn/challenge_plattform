"""Die erste Seite, die Schülerinnen und Schüler sehen.

Sie muss beides anbieten: den QR-Code fürs Handy und die Adresse zum
Abtippen am PC. Und sie darf nicht die Adresse des Servers selbst zeigen -
sonst landen alle auf ihrem eigenen Gerät.
"""

import pytest

from plattform.network import NUR_LOKAL, abtipp_adresse, join_url


class TestBeitrittsAdresse:
    def test_eine_echte_netzwerkadresse_bleibt_stehen(self):
        assert join_url("http://192.168.1.50:8000/") == "http://192.168.1.50:8000/"

    def test_ein_name_bleibt_ebenfalls_stehen(self):
        assert join_url("http://schulserver:8000/") == "http://schulserver:8000/"

    @pytest.mark.parametrize("nur_lokal", ["localhost", "127.0.0.1", "0.0.0.0"])
    def test_lokale_adressen_werden_ersetzt(self, nur_lokal):
        """Sonst steht beim Beamen vom Server aus 'localhost' auf der Wand."""
        ergebnis = join_url(f"http://{nur_lokal}:8000/")

        assert nur_lokal not in ergebnis or ergebnis == "http://127.0.0.1:8000/"
        assert ergebnis.startswith("http://")
        assert ergebnis.endswith(":8000/")

    def test_der_port_bleibt_erhalten(self, monkeypatch):
        from plattform import network

        monkeypatch.setattr(network, "get_local_ip", lambda: "192.168.1.50")

        assert network.join_url("http://localhost:8000/") == "http://192.168.1.50:8000/"

    def test_ohne_port_geht_es_auch(self, monkeypatch):
        from plattform import network

        monkeypatch.setattr(network, "get_local_ip", lambda: "192.168.1.50")

        assert network.join_url("http://localhost/") == "http://192.168.1.50/"

    def test_die_liste_der_lokalen_adressen_ist_klein_geschrieben(self):
        assert all(a == a.lower() for a in NUR_LOKAL)


class TestAbtippAdresse:
    """Über dem QR-Code steht die Adresse mit http://, ohne Schrägstrich.

    So steht sie auch im Startfenster unter „Für die Teams“.
    """

    def test_http_bleibt_der_schraegstrich_faellt_weg(self):
        assert abtipp_adresse("http://10.100.4.17:8000/") == "http://10.100.4.17:8000"

    def test_ohne_port_bleibt_die_ip(self):
        assert abtipp_adresse("http://192.168.1.50/") == "http://192.168.1.50"

    def test_https_bleibt_stehen(self):
        assert abtipp_adresse("https://schule.example:8443/") == \
            "https://schule.example:8443"

    def test_ein_unterordner_bleibt_stehen(self):
        """Läuft die Anwendung hinter einem Pfad, gehört er zur Adresse."""
        assert abtipp_adresse("http://10.0.0.7/wettbewerb/") == \
            "http://10.0.0.7/wettbewerb/"


class TestSeitenaufbau:
    def test_reihenfolge_gruss_adresse_qr_anmeldung(self, client, make_challenge):
        """Von oben nach unten, wie im Unterricht gebraucht."""
        make_challenge(greeting="Los geht's!")
        html = client.get("/").get_data(as_text=True)

        willkommen = html.index("Los geht")
        adresse = html.index("Tippt diese Adresse in den Browser")
        qr = html.index("data:image/png;base64")
        anmeldung = html.index('name="team"')

        assert willkommen < adresse < qr < anmeldung

    def test_die_adresse_steht_zum_abtippen_da(self, client, make_challenge):
        make_challenge()
        html = client.get("/").get_data(as_text=True)

        import re
        treffer = re.search(r'style="--zeichen: (\d+)">([^<]+)</p>', html)
        assert treffer, "Adresse steht nicht auf der Seite"

        # Nach der Zeichenzahl richtet style.css die Schriftgröße aus
        assert int(treffer.group(1)) == len(treffer.group(2))

    def test_die_hinweise_nennen_kein_geraet(self, client, make_challenge):
        """Getippt und gescannt wird am PC, am Tablet und am Handy."""
        make_challenge()
        html = client.get("/").get_data(as_text=True)

        assert "Tippt diese Adresse in den Browser:" in html
        assert "Oder scannt den QR-Code mit der Kamera" in html
        assert "Am Computer" not in html
        assert "Mit dem Handy" not in html

    def test_der_qr_code_steht_in_seiner_flaeche(self, client, make_challenge):
        """Ab lg gibt die Fläche dem Code die Höhe, die in der Karte bleibt."""
        make_challenge()
        html = client.get("/").get_data(as_text=True)

        import re
        assert re.search(r'<div class="qr-flaeche">\s*<img src="data:image/png;base64,', html)

    def test_der_qr_code_ist_da(self, client, make_challenge):
        make_challenge()

        assert "data:image/png;base64" in client.get("/").get_data(as_text=True)

    def test_qr_code_und_angezeigte_adresse_gehoeren_zusammen(
            self, flask_app, make_challenge, monkeypatch):
        """Beide müssen dieselbe Adresse meinen.

        Der QR-Code trägt sie vollständig, angezeigt wird sie mit http://,
        aber ohne Schrägstrich - siehe TestAbtippAdresse.
        """
        from blueprints.public import generate_qr_code

        make_challenge()
        html = flask_app.test_client().get("/").get_data(as_text=True)

        import re
        treffer = re.search(r'class="beitritt-adresse[^"]*"[^>]*>([^<]+)<', html)
        assert treffer, "Adresse steht nicht auf der Seite"
        angezeigt = treffer.group(1).strip()
        assert angezeigt.startswith("http://")
        assert not angezeigt.endswith("/")

        # Denselben Code noch einmal erzeugen und die Bilder vergleichen
        erwartet = generate_qr_code(f"{angezeigt}/")

        assert erwartet in html, "QR-Code zeigt eine andere Adresse als der Text"

    def test_auch_bei_einer_fehlermeldung_bleibt_alles_stehen(
            self, client, make_challenge, token):
        """Wer sich vertippt, soll die Adresse nicht verlieren."""
        make_challenge()

        antwort = client.post("/", data={
            "csrf_token": token(client, "/"),
            "team": "", "password": "",
        })
        html = antwort.get_data(as_text=True)

        assert "Bitte Teamname und Passwort angeben" in html
        assert "beitritt-adresse" in html
        assert "data:image/png;base64" in html

    def test_ohne_wettbewerb_steht_die_adresse_auch_da(self, client, database):
        html = client.get("/").get_data(as_text=True)

        assert "beitritt-adresse" in html


class TestAdresseAufDerRangliste:
    """Neben dem Titel der Rangliste steht klein die Adresse der Startseite.

    Für Teams, die später dazukommen oder die Seite geschlossen haben - die
    Rangliste hängt den ganzen Tag am großen Bildschirm.
    """

    @staticmethod
    def adresse(html):
        import re
        treffer = re.search(r'class="ranglisten-adresse-text">([^<]+)<', html)
        assert treffer, "Adresse steht nicht auf der Rangliste"
        return treffer.group(1)

    def test_dieselbe_adresse_wie_auf_der_startseite(self, client, make_challenge):
        make_challenge()

        import re
        start = client.get("/").get_data(as_text=True)
        auf_der_startseite = re.search(
            r'class="beitritt-adresse[^"]*"[^>]*>([^<]+)<', start).group(1)

        assert self.adresse(client.get("/scoreboard").get_data(as_text=True)) == \
            auf_der_startseite

    def test_mit_http_ohne_schraegstrich(self, client, make_challenge):
        make_challenge()
        angezeigt = self.adresse(client.get("/scoreboard").get_data(as_text=True))

        assert angezeigt.startswith("http://")
        assert not angezeigt.endswith("/")

    def test_vom_server_aus_steht_die_netzwerkadresse_da(
            self, client, make_challenge, monkeypatch):
        """Am großen Bildschirm am Server selbst stünde sonst localhost."""
        from plattform import network

        monkeypatch.setattr(network, "get_local_ip", lambda: "192.168.1.50")
        make_challenge()

        html = client.get("/scoreboard", base_url="http://localhost:8000").get_data(
            as_text=True)

        assert self.adresse(html) == "http://192.168.1.50:8000"

    def test_sie_steht_neben_dem_titel(self, client, make_challenge):
        make_challenge()
        html = client.get("/scoreboard").get_data(as_text=True)

        kopf = html[html.index('class="ranglisten-kopf'):]
        assert kopf.index("Rangliste</h1>") < kopf.index("Zum Mitmachen:") \
            < kopf.index("ranglisten-adresse-text") < kopf.index("</div>")

    def test_ohne_wettbewerb_steht_sie_auch_da(self, client, database):
        assert self.adresse(client.get("/scoreboard").get_data(as_text=True)) \
            .startswith("http://")

    def test_sie_bricht_nie_um(self):
        """Ein Umbruch in der Portnummer lädt zum Abtippen von "800" ein."""
        from pathlib import Path

        css = (Path(__file__).resolve().parent.parent / "static" / "style.css").read_text(
            encoding="utf-8")
        regel = css[css.index(".ranglisten-adresse-text {"):]
        regel = regel[:regel.index("}")]

        assert "white-space: nowrap" in regel


class TestOhneScrollen:
    """Ab lg passt die Startseite auf den Bildschirm (style.css)."""

    def test_die_startseite_traegt_ihre_klasse(self, client, make_challenge):
        make_challenge()
        html = client.get("/").get_data(as_text=True)

        assert '<html lang="de" class="startseite">' in html
        assert 'class="container startinhalt"' in html

    def test_andere_seiten_scrollen_wie_bisher(self, client, make_challenge):
        """Die Klasse macht die Seite so hoch wie den Bildschirm. Auf einer
        langen Seite wie der Rangliste wäre das falsch."""
        make_challenge()

        for pfad in ("/login", "/admin/login", "/scoreboard"):
            html = client.get(pfad).get_data(as_text=True)
            assert '<html lang="de">' in html, pfad
            assert "startinhalt" not in html, pfad
            assert "py-3 py-md-5" in html, pfad

    def test_die_regeln_gelten_erst_ab_lg(self):
        """Auf dem Handy stehen die Karten untereinander und es wird
        gescrollt; die Seite darf dort nicht auf Bildschirmhöhe schrumpfen."""
        from pathlib import Path

        css = (Path(__file__).resolve().parent.parent / "static" / "style.css").read_text(
            encoding="utf-8")
        abschnitt = css[css.index("====== Startseite ohne Scrollen"):]
        media = abschnitt.index("@media (min-width: 992px)")

        assert abschnitt.index(".startseite body") > media
        assert abschnitt.index("container-type: size") > media
