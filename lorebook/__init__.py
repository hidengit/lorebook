"""LoreBook : archive privée de captures d'écran d'un groupe d'amis."""

import io
import os
import sqlite3
import unicodedata
from calendar import monthrange
from datetime import date, datetime
from itertools import groupby

import click
from flask import (
    Flask,
    abort,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    url_for,
)
from werkzeug.middleware.proxy_fix import ProxyFix

from . import comptes, doublons, ia, images, sauvegarde, tetes
from .db import db, fermer, migrer, plat

# Fonds au choix de chacun ; les teintes sont dans style.css.
COULEURS = ["ciel", "menthe", "beurre", "rose", "lilas", "blanc"]
ORDRE_DATE = (
    "annee IS NULL, annee, mois IS NULL, mois, jour IS NULL, jour, heure IS NULL, heure, c.id"
)
# Tout ce qu'une recherche regarde, sans accents ni majuscules.
CHERCHABLE = """plat(
    c.texte
    || ' ' || coalesce((SELECT group_concat(texte, ' ') FROM commentaire
                        WHERE capture_id = c.id), '')
    || ' ' || coalesce((SELECT group_concat(p.nom, ' ') FROM apparition a
                        JOIN pseudo p ON p.id = a.pseudo_id WHERE a.capture_id = c.id), '')
    || ' ' || coalesce((SELECT group_concat(q.nom, ' ') FROM presence v
                        JOIN membre q ON q.id = v.membre_id WHERE v.capture_id = c.id), '')
)"""
# Les seules pages visibles sans compte. Toute nouvelle route est fermée d'office.
PUBLIC = {"static", "connexion", "invitation"}
MOIS = [
    "janvier", "février", "mars", "avril", "mai", "juin",
    "juillet", "août", "septembre", "octobre", "novembre", "décembre",
]


def date_lisible(c):
    """« 14 mars 2021 », « Mars 2021 », « 2021 » ou « Sans date »."""
    if not c["annee"]:
        return "Sans date"
    mots = [str(c["annee"])]
    if c["mois"]:
        mots.insert(0, MOIS[c["mois"] - 1])
        if c["jour"]:
            mots.insert(0, "1er" if c["jour"] == 1 else str(c["jour"]))
    texte = " ".join(mots)
    return texte[0].upper() + texte[1:]


def date_courte(c):
    """Légende sous une vignette, l'année étant déjà en titre : « 14 mars », « Mars »."""
    if not c["mois"]:
        return ""
    return date_lisible(c).removesuffix(f" {c['annee']}")


def jour_du(quand):
    """« 3 mai 2024 » à partir d'un horodatage de la base."""
    d = datetime.fromisoformat(quand)
    return f"{'1er' if d.day == 1 else d.day} {MOIS[d.month - 1]} {d.year}"


def enumerer(noms):
    """« Nora, Léo et Sami »."""
    noms = list(noms)
    return " et ".join(filter(None, [", ".join(noms[:-1]), *noms[-1:]]))


def _entier(valeur, mini, maxi):
    """Entier d'un formulaire ; None si vide, erreur 400 s'il est hors limites."""
    if not valeur:
        return None
    if not valeur.isascii() or not valeur.isdigit() or not mini <= int(valeur) <= maxi:
        abort(400)
    return int(valeur)


def _annee(valeur):
    return _entier(valeur, images.ANNEE_MIN, date.today().year)


def create_app(config=None):
    """Fabrique l'application ; `config` remplace les variables d'environnement (tests)."""
    env = os.environ.get
    app = Flask(__name__)
    app.config.update(
        DATA=os.path.abspath(env("LOREBOOK_DATA", "data")),
        HTTPS=env("LOREBOOK_HTTPS", "1") != "0",
        NOM=env("LOREBOOK_NOM", "LoreBook"),
        IA_CLE=env("LOREBOOK_CLE_API", ""),
        IA_BUDGET=float(env("LOREBOOK_IA_BUDGET", "5")),
        MAX_CONTENT_LENGTH=int(env("LOREBOOK_TAILLE_MAX_MO", "25")) * 1024 * 1024,
    )
    app.config.update(config or {})
    data = app.config["DATA"]
    app.config["BASE"] = os.path.join(data, "lorebook.db")
    os.makedirs(data, mode=0o700, exist_ok=True)
    migrer(app.config["BASE"])
    if env("LOREBOOK_PROXY", "0") == "1":
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
    app.teardown_appcontext(fermer)
    app.jinja_env.globals.update(
        date_lisible=date_lisible, date_courte=date_courte, enumerer=enumerer, MOIS=MOIS
    )
    app.jinja_env.filters["jour"] = jour_du
    # Le préfixe __Host- interdit à un sous-domaine voisin de poser ce cookie.
    cookie = "__Host-lorebook" if app.config["HTTPS"] else "lorebook"

    @app.before_request
    def proteger():
        g.membre = None
        # Protocole compris : une page http:// du même nom ne passe pas.
        meme_site = request.headers.get("Sec-Fetch-Site", "same-origin") == "same-origin" and (
            request.headers.get("Origin") == request.host_url.rstrip("/")
        )
        if request.method not in ("GET", "HEAD", "OPTIONS") and not meme_site:
            abort(403)
        if request.endpoint == "static":
            return None
        g.membre = comptes.membre_du_jeton(request.cookies.get(cookie))
        if g.membre or request.endpoint in PUBLIC:
            return None
        if request.method == "GET" and request.endpoint not in ("image", "photo"):
            return redirect(url_for("connexion"))
        abort(401)

    @app.after_request
    def entetes(r):
        r.headers["Content-Security-Policy"] = (
            "default-src 'none'; script-src 'self'; style-src 'self'; font-src 'self'; connect-src 'self';"
            " img-src 'self' blob: data:; form-action 'self'; base-uri 'none';"
            " frame-ancestors 'none'"
        )
        r.headers["X-Content-Type-Options"] = "nosniff"
        r.headers["Referrer-Policy"] = "same-origin"
        r.headers["X-Robots-Tag"] = "noindex, nofollow"
        if request.endpoint != "static":
            # Le navigateur redemande toujours l'accord du serveur, images comprises.
            r.headers["Cache-Control"] = "private, no-cache"
        return r

    @app.context_processor
    def nom_du_site():
        ligne = db().execute("SELECT valeur FROM reglage WHERE cle = 'nom'").fetchone()
        site = {"site": ligne["valeur"] if ligne else app.config["NOM"]}
        if g.get("membre") and g.membre["admin"]:
            site["a_ranger"] = db().execute(
                "SELECT count(*) FROM pseudo WHERE membre_id IS NULL AND NOT hors_groupe"
                " AND id IN (SELECT pseudo_id FROM apparition)"
            ).fetchone()[0]
        return site

    def page(modele, **donnees):
        annees = range(date.today().year, images.ANNEE_MIN - 1, -1)
        return render_template(modele, moi=g.membre, annees=annees, **donnees)

    def les_membres():
        """Les amis, par nom, sans compte et anciens compris s'ils sont sur une capture."""
        return db().execute(
            "SELECT * FROM membre"
            " WHERE actif OR id IN (SELECT membre_id FROM presence) ORDER BY nom"
        ).fetchall()

    def lister(ou="1", valeurs=(), ordre=ORDRE_DATE):
        """Captures avec leur auteur et leurs compteurs ; `ou` et `ordre` sont du SQL fixe."""
        return db().execute(
            "SELECT c.*, m.nom AS par,"
            " (SELECT count(*) FROM reaction WHERE capture_id = c.id AND sorte = 'rt') AS rts,"
            " (SELECT count(*) FROM reaction WHERE capture_id = c.id AND sorte = 'like') AS likes,"
            " (SELECT count(*) FROM commentaire WHERE capture_id = c.id) AS commentaires"
            " FROM capture c JOIN membre m ON m.id = c.ajoutee_par"
            f" WHERE {ou} ORDER BY {ordre}",
            valeurs,
        ).fetchall()

    def par_an(lignes):
        return [(a, list(cs)) for a, cs in groupby(lignes, key=lambda c: c["annee"])]

    def poser_session(membre_id):
        r = redirect(url_for("accueil"))
        r.set_cookie(
            cookie,
            comptes.ouvrir_session(membre_id),
            max_age=comptes.SESSION_JOURS * 86400,
            httponly=True,
            secure=app.config["HTTPS"],
            samesite="Lax",
        )
        return r

    def admin_seulement():
        if not g.membre["admin"]:
            abort(403)

    def capture_ou_404(numero):
        c = db().execute("SELECT * FROM capture WHERE id = ?", (numero,)).fetchone()
        return c or abort(404)

    # --- Connexion

    @app.route("/connexion", methods=["GET", "POST"])
    def connexion():
        if request.method == "GET":
            return redirect(url_for("accueil")) if g.membre else render_template("connexion.html")
        nom = request.form.get("nom", "").strip()
        m, bloque = comptes.connecter(nom, request.form.get("mdp", ""), request.remote_addr)
        if m:
            return poser_session(m["id"])
        erreur = (
            "Trop d'essais. Réessaie dans 15 minutes."
            if bloque
            else "Nom ou mot de passe incorrect."
        )
        return render_template("connexion.html", erreur=erreur, nom=nom), 429 if bloque else 401

    @app.post("/deconnexion")
    def deconnexion():
        comptes.fermer_session(request.cookies[cookie])
        r = redirect(url_for("connexion"))
        r.delete_cookie(cookie, secure=app.config["HTTPS"], httponly=True, samesite="Lax")
        return r

    @app.route("/invitation/<jeton>", methods=["GET", "POST"])
    def invitation(jeton):
        invite = comptes.membre_invite(jeton)
        if not invite:
            return render_template("invitation.html", invite=None), 404
        if request.method == "GET":
            return render_template("invitation.html", invite=invite, mini=comptes.MDP_MIN)
        mdp = request.form.get("mdp", "")
        if len(mdp) < comptes.MDP_MIN:
            erreur = f"Il faut au moins {comptes.MDP_MIN} caractères."
            return render_template(
                "invitation.html", invite=invite, mini=comptes.MDP_MIN, erreur=erreur
            ), 400
        membre_id = comptes.accepter(jeton, mdp)
        return poser_session(membre_id) if membre_id else abort(404)

    # --- Captures

    @app.get("/")
    def accueil():
        amis = les_membres()
        choisis = {_entier(v, 1, 2**31) for v in request.args.getlist("avec") if v}
        cherche = request.args.get("q", "").strip()[:200]
        conditions, valeurs = ["1"], []
        for i in sorted(choisis):  # Nora ET Léo : les captures où les deux sont là
            conditions.append("c.id IN (SELECT capture_id FROM presence WHERE membre_id = ?)")
            valeurs.append(i)
        # ponytail: parcourt tous les textes à chaque recherche ; FTS5 au-delà de ~20 000 captures.
        for mot in plat(cherche).split():
            conditions.append(f"instr({CHERCHABLE}, ?)")
            valeurs.append(mot)
        lignes = lister(" AND ".join(conditions), valeurs)
        return page(
            "grille.html", groupes=par_an(lignes), n=len(lignes), amis=amis, choisis=choisis,
            # Toucher un visage l'ajoute au filtre, ou l'en retire.
            bascules={m["id"]: sorted(choisis ^ {m["id"]}) for m in amis},
            q=cherche, filtre=bool(choisis or cherche), vue="toutes",
        )

    @app.get("/preferees")
    def preferees():
        annee = _annee(request.args.get("annee"))
        lignes = lister(
            "rts > 0 AND (? IS NULL OR annee = ?)", (annee, annee),
            f"rts DESC, commentaires DESC, {ORDRE_DATE} LIMIT 100",
        )
        retweets = "SELECT DISTINCT annee FROM capture JOIN reaction ON capture_id = id"
        ans = db().execute(
            f"{retweets} WHERE sorte = 'rt' AND annee IS NOT NULL ORDER BY annee"
        ).fetchall()
        return page("preferees.html", lignes=lignes, ans=ans, annee=annee, vue="preferees")

    @app.get("/likes")
    def likes():
        lignes = lister(
            "EXISTS (SELECT 1 FROM reaction WHERE capture_id = c.id AND membre_id = ?"
            " AND sorte = 'like')", (g.membre["id"],),
        )
        return page("likes.html", groupes=par_an(lignes), n=len(lignes), vue="likes")

    @app.get("/hasard")
    def hasard():
        c = db().execute("SELECT id FROM capture ORDER BY random() LIMIT 1").fetchone()
        return redirect(url_for("accueil", _anchor=f"c{c['id']}" if c else None))

    @app.get("/annees")
    def par_annee():
        # SQLite renvoie l'id de la ligne qui porte le max : la capture la plus haute
        # fait une couverture carrée sans texte coupé sur les côtés.
        lignes = db().execute(
            "SELECT annee, count(*) AS n, id, max(1.0 * hauteur / largeur) FROM capture"
            " WHERE annee IS NOT NULL GROUP BY annee ORDER BY annee"
        ).fetchall()
        return page("annees.html", lignes=lignes, vue="annees")

    @app.get("/image/<int:numero>/<any(mini, lecture):sorte>")
    def image(numero, sorte):
        c = capture_ou_404(numero)
        return send_file(
            images.chemin(data, sorte, c["sha256"]),
            mimetype="image/webp",
            etag=f"{c['sha256']}-{sorte}",
        )

    @app.post("/captures")
    def ajouter():
        fichier = request.files.get("image") or abort(400)
        octets = fichier.read()
        try:
            p = images.preparer(octets)
        except images.ImageRefusee as e:
            return jsonify(erreur=str(e)), 400
        nom, modifie = (fichier.filename or "")[:255], request.form.get("modifie", "")[:19]
        jour, source, heure = images.deviner_date(p["img"], nom, modifie)
        dates = (jour and jour.year, jour and jour.month, jour and jour.day, heure, source)
        # Le verrou d'écriture couvre fichiers et ligne : ni double envoi, ni suppression
        # de la même image ne peut passer entre les deux.
        with db() as con:
            con.execute("BEGIN IMMEDIATE")
            fondue = con.execute(
                "SELECT c.* FROM fusion f JOIN capture c ON c.id = f.capture_id"
                " WHERE f.sha256 = ?", (p["sha256"],),
            ).fetchone()
            if fondue:
                return completer_date(con, fondue, dates)
            images.ecrire(images.chemin(data, "originaux", p["sha256"], p["ext"]), octets)
            images.ecrire(images.chemin(data, "lecture", p["sha256"]), p["lecture"])
            images.ecrire(images.chemin(data, "mini", p["sha256"]), p["mini"])
            ligne = con.execute(
                "INSERT INTO capture(sha256, ext, largeur, hauteur, mini_hauteur, annee, mois,"
                " jour, heure, date_source, nom_fichier, fichier_date, ajoutee_par, empreinte)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(sha256) DO NOTHING RETURNING id",
                (p["sha256"], p["ext"], p["largeur"], p["hauteur"], p["mini_hauteur"], *dates,
                 nom, modifie, g.membre["id"], p["empreinte"]),
            ).fetchone()
            if ligne:
                return jsonify(statut="ajoutee", id=ligne["id"], datee=bool(jour)), 201
            c = con.execute("SELECT * FROM capture WHERE sha256 = ?", (p["sha256"],)).fetchone()
            return completer_date(con, c, dates)

    def completer_date(con, c, dates):
        """Renvoyer une image déjà là complète sa date si le nouveau fichier en sait plus."""
        if images.surete({"date_source": dates[4], "jour": dates[2]}) <= images.surete(c):
            return jsonify(statut="doublon")
        con.execute(
            "UPDATE capture SET annee = ?, mois = ?, jour = ?, heure = ?, date_source = ?"
            " WHERE id = ?", (*dates, c["id"]),
        )
        return jsonify(statut="redatee")

    @app.post("/captures/<int:numero>/date")
    def dater(numero):
        c = capture_ou_404(numero)
        # Tout le monde aide à dater ; corriger une date déjà posée est réservé.
        if c["annee"] and not (g.membre["admin"] or g.membre["id"] == c["ajoutee_par"]):
            abort(403)
        annee = _annee(request.form.get("annee")) or abort(400)
        mois = _entier(request.form.get("mois"), 1, 12)
        jour = _entier(request.form.get("jour"), 1, 31)
        if jour and not (mois and jour <= monthrange(annee, mois)[1]):
            abort(400)
        with db() as con:
            con.execute(
                "UPDATE capture SET annee = ?, mois = ?, jour = ?, date_source = 'membre',"
                " heure = CASE WHEN (annee, mois, jour) IS (?, ?, ?) THEN heure END WHERE id = ?",
                (annee, mois, jour, annee, mois, jour, numero),
            )
        return redirect(url_for("accueil", _anchor=f"c{numero}"))

    @app.post("/captures/<int:numero>/supprimer")
    def supprimer(numero):
        admin_seulement()
        c = capture_ou_404(numero)
        with db() as con:
            con.execute("DELETE FROM capture WHERE id = ?", (numero,))
        effacer_fichiers(c)
        return redirect(url_for("accueil"))

    def effacer_fichiers(c):
        # Deuxième transaction : si l'image vient d'être renvoyée, ses fichiers restent.
        with db() as con:
            con.execute("BEGIN IMMEDIATE")
            revenue = con.execute("SELECT 1 FROM capture WHERE sha256 = ?", (c["sha256"],))
            if not revenue.fetchone():
                for sorte, ext in (("originaux", c["ext"]), ("lecture", "webp"), ("mini", "webp")):
                    images.effacer(images.chemin(data, sorte, c["sha256"], ext))

    # --- Vie du groupe : chaque action renvoie le panneau de la capture, à jour

    @app.get("/captures/<int:numero>")
    def panneau(numero):
        c = lister("c.id = ?", (numero,))
        if not c:
            abort(404)
        reactions = db().execute(
            "SELECT r.sorte, m.id, m.nom FROM reaction r JOIN membre m ON m.id = r.membre_id"
            " WHERE capture_id = ? ORDER BY r.rowid", (numero,),
        ).fetchall()
        fils = db().execute(
            "SELECT k.*, m.nom, m.photo FROM commentaire k JOIN membre m ON m.id = k.membre_id"
            " WHERE capture_id = ? ORDER BY k.id", (numero,),
        ).fetchall()
        presents = {
            v["membre_id"]
            for v in db().execute(
                "SELECT membre_id FROM presence WHERE capture_id = ?", (numero,)
            )
        }
        pseudos = db().execute(
            "SELECT p.nom FROM apparition a JOIN pseudo p ON p.id = a.pseudo_id"
            " WHERE capture_id = ? AND membre_id IS NULL ORDER BY p.nom", (numero,),
        ).fetchall()
        return page(
            "panneau.html", c=c[0], fils=fils, presents=presents, amis=les_membres(),
            pseudos=pseudos, qui={
                s: {r["id"]: r["nom"] for r in reactions if r["sorte"] == s} for s in ("rt", "like")
            },
        )

    @app.post("/captures/<int:numero>/reaction/<any(rt, like):sorte>")
    def reagir(numero, sorte):
        capture_ou_404(numero)
        # Le client dit l'état voulu : un double clic ne peut pas compter deux fois.
        with db() as con:
            if request.form.get("oui") == "1":
                con.execute(
                    "INSERT OR IGNORE INTO reaction(capture_id, membre_id, sorte) VALUES (?, ?, ?)",
                    (numero, g.membre["id"], sorte),
                )
            else:
                con.execute(
                    "DELETE FROM reaction WHERE capture_id = ? AND membre_id = ? AND sorte = ?",
                    (numero, g.membre["id"], sorte),
                )
        return panneau(numero)

    @app.post("/captures/<int:numero>/commentaires")
    def commenter(numero):
        capture_ou_404(numero)
        texte = request.form.get("texte", "").strip()
        if not 1 <= len(texte) <= 1000:
            abort(400)
        with db() as con:
            con.execute(
                "INSERT INTO commentaire(capture_id, membre_id, texte) VALUES (?, ?, ?)",
                (numero, g.membre["id"], texte),
            )
        return panneau(numero)

    @app.post("/commentaires/<int:numero>/supprimer")
    def supprimer_commentaire(numero):
        k = db().execute("SELECT * FROM commentaire WHERE id = ?", (numero,)).fetchone()
        if not k:
            abort(404)
        if not (g.membre["admin"] or k["membre_id"] == g.membre["id"]):
            abort(403)
        with db() as con:
            con.execute("DELETE FROM commentaire WHERE id = ?", (numero,))
        return panneau(k["capture_id"])

    @app.post("/captures/<int:numero>/presence")
    def corriger_presence(numero):
        capture_ou_404(numero)
        membre = _entier(request.form.get("membre"), 1, 2**31)
        if not db().execute("SELECT 1 FROM membre WHERE id = ?", (membre,)).fetchone():
            abort(400)
        with db() as con:
            con.execute(
                "INSERT INTO correction VALUES (?, ?, ?)"
                " ON CONFLICT DO UPDATE SET present = excluded.present",
                (numero, membre, request.form.get("oui") == "1"),
            )
        return panneau(numero)

    @app.get("/photo/<int:numero>")
    def photo(numero):
        m = db().execute("SELECT photo FROM membre WHERE id = ?", (numero,)).fetchone()
        if not m or not m["photo"]:
            abort(404)
        return send_file(
            images.chemin(data, "photos", m["photo"]), mimetype="image/webp", etag=m["photo"]
        )

    @app.post("/membres/<int:numero>/photo")
    def changer_photo(numero):
        if numero != g.membre["id"]:
            admin_seulement()
        m = db().execute("SELECT * FROM membre WHERE id = ?", (numero,)).fetchone()
        if not m:
            abort(404)
        fichier = request.files.get("photo") or abort(400)
        try:
            octets = images.portrait(fichier.read())
        except images.ImageRefusee as e:
            return str(e), 400
        tetes.poser(data, numero, octets)
        return redirect(url_for("profil" if numero == g.membre["id"] else "membres"))

    @app.get("/tetes/<int:numero>")
    def tete_trouvee(numero):
        admin_seulement()
        return send_file(io.BytesIO(tetes.decouper(data, tete_ou_404(numero))), "image/webp")

    @app.post("/tetes/<int:numero>")
    def choisir_tete(numero):
        admin_seulement()
        t = tete_ou_404(numero)
        if not t["membre_id"]:
            abort(400)
        tetes.poser(data, t["membre_id"], tetes.decouper(data, t))  # choisie : ne bougera plus
        return redirect(url_for("membres"))

    def tete_ou_404(numero):
        t = db().execute(
            "SELECT t.*, c.sha256, p.membre_id FROM tete t JOIN capture c ON c.id = t.capture_id"
            " JOIN pseudo p ON p.id = t.pseudo_id WHERE t.id = ?", (numero,),
        ).fetchone()
        return t or abort(404)

    # --- Membres (admin)

    def nom_valide():
        nom = unicodedata.normalize("NFC", " ".join(request.form.get("nom", "").split()))
        return nom if len(nom) <= 40 and plat(nom) else None

    @app.route("/membres", methods=["GET", "POST"])
    def membres():
        admin_seulement()
        lien = erreur = None
        if request.method == "POST":
            nom = nom_valide()
            if not nom:
                erreur = "Écris un nom de 1 à 40 caractères."
            else:
                try:
                    with db() as con:
                        i = con.execute("INSERT INTO membre(nom) VALUES (?)", (nom,)).lastrowid
                    # « profil » : la personne existe pour trier, sans pouvoir se connecter.
                    if not request.form.get("profil"):
                        jeton = comptes.inviter(i)
                        lien = (nom, url_for("invitation", jeton=jeton, _external=True))
                except sqlite3.IntegrityError:
                    erreur = f"{nom} existe déjà."
        return _page_membres(lien, erreur)

    def changer_nom(numero):
        """Applique le nom du formulaire ; renvoie un message d'erreur, ou None."""
        nom = nom_valide()
        if not nom:
            return "Écris un nom de 1 à 40 caractères."
        try:
            with db() as con:
                fait = con.execute("UPDATE membre SET nom = ? WHERE id = ?", (nom, numero))
        except sqlite3.IntegrityError:
            return f"{nom} existe déjà."
        return None if fait.rowcount else abort(404)

    @app.post("/membres/<int:numero>/nom")
    def renommer(numero):
        admin_seulement()
        if erreur := changer_nom(numero):
            return _page_membres(erreur=erreur), 400
        return redirect(url_for("membres"))

    @app.route("/profil", methods=["GET", "POST"])
    def profil():
        """Chacun choisit son nom affiché, qui est aussi celui de connexion."""
        erreur = changer_nom(g.membre["id"]) if request.method == "POST" else None
        if request.method == "POST" and not erreur:
            return redirect(url_for("profil", ok=1))
        return page("profil.html", vue="", erreur=erreur, couleurs=COULEURS), 400 if erreur else 200

    @app.post("/profil/couleur")
    def changer_couleur():
        couleur = request.form.get("couleur")
        if couleur not in COULEURS:
            abort(400)
        with db() as con:
            con.execute(
                "UPDATE membre SET couleur = ? WHERE id = ?", (couleur, g.membre["id"])
            )
        return redirect(url_for("profil"))

    @app.post("/membres/<int:numero>/retirer")
    def retirer(numero):
        """Efface un profil sans compte ; ses pseudos redeviennent « à ranger »."""
        admin_seulement()
        with db() as con:
            con.execute("BEGIN IMMEDIATE")
            m = con.execute("SELECT * FROM membre WHERE id = ?", (numero,)).fetchone()
            if not m:
                abort(404)
            if m["mdp_hash"] or m["admin"]:
                abort(400)
            con.execute("UPDATE pseudo SET membre_id = NULL WHERE membre_id = ?", (numero,))
            con.execute("DELETE FROM correction WHERE membre_id = ?", (numero,))
            con.execute("DELETE FROM membre WHERE id = ?", (numero,))
            # Sous le verrou : un nouveau profil peut reprendre ce numéro aussitôt après.
            if m["photo"]:
                images.effacer(images.chemin(data, "photos", m["photo"]))
        return redirect(url_for("membres"))

    def _page_membres(lien=None, erreur=None):
        liste = db().execute(
            "SELECT m.*, (SELECT count(*) FROM capture WHERE ajoutee_par = m.id) AS n"
            " FROM membre m ORDER BY actif DESC, nom"
        ).fetchall()
        return page("membres.html", membres=liste, lien=lien, erreur=erreur, vue="",
                    trouvees={m["id"]: tetes.candidates(m["id"]) for m in liste})

    @app.post("/membres/<int:numero>/lien")
    def nouveau_lien(numero):
        admin_seulement()
        m = db().execute("SELECT * FROM membre WHERE id = ? AND actif", (numero,)).fetchone()
        if not m:
            abort(404)
        lien = url_for("invitation", jeton=comptes.inviter(numero), _external=True)
        return _page_membres((m["nom"], lien))

    @app.post("/membres/<int:numero>/acces")
    def acces(numero):
        admin_seulement()
        if numero == g.membre["id"]:
            abort(400)  # sinon plus personne ne pourrait administrer
        with db() as con:
            con.execute("UPDATE membre SET actif = 1 - actif WHERE id = ?", (numero,))
            con.execute("DELETE FROM session WHERE membre_id = ?", (numero,))
        return redirect(url_for("membres"))

    @app.post("/reglages")
    def reglages():
        admin_seulement()
        nom = " ".join(request.form.get("nom", "").split())
        if not 1 <= len(nom) <= 30:
            abort(400)
        with db() as con:
            con.execute("INSERT OR REPLACE INTO reglage VALUES ('nom', ?)", (nom,))
        return redirect(url_for("membres"))

    # --- Pseudos (admin) : relier les noms lus sur les captures aux amis

    @app.get("/pseudos")
    def pseudos():
        admin_seulement()
        liste = db().execute(
            "SELECT p.*, count(*) AS n, min(a.capture_id) AS exemple"
            " FROM pseudo p JOIN apparition a ON a.pseudo_id = p.id"
            " GROUP BY p.id ORDER BY n DESC, p.nom"
        ).fetchall()
        etats = dict(
            tuple(e) for e in db().execute("SELECT lecture, count(*) FROM capture GROUP BY 1")
        )
        return page(
            "pseudos.html", vue="", etats=etats,
            # Anciens membres compris, sinon enregistrer la page détacherait leurs pseudos.
            amis=db().execute("SELECT * FROM membre ORDER BY actif DESC, nom").fetchall(),
            nouveaux=[p for p in liste if not p["membre_id"] and not p["hors_groupe"]],
            ranges=[p for p in liste if p["membre_id"] or p["hors_groupe"]],
            ia=bool(app.config["IA_CLE"]), budget=app.config["IA_BUDGET"],
            depense=ia.depense_du_mois(),
        )

    @app.post("/pseudos")
    def ranger_pseudos():
        admin_seulement()
        with db() as con:
            for champ, choix in request.form.items():
                if not champ.startswith("p") or not choix:
                    continue
                numero = _entier(champ[1:], 1, 2**31)
                p = con.execute("SELECT * FROM pseudo WHERE id = ?", (numero,)).fetchone()
                if not p:
                    continue
                membre = None
                if choix == "nouveau":
                    nom = p["nom"].lstrip("@").strip()[:40] or p["nom"][:40]
                    # Un ami qui porte déjà ce nom est repris au lieu d'être créé en double.
                    membre = con.execute(
                        "INSERT INTO membre(nom) VALUES (?)"
                        " ON CONFLICT DO UPDATE SET nom = nom RETURNING id", (nom,),
                    ).fetchone()["id"]
                elif choix not in ("hors", "aucun"):
                    membre = _entier(choix, 1, 2**31)
                    if not con.execute("SELECT 1 FROM membre WHERE id = ?", (membre,)).fetchone():
                        abort(400)
                con.execute(
                    "UPDATE pseudo SET membre_id = ?, hors_groupe = ? WHERE id = ?",
                    (membre, choix == "hors", numero),
                )
        tetes.actualiser(data)  # un pseudo change de mains : sa photo le suit
        return redirect(url_for("pseudos"))

    # --- Doublons possibles (admin) : rien n'est retiré sans son choix

    @app.get("/doublons")
    def voir_doublons():
        admin_seulement()
        doublons.completer(db(), data)
        toutes = doublons.chercher(db())
        paires = []
        for a, b in toutes[:20]:
            deux = lister("c.id IN (?, ?)", (a, b), "c.largeur * c.hauteur DESC, c.id")
            if len(deux) == 2:  # sinon supprimée entre-temps
                paires.append(deux)
        return page("doublons.html", vue="", paires=paires, total=len(toutes))

    @app.post("/doublons")
    def fusionner():
        admin_seulement()
        garde, retire = deux_captures("garde", "retire")
        with db() as con:
            con.execute("BEGIN IMMEDIATE")
            g_, r = (
                con.execute("SELECT * FROM capture WHERE id = ?", (n,)).fetchone()
                for n in (garde, retire)
            )
            if g_ and r:  # sinon déjà réglé : double clic, ou autre onglet
                doublons.fusionner(con, g_, r)
        if g_ and r:
            effacer_fichiers(r)
        return redirect(url_for("voir_doublons"))

    @app.post("/doublons/distinctes")
    def distinguer():
        admin_seulement()
        with db() as con:
            con.execute(
                "INSERT OR IGNORE INTO distincte SELECT x.id, y.id FROM capture x, capture y"
                " WHERE x.id = ? AND y.id = ?", sorted(deux_captures("a", "b")),
            )
        return redirect(url_for("voir_doublons"))

    def deux_captures(*champs):
        a, b = (_entier(request.form.get(c), 1, 2**31) or abort(400) for c in champs)
        return (a, b) if a != b else abort(400)

    # --- Erreurs et commandes

    @app.errorhandler(sqlite3.IntegrityError)
    def disparue(e):
        """Capture retirée par l'admin pendant qu'un ami réagissait ou commentait."""
        if "FOREIGN KEY" not in str(e):
            raise e
        return "Cette capture n'existe plus.", 404

    @app.errorhandler(413)
    def trop_lourd(_e):
        mo = app.config["MAX_CONTENT_LENGTH"] // 1024 // 1024
        return jsonify(erreur=f"Image trop lourde ({mo} Mo maximum)."), 413

    @app.cli.command("lire")
    @click.option("--suivre", is_flag=True, help="Reste ouvert et lit les nouvelles captures.")
    @click.option("--reessayer", is_flag=True, help="Remet en file les lectures ratées.")
    def lire(suivre, reessayer):
        """Lit le texte et les pseudos des captures en attente (IA)."""
        if not app.config["IA_CLE"]:
            click.echo("Lecture automatique éteinte : LOREBOOK_CLE_API est vide.")
            return
        if reessayer:
            with db() as con:
                con.execute(
                    "UPDATE capture SET lecture = 'attente', lecture_essais = 0"
                    " WHERE lecture = 'echec'"
                )
        compte, fin = ia.boucle(app.config["IA_CLE"], data, app.config["IA_BUDGET"], suivre)
        raison = {"budget": " Plafond du mois atteint.", "panne": " API injoignable, relance plus tard."}
        click.echo(f"{compte['lue']} lues, {compte['ratee']} ratées.{raison.get(fin, '')}")

    @app.cli.command("sauvegarder")
    @click.argument("dossier", type=click.Path(file_okay=False))
    def copier(dossier):
        """Copie la base et les images dans DOSSIER, hors du dossier de données."""
        cible, nouvelles = sauvegarde.sauvegarder(data, dossier)
        click.echo(f"{cible}, {nouvelles} nouveaux fichiers.")

    @app.cli.command("creer-admin")
    @click.argument("nom")
    @click.option("--site", default="http://localhost:8081", help="Adresse du site.")
    def creer_admin(nom, site):
        """Crée le compte administrateur NOM (ou redonne un lien) ; affiche le lien."""
        with db() as con:
            i = con.execute(
                "INSERT INTO membre(nom, admin) VALUES (?, 1)"
                " ON CONFLICT DO UPDATE SET admin = 1, actif = 1 RETURNING id",
                (nom,),
            ).fetchone()["id"]
        click.echo("Ouvre ce lien pour choisir ton mot de passe (valable une fois, 7 jours) :")
        click.echo(f"{site.rstrip('/')}/invitation/{comptes.inviter(i)}")

    return app
