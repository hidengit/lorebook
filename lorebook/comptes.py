"""Comptes : mots de passe, sessions, invitations et limite d'essais."""

import hashlib
import ipaddress
import secrets

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

from .db import db, plat

HACHEUR = PasswordHasher()
# Vérifié quand le nom n'existe pas : le temps de réponse ne révèle pas les membres.
FAUX_HASH = HACHEUR.hash(secrets.token_hex(16))
MDP_MIN = 10
SESSION_JOURS = 90
INVITATION_JOURS = 7
FENETRE = "-15 minutes"
ESSAIS_PAR_NOM = 5
ESSAIS_PAR_IP = 30


def empreinte(jeton):
    """Seule l'empreinte des jetons est en base : la lire ne permet pas de se connecter."""
    return hashlib.sha256(jeton.encode()).hexdigest()


def ouvrir_session(membre_id):
    """Crée une session et renvoie le jeton à poser en cookie."""
    jeton = secrets.token_urlsafe(32)
    with db() as con:
        con.execute("DELETE FROM session WHERE expire < datetime('now')")
        con.execute(
            "INSERT INTO session VALUES (?, ?, datetime('now', ?))",
            (empreinte(jeton), membre_id, f"+{SESSION_JOURS} days"),
        )
    return jeton


def membre_du_jeton(jeton):
    """Membre actif lié à une session valide, sinon None."""
    if not jeton:
        return None
    return db().execute(
        "SELECT m.* FROM session s JOIN membre m ON m.id = s.membre_id"
        " WHERE s.jeton_hash = ? AND s.expire > datetime('now') AND m.actif = 1",
        (empreinte(jeton),),
    ).fetchone()


def fermer_session(jeton):
    """Rend le jeton inutilisable, même s'il a été copié."""
    with db() as con:
        con.execute("DELETE FROM session WHERE jeton_hash = ?", (empreinte(jeton),))


def _cle_ip(ip):
    # Une box IPv6 possède des milliards d'adresses : on compte par bloc /64.
    try:
        a = ipaddress.ip_address(ip or "")
    except ValueError:
        return "?"
    a = getattr(a, "ipv4_mapped", None) or a  # « ::ffff:1.2.3.4 » est une adresse IPv4
    return str(ipaddress.ip_network((a, 64), strict=False)) if a.version == 6 else str(a)


def connecter(nom, mdp, ip):
    """Vérifie un nom et un mot de passe.

    Returns:
        (membre ou None, True si trop d'essais)
    """
    cle_ip = f"ip:{_cle_ip(ip)}"
    cle_nom = f"{cle_ip}|{plat(nom)[:80]}"
    # L'essai est compté AVANT la vérification : des requêtes simultanées
    # ne peuvent pas toutes passer sous la limite.
    with db() as con:
        con.execute("DELETE FROM essai WHERE quand < datetime('now', ?)", (FENETRE,))
        con.executemany("INSERT INTO essai(cle) VALUES (?)", [(cle_ip,), (cle_nom,)])
    n = {
        c: db().execute("SELECT count(*) FROM essai WHERE cle = ?", (c,)).fetchone()[0]
        for c in (cle_ip, cle_nom)
    }
    if n[cle_ip] > ESSAIS_PAR_IP or n[cle_nom] > ESSAIS_PAR_NOM:
        return None, True
    m = db().execute("SELECT * FROM membre WHERE plat(nom) = plat(?) AND actif = 1", (nom,)).fetchone()
    try:
        HACHEUR.verify((m and m["mdp_hash"]) or FAUX_HASH, mdp)
    except (VerificationError, InvalidHashError):
        return None, False
    if not m or not m["mdp_hash"]:
        return None, False
    with db() as con:
        con.execute("DELETE FROM essai WHERE cle = ?", (cle_nom,))
    return m, False


def inviter(membre_id):
    """Crée un lien à usage unique ; le précédent cesse de marcher."""
    jeton = secrets.token_urlsafe(32)
    with db() as con:
        con.execute(
            "UPDATE membre SET invitation_hash = ?, invitation_expire = datetime('now', ?)"
            " WHERE id = ?",
            (empreinte(jeton), f"+{INVITATION_JOURS} days", membre_id),
        )
    return jeton


INVITATION_VALIDE = (
    "invitation_hash = ? AND invitation_expire > datetime('now') AND actif = 1"
)


def membre_invite(jeton):
    """Membre visé par un lien encore valable, sinon None."""
    return db().execute(
        f"SELECT * FROM membre WHERE {INVITATION_VALIDE}", (empreinte(jeton),)
    ).fetchone()


def accepter(jeton, mdp):
    """Enregistre le mot de passe choisi et consomme le lien en une seule opération."""
    hache = HACHEUR.hash(mdp)
    with db() as con:
        m = con.execute(
            "UPDATE membre SET mdp_hash = ?, invitation_hash = NULL, invitation_expire = NULL"
            f" WHERE {INVITATION_VALIDE} RETURNING id",
            (hache, empreinte(jeton)),
        ).fetchone()
        if m:
            con.execute("DELETE FROM session WHERE membre_id = ?", (m["id"],))
    return m["id"] if m else None
