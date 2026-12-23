# LoreBook

Archive privée des captures d'écran d'un groupe d'amis : on dépose les images, le site les
range par année, on les parcourt. Python (Flask), SQLite, aucune étape de compilation.

Rien n'est visible sans compte, images comprises.

## Essayer en local

Il faut [uv](https://docs.astral.sh/uv/).

```sh
uv run flask --app lorebook creer-admin TonNom   # affiche un lien pour choisir ton mot de passe
./lancer                                         # http://localhost:8081
```

Ta photo, en haut à droite, ouvre le menu. « Le groupe » sert à inviter un ami et à changer le nom
du site ; « Les pseudos » relie les noms lus sur les captures aux membres.

## Mettre en ligne

Sur un serveur avec Docker et [Caddy](https://caddyserver.com) :

```sh
git clone https://github.com/hidengit/lorebook.git && cd lorebook
cp .env.example .env && chmod 600 .env
mkdir data sauvegardes          # à donner à l'utilisateur 1001, ou LOREBOOK_UID=<ton uid> dans .env
docker compose up -d --build
docker compose exec site flask creer-admin TonNom --site https://ton-adresse
```

Copie ensuite `deploy/lorebook.caddy` dans la configuration de Caddy, avec ton adresse.
Pour mettre à jour : `deploy/deployer.sh`. GitHub Actions peut le lancer à chaque push
(voir `.github/workflows/ci.yml`).

## Sauvegardes

Le service `sauvegarde` copie chaque jour la base (14 jours gardés) et les images dans `sauvegardes/`.
C'est le même disque que le site : recopie ce dossier ailleurs de temps en temps.
Pour restaurer : `docker compose down`, efface `lorebook.db`, `lorebook.db-wal` et `lorebook.db-shm`
de `data/`, remets-y les quatre dossiers d'images et la base choisie, renommée `lorebook.db`, puis
`docker compose up -d`.

## Réglages

Tout est facultatif et passe par des variables d'environnement, listées dans `.env.example`.
Base et images sont dans `data/`, qui n'est jamais suivi par Git.

## Lecture automatique (facultatif)

Avec une clé d'API Anthropic dans `LOREBOOK_CLE_API`, `flask --app lorebook lire --suivre` lit le
texte et les pseudos de chaque capture : on peut alors chercher une phrase ou voir toutes les
captures avec deux amis. **Chaque capture est envoyée à Anthropic : préviens le groupe.**
La lecture s'arrête au plafond mensuel `LOREBOOK_IA_BUDGET`. Sans clé, rien ne sort du serveur.

Police : [Familjen Grotesk](https://github.com/Familjen-Sthlm/Familjen-Grotesk), licence OFL
(`lorebook/static/polices/OFL.txt`).

## Contribuer

```sh
git config core.hooksPath .githooks   # bloque un commit contenant un secret ou une capture
./verify                              # fuites, lint, tests
```

## Licence

Code sous licence [MIT](LICENSE) ; police sous licence OFL.
