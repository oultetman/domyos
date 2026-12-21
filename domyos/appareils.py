"""Appareils : interface commune, simulateur et velo Bluetooth FTMS.

Tout ce module tourne dans le fil Bluetooth (boucle asyncio de ble.py).
Les mesures sont remises a l'interface par le rappel `sur_evenement(type, valeur)`.
"""
from __future__ import annotations

import asyncio
import math
import time
import random
import struct
from dataclasses import dataclass
from typing import Callable, Optional

from bleak import BleakClient, BleakScanner

UUID_FTMS = "00001826-0000-1000-8000-00805f9b34fb"
UUID_VELO = "00002ad2-0000-1000-8000-00805f9b34fb"  # Indoor Bike Data
UUID_PLAGE_RES = "00002ad6-0000-1000-8000-00805f9b34fb"  # Supported Resistance Level Range
UUID_CONTROLE = "00002ad9-0000-1000-8000-00805f9b34fb"  # Fitness Machine Control Point
UUID_DOMYOS = "49535343-fe7d-4ae5-8fa9-9fafd205e455"  # ancien protocole Domyos proprietaire


@dataclass
class Mesure:
    """Une trame de donnees ; un champ a None signifie "non fourni par l'appareil"."""
    vitesse: Optional[float] = None  # km/h
    cadence: Optional[float] = None  # tr/min
    puissance: Optional[float] = None  # W
    distance: Optional[float] = None  # m (compteur de l'appareil)
    calories: Optional[float] = None  # kcal (compteur de l'appareil)
    fc: Optional[int] = None  # battements/min
    resistance: Optional[float] = None  # niveau


@dataclass
class Trouve:
    """Resultat de scan."""
    nom: str
    adresse: str
    protocole: str  # "ftms", "domyos" ou "inconnu"
    rssi: int = 0

    @property
    def libelle(self) -> str:
        proto = {"ftms": "FTMS", "domyos": "Domyos propriétaire", "inconnu": "?"}[self.protocole]
        return f"{self.nom or '(sans nom)'}  [{proto}]  {self.adresse}"


class Appareil:
    nom = "?"
    res_min = 1
    res_max = 16
    regle_resistance = True
    vitesse_calculee = False  # vrai si l'interface doit recalculer la vitesse d'apres la puissance et la pente

    def __init__(self, sur_evenement: Callable[[str, object], None]):
        self.sur_evenement = sur_evenement
        self.affiche: Optional[dict] = None  # tenu a jour par l'interface : vitesse, calories, secondes a afficher
        self.en_seance = False  # tenu a jour par l'interface : une seance est en cours, hors pause

    async def connecter(self) -> None: ...
    async def deconnecter(self) -> None: ...
    async def regler_resistance(self, niveau: int) -> None: ...


class Simulateur(Appareil):
    """Faux velo pour essayer l'application sans materiel."""
    nom = "Simulateur"

    def __init__(self, sur_evenement):
        super().__init__(sur_evenement)
        self._res = 5
        self._tache: Optional[asyncio.Task] = None
        self._distance = 0.0
        self._kcal = 0.0

    async def connecter(self) -> None:
        self._tache = asyncio.create_task(self._boucle())

    async def deconnecter(self) -> None:
        if self._tache:
            self._tache.cancel()
            self._tache = None

    async def regler_resistance(self, niveau: int) -> None:
        self._res = niveau

    async def _boucle(self) -> None:
        cadence = 75.0
        while True:
            await asyncio.sleep(1)
            if not self.en_seance:  # personne ne pedale hors seance : tout reste a zero
                self.sur_evenement("mesure", Mesure(vitesse=0.0, cadence=0.0, puissance=0.0, distance=self._distance,
                                                    calories=self._kcal, fc=0, resistance=self._res))
                continue
            cadence = min(105, max(55, cadence + random.uniform(-2.5, 2.5)))
            puissance = cadence * (0.55 + 0.17 * self._res)
            vitesse = 3.6 * (puissance / 0.32) ** (1 / 3)
            self._distance += vitesse / 3.6
            self._kcal += puissance / 1000
            self.sur_evenement("mesure", Mesure(
                vitesse=vitesse, cadence=cadence, puissance=puissance,
                distance=self._distance, calories=self._kcal,
                fc=int(95 + puissance * 0.3 + random.uniform(-2, 2)), resistance=self._res))


def decoder_velo_ftms(d: bytes) -> Mesure:
    """Decode la caracteristique Indoor Bike Data (0x2AD2) de la norme FTMS."""
    m = Mesure()
    (drapeaux,) = struct.unpack_from("<H", d, 0)
    i = 2

    def lire(fmt: str):
        nonlocal i
        (v,) = struct.unpack_from(fmt, d, i)
        i += struct.calcsize(fmt)
        return v

    if not drapeaux & 0x0001:  # bit 0 a 0 = vitesse instantanee presente
        m.vitesse = lire("<H") / 100
    if drapeaux & 0x0002:
        lire("<H")  # vitesse moyenne
    if drapeaux & 0x0004:
        m.cadence = lire("<H") / 2
    if drapeaux & 0x0008:
        lire("<H")  # cadence moyenne
    if drapeaux & 0x0010:
        m.distance = float(int.from_bytes(d[i:i + 3], "little"))
        i += 3
    if drapeaux & 0x0020:
        m.resistance = float(lire("<h"))
    if drapeaux & 0x0040:
        m.puissance = float(lire("<h"))
    if drapeaux & 0x0080:
        lire("<h")  # puissance moyenne
    if drapeaux & 0x0100:
        total = lire("<H")
        lire("<H")
        lire("<B")
        if total != 0xFFFF:
            m.calories = float(total)
    if drapeaux & 0x0200:
        fc = lire("<B")
        m.fc = fc or None
    return m


class VeloFtms(Appareil):
    """Velo ou home trainer au standard Bluetooth FTMS (Fitness Machine Service)."""

    def __init__(self, sur_evenement, trouve: Trouve):
        super().__init__(sur_evenement)
        self.nom = trouve.nom or trouve.adresse
        self._client = BleakClient(trouve.adresse, disconnected_callback=self._perdu)
        self._pas = 1.0
        self._voulu = True

    def _perdu(self, _client) -> None:
        if self._voulu:
            self.sur_evenement("deconnecte", None)

    async def connecter(self) -> None:
        await self._client.connect()
        services = self._client.services
        if services.get_characteristic(UUID_VELO) is None:
            await self._client.disconnect()
            raise RuntimeError("Cet appareil n'expose pas de données vélo FTMS.")
        if services.get_characteristic(UUID_PLAGE_RES) is not None:
            try:
                brut = await self._client.read_gatt_char(UUID_PLAGE_RES)
                mini, maxi, pas = struct.unpack_from("<hhH", brut)
                self.res_min, self.res_max = round(mini / 10), round(maxi / 10)
                self._pas = max(pas / 10, 0.1)
            except Exception:
                pass
        await self._client.start_notify(UUID_VELO, self._sur_velo)
        if services.get_characteristic(UUID_CONTROLE) is not None:
            await self._client.start_notify(UUID_CONTROLE, self._sur_controle)
            await self._ecrire(bytes([0x00]))  # demande de controle
            await self._ecrire(bytes([0x07]))  # demarrer / reprendre
        else:
            self.regle_resistance = False

    async def deconnecter(self) -> None:
        self._voulu = False
        if self._client.is_connected:
            await self._client.disconnect()

    async def regler_resistance(self, niveau: int) -> None:
        if not self.regle_resistance:
            return
        await self._ecrire(bytes([0x04]) + struct.pack("<h", int(round(niveau * 10))))

    async def _ecrire(self, trame: bytes) -> None:
        await self._client.write_gatt_char(UUID_CONTROLE, trame, response=True)

    def _sur_velo(self, _car, donnees: bytearray) -> None:
        try:
            self.sur_evenement("mesure", decoder_velo_ftms(bytes(donnees)))
        except struct.error:
            pass

    def _sur_controle(self, _car, donnees: bytearray) -> None:
        # Reponse : 0x80, code de la demande, resultat (1 = succes)
        if len(donnees) >= 3 and donnees[0] == 0x80 and donnees[2] != 0x01:
            self.sur_evenement("etat", f"Commande 0x{donnees[1]:02X} refusée par l'appareil (code {donnees[2]})")


UUID_DOMYOS_ECRITURE = "49535343-8841-43f4-a8d4-ecbe34729bb3"
UUID_DOMYOS_NOTIF = "49535343-1e4d-4bd9-ba61-23c647249616"
_FF = [0xFF]
# Trames d'initialisation (le dernier octet de chacune est la somme des precedents, modulo 256).
# Protocole decrit d'apres le projet libre qdomyos-zwift.
INIT_DOMYOS = [bytes(t) for t in (
    [0xF0, 0xC8, 0x01, 0xB9], [0xF0, 0xC9, 0xB9], [0xF0, 0xA3, 0x93], [0xF0, 0xA4, 0x94], [0xF0, 0xA5, 0x95],
    [0xF0, 0xAB, 0x9B], [0xF0, 0xC4, 0x03, 0xB7],
    [0xF0, 0xAD] + _FF * 16 + [0x01] + _FF * 3 + [0x8B],
    [0xF0, 0xCB, 0x02, 0x00, 0x08] + _FF * 13 + [0x01, 0x00, 0x00, 0x01] + _FF * 4 + [0xB6],
    [0xF0, 0xAD, 0xFF, 0xFF, 0x00, 0x05] + _FF * 7 + [0x00, 0x00] + _FF * 3 + [0x01] + _FF * 3 + [0x94],
    # « depart » : sans cette trame la console reste en attente et renvoie des valeurs a zero
    [0xF0, 0xCB] + _FF * 12 + [0x01, 0x00, 0x14, 0x01] + _FF * 8 + [0xBD],
)]
SONDE_DOMYOS = bytes([0xF0, 0xAC, 0x9C])


def affichage_domyos(secondes: float, m: Optional[Mesure], vitesse: Optional[float] = None, calories: float = 0) -> bytes:
    """Trame d'affichage : l'appli renvoie a la console la duree et les valeurs a afficher."""
    t = [0xF0, 0xCB, 0x03, 0, 0, 0xFF, 0x01, 0, 0, 0x02, 0x01, 0, 0, 0, 0x01, 0, 0, 0x01, 0x01, 0, 0, 0x01] + _FF * 4
    v = vitesse if vitesse is not None else (m.vitesse if m else 0) or 0
    cote = round(v * 10)  # toujours en dixiemes : la console ignore les centiemes
    t[3], t[4] = int(secondes // 60) & 0xFF, int(secondes % 60)
    t[7], t[8], t[9] = cote >> 8, cote & 0xFF, 0x01
    t[12] = (m.fc if m else 0) or 0
    t[16] = min(255, round((m.cadence if m else 0) or 0))
    kcal = min(65535, round(calories))
    t[19], t[20] = kcal >> 8, kcal & 0xFF
    return bytes(t + [sum(t) & 0xFF])


def distance_domyos(metres: float) -> bytes:
    """Trame qui fait afficher la distance (en dixiemes de km) par la console."""
    d = min(65535, round(metres / 100))
    t = [0xF0, 0xCD, 0x01, d >> 8, d & 0xFF, 0x01] + _FF * 20
    return bytes(t + [sum(t) & 0xFF])


def decoder_domyos(t: bytes) -> Optional[Mesure]:
    """Trame d'etat de 26 octets de l'ancien protocole Domyos ; None si elle est incoherente."""
    if len(t) != 26 or t[0] != 0xF0:
        return None
    vitesse, cadence, resistance = ((t[6] << 8) | t[7]) / 10, t[9], max(1, t[14])
    if vitesse > 150 or resistance > 40:
        return None
    # ces velos ne mesurent pas la puissance : estimation a partir de la cadence et de la resistance
    puissance = (10.39 + 1.45 * (resistance - 1)) * math.exp(0.028 * cadence) if cadence > 0 else 0.0
    return Mesure(vitesse=vitesse, cadence=float(cadence), puissance=puissance, resistance=float(resistance),
                  fc=t[18] or None)


class VeloDomyos(Appareil):
    """Velo Domyos a l'ancien protocole proprietaire (pas de service FTMS)."""
    res_min, res_max = 1, 15
    vitesse_calculee = True  # la vitesse de la console monte avec la resistance : l'interface la recalcule

    def __init__(self, sur_evenement, trouve: Trouve):
        super().__init__(sur_evenement)
        self.nom = (trouve.nom or trouve.adresse) + " (protocole Domyos, puissance estimée)"
        self._client = BleakClient(trouve.adresse, disconnected_callback=self._perdu)
        self._voulu = True
        self._pret = False
        self._debut: Optional[bytes] = None
        self._derniere: Optional[Mesure] = None
        self._tache: Optional[asyncio.Task] = None
        self._bouton = 0

    def _perdu(self, _client) -> None:
        if self._voulu:
            self.sur_evenement("deconnecte", None)

    async def connecter(self) -> None:
        self._verrou = asyncio.Lock()
        self._reponse = asyncio.Event()
        await self._client.connect()
        ecriture = self._client.services.get_characteristic(UUID_DOMYOS_ECRITURE)
        if ecriture is None:
            await self._client.disconnect()
            raise RuntimeError("Cet appareil n'expose ni FTMS ni le protocole Domyos.")
        self._avec_reponse = "write" in ecriture.properties
        await self._client.start_notify(UUID_DOMYOS_NOTIF, self._recu)
        for trame in INIT_DOMYOS:
            await self._envoyer(trame, True)
        self._pret = True
        self._tache = asyncio.create_task(self._sonder())

    async def deconnecter(self) -> None:
        self._voulu = False
        if self._tache:
            self._tache.cancel()
        if self._client.is_connected:
            await self._client.disconnect()

    async def regler_resistance(self, niveau: int) -> None:
        t = [0xF0, 0xAD] + _FF * 15 + [0x00, 0x01] + _FF * 3
        t[10] = max(1, min(15, int(round(niveau))))
        await self._envoyer(bytes(t + [sum(t) & 0xFF]), False)

    async def _depart(self) -> None:
        """Appui sur Start : la console attend qu'on lui renvoie la sequence de depart."""
        for trame in INIT_DOMYOS:
            await self._envoyer(trame, True)

    async def _sonder(self) -> None:
        """Le velo n'envoie son etat que si on l'interroge, environ trois fois par seconde."""
        debut, tour = time.monotonic(), 0
        while self._client.is_connected:
            tour += 1  # un tour sur quatre : mise a jour de l'afficheur de la console
            a = self.affiche  # valeurs fournies par l'interface (vitesse recalculee, calories, duree de la seance)
            trame = SONDE_DOMYOS
            if tour % 4 == 0:
                await self._envoyer(distance_domyos(a.get("distance", 0) if a else 0), True)
                trame = (affichage_domyos(a["secondes"], self._derniere, a["vitesse"], a["calories"]) if a
                         else affichage_domyos(time.monotonic() - debut, self._derniere))
            await self._envoyer(trame, True)
            await asyncio.sleep(0.3)

    async def _envoyer(self, octets: bytes, attendre: bool) -> None:
        async with self._verrou:  # une commande a la fois, par morceaux de 20 octets au plus
            self._reponse.clear()
            for i in range(0, len(octets), 20):
                await self._client.write_gatt_char(UUID_DOMYOS_ECRITURE, octets[i:i + 20], response=self._avec_reponse)
            if attendre:
                try:
                    await asyncio.wait_for(self._reponse.wait(), 0.3)
                except asyncio.TimeoutError:
                    pass

    def _recu(self, _car, donnees: bytearray) -> None:
        o = bytes(donnees)
        if len(o) == 20:  # debut d'une trame coupee en deux par le Bluetooth
            self._debut = o if o[:2] == b"\xf0\xbc" else None
            return
        self._reponse.set()  # toute autre trame vaut reponse a la commande en cours
        trame = o if len(o) == 26 else self._debut + o if len(o) == 6 and self._debut else None
        self._debut = None
        mesure = decoder_domyos(trame) if trame and self._pret else None
        if mesure:
            if trame[22] == 0x06 and self._bouton != 0x06:  # bouton Start de la console
                asyncio.ensure_future(self._depart())
            self._bouton = trame[22]
            self._derniere = mesure
            self.sur_evenement("mesure", mesure)


async def scanner(duree: float = 8.0) -> list[Trouve]:
    """Cherche les appareils de fitness Bluetooth a proximite."""
    vus = await BleakScanner.discover(timeout=duree, return_adv=True)
    resultat = []
    for adresse, (app, pub) in vus.items():
        nom = pub.local_name or app.name or ""
        uuids = {u.lower() for u in pub.service_uuids}
        if UUID_FTMS in uuids:
            proto = "ftms"
        elif UUID_DOMYOS in uuids or "domyos" in nom.lower():
            proto = "domyos"
        else:
            continue
        resultat.append(Trouve(nom, adresse, proto, pub.rssi or 0))
    resultat.sort(key=lambda t: -t.rssi)
    return resultat
