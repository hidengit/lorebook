"""Doublons possibles : deux fichiers différents qui montrent la même capture."""

from collections import Counter, defaultdict
from itertools import combinations

from PIL import Image

from . import images
from .db import plat

# Réglés sur des DM dessinés (voir les tests) : à ajuster sur de vraies captures si besoin.
IMAGE_PAREILLE = 0.8
TEXTE_PAREIL = 0.7
SUITES_MIN = 5  # sous ce nombre de suites de mots, un texte est trop court pour conclure


def suites(texte):
    """Suites de 3 mots : un « je t'ai dit » en commun ne suffit pas à rapprocher deux DM."""
    mots = plat(texte).split()
    return {tuple(mots[i : i + 3]) for i in range(len(mots) - 2)}


def _par_image(captures):
    """Même image recompressée ou réduite."""
    # ponytail: toutes les paires, environ 1 s pour 3 000 captures ; seul l'admin ouvre la page.
    faites = [
        (c["id"], c["largeur"] / c["hauteur"], e)
        for c in captures
        if (e := int(c["empreinte"] or "0", 16))
    ]
    faites.sort(key=lambda f: f[1])
    for i, (a, forme, ea) in enumerate(faites):
        for j in range(i + 1, len(faites)):
            b, autre, eb = faites[j]
            if autre > forme * 1.03:
                break
            commun = (ea & eb).bit_count()
            if commun >= IMAGE_PAREILLE * (ea | eb).bit_count():
                yield (min(a, b), max(a, b)), commun / (ea | eb).bit_count()


def _par_texte(captures):
    """Même conversation recadrée : presque tout le texte de l'une est dans l'autre."""
    ou = defaultdict(list)
    for c in captures:
        for s in suites(c["texte"]):
            ou[s].append(c["id"])
    # Une suite présente partout (texte d'interface) ne dit rien, et coûterait cher.
    ou = [ids for ids in ou.values() if len(ids) <= 20]
    tailles = Counter(i for ids in ou for i in ids)
    communes = Counter(p for ids in ou for p in combinations(sorted(ids), 2))
    for (a, b), n in communes.items():
        petite = min(tailles[a], tailles[b])
        if petite >= SUITES_MIN and n >= TEXTE_PAREIL * petite:
            yield (a, b), n / petite


def chercher(con):
    """Paires (id, id) à montrer à l'admin, les plus ressemblantes d'abord."""
    captures = con.execute("SELECT id, largeur, hauteur, empreinte, texte FROM capture").fetchall()
    ecartees = {tuple(p) for p in con.execute("SELECT a, b FROM distincte")}
    notes = {}
    for paire, note in (*_par_image(captures), *_par_texte(captures)):
        if paire not in ecartees:
            notes[paire] = max(note, notes.get(paire, 0))
    return sorted(notes, key=lambda p: (-notes[p], p))


def completer(con, data):
    """Calcule l'empreinte des captures ajoutées avant cette fonction."""
    for c in con.execute("SELECT id, sha256 FROM capture WHERE empreinte IS NULL").fetchall():
        try:
            with Image.open(images.chemin(data, "mini", c["sha256"])) as img:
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
