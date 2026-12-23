"""Copie de sécurité : la base du jour, et les images qui manquent."""

import contextlib
import fcntl
import os
import shutil
import sqlite3
from datetime import date

GARDEES = 14


def sauvegarder(data, dossier):
    """Une seule copie à la fois : le service quotidien et un déploiement peuvent tomber ensemble."""
    os.makedirs(dossier, mode=0o700, exist_ok=True)
    with open(os.path.join(dossier, ".verrou"), "w") as verrou:
        fcntl.flock(verrou, fcntl.LOCK_EX)  # rendu par le système, même après un arrêt brutal
        return _copier(data, dossier)


def _copier(data, dossier):
    """Copie la base (même pendant une écriture) et les nouvelles images.

    Une image supprimée du site reste dans la copie : c'est voulu, on peut la reprendre.

    Returns:
        (chemin de la base copiée, nombre d'images ajoutées)
    """
    cible = os.path.join(dossier, f"lorebook-{date.today():%Y-%m-%d}.db")
    for reste in (cible + ".tmp", cible + ".tmp-journal"):  # copie interrompue plus tôt
        with contextlib.suppress(FileNotFoundError):
            os.unlink(reste)
    source, copie = sqlite3.connect(os.path.join(data, "lorebook.db")), sqlite3.connect(cible + ".tmp")
    try:
        source.backup(copie)
    finally:
        copie.close()
        source.close()
    os.replace(cible + ".tmp", cible)
    # Après la base : toute image citée par la copie est donc présente, sauf suppression entre-temps.
    nouvelles = 0
    for sorte in ("originaux", "lecture", "mini", "photos"):
        depuis, vers = os.path.join(data, sorte), os.path.join(dossier, sorte)
        os.makedirs(vers, exist_ok=True)
        for nom in os.listdir(depuis) if os.path.isdir(depuis) else ():
            arrivee = os.path.join(vers, nom)
            if "." in nom and not os.path.exists(arrivee):  # sans point : écriture en cours
                try:
                    shutil.copy2(os.path.join(depuis, nom), arrivee + ".tmp")
                except FileNotFoundError:
                    continue
                os.replace(arrivee + ".tmp", arrivee)
                nouvelles += 1
    bases = sorted(n for n in os.listdir(dossier) if n.startswith("lorebook-") and n.endswith(".db"))
    for vieille in bases[:-GARDEES]:
        os.unlink(os.path.join(dossier, vieille))
    return cible, nouvelles
