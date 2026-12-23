"""Doublons possibles : deux fichiers différents qui montrent la même capture."""

from collections import Counter, defaultdict
from heapq import nlargest
from itertools import chain

from PIL import Image

from . import images
from .db import plat

# Réglés sur des DM dessinés (voir les tests) : à ajuster sur de vraies captures si besoin.
IMAGE_PAREILLE = 0.8
TEXTE_PAREIL = 0.7
SUITES_MIN = 5  # sous ce nombre de suites de mots, un texte est trop court pour conclure
VOISINES = 5  # paires au plus par capture : les suivantes viennent après les premiers choix


def suites(texte):
    """Suites de 3 mots : un « je t'ai dit » en commun ne suffit pas à rapprocher deux DM."""
    mots = plat(texte).split()
    return {tuple(mots[i : i + 3]) for i in range(len(mots) - 2)}


def _par_image(captures, ecartees):
    """Même image recompressée ou réduite : [(ressemblance, a, b)] pour chaque capture."""
    # ponytail: toutes les paires, environ 1 s pour 3 000 captures ; seul l'admin ouvre la page.
    faites = [
        (c["largeur"] / c["hauteur"], c["id"], e, e.bit_count())
        for c in captures
        if (e := int(c["empreinte"] or "0", 16))
    ]
    faites.sort()
    for i, (forme, a, ea, na) in enumerate(faites):
        proches = []
        for j in range(i + 1, len(faites)):
            autre, b, eb, nb = faites[j]
            if autre > forme * 1.03:
                break
            commun = (ea & eb).bit_count()
            if commun >= IMAGE_PAREILLE * (na + nb - commun):
                paire = (min(a, b), max(a, b))
                if paire not in ecartees:
                    proches.append((commun / (na + nb - commun), *paire))
        yield proches


def _par_texte(captures, ecartees):
    """Même conversation recadrée : presque tout le texte de l'une est dans l'autre."""
    textes = {c["id"]: suites(c["texte"]) for c in captures}
    ou = defaultdict(list)
    for i, s in textes.items():
        for suite in s:
            ou[suite].append(i)
    for a, s in textes.items():
        # Une suite présente partout (texte d'interface) ne dit rien, et coûterait cher.
        communes = Counter(b for suite in s if len(ou[suite]) <= 20 for b in ou[suite] if b > a)
        proches = []
        for b, n in communes.items():
            petite = min(len(s), len(textes[b]))
            if petite >= SUITES_MIN and n >= TEXTE_PAREIL * petite and (a, b) not in ecartees:
                proches.append((n / petite, a, b))
        yield proches


def chercher(con):
    """Paires (id, id) à montrer à l'admin, les plus ressemblantes d'abord."""
    captures = con.execute(
        "SELECT id, largeur, hauteur, empreinte, texte FROM capture ORDER BY id"
    ).fetchall()
    ecartees = {tuple(p) for p in con.execute("SELECT a, b FROM distincte")}
    notes = {}
    for proches in chain(_par_image(captures, ecartees), _par_texte(captures, ecartees)):
        for note, *paire in nlargest(VOISINES, proches):
            notes[tuple(paire)] = max(note, notes.get(tuple(paire), 0))
    return sorted(notes, key=lambda p: (-notes[p], p))


def completer(con, data):
    """Calcule l'empreinte des captures ajoutées avant cette fonction."""
    for c in con.execute("SELECT id, sha256 FROM capture WHERE empreinte IS NULL").fetchall():
        try:
            with Image.open(images.chemin(data, "lecture", c["sha256"])) as img:
                e = images.empreinte(img)
        except OSError:
            continue  # fichier absent : la capture garde une chance par son texte
        with con:
            con.execute("UPDATE capture SET empreinte = ? WHERE id = ?", (e, c["id"]))


def fusionner(con, garde, retire):
    """Regroupe tout sur `garde` et retire l'autre ligne. À appeler dans une transaction.

    Args:
        garde, retire: lignes de la table capture.
    """
    g, r = garde["id"], retire["id"]
    # Un ami qui a liké les deux copies ne compte qu'une fois.
    con.execute(
        "INSERT OR IGNORE INTO reaction SELECT ?, membre_id, sorte, quand FROM reaction"
        " WHERE capture_id = ? ORDER BY rowid", (g, r),
    )
    con.execute("UPDATE commentaire SET capture_id = ? WHERE capture_id = ?", (g, r))
    con.execute(
        "INSERT OR IGNORE INTO apparition SELECT ?, pseudo_id FROM apparition"
        " WHERE capture_id = ?", (g, r),
    )
    con.execute(
        "INSERT OR IGNORE INTO correction SELECT ?, membre_id, present FROM correction"
        " WHERE capture_id = ?", (g, r),
    )
    if images.surete(retire) > images.surete(garde):
        con.execute(
            "UPDATE capture SET (annee, mois, jour, heure, date_source) ="
            " (SELECT annee, mois, jour, heure, date_source FROM capture WHERE id = ?)"
            " WHERE id = ?", (r, g),
        )
    # Le fichier retiré reste connu : le renvoyer ne recrée pas le doublon.
    con.execute("UPDATE fusion SET capture_id = ? WHERE capture_id = ?", (g, r))
    con.execute("INSERT INTO fusion VALUES (?, ?)", (retire["sha256"], g))
    con.execute("DELETE FROM capture WHERE id = ?", (r,))
