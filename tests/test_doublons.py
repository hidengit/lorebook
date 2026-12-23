"""Doublons possibles : repérage sur des DM dessinés, puis fusion sans perte."""

import io
import os
import random
import re

import pytest
from PIL import Image, ImageDraw
from test_groupe import agir, lire, reponse
from test_site import O, admin, ami, app, creer, envoyer, lignes  # noqa: F401

from lorebook.db import MIGRATIONS, migrer, ouvrir

# ruff: noqa: F811


def dm(graine):
    """Fausse conversation : bulles placées au hasard, toujours pareilles pour une graine."""
    r = random.Random(graine)
    img = Image.new("RGB", (585, 1266), "white")
    d, y = ImageDraw.Draw(img), 160
    d.ellipse((60, 75, 110, 125), fill="orange")
    while y < 1080:
        large, haut, moi = r.randint(90, 420), r.choice([55, 85, 115]), r.random() < 0.5
        x = 565 - large if moi else 20
        d.rounded_rectangle((x, y, x + large, y + haut), 22, fill="#1d9bf0" if moi else "#e0e4e6")
        y += haut + r.choice([6, 25])
    return img


def fichier(img, sorte="PNG", **options):
    b = io.BytesIO()
    img.save(b, sorte, **options)
    return b.getvalue()


def copie(img, largeur=370, qualite=40):
    """La même image après un passage par une messagerie."""
    petite = img.resize((largeur, round(img.height * largeur / img.width)))
    return fichier(petite, "JPEG", quality=qualite)


def paires(client):
    page = client.get("/doublons").text
    return [
        tuple(sorted(map(int, p)))
        for p in re.findall(r'name="a" value="(\d+)"><input type="hidden" name="b" value="(\d+)"', page)
    ]


def test_seul_l_admin(app, admin, ami):
    for image in (fichier(dm(1)), copie(dm(1))):
        envoyer(ami, image)
    assert ami.get("/doublons").status_code == 403
    assert agir(ami, "/doublons", garde="1", retire="2").status_code == 403
    assert agir(ami, "/doublons/distinctes", a="1", b="2").status_code == 403
    assert "/doublons" in admin.get("/").text and "/doublons" not in ami.get("/").text
    assert lignes(app, "SELECT count(*) FROM capture") == [(2,)]


def test_copie_recompressee_reperee_et_dm_differents_ignores(app, admin, ami):
    for graine in range(12):
        envoyer(ami, fichier(dm(graine)))
    assert paires(admin) == []
    envoyer(ami, copie(dm(4)))
    assert paires(admin) == [(5, 13)]


def test_capture_recadree_reperee_par_son_texte(app, admin, ami):
    r = random.Random(3)
    mots = ["tu", "viens", "demain", "soir", "au", "match", "oui", "non", "mdr", "train"]
    phrases = [" ".join(r.choices(mots, k=8)) for _ in range(8)]
    bas = dm(1).crop((0, 500, 585, 1266))
    for image in (fichier(dm(1)), fichier(bas), fichier(dm(2)), fichier(dm(3))):
        envoyer(ami, image)
    assert paires(admin) == []
    lire(app, reponse("\n".join(phrases)), reponse("\n".join(phrases[4:])),
         reponse("tu viens demain soir"), reponse("tu viens demain soir ou pas"))
    assert paires(admin) == [(1, 2)]


def test_fusion_ne_perd_rien(app, admin, ami):
    envoyer(ami, fichier(dm(1)))
    envoyer(admin, copie(dm(1)), annee="2021")
    lire(app, reponse("salut", ["@nora"]), reponse("salut", ["@nora", "@leo"]))
    agir(ami, "/captures/1/reaction/rt", oui="1")
    agir(ami, "/captures/2/reaction/rt", oui="1")  # la même personne sur les deux
    agir(admin, "/captures/2/reaction/rt", oui="1")
    agir(ami, "/captures/2/reaction/like", oui="1")
    agir(ami, "/captures/1/commentaires", texte="un")
    agir(admin, "/captures/2/commentaires", texte="deux")
    agir(admin, "/captures/1/presence", membre="1", oui="0")
    agir(admin, "/captures/2/presence", membre="1", oui="1")
    agir(admin, "/captures/2/presence", membre="2", oui="1")

    for _ in range(2):  # un double clic ne fait rien de plus
        assert agir(admin, "/doublons", garde="1", retire="2").status_code == 302

    assert lignes(app, "SELECT id, annee, mois, date_source FROM capture") == [(1, 2021, 6, "nom")]
    assert lignes(app, "SELECT capture_id, membre_id, sorte FROM reaction ORDER BY 2, 3") == [
        (1, 1, "rt"), (1, 2, "like"), (1, 2, "rt")]
    assert lignes(app, "SELECT capture_id, texte FROM commentaire") == [(1, "un"), (1, "deux")]
    assert lignes(app, "SELECT count(*) FROM apparition WHERE capture_id = 1") == [(2,)]
    # Ce qui était dit sur la capture gardée l'emporte.
    assert lignes(app, "SELECT * FROM correction ORDER BY 2") == [(1, 1, 0), (1, 2, 1)]
    for sorte in ("originaux", "lecture", "mini"):
        assert len(os.listdir(os.path.join(app.config["DATA"], sorte))) == 1
    assert ami.get("/image/1/lecture").status_code == 200
    assert paires(admin) == []


def test_une_date_sure_n_est_pas_remplacee(app, admin, ami):
    envoyer(ami, fichier(dm(1)), annee="2020")
    envoyer(ami, copie(dm(1)), annee="2021")
    agir(admin, "/captures/1/date", annee="2019")
    agir(admin, "/doublons", garde="1", retire="2")
    assert lignes(app, "SELECT annee, date_source FROM capture") == [(2019, "membre")]


def test_fichier_retire_puis_renvoye(app, admin, ami):
    trois = [fichier(dm(1)), copie(dm(1)), copie(dm(1), 300)]
    for image in trois:
        envoyer(ami, image)
    agir(admin, "/doublons", garde="2", retire="3")
    agir(admin, "/doublons", garde="1", retire="2")  # le 3 suit le 2
    for image in trois:
        assert envoyer(ami, image).get_json() == {"statut": "doublon"}
    assert envoyer(ami, trois[2], annee="2022").get_json() == {"statut": "redatee"}
    assert lignes(app, "SELECT id, annee FROM capture") == [(1, 2022)]
    assert len(os.listdir(os.path.join(app.config["DATA"], "originaux"))) == 1
    # Capture supprimée pour de bon : l'image peut revenir, comme avant.
    agir(admin, "/captures/1/supprimer")
    assert envoyer(ami, trois[2]).status_code == 201


def test_garder_les_deux(app, admin, ami):
    for image in (fichier(dm(1)), copie(dm(1))):
        envoyer(ami, image)
    assert paires(admin) == [(1, 2)]
    for _ in range(2):
        assert agir(admin, "/doublons/distinctes", a="2", b="1").status_code == 302
    assert paires(admin) == []
    assert lignes(app, "SELECT count(*) FROM capture") == [(2,)]
    agir(admin, "/captures/1/supprimer")
    assert lignes(app, "SELECT count(*) FROM distincte") == [(0,)]


@pytest.mark.parametrize("corps", [{}, {"garde": "1"}, {"garde": "1", "retire": "1"},
                                   {"garde": "x", "retire": "1"}])
def test_demande_abimee(app, admin, ami, corps):
    envoyer(ami, fichier(dm(1)))
    assert agir(admin, "/doublons", **corps).status_code == 400
    assert agir(admin, "/doublons", garde="1", retire="99").status_code == 302
    assert lignes(app, "SELECT count(*) FROM capture") == [(1,)]


def test_captures_d_avant_la_mise_a_jour(app, admin, ami, tmp_path):
    for image in (fichier(dm(1)), copie(dm(1)), fichier(dm(2))):
        envoyer(ami, image)
    con = ouvrir(app.config["BASE"])
    con.execute("UPDATE capture SET empreinte = NULL")
    con.commit()
    con.close()
    os.unlink(os.path.join(app.config["DATA"], "mini",
                           lignes(app, "SELECT sha256 FROM capture WHERE id = 3")[0][0] + ".webp"))
    assert paires(admin) == [(1, 2)]
    # Une base de la version précédente garde ses captures.
    con = ouvrir(tmp_path / "v4.db")
    for version in MIGRATIONS[:4]:
        con.executescript(version)
    con.execute("PRAGMA user_version = 4")
    con.execute("INSERT INTO membre(nom) VALUES ('Nora')")
    con.execute("INSERT INTO capture(sha256, ext, largeur, hauteur, mini_hauteur, ajoutee_par)"
                " VALUES ('a', 'png', 1, 1, 1, 1)")
    con.commit()
    con.close()
    migrer(tmp_path / "v4.db")
    con = ouvrir(tmp_path / "v4.db")
    assert tuple(con.execute("SELECT id, sha256, empreinte FROM capture").fetchone()) == (1, "a", None)
    con.close()
