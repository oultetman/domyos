"""Trajets : itineraire velo sur OpenStreetMap (service BRouter), import GPX, altitude et pente."""
from __future__ import annotations

import json
import math
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from bisect import bisect_right
from dataclasses import dataclass, field
from pathlib import Path

from . import seance as S

URL_BROUTER = "https://brouter.de/brouter"
FENETRE_PENTE = 60.0  # la pente est mesuree de 60 m derriere a 60 m devant
PENTE_MAX = 20.0
PAS_TRONCON = 100.0  # la difficulte est evaluee par pas de 100 m

# Difficulte selon la pente : (pente maximale en %, couleur, libelle)
CATEGORIES = [(-2.0, "#3d8bfd", "descente"), (2.0, "#2fb344", "plat"), (5.0, "#e6c029", "2–5 %"),
              (8.0, "#f08c2e", "5–8 %"), (12.0, "#e03131", "8–12 %"), (math.inf, "#9c36b5", "> 12 %")]


def categorie(pente: float) -> int:
    """Indice dans CATEGORIES pour une pente en %."""
    return next(i for i, (maxi, _c, _l) in enumerate(CATEGORIES) if pente < maxi)


def _fichier() -> Path:
    return S.DOSSIER / "trajets.json"


def _metres(a: tuple, b: tuple) -> float:
    """Distance entre deux points (lat, lon, ...) par la formule de haversine."""
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 12742000 * math.asin(math.sqrt(h))


@dataclass
class Trajet:
    nom: str
    points: list[tuple[float, float, float]]  # (latitude, longitude, altitude en m)
    cumul: list[float] = field(default_factory=list, repr=False)  # distance depuis le depart, par point

    def __post_init__(self):
        self.cumul = [0.0]
        for a, b in zip(self.points, self.points[1:]):
            self.cumul.append(self.cumul[-1] + _metres(a, b))
        # lissage des altitudes : les donnees SRTM font des marches d'escalier
        alt = [p[2] for p in self.points]
        self._alt = [sum(alt[max(0, i - 2):i + 3]) / len(alt[max(0, i - 2):i + 3]) for i in range(len(alt))]

    @property
    def longueur(self) -> float:
        return self.cumul[-1]

    @property
    def denivele(self) -> float:
        """Denivele positif cumule, en metres."""
        return sum(max(0.0, b - a) for a, b in zip(self._alt, self._alt[1:]))

    @property
    def a_des_altitudes(self) -> bool:
        return any(p[2] for p in self.points)

    def _interpoler(self, d: float) -> tuple[int, float]:
        d = min(max(d, 0.0), self.longueur)
        i = min(max(bisect_right(self.cumul, d) - 1, 0), len(self.points) - 2)
        segment = self.cumul[i + 1] - self.cumul[i]
        return i, (d - self.cumul[i]) / segment if segment else 0.0

    def position_a(self, d: float) -> tuple[float, float]:
        i, f = self._interpoler(d)
        a, b = self.points[i], self.points[i + 1]
        return a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f

    def altitude_a(self, d: float) -> float:
        i, f = self._interpoler(d)
        return self._alt[i] + (self._alt[i + 1] - self._alt[i]) * f

    def pente_a(self, d: float) -> float:
        """Pente en % autour de la distance d (positive en montee)."""
        debut, fin = max(0.0, d - FENETRE_PENTE), min(self.longueur, d + FENETRE_PENTE)
        if fin - debut < 1:
            return 0.0
        pente = 100 * (self.altitude_a(fin) - self.altitude_a(debut)) / (fin - debut)
        return max(-PENTE_MAX, min(PENTE_MAX, pente))

    def troncons(self) -> list[tuple[float, float, int]]:
        """Decoupe le trajet en troncons (debut, fin, categorie) de difficulte homogene."""
        if not hasattr(self, "_troncons"):
            resultat: list[tuple[float, float, int]] = []
            debut = 0.0
            while debut < self.longueur:
                fin = min(self.longueur, debut + PAS_TRONCON)
                if self.longueur - fin < PAS_TRONCON / 2:  # pas de miette en fin de trajet
                    fin = self.longueur
                cat = categorie(100 * (self.altitude_a(fin) - self.altitude_a(debut)) / max(fin - debut, 1.0))
                if resultat and resultat[-1][2] == cat:
                    resultat[-1] = (resultat[-1][0], fin, cat)
                else:
                    resultat.append((debut, fin, cat))
                debut = fin
            self._troncons = resultat
        return self._troncons

    def points_entre(self, d0: float, d1: float) -> list[tuple[float, float]]:
        """Points (lat, lon) de la trace entre deux distances, extremites interpolees."""
        i0, i1 = bisect_right(self.cumul, d0), bisect_right(self.cumul, d1)
        milieu = [self.points[i][:2] for i in range(i0, i1) if self.cumul[i] < d1]
        return [self.position_a(d0), *milieu, self.position_a(d1)]

    def profil(self, n: int) -> list[tuple[float, float]]:
        """n points (distance, altitude) regulierement espaces, pour le dessin."""
        return [(d, self.altitude_a(d)) for d in (self.longueur * k / (n - 1) for k in range(n))]


def calculer_itineraire(etapes: list[tuple[float, float]], nom: str = "Itinéraire") -> Trajet:
    """Demande a BRouter un itineraire velo (avec altitudes) passant par les points (lat, lon) donnes."""
    lonlats = "|".join(f"{lon:.6f},{lat:.6f}" for lat, lon in etapes)
    url = URL_BROUTER + "?" + urllib.parse.urlencode(
        {"lonlats": lonlats, "profile": "trekking", "alternativeidx": 0, "format": "geojson"})
    requete = urllib.request.Request(url, headers={"User-Agent": "domyos-trainer"})
    for essai in range(3):  # le serveur public refuse parfois une demande quand il est charge
        try:
            with urllib.request.urlopen(requete, timeout=40) as reponse:
                donnees = json.loads(reponse.read().decode("utf-8"))
            break
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace").strip()[:200]
            if essai == 2 or "watchdog" not in detail:
                raise RuntimeError(detail or f"erreur {e.code} du service d'itinéraire") from None
            time.sleep(2)
    coords = donnees["features"][0]["geometry"]["coordinates"]
    points = [(c[1], c[0], float(c[2]) if len(c) > 2 else 0.0) for c in coords]
    if len(points) < 2:
        raise RuntimeError("itinéraire vide")
    return Trajet(nom, points)


def charger_gpx(chemin: str) -> Trajet:
    """Lit la trace (ou, a defaut, la route) d'un fichier GPX."""
    racine = ET.parse(chemin).getroot()
    points = []
    for balise in ("trkpt", "rtept"):
        for e in racine.iter():
            if e.tag.rsplit("}", 1)[-1] == balise:
                alt = next((c.text for c in e if c.tag.rsplit("}", 1)[-1] == "ele"), None)
                points.append((float(e.get("lat")), float(e.get("lon")), float(alt) if alt else 0.0))
        if points:
            break
    if len(points) < 2:
        raise RuntimeError("aucune trace dans ce fichier GPX")
    return Trajet(Path(chemin).stem, points)


def charger_trajets() -> dict[str, Trajet]:
    if not _fichier().exists():
        return {}
    brut = json.loads(_fichier().read_text(encoding="utf-8"))
    return {nom: Trajet(nom, [tuple(p) for p in pts]) for nom, pts in brut.items()}


def enregistrer_trajets(trajets: dict[str, Trajet]) -> None:
    S.DOSSIER.mkdir(exist_ok=True)
    _fichier().write_text(json.dumps(
        {nom: [[round(p[0], 6), round(p[1], 6), round(p[2], 1)] for p in t.points] for nom, t in trajets.items()}),
        encoding="utf-8")
