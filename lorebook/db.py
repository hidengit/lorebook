"""Base SQLite : connexion par requête et schéma versionné."""

import sqlite3
import time
import unicodedata

from flask import current_app, g

# Une entrée par version. On n'en modifie jamais une déjà livrée : on en ajoute une.
MIGRATIONS = [
    """
    CREATE TABLE membre (
        id INTEGER PRIMARY KEY,
        nom TEXT NOT NULL UNIQUE COLLATE NOCASE,
        mdp_hash TEXT,
        admin INTEGER NOT NULL DEFAULT 0,
        actif INTEGER NOT NULL DEFAULT 1,
        invitation_hash TEXT UNIQUE,
        invitation_expire TEXT
    );
    CREATE TABLE session (
        jeton_hash TEXT PRIMARY KEY,
        membre_id INTEGER NOT NULL REFERENCES membre(id) ON DELETE CASCADE,
        expire TEXT NOT NULL
    );
    CREATE TABLE essai (cle TEXT NOT NULL, quand TEXT NOT NULL DEFAULT (datetime('now')));
    CREATE INDEX essai_cle ON essai(cle, quand);
    CREATE TABLE capture (
        id INTEGER PRIMARY KEY,
        sha256 TEXT NOT NULL UNIQUE,
        ext TEXT NOT NULL,
        largeur INTEGER NOT NULL,
        hauteur INTEGER NOT NULL,
        mini_hauteur INTEGER NOT NULL,
        annee INTEGER,
        mois INTEGER CHECK (mois BETWEEN 1 AND 12),
        jour INTEGER CHECK (jour BETWEEN 1 AND 31),
        date_source TEXT,
        annee_suggeree INTEGER,
        mois_suggere INTEGER,
        ajoutee_par INTEGER NOT NULL REFERENCES membre(id),
        ajoutee_le TEXT NOT NULL DEFAULT (datetime('now'))
    );
    CREATE INDEX capture_date ON capture(annee, mois, jour, id);
    """,
    # Dates automatiques : l'indice tiré du fichier devient la date, plus rien à valider.
    """
    ALTER TABLE capture ADD COLUMN heure TEXT;
    ALTER TABLE capture ADD COLUMN nom_fichier TEXT;
    ALTER TABLE capture ADD COLUMN fichier_date TEXT;
    UPDATE capture SET annee = annee_suggeree, mois = mois_suggere, date_source = 'fichier'
        WHERE annee IS NULL AND annee_suggeree IS NOT NULL;
    ALTER TABLE capture DROP COLUMN annee_suggeree;
    ALTER TABLE capture DROP COLUMN mois_suggere;
    """,
    # Vie du groupe, lecture automatique et pseudos.
    """
    CREATE TABLE reglage (cle TEXT PRIMARY KEY, valeur TEXT NOT NULL);
    ALTER TABLE membre ADD COLUMN photo TEXT;
    CREATE TABLE reaction (
        capture_id INTEGER NOT NULL REFERENCES capture(id) ON DELETE CASCADE,
        membre_id INTEGER NOT NULL REFERENCES membre(id),
        sorte TEXT NOT NULL CHECK (sorte IN ('rt', 'like')),
        quand TEXT NOT NULL DEFAULT (datetime('now')),
        PRIMARY KEY (capture_id, membre_id, sorte)
    );
    CREATE TABLE commentaire (
        id INTEGER PRIMARY KEY,
        capture_id INTEGER NOT NULL REFERENCES capture(id) ON DELETE CASCADE,
        membre_id INTEGER NOT NULL REFERENCES membre(id),
        texte TEXT NOT NULL,
        quand TEXT NOT NULL DEFAULT (datetime('now'))
    );
    CREATE INDEX commentaire_capture ON commentaire(capture_id);
    ALTER TABLE capture ADD COLUMN texte TEXT NOT NULL DEFAULT '';
    ALTER TABLE capture ADD COLUMN lecture TEXT NOT NULL DEFAULT 'attente';
    ALTER TABLE capture ADD COLUMN lecture_essais INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE capture ADD COLUMN bulles_envoyees INTEGER NOT NULL DEFAULT 0;
    CREATE TABLE depense (quand TEXT NOT NULL DEFAULT (datetime('now')), dollars REAL NOT NULL);
    CREATE TABLE pseudo (
        id INTEGER PRIMARY KEY,
        nom TEXT NOT NULL,
        cle TEXT NOT NULL UNIQUE,
        membre_id INTEGER REFERENCES membre(id),
        hors_groupe INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE apparition (
        capture_id INTEGER NOT NULL REFERENCES capture(id) ON DELETE CASCADE,
        pseudo_id INTEGER NOT NULL REFERENCES pseudo(id),
        PRIMARY KEY (capture_id, pseudo_id)
    );
    CREATE INDEX apparition_pseudo ON apparition(pseudo_id);
    CREATE TABLE correction (
        capture_id INTEGER NOT NULL REFERENCES capture(id) ON DELETE CASCADE,
        membre_id INTEGER NOT NULL REFERENCES membre(id),
        present INTEGER NOT NULL,
        PRIMARY KEY (capture_id, membre_id)
    );
    CREATE VIEW presence AS
        SELECT a.capture_id, p.membre_id FROM apparition a JOIN pseudo p ON p.id = a.pseudo_id
            WHERE p.membre_id IS NOT NULL
        UNION SELECT id, ajoutee_par FROM capture WHERE bulles_envoyees
        EXCEPT SELECT capture_id, membre_id FROM correction WHERE NOT present
        UNION SELECT capture_id, membre_id FROM correction WHERE present;
    """,
    # Couleur de chacun ; et « Élodie », « élodie » et « Elodie » sont la même personne.
    """
    ALTER TABLE membre ADD COLUMN couleur TEXT NOT NULL DEFAULT 'ciel';
    UPDATE membre SET nom = nom || ' ' || id WHERE EXISTS
        (SELECT 1 FROM membre m WHERE plat(m.nom) = plat(membre.nom) AND m.id < membre.id);
    CREATE UNIQUE INDEX membre_nom ON membre(plat(nom));
    """,
    # Doublons : empreinte visuelle, paires jugées différentes, fichiers fondus dans un autre.
    """
    ALTER TABLE capture ADD COLUMN empreinte TEXT;
    CREATE TABLE distincte (
        a INTEGER NOT NULL REFERENCES capture(id) ON DELETE CASCADE,
        b INTEGER NOT NULL REFERENCES capture(id) ON DELETE CASCADE,
        PRIMARY KEY (a, b),
        CHECK (a < b)
    );
    CREATE INDEX distincte_b ON distincte(b);
    CREATE TABLE fusion (
        sha256 TEXT PRIMARY KEY,
        capture_id INTEGER NOT NULL REFERENCES capture(id) ON DELETE CASCADE
    );
    CREATE INDEX fusion_capture ON fusion(capture_id);
    """,
    # Photos trouvées sur les captures. `tete_id` : photo posée par le site, donc remplaçable.
    """
    ALTER TABLE capture ADD COLUMN tetes TEXT NOT NULL DEFAULT 'attente';
    ALTER TABLE capture ADD COLUMN tetes_essais INTEGER NOT NULL DEFAULT 0;
    CREATE TABLE tete (
        id INTEGER PRIMARY KEY,
        capture_id INTEGER NOT NULL REFERENCES capture(id) ON DELETE CASCADE,
        pseudo_id INTEGER NOT NULL REFERENCES pseudo(id),
        x INTEGER NOT NULL,
        y INTEGER NOT NULL,
        cote INTEGER NOT NULL,
        empreinte TEXT NOT NULL
    );
    CREATE INDEX tete_capture ON tete(capture_id);
    CREATE INDEX tete_pseudo ON tete(pseudo_id);
    ALTER TABLE membre ADD COLUMN tete_id INTEGER REFERENCES tete(id) ON DELETE SET NULL;
    """,
]


def plat(texte):
    """Texte comparable : sans accents, sans majuscules, espaces simples."""
    lettres = unicodedata.normalize("NFKD", texte or "").casefold()
    return " ".join("".join(c for c in lettres if not unicodedata.combining(c)).split())


def ouvrir(chemin):
    """Ouvre la base avec les réglages communs (clés étrangères, attente des verrous)."""
    con = sqlite3.connect(chemin, timeout=10)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    con.create_function("plat", 1, plat, deterministic=True)
    return con


def migrer(chemin):
    """Amène la base à la dernière version du schéma, une transaction par étape."""
    con = ouvrir(chemin)
    # SQLite refuse aussitôt, sans attendre, si un autre démarrage fait ce même réglage.
    for essai in range(100):
        try:
            con.execute("PRAGMA journal_mode = WAL")
            break
        except sqlite3.OperationalError:
            if essai == 99:
                raise
            time.sleep(0.05)
    while True:
        # Le verrou d'écriture est pris avant de lire la version : deux démarrages
        # simultanés n'appliquent pas la même étape deux fois.
        con.isolation_level = None
        con.execute("BEGIN IMMEDIATE")
        version = con.execute("PRAGMA user_version").fetchone()[0]
        if version >= len(MIGRATIONS):
            con.execute("ROLLBACK")
            break
        for ordre in MIGRATIONS[version].split(";"):
            if ordre.strip():
                con.execute(ordre)
        con.execute(f"PRAGMA user_version = {version + 1}")
        con.execute("COMMIT")
    con.close()


def db():
    """Renvoie la connexion de la requête en cours."""
    if "db" not in g:
        g.db = ouvrir(current_app.config["BASE"])
    return g.db


def fermer(_erreur=None):
    """Ferme la connexion en fin de requête."""
    con = g.pop("db", None)
    if con is not None:
        con.close()
