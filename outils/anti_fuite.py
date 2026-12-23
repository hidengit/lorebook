"""Refuse un commit qui contiendrait un secret, une base ou une capture."""

import os
import re
import subprocess
import sys

INTERDITS = re.compile(
    r"(^|/)\.env(\.(?!example$)[^/]*)?$|(^|/)data[^/]*/|\.(db|sqlite3?|pem|key)(-\w+)?$"
    r"|\.(png|jpe?g|jfif|webp|hei[cf]|avif|gif)$",
    re.IGNORECASE,
)
SECRETS = re.compile(
    rb"\bsk-[\w-]{20,}|\bAIza[\w-]{35}|gh[pousr]_\w{30,}|github_pat_\w{30,}|AKIA[0-9A-Z]{16}"
    rb"|-----BEGIN [A-Z ]*PRIVATE KEY-----"
)


def fuites():
    """Liste les problèmes dans tout ce que Git suit ou pourrait suivre."""
    noms = subprocess.run(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"], capture_output=True, check=True, text=True
    ).stdout.split("\0")[:-1]
    for nom in noms:
        if INTERDITS.search(nom):
            yield f"{nom} : ce type de fichier ne doit pas être publié"
            continue
        # « :nom » lit la version indexée, celle qui part vraiment dans le commit ;
        # la version sur le disque est celle qui partirait au prochain « commit -a ».
        contenu = subprocess.run(
            ["git", "show", f":{nom}"], capture_output=True, check=False
        ).stdout
        if os.path.isfile(nom):
            with open(nom, "rb") as f:
                contenu += b"\n" + f.read()
        if SECRETS.search(contenu):
            yield f"{nom} : contient ce qui ressemble à une clé secrète"


if __name__ == "__main__":
    trouvees = list(fuites())
    for f in trouvees:
        print("FUITE", f, file=sys.stderr)
    sys.exit(bool(trouvees))
