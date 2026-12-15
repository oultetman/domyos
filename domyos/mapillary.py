"""Fabrique la video d'un trajet a partir des photos de rue Mapillary (API v4) et de ffmpeg."""
from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from . import seance as S
from .trajet import Trajet

URL_API = "https://graph.mapillary.com/images"
PAGE_JETON = "https://mapillary.com/dashboard/developers"
CHAMPS = "id,geometry,computed_geometry,compass_angle,computed_compass_angle,captured_at,sequence,is_pano,thumb_1024_url"
PAS_RECHERCHE = 300.0  # m de trajet par requete (zone de recherche bien plus petite que la limite de l'API)
ECART_LATERAL = 14.0  # m : au-dela, la photo n'est pas prise sur notre route
ECART_CAP = 40.0  # degres : la photo doit regarder dans le sens de la marche
PAS_IMAGE = 6.0  # m : inutile de garder des photos plus rapprochees
TROU = 40.0  # m sans photo a partir desquels le trajet est considere non couvert a cet endroit
VITESSE = 25 / 3.6  # m/s : vitesse a laquelle la video « roule » (la lecture s'adapte ensuite au cycliste)
IMAGES_PAR_S = 15
TAILLE = (1280, 720)
AVANCE_MAX = 12.0  # m : distance sur laquelle une photo « avance » avant de se fondre dans la suivante
PROFONDEUR = 30.0  # m : distance type du decor, pour convertir une avancee en zoom


class ErreurMapillary(RuntimeError):
    pass


@dataclass
class Photo:
    ident: str
    distance: float  # position le long du trajet (m)
    ecart: float  # distance a la trace (m)
    sequence: str
    date: int
    url: str


def _dossier() -> Path:
    return S.DOSSIER / "mapillary"


def _fichier_reglages() -> Path:
    return S.DOSSIER / "reglages.json"


def lire_jeton() -> str:
    try:
        return json.loads(_fichier_reglages().read_text(encoding="utf-8")).get("jeton_mapillary", "")
    except (OSError, ValueError):
        return ""


def enregistrer_jeton(jeton: str) -> None:
    S.DOSSIER.mkdir(exist_ok=True)
    try:
        reglages = json.loads(_fichier_reglages().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        reglages = {}
    reglages["jeton_mapillary"] = jeton.strip()
    _fichier_reglages().write_text(json.dumps(reglages, indent=1), encoding="utf-8")


# ------------------------------------------------------------------ recherche

def _demander(bbox: tuple[float, float, float, float], jeton: str) -> list[dict]:
    url = URL_API + "?" + urllib.parse.urlencode(
        {"fields": CHAMPS, "bbox": ",".join(f"{v:.6f}" for v in bbox), "limit": 2000, "is_pano": "false"})
    requete = urllib.request.Request(url, headers={"Authorization": "OAuth " + jeton, "User-Agent": "domyos-trainer"})
    try:
        with urllib.request.urlopen(requete, timeout=40) as reponse:
            return json.loads(reponse.read().decode("utf-8")).get("data", [])
    except urllib.error.HTTPError as e:
        corps = e.read().decode("utf-8", "replace")
        try:
            erreur = json.loads(corps).get("error", {})
        except ValueError:
            erreur = {}
        if e.code in (401, 403) or erreur.get("code") == 190:
            raise ErreurMapillary("jeton Mapillary refusé : vérifiez-le ou créez-en un nouveau") from None
        if erreur.get("code") == 100:
            raise _ZoneTropDense() from None
        raise ErreurMapillary(erreur.get("message") or f"erreur {e.code} du service Mapillary") from None
    except urllib.error.URLError as e:
        raise ErreurMapillary(f"Mapillary injoignable ({e.reason})") from None


class _ZoneTropDense(Exception):
    """L'API abandonne quand la zone contient trop d'images : il faut la reduire."""


def _projeter(lat: float, lon: float, t: Trajet, i0: int, i1: int) -> tuple[float, float, float]:
    """Projette un point sur la portion [i0, i1] de la trace : (distance le long du trajet, ecart en m, cap)."""
    kx, ky = 111320 * math.cos(math.radians(lat)), 110540
    meilleur = (0.0, math.inf, 0.0)
    for i in range(i0, i1):
        a, b = t.points[i], t.points[i + 1]
        ax, ay = (a[1] - lon) * kx, (a[0] - lat) * ky
        bx, by = (b[1] - lon) * kx, (b[0] - lat) * ky
        dx, dy = bx - ax, by - ay
        long2 = dx * dx + dy * dy
        if long2 < 0.01:
            continue
        f = min(1.0, max(0.0, -(ax * dx + ay * dy) / long2))
        ecart = math.hypot(ax + f * dx, ay + f * dy)
        if ecart < meilleur[1]:
            meilleur = (t.cumul[i] + f * (t.cumul[i + 1] - t.cumul[i]), ecart, math.degrees(math.atan2(dx, dy)) % 360)
    return meilleur


def chercher_photos(t: Trajet, jeton: str, progression: Callable[[str], None] = lambda _m: None) -> list[Photo]:
    """Photos Mapillary prises sur le trajet, dans le sens de la marche, classees le long du trajet."""
    trouvees: dict[tuple[str, int], Photo] = {}
    morceaux = [(d, min(t.longueur, d + PAS_RECHERCHE)) for d in
                (k * PAS_RECHERCHE for k in range(max(1, math.ceil(t.longueur / PAS_RECHERCHE))))]
    while morceaux:
        d0, d1 = morceaux.pop(0)
        progression(f"Recherche des photos… km {d0 / 1000:.1f} / {t.longueur / 1000:.1f}")
        i0 = max(0, min(len(t.points) - 2, _indice(t, d0 - 30)))
        i1 = min(len(t.points) - 1, _indice(t, d1 + 30) + 1)
        lats = [p[0] for p in t.points[i0:i1 + 1]]
        lons = [p[1] for p in t.points[i0:i1 + 1]]
        marge = 0.0003  # ~30 m
        try:
            images = _demander((min(lons) - marge, min(lats) - marge, max(lons) + marge, max(lats) + marge), jeton)
        except _ZoneTropDense:
            if d1 - d0 < 40:
                continue
            milieu = (d0 + d1) / 2
            morceaux[:0] = [(d0, milieu), (milieu, d1)]
            continue
        for im in images:
            geo = (im.get("computed_geometry") or im.get("geometry") or {}).get("coordinates")
            cap = im.get("computed_compass_angle", im.get("compass_angle"))
            if not geo or cap is None or im.get("is_pano") or not im.get("thumb_1024_url"):
                continue
            distance, ecart, cap_route = _projeter(geo[1], geo[0], t, i0, i1)
            if ecart > ECART_LATERAL or not d0 - 1 <= distance <= d1 + 1:
                continue
            if abs((cap - cap_route + 180) % 360 - 180) > ECART_CAP:
                continue
            # une meme photo peut servir a deux passages du trajet au meme endroit (aller-retour, boucle)
            trouvees[(im["id"], round(distance / 50))] = Photo(
                str(im["id"]), distance, ecart, str(im.get("sequence", "")), int(im.get("captured_at") or 0),
                im["thumb_1024_url"])
    return _choisir(sorted(trouvees.values(), key=lambda p: p.distance))


def _indice(t: Trajet, d: float) -> int:
    from bisect import bisect_right
    return max(0, bisect_right(t.cumul, min(max(d, 0.0), t.longueur)) - 1)


def _choisir(photos: list[Photo]) -> list[Photo]:
    """Ne garde qu'une photo tous les quelques metres, en restant si possible dans la meme prise de vue
    (meme « sequence ») pour eviter les changements de lumiere et de saison d'une image a l'autre."""
    choisies: list[Photo] = []
    i = 0
    while i < len(photos):
        if not choisies:
            fenetre = [p for p in photos[i:] if p.distance <= photos[i].distance + 20]
        else:
            suivant = choisies[-1].distance + PAS_IMAGE
            fenetre = [p for p in photos[i:] if suivant <= p.distance <= suivant + 20]
            if not fenetre:  # trou : on reprend a la premiere photo disponible plus loin
                reste = [p for p in photos[i:] if p.distance >= suivant]
                if not reste:
                    break
                fenetre = [p for p in reste if p.distance <= reste[0].distance + 20]
        memes = [p for p in fenetre if choisies and p.sequence == choisies[-1].sequence]
        if memes:
            choix = memes[0]
        else:  # changement de prise de vue : la sequence la plus recente, puis la photo la plus proche du depart
            recente = max(fenetre, key=lambda p: p.date).sequence
            choix = next(p for p in fenetre if p.sequence == recente)
        choisies.append(choix)
        while i < len(photos) and photos[i].distance <= choix.distance:
            i += 1
    return choisies


def couverture(t: Trajet, photos: list[Photo]) -> float:
    """Part du trajet (0 a 1) ou une photo est disponible a moins de TROU metres."""
    if not photos:
        return 0.0
    bornes = [0.0] + [p.distance for p in photos] + [t.longueur]
    manque = sum(max(0.0, b - a - TROU) for a, b in zip(bornes, bornes[1:]))
    return max(0.0, 1 - manque / max(t.longueur, 1.0))


# ---------------------------------------------------------------------- video

def _telecharger(photo: Photo, chemin: Path) -> bool:
    if chemin.exists() and chemin.stat().st_size > 0:
        return True
    try:
        requete = urllib.request.Request(photo.url, headers={"User-Agent": "domyos-trainer"})
        with urllib.request.urlopen(requete, timeout=40) as reponse:
            chemin.write_bytes(reponse.read())
        return True
    except (urllib.error.URLError, OSError):
        return False


def creer_video(t: Trajet, jeton: str, progression: Callable[[str], None] = lambda _m: None) -> tuple[str, int, float]:
    """Cherche les photos, les telecharge et en fait une video calee sur le trajet.

    Renvoie (chemin de la video, nombre de photos, couverture de 0 a 1). La video « roule » a VITESSE :
    il suffit ensuite de donner au trajet les horaires correspondants (voir horaires()).
    """
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise ErreurMapillary("ffmpeg est introuvable : impossible de fabriquer la vidéo")
    photos = chercher_photos(t, jeton, progression)
    if len(photos) < 5:
        raise ErreurMapillary("presque aucune photo Mapillary le long de ce trajet")
    dossier = _dossier() / (re.sub(r"[^\w\-]+", "_", t.nom).strip("_") or "trajet")
    if dossier.exists():
        shutil.rmtree(dossier)
    dossier.mkdir(parents=True)
    chemins = [dossier / f"{n:05d}.jpg" for n in range(len(photos))]
    faits = 0

    def un(couple: tuple[Photo, Path]) -> bool:
        nonlocal faits
        ok = _telecharger(*couple)
        faits += 1
        if faits % 10 == 0:
            progression(f"Téléchargement des photos… {faits} / {len(photos)}")
        return ok

    with ThreadPoolExecutor(8) as groupe:
        reussis = list(groupe.map(un, zip(photos, chemins)))
    gardes = [(p, c) for p, c, ok in zip(photos, chemins, reussis) if ok]
    if len(gardes) < 5:
        raise ErreurMapillary("le téléchargement des photos a échoué")

    progression("Assemblage de la vidéo…")
    sortie = dossier / "video.mp4"
    _assembler(ffmpeg, [(p.distance, c) for p, c in gardes], t.longueur, sortie, progression)
    for _photo, chemin in gardes:  # les photos ne servent plus une fois la video faite
        try:
            os.unlink(chemin)
        except OSError:
            pass
    return str(sortie), len(gardes), couverture(t, [p for p, _c in gardes])


def _assembler(ffmpeg: str, images: list[tuple[float, Path]], longueur: float, sortie: Path,
               progression: Callable[[str], None]) -> None:
    """Fabrique la video image par image : chaque photo avance (zoom) puis se fond dans la suivante,
    ce qui donne une impression de deplacement continu au lieu d'un diaporama."""
    from PIL import Image, ImageOps

    def charger(chemin: Path) -> "Image.Image":
        with Image.open(chemin) as im:  # recadree pour remplir l'ecran, sans bandes noires
            return ImageOps.fit(im.convert("RGB"), TAILLE, Image.BILINEAR, centering=(0.5, 0.45))

    def vue(im: "Image.Image", zoom: float) -> "Image.Image":
        if zoom <= 1.001:
            return im
        w, h = TAILLE[0] / zoom, TAILLE[1] / zoom
        x, y = (TAILLE[0] - w) / 2, (TAILLE[1] - h) * 0.5
        return im.resize(TAILLE, Image.BILINEAR, box=(x, y, x + w, y + h))

    def image(spec: tuple) -> bytes:
        a, b, zoom, fondu = spec
        rendu = vue(a, zoom)
        if b is not None and fondu > 0:
            rendu = Image.blend(rendu, b, fondu)
        return rendu.tobytes()

    journal = sortie.with_suffix(".log")
    with open(journal, "w", encoding="utf-8") as erreurs:
        codeur = subprocess.Popen(
            [ffmpeg, "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{TAILLE[0]}x{TAILLE[1]}",
             "-r", str(IMAGES_PAR_S), "-i", "-", "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
             "-g", str(IMAGES_PAR_S * 2), "-pix_fmt", "yuv420p", str(sortie)],
            stdin=subprocess.PIPE, stderr=erreurs, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            with ThreadPoolExecutor(4) as groupe:
                actuelle = charger(images[0][1])
                ecrites = 0  # nombre d'images video deja envoyees : sert a ne pas deriver dans le temps
                for n, (distance, _chemin) in enumerate(images):
                    debut = 0.0 if n == 0 else distance
                    fin = images[n + 1][0] if n + 1 < len(images) else longueur
                    suivante = charger(images[n + 1][1]) if n + 1 < len(images) else None
                    total = max(1, round(fin / VITESSE * IMAGES_PAR_S) - ecrites)
                    # on n'avance « dans » la photo que sur les derniers metres avant la suivante
                    avance = min(fin - debut, AVANCE_MAX) if suivante is not None else 0.0
                    mobiles = min(total, max(1, round(avance / VITESSE * IMAGES_PAR_S)))
                    zoom_max = PROFONDEUR / (PROFONDEUR - avance)
                    specs = [(actuelle, None, 1.0, 0.0)] * (total - mobiles)
                    for k in range(mobiles):
                        u = k / mobiles
                        specs.append((actuelle, suivante, 1 + (zoom_max - 1) * u, max(0.0, (u - 0.65) / 0.35)))
                    for octets in groupe.map(image, specs):
                        codeur.stdin.write(octets)
                    ecrites += total
                    if suivante is not None:
                        actuelle = suivante
                    if n % 20 == 0:
                        progression(f"Assemblage de la vidéo… {n + 1} / {len(images)} photos")
            codeur.stdin.close()
            code = codeur.wait()
        except (OSError, ValueError) as e:  # ffmpeg s'est arrete en cours de route
            codeur.kill()
            raise ErreurMapillary(f"assemblage interrompu ({e})") from None
    if code != 0 or not sortie.exists():
        raise ErreurMapillary("assemblage impossible : " + (journal.read_text(encoding="utf-8").strip()[-300:] or "erreur ffmpeg"))
    journal.unlink(missing_ok=True)


def horaires(t: Trajet) -> list[float]:
    """Horaires a donner aux points du trajet pour qu'ils correspondent a la video fabriquee."""
    return [c / VITESSE for c in t.cumul]
