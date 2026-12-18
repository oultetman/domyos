// Appareils : simulateur et home trainer Bluetooth au standard FTMS (Web Bluetooth).
"use strict";

const FTMS = 0x1826, VELO = 0x2ad2, PLAGE_RES = 0x2ad6, CONTROLE = 0x2ad9;
const DOMYOS = "49535343-fe7d-4ae5-8fa9-9fafd205e455";  // ancien protocole Domyos proprietaire (non gere)

class Simulateur {
  constructor() {
    this.nom = "Simulateur"; this.resMin = 1; this.resMax = 16; this.regle = true;
    this.enSeance = false;  // tenu a jour par l'application : on ne « pedale » qu'en seance
    this._res = 5; this._cadence = 75;
  }
  async connecter(surMesure) {
    this._minuterie = setInterval(() => {
      if (!this.enSeance) return surMesure({vitesse: 0, cadence: 0, puissance: 0, fc: 0, resistance: this._res});
      this._cadence = Math.min(105, Math.max(55, this._cadence + (Math.random() * 5 - 2.5)));
      const puissance = this._cadence * (0.55 + 0.17 * this._res);
      surMesure({vitesse: 3.6 * Math.cbrt(puissance / 0.32), cadence: this._cadence, puissance,
                 fc: Math.round(95 + puissance * 0.3 + Math.random() * 4 - 2), resistance: this._res});
    }, 1000);
  }
  async deconnecter() { clearInterval(this._minuterie); }
  async reglerResistance(niveau) { this._res = niveau; }
}

function decoderVelo(v) {  // v : DataView de la caracteristique Indoor Bike Data (0x2AD2)
  const m = {}, drapeaux = v.getUint16(0, true);
  let i = 2;
  const u16 = () => { const x = v.getUint16(i, true); i += 2; return x; };
  const s16 = () => { const x = v.getInt16(i, true); i += 2; return x; };
  if (!(drapeaux & 0x0001)) m.vitesse = u16() / 100;  // bit 0 a 0 = vitesse instantanee presente
  if (drapeaux & 0x0002) u16();                         // vitesse moyenne
  if (drapeaux & 0x0004) m.cadence = u16() / 2;
  if (drapeaux & 0x0008) u16();                         // cadence moyenne
  if (drapeaux & 0x0010) i += 3;                        // distance totale (24 bits)
  if (drapeaux & 0x0020) m.resistance = s16();
  if (drapeaux & 0x0040) m.puissance = s16();
  if (drapeaux & 0x0080) s16();                         // puissance moyenne
  if (drapeaux & 0x0100) i += 5;                        // energie (total, par heure, par minute)
  if (drapeaux & 0x0200) { const fc = v.getUint8(i); i += 1; if (fc) m.fc = fc; }
  return m;
}

class VeloFtms {
  constructor() { this.nom = "Home trainer"; this.resMin = 1; this.resMax = 16; this.regle = true; this.enSeance = false; }

  async connecter(surMesure, surPerte, surEtat) {
    if (!navigator.bluetooth)
      throw new Error("ce navigateur ne gère pas le Bluetooth : utilisez Chrome sur Android, en HTTPS");
    this._appareil = await navigator.bluetooth.requestDevice({
      filters: [{services: [FTMS]}, {namePrefix: "Domyos"}, {namePrefix: "DOMYOS"}],
      optionalServices: [FTMS, DOMYOS],
    });
    this.nom = this._appareil.name || "Home trainer";
    this._voulu = true;
    this._appareil.addEventListener("gattserverdisconnected", () => { if (this._voulu) surPerte(); });
    const serveur = await this._appareil.gatt.connect();
    let service;
    try {
      service = await serveur.getPrimaryService(FTMS);
    } catch (e) {
      this._voulu = false;
      this._appareil.gatt.disconnect();
      throw new Error("cet appareil utilise l'ancien protocole Domyos propriétaire, pas encore pris en charge");
    }
    try {  // plage de resistance : min, max, pas (en dixiemes)
      const v = await (await service.getCharacteristic(PLAGE_RES)).readValue();
      this.resMin = Math.round(v.getInt16(0, true) / 10);
      this.resMax = Math.round(v.getInt16(2, true) / 10);
    } catch (e) { /* caracteristique absente : on garde 1 a 16 */ }
    const velo = await service.getCharacteristic(VELO);
    velo.addEventListener("characteristicvaluechanged", e => {
      try { surMesure(decoderVelo(e.target.value)); } catch (err) { /* trame tronquee */ }
    });
    await velo.startNotifications();
    try {
      this._controle = await service.getCharacteristic(CONTROLE);
      this._controle.addEventListener("characteristicvaluechanged", e => {
        const v = e.target.value;  // reponse : 0x80, code de la demande, resultat (1 = succes)
        if (v.byteLength >= 3 && v.getUint8(0) === 0x80 && v.getUint8(2) !== 1)
          surEtat(`Commande 0x${v.getUint8(1).toString(16)} refusée par l'appareil (code ${v.getUint8(2)})`);
      });
      await this._controle.startNotifications();
      await this._ecrire([0x00]);  // demande de controle
      await this._ecrire([0x07]);  // demarrer / reprendre
    } catch (e) {
      this._controle = null;
      this.regle = false;  // resistance manuelle uniquement
    }
  }

  async deconnecter() {
    this._voulu = false;
    if (this._appareil && this._appareil.gatt.connected) this._appareil.gatt.disconnect();
  }

  async reglerResistance(niveau) {
    if (!this._controle) return;
    const v = Math.round(niveau * 10);
    await this._ecrire([0x04, v & 0xff, (v >> 8) & 0xff]);
  }

  _ecrire(octets) {  // les ecritures Bluetooth ne peuvent pas se chevaucher : on les met en file
    const suite = () => this._controle.writeValueWithResponse(new Uint8Array(octets));
    this._file = (this._file || Promise.resolve()).then(suite, suite);
    return this._file;
  }
}
