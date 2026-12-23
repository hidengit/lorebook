"""Parcours réels sur une base jetable : accès, comptes, images, dates."""

import io
import re
import sqlite3
import threading
from datetime import date, timedelta

import pytest
from PIL import Image, ImageCms

from lorebook import PUBLIC, comptes, create_app, images
from lorebook.db import MIGRATIONS

O = {"Origin": "http://localhost"}
MDP = "un mot de passe long"


@pytest.fixture
def app(tmp_path):
    return create_app({"DATA": str(tmp_path / "data"), "HTTPS": False, "TESTING": True})


def creer(app, nom, admin=0):
    with app.app_context():
        with comptes.db() as con:
            i = con.execute("INSERT INTO membre(nom, admin) VALUES (?, ?)", (nom, admin)).lastrowid
        jeton = comptes.inviter(i)
    c = app.test_client()
    assert c.post(f"/invitation/{jeton}", data={"mdp": MDP}, headers=O).status_code == 302
    return c


@pytest.fixture
def admin(app):
    return creer(app, "Eren", 1)


@pytest.fixture
def ami(app):
    return creer(app, "Nora")


def png(couleur="red", taille=(300, 600), **options):
    b = io.BytesIO()
    Image.new("RGB", taille, couleur).save(b, options.pop("format", "PNG"), **options)
    return b.getvalue()


def envoyer(client, octets, nom="a.png", annee=None, **champs):
    nom = f"Screenshot_{annee}-06-01.png" if annee else nom
    return client.post(
        "/captures", data={"image": (io.BytesIO(octets), nom), **champs}, headers=O
    )


def lignes(app, sql):
    con = sqlite3.connect(app.config["BASE"])
    try:
        return con.execute(sql).fetchall()
    finally:
        con.close()


# --- Rien n'est visible sans compte


def test_toute_route_est_fermee_sans_compte(app, ami):
    envoyer(ami, png(), annee="2021")
    anonyme = app.test_client()
    vues = 0
    for r in app.url_map.iter_rules():
        if r.endpoint in PUBLIC:
            continue
        url = re.sub(r"<any[^>]*>", "lecture", r.rule)
        url = re.sub(r"<[^>]+>", "1", url)
        for methode in r.methods - {"OPTIONS", "HEAD"}:
            rep = anonyme.open(url, method=methode, headers=O)
            assert rep.status_code in (302, 401), f"{methode} {url} est ouvert"
            if rep.status_code == 302:
                assert rep.location == "/connexion"
            vues += 1
    assert vues >= 10


def test_image_directe(app, ami):
    envoyer(ami, png(), annee="2021")
    assert ami.get("/image/1/lecture").mimetype == "image/webp"
    assert app.test_client().get("/image/1/lecture").status_code == 401
    r = ami.get("/image/1/mini")
    assert r.headers["Cache-Control"] == "private, no-cache"
    assert ami.get("/image/1/mini", headers={"If-None-Match": r.headers["ETag"]}).status_code == 304
    assert ami.get("/image/1/originaux").status_code == 404


def test_deconnexion_annule_un_cookie_copie(app, ami):
    copie = app.test_client()
    copie.set_cookie("lorebook", ami.get_cookie("lorebook").value)
    assert copie.get("/").status_code == 200
    ami.post("/deconnexion", headers=O)
    assert copie.get("/").status_code == 302


def test_requete_venue_d_un_autre_site(ami):
    assert ami.post("/captures", headers={"Origin": "https://pirate.example"}).status_code == 403
    assert ami.post("/captures").status_code == 403
    assert ami.post("/captures", headers={**O, "Sec-Fetch-Site": "cross-site"}).status_code == 403


def test_cookie_protege_en_https(tmp_path):
    app = create_app({"DATA": str(tmp_path), "HTTPS": True})
    with app.app_context():
        with comptes.db() as con:
            con.execute("INSERT INTO membre(nom) VALUES ('Nora')")
        jeton = comptes.inviter(1)
    c = app.test_client().post(
        f"/invitation/{jeton}", data={"mdp": MDP}, headers=O
    ).headers["Set-Cookie"]
    assert c.startswith("__Host-lorebook=")
    for mot in ("Secure", "HttpOnly", "SameSite=Lax", "Path=/"):
        assert mot in c


# --- Comptes


def test_limite_d_essais(app, ami):
    c = app.test_client()

    def essai(mdp):
        return c.post("/connexion", data={"nom": "nora", "mdp": mdp}, headers=O).status_code

    assert [essai("faux") for _ in range(5)] == [401] * 5
    assert essai("faux") == 429
    assert essai(MDP) == 429, "le bon mot de passe ne doit pas révéler qu'il est bon"


def test_connexion_puis_acces_coupe(app, admin, ami):
    c = app.test_client()
    assert c.post("/connexion", data={"nom": "NORA", "mdp": MDP}, headers=O).status_code == 302
    assert c.get("/").status_code == 200
    admin.post("/membres/2/acces", headers=O)
    assert c.get("/").status_code == 302
    assert c.post("/connexion", data={"nom": "Nora", "mdp": MDP}, headers=O).status_code == 401


def test_invitation_a_usage_unique(app, admin):
    page = admin.post("/membres", data={"nom": "Léo"}, headers=O).text
    chemin = re.search(r"http://localhost(/invitation/[\w-]+)", page)[1]
    c = app.test_client()
    assert "Léo" in c.get(chemin).text
    assert c.post(chemin, data={"mdp": "court"}, headers=O).status_code == 400
    assert c.post(chemin, data={"mdp": MDP}, headers=O).status_code == 302
    assert app.test_client().post(chemin, data={"mdp": MDP + "!"}, headers=O).status_code == 404


def test_un_ami_n_est_pas_admin(app, ami):
    envoyer(ami, png(), annee="2021")
    for url in ("/membres", "/captures/1/supprimer", "/membres/1/lien", "/membres/1/acces"):
        assert ami.post(url, data={"nom": "x"}, headers=O).status_code == 403
    assert lignes(app, "SELECT count(*) FROM capture") == [(1,)]


def test_rien_de_secret_en_clair_dans_la_base(app, ami):
    contenu = "".join(sqlite3.connect(app.config["BASE"]).iterdump())
    assert MDP not in contenu
    assert ami.get_cookie("lorebook").value not in contenu


# --- Images


def test_doublon_et_auteur(app, admin, ami):
    assert envoyer(ami, png(), annee="2021").status_code == 201
    assert envoyer(admin, png(), annee="2022").json == {"statut": "doublon"}
    assert "Ajoutée par" not in ami.get("/").text  # texte posé par la visionneuse
    assert 'data-par="Nora"' in admin.get("/").text


def test_meme_image_envoyee_en_meme_temps(app, ami):
    jeton, statuts = ami.get_cookie("lorebook").value, []

    def un():
        c = app.test_client()
        c.set_cookie("lorebook", jeton)
        statuts.append(envoyer(c, png(), annee="2021").json["statut"])

    fils = [threading.Thread(target=un) for _ in range(6)]
    [f.start() for f in fils]
    [f.join() for f in fils]
    assert sorted(statuts) == ["ajoutee"] + ["doublon"] * 5
    assert ami.get("/image/1/lecture").status_code == 200


@pytest.mark.parametrize(
    "octets", [b"", b"<svg onload=alert(1)>", png()[:80], png(format="GIF")],
    ids=["vide", "svg", "tronquee", "gif"],
)
def test_fichier_refuse(app, ami, octets):
    r = envoyer(ami, octets)
    assert r.status_code == 400 and r.json["erreur"]
    assert lignes(app, "SELECT count(*) FROM capture") == [(0,)]


def test_image_trop_lourde(tmp_path):
    app = create_app({"DATA": str(tmp_path), "HTTPS": False, "MAX_CONTENT_LENGTH": 2000})
    r = envoyer(creer(app, "Nora"), b"x" * 5000)
    assert r.status_code == 413 and "trop lourde" in r.json["erreur"]


def test_original_garde_et_position_gps_retiree():
    exif = Image.Exif()
    exif.get_ifd(0x8769)[36867] = "2020:05:17 21:04:00"
    exif.get_ifd(0x8825)[1] = "N"
    octets = png(format="JPEG", exif=exif)
    p = images.preparer(octets)
    assert images.deviner_date(p["img"], "x.jpg", None)[:2] == (date(2020, 5, 17), "exif")
    for sorte in ("mini", "lecture"):
        assert not Image.open(io.BytesIO(p[sorte])).getexif()


@pytest.mark.parametrize("taille", [(1080, 2400), (1080, 24000), (90, 40), (3000, 500), (1, 900)])
def test_versions_de_toutes_formes(taille):
    p = images.preparer(png(taille=taille))
    lecture = Image.open(io.BytesIO(p["lecture"]))
    assert lecture.size == (p["largeur"], p["hauteur"])
    assert lecture.width <= 1600 and lecture.height <= 16000
    mini = Image.open(io.BytesIO(p["mini"]))
    assert mini.width <= 480 and mini.height <= 2 * mini.width


def test_profil_de_couleurs_garde():
    p = images.preparer(png(icc_profile=ImageCms.ImageCmsProfile(
        ImageCms.createProfile("sRGB")).tobytes()))
    for sorte in ("mini", "lecture"):
        assert Image.open(io.BytesIO(p[sorte])).info.get("icc_profile")


# --- Dates


@pytest.mark.parametrize(
    ("nom", "attendu"),
    [
        ("Screenshot_20210314-153000.png", date(2021, 3, 14)),
        ("Screenshot_20210314153000.png", date(2021, 3, 14)),
        ("Capture d’écran 2022-11-02 à 15.03.21.png", date(2022, 11, 2)),
        ("Screenshot_2020-02-30.png", None),
        ("IMG_4821.png", None),
        ("1620210314999.png", None),
        ("2099-01-01.png", None),
    ],
)
def test_date_du_nom(nom, attendu):
    assert images.date_du_nom(nom) == attendu


def test_heure_du_nom():
    img = Image.new("RGB", (9, 9))
    for nom in ("Screenshot_20210314-235001.png", "Screenshot_20210314235001.png",
                "Capture d’écran 2021-03-14 a\u0300 23.50.01.png"):
        assert images.deviner_date(img, nom, "") == (date(2021, 3, 14), "nom", "23:50:01")


def test_date_xmp_d_une_capture_d_iphone():
    img = Image.new("RGB", (9, 9))
    img.info["xmp"] = b"<photoshop:DateCreated>2023-08-09T01:02:03</photoshop:DateCreated>"
    # La date dans l'image passe avant celles du nom et du fichier.
    trouve = images.deviner_date(img, "Screenshot_20240101.png", "2025-01-01T00:00:00")
    assert trouve == (date(2023, 8, 9), "exif", "01:02:03")


def test_date_whatsapp(app, ami):
    assert envoyer(ami, png(), "IMG-20240105-WA0003.jpg").json["datee"] is True
    assert lignes(app, "SELECT annee, mois, jour, date_source FROM capture") == [
        (2024, 1, 5, "partage")
    ]


def test_date_du_fichier(app, ami):
    envoyer(ami, png(), modifie="2021-03-14T23:50:00")
    assert lignes(app, "SELECT annee, mois, jour, heure, date_source FROM capture") == [
        (2021, 3, 14, "23:50:00", "fichier")
    ]
    assert "14 mars" in ami.get("/").text


def test_fichier_tout_juste_telecharge_n_a_pas_de_date(app, ami):
    hier = (date.today() - timedelta(days=1)).isoformat() + "T10:00:00"
    for n, modifie in enumerate((hier, "n'importe quoi", "")):
        assert envoyer(ami, png((n, 0, 0)), modifie=modifie).json["datee"] is False
    assert "Sans date" in ami.get("/").text


def test_renvoyer_complete_la_date_sans_jamais_l_abimer(app, ami):
    def date_en_base():
        return lignes(app, "SELECT annee, mois, jour, date_source FROM capture")[0]

    envoyer(ami, png())
    envoyer(ami, png(), modifie="2022-05-01T10:00:00")
    assert date_en_base() == (2022, 5, 1, "fichier")
    assert envoyer(ami, png(), "Screenshot_2021-03-14.png").json["statut"] == "redatee"
    assert envoyer(ami, png(), modifie="2022-05-01T10:00:00").json["statut"] == "doublon"
    assert date_en_base() == (2021, 3, 14, "nom")
    ami.post("/captures/1/date", data={"annee": "2020"}, headers=O)
    assert envoyer(ami, png(), "Screenshot_2021-03-14.png").json["statut"] == "doublon"
    assert date_en_base() == (2020, None, None, "membre")


def test_migration_depuis_la_premiere_version(tmp_path):
    con = sqlite3.connect(tmp_path / "lorebook.db")
    con.executescript(MIGRATIONS[0])
    con.execute("PRAGMA user_version = 1")
    con.execute("INSERT INTO membre(nom) VALUES ('Nora')")
    con.executemany(
        "INSERT INTO capture(sha256, ext, largeur, hauteur, mini_hauteur, annee, mois, jour,"
        " annee_suggeree, mois_suggere, ajoutee_par) VALUES (?,'png',1,1,1,?,?,?,?,?,1)",
        [("a", 2021, 3, 14, None, None), ("b", None, None, None, 2022, 5), ("c", *[None] * 5)],
    )
    con.commit()
    con.close()
    app = create_app({"DATA": str(tmp_path), "HTTPS": False})
    assert lignes(app, "SELECT sha256, annee, mois, jour FROM capture ORDER BY id") == [
        ("a", 2021, 3, 14), ("b", 2022, 5, None), ("c", None, None, None)
    ]


def test_dater_a_plusieurs_puis_corriger(app, admin, ami):
    lou = creer(app, "Lou")
    envoyer(ami, png())
    assert lou.post("/captures/1/date", data={"annee": "2020"}, headers=O).status_code == 302
    assert lou.post("/captures/1/date", data={"annee": "2021"}, headers=O).status_code == 403
    for client in (ami, admin):
        d = {"annee": "2021", "mois": "3", "jour": "14"}
        assert client.post("/captures/1/date", data=d, headers=O).status_code == 302
    assert "14 mars 2021" in lou.get("/").text
    for mauvais in ({"annee": "1999"}, {"annee": "2021", "mois": "13"}, {"annee": "²"}, {},
                    {"annee": "2021", "mois": "2", "jour": "30"}, {"annee": "2021", "jour": "3"}):
        assert ami.post("/captures/1/date", data=mauvais, headers=O).status_code == 400


def test_ordre_de_la_grille(ami):
    for i, nom in enumerate(["b_2021-05-02.png", "a_2020-07-01.png", "c_2021-01-09.png"]):
        envoyer(ami, png((i, 0, 0)), nom)
    envoyer(ami, png((9, 0, 0)), annee="2021")
    assert re.findall(r'data-id="(\d)"', ami.get("/").text) == ["2", "3", "1", "4"]


def test_suppression_efface_les_fichiers(app, admin):
    envoyer(admin, png(), annee="2021")
    admin.post("/captures/1/supprimer", headers=O)
    data = app.config["DATA"]
    import pathlib

    restes = [p for p in pathlib.Path(data).rglob("*") if p.suffix in (".png", ".webp")]
    assert restes == [] and admin.get("/image/1/mini").status_code == 404


def test_nom_de_membre_echappe(admin):
    page = admin.post("/membres", data={"nom": "<script>x</script>"}, headers=O).text
    assert "<script>x" not in page


def test_pages_repondent(admin):
    envoyer(admin, png(), annee="2021")
    for url in ("/", "/annees", "/membres"):
        assert admin.get(url).status_code == 200, url


def test_commande_creer_admin(app):
    sortie = app.test_cli_runner().invoke(args=["creer-admin", "Eren", "--site", "http://localhost"])
    chemin = sortie.output.split("http://localhost")[1].strip()
    c = app.test_client()
    c.post(chemin, data={"mdp": MDP}, headers=O)
    assert c.get("/membres").status_code == 200
