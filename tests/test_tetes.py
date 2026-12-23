"""Photos de profil retrouvées sur les captures (faux client, aucun appel réel)."""

import io
import json
import os
import sqlite3

import pytest
from PIL import Image, ImageDraw
from test_groupe import FauxClaude, agir, erreur_api, lire, reponse
from test_site import O, admin, ami, app, creer, envoyer, lignes, png  # noqa: F401

from lorebook import ia, images, tetes
from lorebook.db import MIGRATIONS, migrer, ouvrir

# ruff: noqa: F811


def capture(*couleurs, taille=(1125, 1500)):
    """Une conversation : un rond de 100 px par couleur, tous les 200 px."""
    img = Image.new("RGB", taille, "black")
    d = ImageDraw.Draw(img)
    for i, couleur in enumerate(couleurs):
        y = 200 + 200 * i
        d.ellipse((40, y, 140, y + 100), fill=couleur)
        # Un motif propre à chaque couleur, comme un vrai visage.
        d.rectangle((70, y + 20 + 8 * len(couleur), 110, y + 30 + 8 * len(couleur)), fill="white")
    b = io.BytesIO()
    img.save(b, "PNG")
    return b.getvalue()


def vues(*photos, **options):
    r = reponse(brut=json.dumps({"photos": [
        dict(zip(("numero", "x1", "y1", "x2", "y2"), p, strict=True)) for p in photos]}), **options)
    return r


def chercher(app, *suite, budget=5):
    claude, etats = FauxClaude(*suite), []
    with app.app_context():
        for _ in range(len(suite) or 1):
            etats.append(tetes.chercher_une(claude, app.config["DATA"], budget))
    return claude, etats


def couleur(client, membre):
    r = client.get(f"/photo/{membre}")
    if r.status_code == 404:
        return None
    return max(Image.open(io.BytesIO(r.data)).convert("RGB").getcolors(70000))[1]


def proche(a, b):
    return a is not None and all(abs(x - y) < 12 for x, y in zip(a, b, strict=True))


ROUGE, BLEU, VERT = (255, 0, 0), (0, 0, 255), (0, 128, 0)
A, B = (40, 200, 140, 300), (40, 400, 140, 500)


@pytest.fixture
def groupe(app, admin, ami):
    """Deux profils, Léo (3) et Sami (4), et leurs pseudos lus sur une capture de 2021."""
    envoyer(ami, capture("red", "blue"), annee="2021")
    lire(app, reponse("salut", ["@leo", "Sami", "PSG"]))
    agir(admin, "/pseudos", p1="nouveau", p2="nouveau", p3="hors")
    return admin


def test_photos_posees_sur_les_bons_amis(app, groupe, ami):
    claude, etats = chercher(app, vues((1, *A), (2, *B)))
    assert etats == ["lue"]
    demande = claude.demandes[0]["messages"][0]["content"][1]["text"]
    assert '1. "@leo"' in demande and '2. "Sami"' in demande
    assert proche(couleur(ami, 3), ROUGE) and proche(couleur(ami, 4), BLEU)
    assert couleur(ami, 2) is None  # Nora n'est sur aucune capture
    assert chercher(app)[1] == ["rien"]  # une capture vue n'est pas payée deux fois


def test_personne_seulement_citee(app, groupe, ami):
    assert chercher(app, vues())[1] == ["lue"]
    assert couleur(ami, 3) is None and chercher(app)[1] == ["rien"]


def test_la_plus_recente_l_emporte(app, groupe, ami):
    for teinte, annee in (("green", "2023"), ("yellow", "2019")):
        envoyer(ami, capture(teinte), annee=annee)
        lire(app, reponse("yo", ["@leo"]))
    chercher(app, vues((1, *A)))  # 2023 d'abord
    assert proche(couleur(ami, 3), VERT)
    chercher(app, vues((1, *A)), vues((1, *A)))
    assert proche(couleur(ami, 3), VERT)
    assert len(os.listdir(os.path.join(app.config["DATA"], "photos"))) == 1


def test_une_photo_choisie_ne_bouge_plus(app, groupe, ami):
    groupe.post("/membres/3/photo", data={"photo": (io.BytesIO(png("purple")), "x.png")}, headers=O)
    chercher(app, vues((1, *A), (2, *B)))
    assert proche(couleur(ami, 3), (128, 0, 128)) and proche(couleur(ami, 4), BLEU)
    # L'admin préfère celle trouvée sur la capture : c'est aussi un choix.
    assert ami.get("/tetes/1").status_code == 403 and agir(ami, "/tetes/1").status_code == 403
    assert "/tetes/1" in groupe.get("/membres").text
    assert groupe.get("/tetes/1").mimetype == "image/webp"
    assert agir(groupe, "/tetes/1").status_code == 302
    assert proche(couleur(ami, 3), ROUGE)
    envoyer(ami, capture("green"), annee="2024")
    lire(app, reponse("yo", ["@leo", "Sami"]))
    chercher(app, vues((1, *A)))
    assert proche(couleur(ami, 3), ROUGE)
    assert agir(groupe, "/tetes/99").status_code == 404


def test_pseudo_attribue_a_quelqu_un_d_autre(app, groupe, ami):
    chercher(app, vues((1, *A)))
    agir(groupe, "/pseudos", p1="2")  # @leo était en fait Nora
    assert couleur(ami, 3) is None and proche(couleur(ami, 2), ROUGE)
    agir(groupe, "/pseudos", p1="hors")
    assert couleur(ami, 2) is None
    assert os.listdir(os.path.join(app.config["DATA"], "photos")) == []


def test_capture_supprimee_garde_la_photo(app, groupe, ami):
    chercher(app, vues((1, *A)))
    agir(groupe, "/captures/1/supprimer")
    assert lignes(app, "SELECT count(*) FROM tete") == [(0,)]
    assert proche(couleur(ami, 3), ROUGE)


@pytest.mark.parametrize("cadre", [
    (1, 40, 200, 80, 240),  # trop petite
    (1, 40, 200, 140, 260),  # coupée
    (1, 1100, 200, 1200, 300),  # hors de l'image
    (9, *A), (0, *A), (-1, *A),  # personne à ce numéro
    (1, 140, 300, 40, 200),  # à l'envers
])
def test_cadres_refuses(app, groupe, ami, cadre):
    assert chercher(app, vues(cadre))[1] == ["lue"]
    assert lignes(app, "SELECT count(*) FROM tete") == [(0,)]


def test_echecs_bornes_et_budget(app, groupe, ami):
    assert chercher(app, budget=0)[1] == ["budget"]
    assert chercher(app, erreur_api(429))[1] == ["panne"]
    _, etats = chercher(app, reponse(brut="{"), vues(fin="max_tokens"), reponse(brut='{"photos": [1]}'))
    assert etats == ["ratee"] * 3
    assert chercher(app)[1] == ["rien"]
    assert lignes(app, "SELECT tetes FROM capture") == [("echec",)]


def test_grande_capture_reduite_puis_remise_a_l_echelle(app, groupe, ami):
    envoyer(ami, capture("green", taille=(1125, 6000)), annee="2025")
    lire(app, *[reponse("yo", ["@leo"])])
    k = 1568 / round(1125 * 2.3)
    claude, _ = chercher(app, vues((1, *(round(v * k) for v in A))))
    assert proche(couleur(ami, 3), VERT)
    assert "1568 pixels" in claude.demandes[0]["messages"][0]["content"][1]["text"]


def test_assez_de_photos_on_arrete_de_payer(app, groupe, ami, monkeypatch):
    monkeypatch.setattr(tetes, "ASSEZ", 1)
    chercher(app, vues((1, *A), (2, *B)))
    envoyer(ami, capture("green"), annee="2024")
    lire(app, reponse("yo", ["@leo", "Sami"]))
    assert chercher(app)[1] == ["rien"]


def test_le_lecteur_cherche_apres_avoir_tout_lu(app, groupe, ami, monkeypatch):
    claude = FauxClaude(reponse("yo", ["@leo"]), vues((1, *A)), vues((1, *A)))
    monkeypatch.setattr(ia.anthropic, "Anthropic", lambda **_: claude)
    envoyer(ami, capture("green"), annee="2024")
    with app.app_context():
        ia.boucle("cle", app.config["DATA"], 5, suivre=False)
    assert claude.suite == [] and proche(couleur(ami, 3), VERT)


def test_migration_garde_les_photos(tmp_path):
    con = ouvrir(tmp_path / "v5.db")
    for version in MIGRATIONS[:5]:
        con.executescript(version)
    con.execute("PRAGMA user_version = 5")
    con.execute("INSERT INTO membre(nom, photo) VALUES ('Nora', 'x')")
    con.commit()
    con.close()
    migrer(tmp_path / "v5.db")
    con = ouvrir(tmp_path / "v5.db")
    assert tuple(con.execute("SELECT nom, photo, tete_id FROM membre").fetchone()) == ("Nora", "x", None)
    con.close()


@pytest.mark.parametrize("brut", [
    json.dumps({"photos": [{"numero": 1, "x1": 10**400, "y1": 200, "x2": 140, "y2": 300}]}),
    '{"photos": [{"numero": 1, "x1": 40, "y1": 200, "x2": 1e309, "y2": 300}]}',
    '{"photos": [{"numero": 1.0, "x1": 40, "y1": 200, "x2": 140, "y2": 300}]}',
    '{"photos": [{"numero": true, "x1": 40, "y1": 200, "x2": 140, "y2": 300}]}',
    '{"photos": {}}', '{"photos": ""}', "[]", "null",
])
def test_reponse_hostile(app, groupe, ami, brut):
    assert chercher(app, reponse(brut=brut))[1] == ["ratee"]
    assert lignes(app, "SELECT count(*) FROM tete") == [(0,)]


def test_pseudo_reattribue_pendant_la_decoupe(app, groupe, ami, monkeypatch):
    vrai = tetes.decouper

    def lent(*args):
        octets = vrai(*args)
        monkeypatch.setattr(tetes, "decouper", vrai)
        agir(groupe, "/pseudos", p1="hors")
        return octets

    monkeypatch.setattr(tetes, "decouper", lent)
    chercher(app, vues((1, *A)))
    assert couleur(ami, 3) is None


def test_retirer_efface_la_photo_sous_le_verrou(app, groupe, ami, monkeypatch):
    """Hors du verrou, un nouveau profil au même numéro pourrait perdre sa photo."""
    chercher(app, vues((1, *A), (2, *B)))
    vrai, libre = images.effacer, []

    def effacer(cible):
        con = sqlite3.connect(app.config["BASE"], timeout=0)
        try:
            con.execute("BEGIN IMMEDIATE")
            libre.append(cible)
        except sqlite3.OperationalError:
            pass
        con.close()
        vrai(cible)

    monkeypatch.setattr(images, "effacer", effacer)
    agir(groupe, "/membres/4/retirer")
    assert libre == [] and len(os.listdir(os.path.join(app.config["DATA"], "photos"))) == 1


def test_disque_plein_ne_cache_pas_la_depense(app, groupe, ami, monkeypatch):
    def plein(*_):
        raise OSError("disque plein")

    monkeypatch.setattr(images, "ecrire", plein)
    with pytest.raises(OSError):
        chercher(app, vues((1, *A)))
    assert lignes(app, "SELECT tetes FROM capture") == [("vue",)]
    assert lignes(app, "SELECT count(*) FROM depense WHERE dollars > 0") == [(2,)]
