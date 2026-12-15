"""Lecture video synchronisee avec le trajet (VLC pilote par python-vlc)."""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

try:
    import vlc
except Exception:  # VLC absent : l'application marche sans video
    vlc = None

TAUX_MIN, TAUX_MAX = 0.25, 4.0  # vitesses de lecture que VLC tient correctement
ECART_SAUT = 4.0  # au-dela de 4 s d'ecart on saute au bon endroit au lieu d'accelerer
VITESSE_ARRET = 0.5  # m/s : en dessous, le cycliste est considere a l'arret


def disponible() -> bool:
    return vlc is not None


class LecteurVideo:
    """Un lecteur VLC affiche dans un widget tkinter, que l'on cale sur un instant et une vitesse."""

    def __init__(self, widget):
        self._vlc = vlc.Instance("--no-audio", "--no-video-title-show", "--quiet", "--no-sub-autodetect-file")
        self._lecteur = self._vlc.media_player_new()
        self._lecteur.set_hwnd(widget.winfo_id())
        self._lecteur.video_set_mouse_input(False)
        self._lecteur.video_set_key_input(False)
        self.duree = 0.0  # secondes
        self.taux = 1.0

    def ouvrir(self, chemin: str, instant: float = 0.0) -> None:
        """Charge la video et s'arrete sur l'image de l'instant demande."""
        self._lecteur.set_media(self._vlc.media_new(chemin))
        self._lecteur.play()
        limite = time.time() + 5
        while self._lecteur.get_length() <= 0 and time.time() < limite:  # VLC demarre en tache de fond
            time.sleep(0.05)
        self.duree = max(self._lecteur.get_length(), 0) / 1000
        self._lecteur.set_pause(1)
        self.aller(instant)

    @property
    def position(self) -> float:
        return max(self._lecteur.get_time(), 0) / 1000

    def aller(self, instant: float) -> None:
        self._lecteur.set_time(int(min(max(instant, 0.0), max(self.duree - 0.5, 0.0)) * 1000))

    def pause(self, oui: bool = True) -> None:
        self._lecteur.set_pause(1 if oui else 0)

    def suivre(self, instant: float, vitesse: float, vitesse_filmee: float) -> None:
        """Cale la lecture : on devrait voir `instant`, on roule a `vitesse` (m/s) la ou le film roulait a
        `vitesse_filmee`. Appele environ une fois par seconde."""
        if vitesse < VITESSE_ARRET or not 0 <= instant < self.duree - 0.5:
            self.pause()
            if 0 <= instant < self.duree and abs(instant - self.position) > 1:
                self.aller(instant)
            return
        ecart = instant - self.position  # > 0 : la video est en retard
        taux = vitesse / max(vitesse_filmee, VITESSE_ARRET)
        if abs(ecart) > ECART_SAUT:
            self.aller(instant)
        else:
            taux += ecart / 4  # rattrape l'ecart en quelques secondes, sans a-coup
        self.taux = min(TAUX_MAX, max(TAUX_MIN, taux))
        self._lecteur.set_rate(self.taux)
        self.pause(False)

    def fermer(self) -> None:
        self._lecteur.stop()
        self._lecteur.release()
        self._vlc.release()


def duree_video(chemin: str) -> float:
    """Duree en secondes (0 si illisible), sans rien afficher."""
    if vlc is None:
        return 0.0
    instance = vlc.Instance("--quiet")
    media = instance.media_new(chemin)
    media.parse_with_options(vlc.MediaParseFlag.local, 5000)
    limite = time.time() + 6
    while media.get_parsed_status() != vlc.MediaParsedStatus.done and time.time() < limite:
        time.sleep(0.05)
    duree = max(media.get_duration(), 0) / 1000
    media.release()
    instance.release()
    return duree


def estimer_decalage(chemin: str, depart_gpx: float | None, duree_gpx: float) -> float | None:
    """Premiere estimation du calage d'apres la date du fichier (fin du tournage) et celle du GPX.

    Renvoie l'instant de la video correspondant au debut du GPX, ou None si les dates ne se recouvrent pas
    (horloge de la camera mal reglee, fichier recopie...) : il faut alors caler a la main.
    """
    duree = duree_video(chemin)
    if not depart_gpx or duree <= 0:
        return None
    debut_video = os.path.getmtime(chemin) - duree
    decalage = depart_gpx - debut_video
    if -duree_gpx < decalage < duree:  # la video et la trace se recouvrent
        return round(decalage, 1)
    return None


def assembler(fichiers: list[str]) -> str:
    """Recolle sans reencodage les morceaux d'un meme tournage (les cameras decoupent les longs fichiers).

    Renvoie le chemin du fichier assemble, cree a cote du premier morceau.
    """
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("ffmpeg est introuvable : impossible de recoller plusieurs fichiers vidéo")
    fichiers = sorted(fichiers)
    premier = Path(fichiers[0])
    sortie = premier.with_name(premier.stem + "_complet" + premier.suffix)
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as liste:
        for f in fichiers:
            liste.write("file '" + Path(f).as_posix().replace("'", "'\\''") + "'\n")
    try:
        resultat = subprocess.run(
            [ffmpeg, "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", liste.name, "-c", "copy", "-map", "0:v",
             "-map", "0:a?", str(sortie)],
            capture_output=True, text=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    finally:
        os.unlink(liste.name)
    if resultat.returncode != 0:
        raise RuntimeError(resultat.stderr.strip()[-300:] or "échec de l'assemblage")
    os.utime(sortie, (os.path.getatime(fichiers[-1]), os.path.getmtime(fichiers[-1])))  # date = fin du tournage
    return str(sortie)
