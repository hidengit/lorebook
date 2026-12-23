"""Vie du groupe, recherche, pseudos et lecture automatique (faux client, aucun appel réel)."""

import io
import json
import os
import random
import re
import subprocess
import sys
import threading
import time
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import anthropic
import httpx2
import pytest
from PIL import Image
from test_site import O, admin, ami, app, creer, envoyer, lignes, png  # noqa: F401

import lorebook
from lorebook import comptes, ia, images
from lorebook.db import MIGRATIONS, migrer, ouvrir, plat

# ruff: noqa: F811


def agir(client, url, **champs):
    return client.post(url, data=champs, headers=O)


def reponse(texte="", pseudos=(), bulles=False, fin="end_turn", brut=None):
    corps = json.dumps({"texte": texte, "pseudos": list(pseudos), "bulles_envoyees": bulles})
    return SimpleNamespace(
        stop_reason=fin,
        content=[SimpleNamespace(type="text", text=corps if brut is None else brut)],
        usage=SimpleNamespace(input_tokens=5000, output_tokens=400),
    )


class FauxClaude:
    """Rend les réponses prévues, dans l'ordre ; lève celles qui sont des erreurs."""

    def __init__(self, *suite):
        self.suite, self.demandes, self.messages = list(suite), [], self

    def create(self, **demande):
        self.demandes.append(demande)
        r = self.suite.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def lire(app, *suite, budget=5):
    claude, etats = FauxClaude(*suite), []
    with app.app_context():
        for _ in range(len(suite) or 1):
            etats.append(ia.lire_une(claude, app.config["DATA"], budget))
    return claude, etats


def erreur_api(code):
    r = httpx2.Response(code, request=httpx2.Request("POST", "http://faux"))
    sorte = {401: anthropic.AuthenticationError, 429: anthropic.RateLimitError}
    return sorte.get(code, anthropic.APIStatusError)("x", response=r, body=None)


# --- Retweets, likes, commentaires


def test_un_retweet_et_un_like_par_compte(app, admin, ami):
    envoyer(ami, png(), annee="2021")
    for _ in range(3):  # trois clics veulent dire la même chose
        assert agir(ami, "/captures/1/reaction/rt", oui="1").status_code == 200
    agir(admin, "/captures/1/reaction/rt", oui="1")
    agir(ami, "/captures/1/reaction/like", oui="1")
    assert lignes(app, "SELECT sorte, count(*) FROM reaction GROUP BY 1 ORDER BY 1") == [
        ("like", 1), ("rt", 2)
    ]
    assert "Nora et Eren" in ami.get("/captures/1").text
    agir(ami, "/captures/1/reaction/rt", oui="0")
    assert lignes(app, "SELECT membre_id FROM reaction WHERE sorte = 'rt'") == [(1,)]
    assert agir(ami, "/captures/9/reaction/rt", oui="1").status_code == 404


def test_commentaires(app, admin, ami):
    lou = creer(app, "Lou")
    envoyer(ami, png(), annee="2021")
    r = agir(ami, "/captures/1/commentaires", texte=" <b>jpp</b> ")
    assert "&lt;b&gt;jpp" in r.text and "<b>jpp" not in r.text
    for mauvais in ("", "   ", "x" * 1001):
        assert agir(ami, "/captures/1/commentaires", texte=mauvais).status_code == 400
    assert agir(lou, "/commentaires/1/supprimer").status_code == 403
    assert "Effacer" not in lou.get("/captures/1").text
    assert agir(ami, "/commentaires/1/supprimer").status_code == 200
    agir(lou, "/captures/1/commentaires", texte="ok")
    assert agir(admin, "/commentaires/1/supprimer").status_code == 200
    assert lignes(app, "SELECT count(*) FROM commentaire") == [(0,)]


def test_preferees_classees_puis_departagees(app, admin, ami):
    for i, an in enumerate((2023, 2021, 2020, 2022, 2019)):
        envoyer(ami, png((i, 0, 0)), annee=an)
    for numero, qui in ((1, [ami]), (2, [ami]), (3, [ami]), (4, [ami, admin])):
        for c in qui:
            agir(c, f"/captures/{numero}/reaction/rt", oui="1")
    agir(ami, "/captures/1/commentaires", texte="un")

    def ordre(url):
        return [int(x.split('"')[0]) for x in ami.get(url).text.split('data-id="')[1:]]

    # 4 : deux RT. 1 : un commentaire de plus. Puis 3 (2020) avant 2 (2021). 5 : aucun RT.
    assert ordre("/preferees") == [4, 1, 3, 2]
    assert ordre("/preferees?annee=2020") == [3]
    assert ami.get("/preferees?annee=x").status_code == 400


def test_mes_likes_sont_les_miens(admin, ami):
    envoyer(ami, png(), annee="2021")
    agir(ami, "/captures/1/reaction/like", oui="1")
    assert 'data-id="1"' in ami.get("/likes").text
    assert 'data-id="1"' not in admin.get("/likes").text


def test_hasard(ami):
    assert ami.get("/hasard").location == "/"
    envoyer(ami, png(), annee="2021")
    assert ami.get("/hasard").location == "/#c1"


def test_supprimer_une_capture_emporte_tout(app, admin, ami):
    envoyer(ami, png(), annee="2021")
    agir(ami, "/captures/1/reaction/rt", oui="1")
    agir(ami, "/captures/1/commentaires", texte="un")
    agir(ami, "/captures/1/presence", membre="1", oui="1")
    lire(app, reponse("salut", ["Nora"]))
    agir(admin, "/captures/1/supprimer")
    for table in ("reaction", "commentaire", "correction", "apparition"):
        assert lignes(app, f"SELECT count(*) FROM {table}") == [(0,)]


# --- Nom du site et photos


def test_nom_du_site(app, admin, ami):
    assert "LoreBook" in app.test_client().get("/connexion").text
    assert agir(ami, "/reglages", nom="pirate").status_code == 403
    for mauvais in ("", " ", "x" * 31):
        assert agir(admin, "/reglages", nom=mauvais).status_code == 400
    agir(admin, "/reglages", nom="amis <i>")
    for c, url in ((ami, "/"), (app.test_client(), "/connexion")):
        assert "amis &lt;i&gt;" in c.get(url).text and "LoreBook" not in c.get(url).text


def test_photo_de_profil(app, admin, ami):
    import pathlib

    def poser(client, numero, octets):
        return client.post(
            f"/membres/{numero}/photo", data={"photo": (io.BytesIO(octets), "x.png")}, headers=O
        )

    assert ami.get("/photo/2").status_code == 404
    assert poser(ami, 1, png()).status_code == 403
    assert poser(ami, 2, b"rien").status_code == 400
    assert poser(ami, 2, png()).status_code == 302
    assert poser(admin, 2, png("blue")).status_code == 302
    assert Image.open(io.BytesIO(ami.get("/photo/2").data)).size == (256, 256)
    assert app.test_client().get("/photo/2").status_code == 401
    assert len(list(pathlib.Path(app.config["DATA"], "photos").iterdir())) == 1


# --- Lecture automatique


def test_lecture_puis_recherche_sans_accents(app, ami):
    envoyer(ami, png(), annee="2021")
    envoyer(ami, png("blue"), annee="2022")
    claude, etats = lire(app, reponse("Mais frérot tu DORS"), reponse("rien à voir"))
    assert etats == ["lue", "lue"] and claude.demandes[0]["model"] == "claude-haiku-5-5"
    agir(ami, "/captures/2/commentaires", texte="Hélène avait raison")

    def trouve(q):
        t = ami.get("/", query_string={"q": q}).text
        return [n for n in (1, 2) if f'data-id="{n}"' in t]

    assert trouve("frerot dors") == [1] and trouve("DÔRS") == [1]
    assert trouve("helene") == [2] and trouve("frerot raison") == []
    assert trouve("%") == [] and trouve("a") == [1, 2]
    assert "Aucune capture" in ami.get("/?q=zzz").text


def test_pseudos_relies_au_passe_et_au_futur(app, admin, ami):
    for i in range(3):
        envoyer(admin, png((i, 0, 0)), annee="2021")
    lire(app, reponse("a", ["@nora_x", "Léo 🌙"]), reponse("b", ["NORA_X ", "@Nora_X"]))
    assert lignes(app, "SELECT nom FROM pseudo ORDER BY id") == [
        ("@nora_x",), ("Léo 🌙",), ("NORA_X",)
    ]
    assert agir(ami, "/pseudos", p1="2").status_code == 403
    assert "@nora_x" in admin.get("/pseudos").text
    agir(admin, "/pseudos", p1="2", p2="nouveau", p3="hors")
    leo = lignes(app, "SELECT id FROM membre WHERE nom = 'Léo 🌙'")[0][0]

    def avec(*qui):
        t = ami.get("/", query_string={"avec": qui}).text
        return [n for n in (1, 2, 3) if f'data-id="{n}"' in t]

    assert avec(2) == [1, 2] and avec(leo) == [1] and avec(2, leo) == [1]  # passé
    lire(app, reponse("c", ["@nora_x"]))
    assert avec(2) == [1, 2, 3]  # futur, sans rien refaire
    agir(admin, "/pseudos", p1="aucun")
    assert avec(2) == []
    assert agir(admin, "/pseudos", p1="999").status_code == 400


def test_auteur_present_et_corrections(app, admin, ami):
    envoyer(ami, png(), annee="2021")
    lire(app, reponse("a", [], bulles=True))

    def presents():
        return lignes(app, "SELECT membre_id FROM presence WHERE capture_id = 1 ORDER BY 1")

    assert presents() == [(2,)]  # bulles à droite : Nora, qui a envoyé la capture
    agir(admin, "/captures/1/presence", membre="2", oui="0")
    agir(admin, "/captures/1/presence", membre="1", oui="1")
    assert presents() == [(1,)]
    agir(admin, "/captures/1/presence", membre="2", oui="1")
    assert presents() == [(1,), (2,)]
    assert agir(admin, "/captures/1/presence", membre="99", oui="1").status_code == 400


def test_reponse_inutilisable_abandonnee_apres_trois_essais(app, ami):
    envoyer(ami, png(), annee="2021")
    _, etats = lire(app, reponse(fin="max_tokens"), reponse(fin="refusal"), reponse(brut="{"))
    assert etats == ["ratee"] * 3
    assert lignes(app, "SELECT lecture, texte FROM capture") == [("echec", "")]
    assert lire(app)[1] == ["rien"]
    assert ami.get("/image/1/lecture").status_code == 200


def test_panne_ne_compte_pas_comme_un_essai(app, ami):
    envoyer(ami, png(), annee="2021")
    coupure = anthropic.APIConnectionError(request=httpx2.Request("POST", "http://faux"))
    assert lire(app, erreur_api(429), erreur_api(529), coupure)[1] == ["panne"] * 3
    assert lignes(app, "SELECT lecture, lecture_essais FROM capture") == [("attente", 0)]
    # 429 et 529 ne coûtent rien ; la coupure garde sa réserve, au cas où elle serait facturée.
    assert lignes(app, "SELECT dollars FROM depense WHERE dollars > 0") == [(ia.RESERVE,)]
    with pytest.raises(anthropic.AuthenticationError):
        lire(app, erreur_api(401))


def test_plafond_de_depense(app, ami):
    for i in range(3):
        envoyer(ami, png((i, 0, 0)), annee="2021")
    vrai = (5000 * 0.10 + 400 * 0.50) / 1e6
    claude, etats = lire(app, reponse(), reponse(), budget=ia.RESERVE + vrai / 2)
    assert etats == ["lue", "budget"] and len(claude.demandes) == 1
    assert lignes(app, "SELECT dollars FROM depense") == [(pytest.approx(vrai),)]


def test_ia_eteinte_sans_cle(app):
    sortie = app.test_cli_runner().invoke(args=["lire", "--suivre"]).output
    assert "éteinte" in sortie


def test_longue_capture_decoupee_sans_perte(app, ami):
    envoyer(ami, png(taille=(1080, 6000)), annee="2021")
    claude, _ = lire(app, reponse())
    contenu = claude.demandes[0]["messages"][0]["content"]
    assert [c["type"] for c in contenu] == ["image"] * 3 + ["text"]


# --- Constats de relecture


def test_origine_d_un_autre_protocole_refusee(ami):
    for origine in ("https://localhost", "javascript://localhost", "null"):
        r = ami.post("/captures", headers={"Origin": origine})
        assert r.status_code == 403, origine


def test_date_et_heure_aller_retour():
    """Propriété : une date écrite dans un nom usuel est relue à l'identique."""
    hasard, img = random.Random(7), Image.new("RGB", (9, 9))
    for _ in range(400):
        d = datetime(2019, 1, 1) + timedelta(seconds=hasard.randrange(7 * 365 * 86400))
        for forme in ("Screenshot_%Y%m%d-%H%M%S.png", "Screenshot_%Y%m%d_%H%M%S_X.jpg",
                      "Capture d’écran %Y-%m-%d à %H.%M.%S.png", "%Y-%m-%d-%H-%M-%S.png",
                      "Screenshot %Y-%m-%d at %I.%M.%S\u202f%p.png"):
            nom = d.strftime(forme)
            assert images.deviner_date(img, nom, "") == (d.date(), "nom", d.time().isoformat()), nom


@pytest.mark.parametrize(
    ("nom", "attendu"),
    [
        ("Screenshot_2020-02-30_2021-03-14.png", (date(2021, 3, 14), "nom", None)),
        ("Screenshot_2021-03-14_1920x1080.png", (date(2021, 3, 14), "nom", None)),
        ("Screenshot_2021-03-14_2022.png", (date(2021, 3, 14), "nom", None)),
        ("Screenshot 2023-05-14 at 3.45.12 PM.png", (date(2023, 5, 14), "nom", "15:45:12")),
        ("WhatsApp Image 2024-01-05 at 14.30.22.jpeg",
         (date(2024, 1, 5), "partage", "14:30:22")),
    ],
)
def test_noms_pieges(nom, attendu):
    assert images.deviner_date(Image.new("RGB", (9, 9)), nom, "") == attendu


def test_quota_ipv4_ecrite_en_ipv6():
    assert comptes._cle_ip("::ffff:192.0.2.1") == comptes._cle_ip("192.0.2.1") == "192.0.2.1"


def test_image_renvoyee_pendant_sa_suppression(app, admin, monkeypatch):
    """L'envoi tombe pile entre l'effacement de la ligne et celui des fichiers."""
    envoyer(admin, png(), annee="2021")
    jeton, vrai, fait = admin.get_cookie("lorebook").value, lorebook.db, []

    def db_piege():
        con = vrai()
        if not fait and not lignes(app, "SELECT id FROM capture"):
            fait.append(1)
            c = app.test_client()
            c.set_cookie("lorebook", jeton)
            fil = threading.Thread(target=lambda: fait.append(envoyer(c, png(), annee="2021")))
            fil.start()
            fil.join()
        return con

    monkeypatch.setattr(lorebook, "db", db_piege)
    agir(admin, "/captures/1/supprimer")
    assert fait[1].status_code == 201
    for sorte in ("mini", "lecture"):
        assert admin.get(f"/image/{fait[1].json['id']}/{sorte}").status_code == 200


def test_plat():
    assert plat("  ÉCOLE\n Œuf  ") == plat("ecole œuf") and plat(None) == ""


# --- Deuxième relecture


def test_site_et_lecteur_demarrent_ensemble(tmp_path):
    code = "import sys; from lorebook.db import migrer; sys.stdin.readline(); migrer(sys.argv[1])"
    for tour in range(2):
        duo = [
            subprocess.Popen(
                [sys.executable, "-c", code, str(tmp_path / f"{tour}.db")],
                stdin=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            for _ in range(3)
        ]
        time.sleep(0.3)  # tous prêts, puis départ commun
        for p in duo:
            p.stdin.write("\n")
            p.stdin.flush()
        for p in duo:
            erreurs = p.communicate(timeout=20)[1]
            assert p.returncode == 0, erreurs


def test_photo_remise_pendant_son_remplacement(app, ami, monkeypatch):
    """Rouge, puis bleu ; pendant l'effacement du rouge, l'ami remet le rouge."""

    def poser(client, couleur):
        fichier = (io.BytesIO(png(couleur)), "x.png")
        return client.post("/membres/1/photo", data={"photo": fichier}, headers=O)

    poser(ami, "red")
    vrai, fils = images.effacer, []
    jeton = ami.get_cookie("lorebook").value

    def effacer_lent(cible):
        if not fils:
            c = app.test_client()
            c.set_cookie("lorebook", jeton)
            fils.append(threading.Thread(target=poser, args=(c, "red")))
            fils[0].start()
            fils[0].join(timeout=0.5)  # avec le verrou, l'autre envoi attend son tour
        vrai(cible)

    monkeypatch.setattr(images, "effacer", effacer_lent)
    poser(ami, "blue")
    fils[0].join()
    assert ami.get("/photo/1").status_code == 200


def test_ranger_ne_detache_pas_un_ancien_membre(app, admin, ami):
    envoyer(ami, png(), annee="2021")
    lire(app, reponse("a", ["@nora_x"]))
    agir(admin, "/pseudos", p1="2")
    agir(admin, "/membres/2/acces")
    assert '<option value="2" selected>' in admin.get("/pseudos").text


@pytest.mark.parametrize(
    "corps",
    [
        {"texte": "a", "pseudos": "@nora", "bulles_envoyees": False},
        {"texte": "a", "pseudos": {"@nora": 1}, "bulles_envoyees": False},
        {"texte": "a", "pseudos": [], "bulles_envoyees": "false"},
        ["texte"],
    ],
)
def test_reponse_mal_typee_refusee(corps):
    with pytest.raises(ia.Illisible):
        ia.comprendre(reponse(brut=json.dumps(corps)))


# --- Profils sans compte


def test_profil_trie_avant_puis_invite(app, admin):
    """Le profil créé d'avance devient le compte : captures et pseudos suivent."""
    page = agir(admin, "/membres", nom="Karim", profil="1").text
    assert "Sans compte" in page and "/invitation/" not in page
    envoyer(admin, png(), annee="2020")
    lire(app, reponse("a", ["@karim_93"]))
    agir(admin, "/pseudos", p1="2")
    assert 'data-id="1"' in admin.get("/?avec=2").text
    c = app.test_client()
    assert c.post("/connexion", data={"nom": "Karim", "mdp": ""}, headers=O).status_code == 401
    lien = re.search(r"localhost(/invitation/[\w-]+)", agir(admin, "/membres/2/lien").text)[1]
    assert c.post(lien, data={"mdp": "un mot de passe long"}, headers=O).status_code == 302
    assert 'data-id="1"' in c.get("/?avec=2").text
    assert lignes(app, "SELECT count(*) FROM membre") == [(2,)]


def test_ancien_du_groupe_reste_dans_les_filtres(app, admin, ami):
    envoyer(admin, png(), annee="2020")
    agir(admin, "/captures/1/presence", membre="2", oui="1")
    agir(admin, "/membres/2/acces")
    assert "avec=2" in admin.get("/").text and "Avec Nora" in admin.get("/captures/1").text


def test_renommer(app, admin, ami):
    assert agir(ami, "/membres/1/nom", nom="x").status_code == 403
    assert agir(admin, "/membres/2/nom", nom="").status_code == 400
    assert agir(admin, "/membres/2/nom", nom="eren").status_code == 400  # déjà pris
    assert agir(admin, "/membres/9/nom", nom="x").status_code == 404
    assert agir(admin, "/membres/2/nom", nom="Nono").status_code == 302
    assert lignes(app, "SELECT nom FROM membre WHERE id = 2") == [("Nono",)]


def test_retirer_seulement_un_profil_sans_compte(app, admin, ami):
    agir(admin, "/membres", nom="Karim", profil="1")
    envoyer(admin, png(), annee="2020")
    lire(app, reponse("a", ["@karim_93"]))
    agir(admin, "/pseudos", p1="3")
    agir(admin, "/captures/1/presence", membre="3", oui="1")
    assert agir(ami, "/membres/3/retirer").status_code == 403
    for avec_compte in (1, 2):
        assert agir(admin, f"/membres/{avec_compte}/retirer").status_code == 400
    assert agir(admin, "/membres/3/retirer").status_code == 302
    assert lignes(app, "SELECT nom FROM membre ORDER BY id") == [("Eren",), ("Nora",)]
    assert lignes(app, "SELECT nom, membre_id FROM pseudo") == [("@karim_93", None)]
    assert admin.get("/captures/1").status_code == 200


def test_chacun_choisit_son_nom(app, admin, ami):
    envoyer(ami, png(), annee="2021")
    for mauvais in ("", "x" * 41, "eren"):
        r = agir(ami, "/profil", nom=mauvais)
        assert r.status_code == 400 and "Couper" not in r.text
    assert agir(ami, "/profil", nom=" Nora  B ").status_code == 302
    assert 'data-par="Nora B"' in admin.get("/").text  # partout, même sur le passé
    c = app.test_client()
    d = {"nom": "nora b", "mdp": "un mot de passe long"}
    assert c.post("/connexion", data=d, headers=O).status_code == 302
    assert lignes(app, "SELECT nom FROM membre ORDER BY id") == [("Eren",), ("Nora B",)]


def test_couleur_de_chacun(app, admin, ami):
    assert 'data-couleur="ciel"' in ami.get("/").text
    assert agir(ami, "/profil/couleur", couleur="rose").status_code == 302
    assert 'data-couleur="rose"' in ami.get("/").text
    assert 'data-couleur="ciel"' in admin.get("/").text
    assert agir(ami, "/profil/couleur", couleur='"><script>').status_code == 400
    style = app.test_client().get("/static/style.css").text
    assert all(f"[data-couleur={c}]" in style for c in lorebook.COULEURS)


def test_mot_de_passe_enregistrable_par_le_telephone(app, admin):
    """Safari n'associe un mot de passe qu'à un champ de nom visible."""
    page = agir(admin, "/membres", nom="Karim").text
    lien = re.search(r"localhost(/invitation/[\w-]+)", page)[1]
    champs = re.findall(r"<input[^>]+>", app.test_client().get(lien).text)
    nom, mdp = (next(c for c in champs if f'name="{n}"' in c) for n in ("nom", "mdp"))
    assert 'autocomplete="username"' in nom and 'value="Karim"' in nom and "hidden" not in nom
    assert 'autocomplete="new-password"' in mdp


def test_nom_reconnu_avec_ou_sans_accent(app, admin, ami):
    assert agir(ami, "/profil", nom="E\u0301lodie  B").status_code == 302
    assert lignes(app, "SELECT nom FROM membre WHERE id = 2") == [("\u00c9lodie B",)]
    for ecrit in ("Élodie B", "élodie b", "Elodie  B", " E\u0301LODIE B "):
        c, d = app.test_client(), {"nom": ecrit, "mdp": "un mot de passe long"}
        assert c.post("/connexion", data=d, headers=O).status_code == 302, ecrit
    for doublon in ("elodie b", "ÉLODIE B"):
        assert "existe déjà" in agir(admin, "/membres", nom=doublon, profil="1").text
    assert agir(ami, "/profil", nom="\u0301").status_code == 400


def test_migration_separe_les_noms_deja_en_double(tmp_path):
    con = ouvrir(tmp_path / "x.db")
    for version in MIGRATIONS[:3]:
        con.executescript(version)
    con.execute("PRAGMA user_version = 3")
    con.executemany("INSERT INTO membre(nom) VALUES (?)", [("Léo",), ("Leo",), ("Nora",)])
    con.commit()
    con.close()
    migrer(tmp_path / "x.db")
    con = ouvrir(tmp_path / "x.db")
    noms = [n["nom"] for n in con.execute("SELECT nom FROM membre ORDER BY id")]
    con.close()
    assert noms == ["Léo", "Leo 2", "Nora"]


def test_sauvegarde_restaurable(app, ami, tmp_path):
    """La copie, ouverte comme un site neuf, contient tout, même ce qui est supprimé ensuite."""
    envoyer(ami, png(), annee="2021")
    copie = str(tmp_path / "copie")

    def copier():
        return app.test_cli_runner().invoke(args=["sauvegarder", copie]).output

    assert "3 nouveaux fichiers" in copier() and "0 nouveaux fichiers" in copier()
    os.rename(copie + f"/lorebook-{date.today():%Y-%m-%d}.db", copie + "/lorebook.db")
    rendu = lorebook.create_app({"DATA": copie, "HTTPS": False}).test_client()
    d = {"nom": "Nora", "mdp": "un mot de passe long"}
    assert rendu.post("/connexion", data=d, headers=O).status_code == 302
    assert 'data-id="1"' in rendu.get("/").text
    assert rendu.get("/image/1/lecture").data == ami.get("/image/1/lecture").data


def test_sauvegarde_apres_coupure_et_en_double(app, ami, tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    from lorebook.sauvegarde import sauvegarder

    envoyer(ami, png())
    data = app.config["DATA"]
    copie = tmp_path / "copies"
    copie.mkdir()
    (copie / f"lorebook-{date.today():%Y-%m-%d}.db.tmp").write_bytes(b"moitie de base" * 500)
    with ThreadPoolExecutor(8) as p:
        faits = list(p.map(lambda _: sauvegarder(data, str(copie)), range(8)))
    assert sorted(n for _, n in faits) == [0] * 7 + [3]
    assert not list(copie.rglob("*.tmp*"))


def test_sauvegarde_garde_quatorze_jours(app, tmp_path):
    for j in range(1, 21):
        (tmp_path / f"lorebook-2020-01-{j:02}.db").touch()
    app.test_cli_runner().invoke(args=["sauvegarder", str(tmp_path)])
    bases = sorted(p.name for p in tmp_path.glob("lorebook-*.db"))
    assert len(bases) == 14 and bases[0] == "lorebook-2020-01-08.db"
