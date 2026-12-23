"""Images : contrôle, date probable, miniature et version de lecture."""

import hashlib
import io
import os
import re
import tempfile
import unicodedata
from datetime import date, time, timedelta

from PIL import Image, ImageOps

FORMATS = {"PNG": "png", "JPEG": "jpg", "WEBP": "webp"}
PIXELS_MAX = 60_000_000
Image.MAX_IMAGE_PIXELS = PIXELS_MAX
MINI_LARGEUR = 480
LECTURE_MAX = (1600, 16000)  # WebP refuse plus de 16 383 px de haut
ANNEE_MIN = 2006  # naissance de Twitter

# De la moins sûre à la plus sûre. « envoi » : année choisie à la main (ancienne version).
CONFIANCE = [None, "envoi", "fichier", "partage", "nom", "exif", "membre"]

# « 20210314-153000 », « 2021-03-14 à 15.30.00 », « 20210314153000 », « 2021-03-14 »
DATE_NOM = re.compile(
    r"(?<!\d)(?P<a>20\d\d)(?P<sep>[-_.]?)(?P<m>0[1-9]|1[0-2])(?P=sep)(?P<j>0[1-9]|[12]\d|3[01])"
    r"(?=\D|$|\d{6}(?!\d))"
)
# L'heure qui suit : « 15.30 », « 3.30.00 PM » ou « 153000 ». « 1920 » seul n'en est pas une.
HEURE_NOM = re.compile(
    r"(?:[-_ T]|\s(?:at|à)\s)?"
    r"(?:(?P<h>\d\d?)[-_.:h](?P<mn>\d\d)(?:[-_.:](?P<s>\d\d))?|(?P<hms>\d{6}))(?!\d)"
    r"(?:\s?(?P<demi>[AP])M\b)?",
    re.IGNORECASE,
)
DATE_ISO = re.compile(
    r"(?P<a>\d{4})[-:](?P<m>\d\d)[-:](?P<j>\d\d)(?:[ T](?P<h>\d\d):(?P<mn>\d\d)(?::(?P<s>\d\d))?)?"
)
DATE_XMP = re.compile(
    r"(?:photoshop:DateCreated|exif:DateTimeOriginal|xmp:CreateDate)(?:=[\"']|>)([^\"'<]+)"
)


class ImageRefusee(ValueError):
    """Fichier illisible, trop grand ou d'un format non accepté."""


def _date_valide(a, m, j):
    try:
        d = date(a, m, j)
    except ValueError:
        return None
    return d if d.year >= ANNEE_MIN and d <= date.today() + timedelta(days=1) else None


def _heure(h, mn, s, demi=None):
    try:
        h = int(h) % 12 + 12 * (demi.upper() == "P") if demi else int(h)
        return time(h, int(mn), int(s or 0)).isoformat()
    except (TypeError, ValueError):
        return None


def _lire_nom(nom):
    nom = unicodedata.normalize("NFC", nom)  # macOS sépare les accents : « à » en deux signes
    for m in DATE_NOM.finditer(nom):
        if d := _date_valide(int(m["a"]), int(m["m"]), int(m["j"])):
            t = HEURE_NOM.match(nom, m.end())
            if not t:
                return d, None
            hms = t["hms"]
            parties = (hms[:2], hms[2:4], hms[4:]) if hms else (t["h"], t["mn"], t["s"])
            return d, _heure(*parties, t["demi"])
    return None


def date_du_nom(nom):
    """Date écrite dans le nom d'un fichier (« Screenshot_20210314-… »), sinon None."""
    trouve = _lire_nom(nom)
    return trouve[0] if trouve else None


def _lire_iso(texte):
    m = DATE_ISO.match(texte)
    d = m and _date_valide(int(m["a"]), int(m["m"]), int(m["j"]))
    return (d, _heure(m["h"], m["mn"], m["s"])) if d else None


def _date_interne(img):
    """Date écrite dans l'image par le téléphone : EXIF, sinon XMP (captures d'iPhone)."""
    try:
        exif = img.getexif()
        prise = exif.get_ifd(0x8769)
        for brut in (prise.get(36867), prise.get(36868)):
            if brut and (d := _lire_iso(str(brut))):
                return d
        xmp = img.info.get("xmp") or img.info.get("XML:com.adobe.xmp") or ""
        xmp = xmp.decode("utf-8", "ignore") if isinstance(xmp, bytes) else xmp
        for m in DATE_XMP.finditer(xmp):
            if d := _lire_iso(m[1]):
                return d
        return _lire_iso(str(exif.get(306, "")))
    except Exception:  # noqa: BLE001 - métadonnées abîmées : l'image reste valable
        return None


def deviner_date(img, nom, modifie):
    """Cherche le jour d'une capture, de l'indice le plus sûr au moins sûr.

    Args:
        modifie: date du fichier à l'heure locale de l'ami (« 2021-03-14T23:50:00 »).

    Returns:
        (date ou None, source ou None, heure ou None) ; les sources sont dans CONFIANCE.
    """
    if trouve := _date_interne(img):
        return trouve[0], "exif", trouve[1]
    if trouve := _lire_nom(nom):
        # WhatsApp écrit le jour du partage, en général celui de la capture.
        source = "partage" if re.search(r"-WA\d+|whatsapp", nom, re.IGNORECASE) else "nom"
        return trouve[0], source, trouve[1]
    # Un fichier daté d'hier vient sûrement d'être téléchargé : aucun indice.
    trouve = _lire_iso(modifie or "")
    if trouve and trouve[0] < date.today() - timedelta(days=2):
        return trouve[0], "fichier", trouve[1]
    return None, None, None


def surete(c):
    """Rang de confiance de la date d'une capture ; à source égale, un jour précis l'emporte."""
    return CONFIANCE.index(c["date_source"]), c["jour"] is not None


def empreinte(img):
    """Dessin des contours d'une image, en hexadécimal : 1 bit par net passage clair ou sombre.

    Deux compressions de la même image donnent presque les mêmes bits.
    """
    l, h = 16, 32
    gris = img.convert("L").resize((l + 1, h + 1), Image.Resampling.BOX).tobytes()
    bits = 0
    for y in range(h):
        for x in range(l):
            ici = gris[y * (l + 1) + x]
            for voisin in (gris[y * (l + 1) + x + 1], gris[(y + 1) * (l + 1) + x]):
                bits = bits << 2 | (voisin > ici + 6) << 1 | (voisin < ici - 6)
    return f"{bits:x}"


def ressemblance(a, b):
    """Part des contours en commun entre deux empreintes, de 0 à 1."""
    a, b = int(a, 16), int(b, 16)
    return (a & b).bit_count() / ((a | b).bit_count() or 1)


def carre(img, profil=None):
    """Photo de profil : carré centré de 256 px, sans métadonnées."""
    return _webp(ImageOps.fit(img.convert("RGB"), (256, 256), Image.Resampling.LANCZOS), 88, profil)


def _webp(img, qualite, profil):
    sortie = io.BytesIO()
    # Le profil de couleurs reste (captures d'iPhone en Display P3), le reste non.
    img.save(
        sortie, "WEBP", quality=qualite, method=4, exif=b"", xmp=b"", icc_profile=profil or b""
    )
    return sortie.getvalue()


def preparer(octets):
    """Contrôle une image et fabrique ses versions affichables.

    Les versions sont ré-encodées : ni GPS ni autre métadonnée n'est servi.

    Returns:
        dict avec sha256, ext, img (pour la date), empreinte, largeur, hauteur,
        mini_hauteur, mini et lecture (octets WebP).
    """
    try:
        img = Image.open(io.BytesIO(octets), formats=list(FORMATS))
        if img.width * img.height > PIXELS_MAX:
            raise ImageRefusee("Image trop grande.")
        ext = FORMATS[img.format]
        img.load()
        profil = img.info.get("icc_profile")
        plein = ImageOps.exif_transpose(img)
        plein = plein.convert("RGBA" if plein.has_transparency_data else "RGB")
        lecture = plein.copy()
        lecture.thumbnail(LECTURE_MAX, Image.Resampling.LANCZOS)
        h = max(1, round(plein.height * MINI_LARGEUR / plein.width))
        if plein.width >= MINI_LARGEUR:
            # Une capture très longue n'est montrée que par son début dans la grille.
            garde = min(plein.height, plein.width * 2)
            h = max(1, round(garde * MINI_LARGEUR / plein.width))
            mini = plein.crop((0, 0, plein.width, garde)).resize(
                (MINI_LARGEUR, h), Image.Resampling.LANCZOS
            )
        else:
            mini = plein.crop((0, 0, plein.width, min(plein.height, plein.width * 2)))
        return {
            "sha256": hashlib.sha256(octets).hexdigest(),
            "ext": ext,
            "img": img,
            "largeur": lecture.width,
            "hauteur": lecture.height,
            "mini_hauteur": max(1, round(mini.height * MINI_LARGEUR / mini.width)),
            "empreinte": empreinte(lecture),
            "mini": _webp(mini, 82, profil),
            "lecture": _webp(lecture, 90, profil),
        }
    except ImageRefusee:
        raise
    except Image.DecompressionBombError as e:
        raise ImageRefusee("Image trop grande.") from e
    except Exception as e:  # Pillow lève des types variés sur un fichier abîmé
        raise ImageRefusee("Fichier illisible. Formats acceptés : PNG, JPEG, WebP.") from e


def portrait(octets):
    """Photo de profil à partir d'un fichier envoyé."""
    try:
        img = Image.open(io.BytesIO(octets), formats=list(FORMATS))
        if img.width * img.height > PIXELS_MAX:
            raise ImageRefusee("Image trop grande.")
        profil = img.info.get("icc_profile")
        return carre(ImageOps.exif_transpose(img), profil)
    except ImageRefusee:
        raise
    except Exception as e:
        raise ImageRefusee("Photo illisible. Formats acceptés : PNG, JPEG, WebP.") from e


def chemin(dossier, sorte, sha256, ext="webp"):
    """Chemin d'une version : « originaux », « lecture », « mini » ou « photos »."""
    return os.path.join(dossier, sorte, f"{sha256}.{ext}")


def ecrire(cible, octets):
    """Écrit un fichier d'un bloc : jamais de moitié d'image, même en cas de coupure."""
    os.makedirs(os.path.dirname(cible), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(cible))
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(octets)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, cible)
    except BaseException:
        os.unlink(tmp)
        raise


def effacer(cible):
    """Supprime un fichier ; sans effet s'il n'existe plus."""
    try:
        os.unlink(cible)
    except FileNotFoundError:
        pass
