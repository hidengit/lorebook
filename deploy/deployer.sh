#!/usr/bin/env bash
# Sur le serveur : copie de sécurité, dernier code de GitHub, reconstruction, contrôle.
# C'est la seule commande que la clé SSH de GitHub Actions a le droit de lancer.
set -euo pipefail
cd "$(dirname "$0")/.."
port=$(sed -n 's/^LOREBOOK_PORT=//p' .env | tail -n 1); port=${port:-8081}
if docker compose ps --status running --services | grep -qx site; then
  docker compose exec -T site flask sauvegarder /sauvegardes
fi
git pull --ff-only
docker compose up -d --build --remove-orphans
for _ in $(seq 1 30); do
  if [ "$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$port/connexion")" = 200 ]; then
    docker image prune -f >/dev/null
    echo "déploiement OK"
    exit 0
  fi
  sleep 2
done
docker compose logs --tail=50 site
echo "ÉCHEC : le site ne répond pas après 60 s" >&2
exit 1
