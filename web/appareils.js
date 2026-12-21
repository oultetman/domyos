// Appareils : simulateur et home trainer Bluetooth au standard FTMS (Web Bluetooth).
"use strict";

const FTMS = 0x1826, VELO = 0x2ad2, PLAGE_RES = 0x2ad6, CONTROLE = 0x2ad9;
const DOMYOS = "49535343-fe7d-4ae5-8fa9-9fafd205e455";  // ancien protocole Domyos proprietaire
const DOMYOS_ECRITURE = "49535343-8841-43f4-a8d4-ecbe34729bb3", DOMYOS_NOTIF = "49535343-1e4d-4bd9-ba61-23c647249616";
const FF = n => Array(n).fill(0xff);
// Trames d'initialisation (le dernier octet de chacune est la somme des precedents, modulo 256).
// Protocole decrit d'apres le projet libre qdomyos-zwift.
const INIT_DOMYOS = [
  [0xf0, 0xc8, 0x01, 0xb9], [0xf0, 0xc9, 0xb9], [0xf0, 0xa3, 0x93], [0xf0, 0xa4, 0x94], [0xf0, 0xa5, 0x95],
  [0xf0, 0xab, 0x9b], [0xf0, 0xc4, 0x03, 0xb7],
  [0xf0, 0xad, ...FF(16), 0x01, ...FF(3), 0x8b],
  [0xf0, 0xcb, 0x02, 0x00, 0x08, ...FF(13), 0x01, 0x00, 0x00, 0x01, ...FF(4), 0xb6],
  [0xf0, 0xad, 0xff, 0xff, 0x00, 0x05, ...FF(7), 0x00, 0x00, ...FF(3), 0x01, ...FF(3), 0x94],
  // « depart » : sans cette trame la console reste en attente et renvoie des valeurs a zero
  [0xf0, 0xcb, ...FF(12), 0x01, 0x00, 0x14, 0x01, ...FF(8), 0xbd],
];
const hexa = o => Array.from(o, x => x.toString(16).padStart(2, "0")).join(" ");
const SONDE_DOMYOS = [0xf0, 0xac, 0x9c];

// Trame d'affichage : l'appli renvoie a la console la duree et les valeurs a afficher.
function affichageDomyos(secondes, m, calories = 0) {
  const t = [0xf0, 0xcb, 0x03, 0, 0, 0xff, 0x01, 0, 0, 0x02, 0x01, 0, 0, 0, 0x01, 0, 0, 0x01, 0x01, 0, 0, 0x01, ...FF(4)];
  const v = m.vitesse || 0, cote = Math.round(v * 10);  // toujours en dixiemes : la console ignore les centiemes
  t[3] = Math.floor(secondes / 60) & 0xff;
  t[4] = Math.floor(secondes % 60);
  t[7] = cote >> 8; t[8] = cote & 0xff; t[9] = 0x01;
  t[12] = m.fc || 0;
  t[16] = Math.min(255, Math.round(m.cadence || 0));
  const kcal = Math.min(65535, Math.round(calories));
  t[19] = kcal >> 8; t[20] = kcal & 0xff;
  t.push(t.reduce((s, x) => s + x, 0) & 0xff);
  return t;
}

function distanceDomyos(metres) {  // trame qui fait afficher la distance (en dixiemes de km) par la console
  const d = Math.min(65535, Math.round(metres / 100));
  const t = [0xf0, 0xcd, 0x01, d >> 8, d & 0xff, 0x01, ...FF(20)];
  t.push(t.reduce((s, x) => s + x, 0) & 0xff);
  return t;
}

function decoderDomyos(t) {  // trame d'etat de 26 octets -> mesure, ou null si elle est incoherente
  if (t.length !== 26 || t[0] !== 0xf0) return null;
  const vitesse = ((t[6] << 8) | t[7]) / 10, cadence = t[9], resistance = Math.max(1, t[14]);
  if (vitesse > 150 || resistance > 40) return null;
  // ces velos ne mesurent pas la puissance : estimation a partir de la cadence et de la resistance
  const puissance = cadence > 0 ? (10.39 + 1.45 * (resistance - 1)) * Math.exp(0.028 * cadence) : 0;
  const m = {vitesse, cadence, resistance, puissance};
  if (t[18]) m.fc = t[18];
  return m;
}

class ProtocoleDomyos {
  constructor() {
    this.longueurs = {}; this.etats = 0; this._file = Promise.resolve(); this._attente = 0;
    this.journal = []; this.varies = 0; this.changements = []; this._t0 = Date.now(); this.departs = 0;  // dernieres trames recues, pour le diagnostic
    this.derniere = null;
  }

  diagnostic() {
    return [
      `Protocole Domyos — états décodés : ${this.etats}, dont différents : ${this.varies}`,
      "Dernière résistance demandée : " + (this.demandee ?? "aucune"),
      "Trames reçues : " + (Object.entries(this.longueurs).map(([l, n]) => `${n}×${l} octets`).join(", ") || "aucune"),
      "Dernier état décodé : " + (this.derniere ? JSON.stringify(this.derniere) : "aucun"),
      `Bouton Start de la console vu : ${this.departs} fois`,
      "Changements d'état (instant, trame) :", ...this.changements,
      "Autres trames :", ...this.journal,
    ].join("\n");
  }

  _depart() {  // appui sur Start : la console attend qu'on lui renvoie la sequence de depart
    this.departs++;
    for (const trame of INIT_DOMYOS) this._envoyer(trame, true).catch(() => {});
  }

  async demarrer(serveur, surMesure, surEtat) {
    const service = await serveur.getPrimaryService(DOMYOS);
    this._ecriture = await service.getCharacteristic(DOMYOS_ECRITURE);
    const notif = await service.getCharacteristic(DOMYOS_NOTIF);
    notif.addEventListener("characteristicvaluechanged", e => {
      const v = e.target.value;
      this._recu(new Uint8Array(v.buffer, v.byteOffset, v.byteLength), surMesure);
    });
    await notif.startNotifications();
    for (const trame of INIT_DOMYOS) await this._envoyer(trame, true);
    this._pret = true;
    const debut = Date.now();
    let tour = 0;
    this._minuterie = setInterval(() => {  // le velo n'envoie son etat que si on l'interroge
      if (this._attente !== 0) return;
      const affichage = ++tour % 4 === 0;  // un tour sur quatre : mise a jour de l'afficheur de la console
      const a = this.affiche;  // valeurs fournies par l'appli (vitesse recalculee, calories, duree de la seance)
      const trame = affichage && affichageDomyos(a ? a.secondes : (Date.now() - debut) / 1000,
                                                 {...(this.derniere || {}), ...(a ? {vitesse: a.vitesse} : {})}, a ? a.calories : 0);
      if (trame) this._envoyer(distanceDomyos(a ? a.distance || 0 : 0), true).catch(() => {});
      this._envoyer(trame || SONDE_DOMYOS, true)
        .catch(() => {});
    }, 300);
    setTimeout(() => {  // aide au diagnostic si le modele repond autrement que prevu
      if (this._pret && !this.etats)
        surEtat("Connecté, mais aucune donnée reconnue (trames reçues : " +
                (Object.entries(this.longueurs).map(([l, n]) => `${n}×${l} octets`).join(", ") || "aucune") + ")");
    }, 6000);
  }

  _recu(o, surMesure) {
    this.longueurs[o.length] = (this.longueurs[o.length] || 0) + 1;
    const ligne = hexa(o), courante = o[0] === 0xf0 && (o[1] === 0xbc || (o[1] === 0xdb && o[2] === 0x03));
    if (!courante && !this.journal.includes(ligne)) { this.journal.push(ligne); if (this.journal.length > 14) this.journal.shift(); }
    if (o.length === 20) {  // debut d'une trame coupee en deux par le Bluetooth
      this._debut = o[0] === 0xf0 && o[1] === 0xbc ? Array.from(o) : null;
      return;
    }
    this._reponse?.();  // toute autre trame vaut reponse a la commande en cours
    const trame = o.length === 26 ? Array.from(o) : o.length === 6 && this._debut ? [...this._debut, ...o] : null;
    this._debut = null;
    const m = trame && this._pret && decoderDomyos(trame);
    if (m) {
      const ligneEtat = hexa(trame);
      if (ligneEtat !== this._ligneEtat) {  // chaque changement d'etat est note, avec son instant
        this.varies++; this._ligneEtat = ligneEtat;
        this.changements.push(`${((Date.now() - this._t0) / 1000).toFixed(1)} s  ${ligneEtat}`);
        if (this.changements.length > 40) this.changements.splice(10, 1);  // garde les 10 premiers et les plus recents
      }
      if (trame[22] === 0x06 && this._bouton !== 0x06) this._depart();  // bouton Start de la console
      this._bouton = trame[22];
      this.etats++; this.derniere = m; surMesure(m);
    }
  }

  _envoyer(octets, attendre) {  // les ecritures sont mises en file, par morceaux de 20 octets au plus
    this._attente++;
    const suite = async () => {
      try {
        for (let i = 0; i < octets.length; i += 20) {
          const morceau = new Uint8Array(octets.slice(i, i + 20));
          if (this._ecriture.properties.write) await this._ecriture.writeValueWithResponse(morceau);
          else await this._ecriture.writeValueWithoutResponse(morceau);
        }
        if (attendre) await new Promise(ok => { this._reponse = ok; setTimeout(ok, 300); });
      } finally {
        this._reponse = null;
        this._attente--;
      }
    };
    return (this._file = this._file.then(suite, suite));
  }

  reglerResistance(niveau) {
    const t = [0xf0, 0xad, ...FF(15), 0x00, 0x01, ...FF(3)];
    t[10] = Math.max(1, Math.min(15, Math.round(niveau)));
    this.demandee = t[10];
    t.push(t.reduce((s, x) => s + x, 0) & 0xff);
    return this._envoyer(t, false);
  }

  arreter() { this._pret = false; clearInterval(this._minuterie); }
}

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
  constructor() {
    this.nom = "Home trainer"; this.resMin = 1; this.resMax = 16; this.regle = true; this.enSeance = false;
    this.note = "";  // precision affichee apres « Connecte a ... »
  }

  // Le dernier velo utilise, s'il est a portee : evite de repasser par la liste de Chrome.
  async _dernierVelo(surEtat) {
    const id = localStorage.getItem("dernierVelo");
    if (!id || !navigator.bluetooth.getDevices || VeloFtms.sansMemoire) return null;
    VeloFtms.sansMemoire = true;  // en cas d'echec, l'appui suivant ouvrira la liste
    try {
      const connu = (await navigator.bluetooth.getDevices()).find(a => a.id === id);
      if (!connu) return null;
      surEtat(`Reconnexion à ${connu.name || "votre vélo"}…`);
      await Promise.race([connu.gatt.connect(),
                          new Promise((_, non) => setTimeout(() => non(new Error("hors de portée")), 4000))]);
      VeloFtms.sansMemoire = false;
      return connu;
    } catch (e) {
      try { (await navigator.bluetooth.getDevices()).find(a => a.id === id)?.gatt.disconnect(); } catch (err) { /* rien a annuler */ }
      return null;
    }
  }

  async connecter(surMesure, surPerte, surEtat) {
    if (!navigator.bluetooth)
      throw new Error("ce navigateur ne gère pas le Bluetooth : utilisez Chrome sur Android, en HTTPS");
    this._appareil = await this._dernierVelo(surEtat);
    if (!this._appareil) {
      try {
        this._appareil = await navigator.bluetooth.requestDevice({
          filters: [{services: [FTMS]}, {namePrefix: "Domyos"}, {namePrefix: "DOMYOS"}],
          optionalServices: [FTMS, DOMYOS],
        });
      } catch (e) {
        // apres une reconnexion manquee, Chrome peut refuser d'ouvrir la liste sans nouvel appui
        if (e.name === "SecurityError") throw new Error("vélo mémorisé introuvable : touchez de nouveau « Connecter » pour le choisir");
        throw e;
      }
    }
    try { localStorage.setItem("dernierVelo", this._appareil.id); } catch (e) { /* memoire indisponible */ }
    VeloFtms.sansMemoire = false;
    this.nom = this._appareil.name || "Home trainer";
    this._voulu = true;
    this._appareil.addEventListener("gattserverdisconnected", () => {
      this._domyos?.arreter();
      if (this._voulu) surPerte();
    });
    const serveur = await this._appareil.gatt.connect();
    let service;
    try {
      service = await serveur.getPrimaryService(FTMS);
    } catch (e) {  // pas de service FTMS : ancien protocole Domyos
      this._domyos = new ProtocoleDomyos();
      this.resMin = 1;
      this.resMax = 15;
      this.note = " (protocole Domyos, puissance estimée)";
      this.vitesseCalculee = true;
      try {
        return await this._domyos.demarrer(serveur, surMesure, surEtat);
      } catch (err) {
        this._voulu = false;
        this._domyos.arreter();
        this._appareil.gatt.disconnect();
        throw new Error(`protocole Domyos : ${err.message}`);
      }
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
    this._domyos?.arreter();
    if (this._appareil && this._appareil.gatt.connected) this._appareil.gatt.disconnect();
  }

  afficher(valeurs) { if (this._domyos) this._domyos.affiche = valeurs; }  // ce que la console doit montrer

  diagnostic() {
    return `Appareil : ${this.nom}\n` +
      (this._domyos ? this._domyos.diagnostic() : "Protocole standard FTMS — rien à signaler ici.");
  }

  async reglerResistance(niveau) {
    if (this._domyos) return this._domyos.reglerResistance(niveau);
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
