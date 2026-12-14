"""Programmes d'entrainement, seance en cours, historique SQLite et export TCX."""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional
from xml.sax.saxutils import escape

DOSSIER = Path(__file__).resolve().parent.parent / "donnees"
FICHIER_PROGRAMMES = DOSSIER / "programmes.json"
FICHIER_BASE = DOSSIER / "historique.db"


# ---------------------------------------------------------------- programmes

@dataclass
class Programme:
    nom: str
    etapes: list[tuple[int, int]]  # (duree en secondes, niveau de resistance)

    @property
    def duree(self) -> int:
        return sum(d for d, _ in self.etapes)

    def etape_a(self, t: float) -> Optional[tuple[int, int, int]]:
        """(numero d'etape, resistance, secondes restantes dans l'etape) ou None si termine."""
        fin = 0
        for n, (duree, res) in enumerate(self.etapes):
            fin += duree
            if t < fin:
                return n, res, int(fin - t)
        return None


PAR_DEFAUT = [
    Programme("Échauffement doux 15 min", [(300, 2), (300, 4), (300, 3)]),
    Programme("Fractionné 30/30 (20 min)", [(300, 3)] + [(30, 10), (30, 3)] * 10 + [(300, 2)]),
    Programme("Pyramide 30 min", [(300, 3), (240, 5), (240, 7), (240, 9), (240, 11), (240, 9), (240, 7), (60, 5), (300, 2)]),
    Programme("Endurance 45 min", [(300, 3), (2100, 6), (300, 3)]),
]


def charger_programmes() -> list[Programme]:
    if not FICHIER_PROGRAMMES.exists():
        enregistrer_programmes(PAR_DEFAUT)
        return list(PAR_DEFAUT)
    brut = json.loads(FICHIER_PROGRAMMES.read_text(encoding="utf-8"))
    return [Programme(p["nom"], [tuple(e) for e in p["etapes"]]) for p in brut]


def enregistrer_programmes(programmes: list[Programme]) -> None:
    DOSSIER.mkdir(exist_ok=True)
    FICHIER_PROGRAMMES.write_text(
        json.dumps([{"nom": p.nom, "etapes": p.etapes} for p in programmes], ensure_ascii=False, indent=1),
        encoding="utf-8")


# -------------------------------------------------------------------- seance

@dataclass
class Seance:
    programme: Optional[Programme] = None
    trajet: Optional[object] = None  # trajet.Trajet suivi pendant la seance
    debut: datetime = field(default_factory=datetime.now)
    duree: int = 0  # secondes actives (hors pause)
    distance: float = 0.0  # m
    calories: float = 0.0  # kcal
    points: list[tuple] = field(default_factory=list)  # (t, vitesse, cadence, puissance, fc, resistance, distance)

    def tic(self, etat: dict) -> None:
        """Appele une fois par seconde hors pause avec les dernieres valeurs connues."""
        self.duree += 1
        v, p = etat.get("vitesse") or 0.0, etat.get("puissance")
        self.distance += v / 3.6
        if p:
            self.calories += p / 1000  # ~1 kcal par kJ mecanique (rendement ~24 %)
        elif v:
            self.calories += 0.0028 * v  # estimation grossiere sans capteur de puissance
        self.points.append((self.duree, v, etat.get("cadence"), p, etat.get("fc"),
                            etat.get("resistance"), self.distance))

    @property
    def activite(self) -> Optional[str]:
        if self.trajet:
            return f"Trajet : {self.trajet.nom}"
        return self.programme.nom if self.programme else None

    def moyenne(self, colonne: int) -> Optional[float]:
        valeurs = [pt[colonne] for pt in self.points if pt[colonne]]
        return sum(valeurs) / len(valeurs) if valeurs else None


# ---------------------------------------------------------------- historique

def _base() -> sqlite3.Connection:
    DOSSIER.mkdir(exist_ok=True)
    b = sqlite3.connect(FICHIER_BASE)
    b.execute("PRAGMA foreign_keys = ON")
    b.executescript("""
        CREATE TABLE IF NOT EXISTS seances(
            id INTEGER PRIMARY KEY, debut TEXT, duree INTEGER, distance REAL, calories REAL,
            puissance_moy REAL, cadence_moy REAL, fc_moy REAL, programme TEXT);
        CREATE TABLE IF NOT EXISTS points(
            seance INTEGER REFERENCES seances(id) ON DELETE CASCADE,
            t INTEGER, vitesse REAL, cadence REAL, puissance REAL, fc REAL, resistance REAL, distance REAL);
    """)
    return b


def enregistrer_seance(s: Seance) -> int:
    with _base() as b:
        cur = b.execute(
            "INSERT INTO seances(debut, duree, distance, calories, puissance_moy, cadence_moy, fc_moy, programme)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (s.debut.isoformat(timespec="seconds"), s.duree, s.distance, s.calories,
             s.moyenne(3), s.moyenne(2), s.moyenne(4), s.activite))
        b.executemany("INSERT INTO points VALUES (?,?,?,?,?,?,?,?)", [(cur.lastrowid, *pt) for pt in s.points])
        return cur.lastrowid


def lister_seances() -> list[tuple]:
    with _base() as b:
        return b.execute("SELECT id, debut, duree, distance, calories, puissance_moy, cadence_moy, fc_moy, programme"
                         " FROM seances ORDER BY debut DESC").fetchall()


def points_seance(ident: int) -> list[tuple]:
    with _base() as b:
        return b.execute("SELECT t, vitesse, cadence, puissance, fc, resistance, distance FROM points"
                         " WHERE seance = ? ORDER BY t", (ident,)).fetchall()


def supprimer_seance(ident: int) -> None:
    with _base() as b:
        b.execute("DELETE FROM seances WHERE id = ?", (ident,))


def exporter_tcx(ident: int, chemin: str) -> None:
    """Ecrit la seance au format TCX (importable dans Strava, Garmin Connect...)."""
    with _base() as b:
        debut, duree, distance, calories = b.execute(
            "SELECT debut, duree, distance, calories FROM seances WHERE id = ?", (ident,)).fetchone()
    depart = datetime.fromisoformat(debut).astimezone(timezone.utc)

    def iso(d: datetime) -> str:
        return d.strftime("%Y-%m-%dT%H:%M:%SZ")

    lignes = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<TrainingCenterDatabase xmlns="http://www.garmin.com/xmlschemas/TrainingCenterDatabase/v2"'
        ' xmlns:ns3="http://www.garmin.com/xmlschemas/ActivityExtension/v2">',
        ' <Activities><Activity Sport="Biking">',
        f'  <Id>{iso(depart)}</Id>',
        f'  <Lap StartTime="{iso(depart)}">',
        f'   <TotalTimeSeconds>{duree}</TotalTimeSeconds><DistanceMeters>{distance:.1f}</DistanceMeters>',
        f'   <Calories>{int(calories)}</Calories><Intensity>Active</Intensity><TriggerMethod>Manual</TriggerMethod>',
        '   <Track>',
    ]
    for t, vitesse, cadence, puissance, fc, _res, dist in points_seance(ident):
        pt = [f'<Trackpoint><Time>{iso(depart + timedelta(seconds=t))}</Time>',
              f'<DistanceMeters>{dist:.1f}</DistanceMeters>']
        if fc:
            pt.append(f'<HeartRateBpm><Value>{int(fc)}</Value></HeartRateBpm>')
        if cadence is not None:
            pt.append(f'<Cadence>{int(cadence)}</Cadence>')
        pt.append(f'<Extensions><ns3:TPX><ns3:Speed>{(vitesse or 0) / 3.6:.2f}</ns3:Speed>')
        if puissance is not None:
            pt.append(f'<ns3:Watts>{int(puissance)}</ns3:Watts>')
        pt.append('</ns3:TPX></Extensions></Trackpoint>')
        lignes.append('    ' + ''.join(pt))
    lignes += ['   </Track>', '  </Lap>', f'  <Notes>{escape("Domyos Trainer")}</Notes>',
               ' </Activity></Activities>', '</TrainingCenterDatabase>']
    Path(chemin).write_text('\n'.join(lignes), encoding="utf-8")
