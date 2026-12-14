"""Appareils : interface commune, simulateur et velo Bluetooth FTMS.

Tout ce module tourne dans le fil Bluetooth (boucle asyncio de ble.py).
Les mesures sont remises a l'interface par le rappel `sur_evenement(type, valeur)`.
"""
from __future__ import annotations

import asyncio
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

    def __init__(self, sur_evenement: Callable[[str, object], None]):
        self.sur_evenement = sur_evenement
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
