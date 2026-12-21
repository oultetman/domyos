// Domyos Trainer (version web pour telephone) : seance, trajets, programmes, historique.
"use strict";

const $ = s => document.querySelector(s);
const COULEURS = {puissance: "#f5a524", cadence: "#4cc2ff", fc: "#ff5c7a", resistance: "#7f8a99"};
const VISIBLE_DEVANT = 300;  // en seance, la carte ne devoile que les 300 m a venir
const ECART_MIN = 0.75;      // on ne change la resistance que si la cible s'eloigne d'au moins 0,75 niveau
const DUREE_MIN = 10;        // en dessous, la seance n'est pas enregistree
const FONDS = {
  plan: ["https://tile.openstreetmap.org/{z}/{x}/{y}.png", "© OpenStreetMap"],
  satellite: ["https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}", "© Esri"],
};
const PROGRAMMES_DEFAUT = [
  {nom: "Échauffement doux 15 min", etapes: [[300, 2], [300, 4], [300, 3]]},
  {nom: "Fractionné 30/30 (20 min)", etapes: [[300, 3], ...Array(10).fill([[30, 10], [30, 3]]).flat(), [300, 2]]},
  {nom: "Pyramide 35 min", etapes: [[300, 3], [240, 5], [240, 7], [240, 9], [240, 11], [240, 9], [240, 7], [60, 5], [300, 2]]},
  {nom: "Endurance 45 min", etapes: [[300, 3], [2100, 6], [300, 3]]},
];

const hms = s => {
  s = Math.floor(s);
  const mm = String(Math.floor(s % 3600 / 60)).padStart(2, "0"), ss = String(s % 60).padStart(2, "0");
  return s >= 3600 ? `${Math.floor(s / 3600)}:${mm}:${ss}` : `${mm}:${ss}`;
};
const stock = {
  lire(cle, defaut) { try { return JSON.parse(localStorage.getItem("domyos." + cle)) ?? defaut; } catch (e) { return defaut; } },
  ecrire(cle, valeur) { localStorage.setItem("domyos." + cle, JSON.stringify(valeur)); },
};
const message = texte => { $("#message").textContent = texte; };

// ------------------------------------------------------------------- etat
let appareil = null;      // Simulateur ou VeloFtms connecte
let etat = {};            // dernieres valeurs recues
let seance = null;        // {debut, duree, distance, calories, points, programme, trajet}
let enPause = false;
let resVoulue = 1;
let programmes = stock.lire("programmes", PROGRAMMES_DEFAUT);
let trajets = {};         // nom -> Trajet, enregistres sur ce telephone
for (const [nom, pts] of Object.entries(stock.lire("trajets", {}))) trajets[nom] = new Trajet(nom, pts);
let trajet = null;        // trajet affiche dans l'onglet Trajet
let verrou = null;        // empeche l'ecran de s'eteindre pendant la seance

// ------------------------------------------------------------- historique
const base = new Promise((ok, ko) => {
  const r = indexedDB.open("domyos", 1);
  r.onupgradeneeded = () => r.result.createObjectStore("seances", {keyPath: "id", autoIncrement: true});
  r.onsuccess = () => ok(r.result);
  r.onerror = () => ko(r.error);
});
async function bd(mode, action) {
  const db = await base;
  return new Promise((ok, ko) => {
    const tx = db.transaction("seances", mode), q = action(tx.objectStore("seances"));
    tx.oncomplete = () => ok(q.result);
    tx.onerror = () => ko(tx.error);
  });
}

// -------------------------------------------------------------- connexion
$("#b-connexion").onclick = async () => {
  if (appareil) {
    if (seance && !confirm("Terminer et enregistrer la séance en cours ?")) return;
    if (seance) await terminer();
    appareil.deconnecter();
    return deconnecte("Non connecté");
  }
  const nouveau = $("#choix-appareil").value === "simulateur" ? new Simulateur() : new VeloFtms();
  $("#b-connexion").disabled = true;
  message("Connexion…");
  try {
    await nouveau.connecter(recuMesure, () => deconnecte("Connexion perdue — reconnectez l'appareil pour reprendre", true), message);
    appareil = nouveau;
    $("#b-connexion").textContent = "Déconnecter";
    message(`Connecté à ${appareil.nom}` + (appareil.note || "") + (appareil.regle ? "" : " (résistance manuelle)"));
    $("#curseur").min = appareil.resMin;
    $("#curseur").max = appareil.resMax;
    resVoulue = appareil.resMin;
    $("#curseur").value = resVoulue;
  } catch (e) {
    message(e.name === "NotFoundError" ? "Aucun appareil choisi" : `Connexion impossible : ${e.message}`);
  }
  $("#b-connexion").disabled = false;
  majCommandes();
};

function deconnecte(texte, perte = false) {
  appareil = null;
  if (perte && seance) { enPause = true; $("#b-pause").textContent = "Reprendre"; } else etat = {};
  $("#b-connexion").textContent = "Connecter";
  message(texte);
  majCommandes();
  majTuiles();
}

function recuMesure(m) {
  if (appareil?.vitesseCalculee && m.puissance != null) {
    // la vitesse de la console monte avec la resistance : on la recalcule d'apres la puissance et la pente
    m = {...m, vitesse: m.cadence > 0 ? vitesseSurRoute(m.puissance, penteCourante()) : 0};
  }
  surveillerConsole(m.resistance);
  Object.assign(etat, m);
  if (appareil?.afficher) appareil.afficher({vitesse: etat.vitesse, calories: seance ? seance.calories : 0,
                                             secondes: seance ? seance.duree : 0, distance: seance ? seance.distance : 0});
  majTuiles();
}

// ------------------------------------------------------------- resistance
function changerResistance(niveau) {
  if (!appareil) return;
  niveau = Math.max(appareil.resMin, Math.min(appareil.resMax, Math.round(niveau)));
  resVoulue = niveau;
  dernierReglage = Date.now();
  synchro = false;
  $("#curseur").value = niveau;
  if (etat.resistance == null) etat.resistance = niveau;
  appareil.reglerResistance(niveau).catch(e => message(`Résistance : ${e.message}`));
}
$("#b-moins").onclick = () => surTrajet() ? changerRapport(-1) : changerResistance(resVoulue - 1);
$("#b-plus").onclick = () => surTrajet() ? changerRapport(+1) : changerResistance(resVoulue + 1);

// ------------------------------------------------- vitesses virtuelles (sur un trajet)
// Comme un derailleur : un petit rapport allege la resistance (on monte moins vite), un grand la durcit.
// Route : 7 vitesses. VTT : 12 vitesses, dont cinq petits rapports de plus pour les fortes pentes.
// La vitesse « neutre » donne la resistance du trajet telle quelle ; chaque cran la change d'environ 15 %.
const VELOS = {route: {rapports: 7, neutre: 4}, vtt: {rapports: 12, neutre: 9}};
const PAS_RAPPORT = 1.15;
let RAPPORTS = 7, RAPPORT_NEUTRE = 4;
function choisirVelo() {
  ({rapports: RAPPORTS, neutre: RAPPORT_NEUTRE} = VELOS[$("#type-velo").value] || VELOS.route);
}
let rapport = RAPPORT_NEUTRE, dernierReglage = 0, synchro = false;
const surTrajet = () => !!seance?.trajet;

function resistancePourPente(pente) {  // resistance cible, avant arrondi et bornes
  const base = +$("#res-plat").value + pente * +$("#res-pct").value;
  return 1 + (Math.max(1, base) - 1) * PAS_RAPPORT ** (rapport - RAPPORT_NEUTRE);
}

function changerRapport(sens) {
  const nouveau = Math.max(1, Math.min(RAPPORTS, rapport + sens));
  if (nouveau === rapport || !surTrajet()) return;
  rapport = nouveau;
  changerResistance(resistancePourPente(penteCourante()));
  majRapport();
}

function majRapport() {
  const actif = surTrajet();
  $("#titre-res").textContent = actif ? "Vitesse" : "Résistance";
  $("#curseur").disabled = actif || !appareil?.regle;
  $("#curseur").hidden = actif;
  $("#tuile-rapport").hidden = !actif;
  const pignons = $("#pignons");  // cassette : un trait par vitesse, de plus en plus haut, celui engage en vert
  pignons.hidden = !actif;
  if (!actif) return;
  $("#t-rapport").textContent = rapport;
  $("#t-rapports").textContent = `sur ${RAPPORTS}`;
  if (pignons.children.length !== RAPPORTS)
    pignons.replaceChildren(...Array.from({length: RAPPORTS}, (_, i) => {
      const trait = document.createElement("span");
      trait.style.height = `${30 + 70 * i / (RAPPORTS - 1)}%`;
      return trait;
    }));
  [...pignons.children].forEach((trait, i) => trait.classList.toggle("engage", i === rapport - 1));
}

// Boutons + / − de la console : le velo change alors lui-meme de resistance, sans que l'appli l'ait demande.
// Sur un trajet, on le prend pour un changement de vitesse.
function surveillerConsole(lue) {
  if (lue == null || !surTrajet() || enPause) return;
  if (lue === resVoulue) { synchro = true; return; }
  if (!synchro || Date.now() - dernierReglage < 1500) return;  // notre propre reglage n'est pas encore applique
  changerRapport(lue > resVoulue ? +1 : -1);
  if (!synchro) return;
  changerResistance(resVoulue);  // deja au premier ou au dernier rapport : on remet la resistance du trajet
}
$("#curseur").onchange = e => changerResistance(+e.target.value);

// ----------------------------------------------------------------- seance
function majActivites() {
  const choix = $("#choix-activite"), avant = choix.value;
  const options = [["libre", "Séance libre"],
    ...programmes.map((p, i) => [`p${i}`, `${p.nom} (${hms(p.etapes.reduce((s, e) => s + e[0], 0))})`]),
    ...trajetsProposes().map((t, i) => [`t${i}`, `Trajet : ${t.nom} (${(t.longueur / 1000).toFixed(1)} km)`])];
  choix.innerHTML = "";
  for (const [valeur, texte] of options) choix.add(new Option(texte, valeur));
  if (options.some(o => o[0] === avant)) choix.value = avant;
}
// trajets offerts dans la liste d'activites : celui affiche sur la carte, puis les enregistres
const trajetsProposes = () =>
  [...(trajet ? [trajet] : []), ...Object.values(trajets).filter(t => !trajet || t.nom !== trajet.nom)];

$("#b-depart").onclick = () => {
  const v = $("#choix-activite").value;
  if (v[0] === "t") {
    const choisi = trajetsProposes()[+v.slice(1)];
    if (choisi !== trajet) afficherTrajet(choisi);
    return demarrer({trajet: choisi});
  }
  demarrer({programme: v[0] === "p" ? programmes[+v.slice(1)] : null});
};
$("#b-rouler").onclick = () => demarrer({trajet});

async function demarrer({programme = null, trajet: t = null}) {
  if (!appareil || seance) return;
  seance = {debut: new Date().toISOString(), duree: 0, distance: 0, calories: 0, points: [], programme, trajet: t};
  enPause = false;
  choisirVelo();
  rapport = RAPPORT_NEUTRE;
  try { verrou = await navigator.wakeLock?.request("screen"); } catch (e) { /* ecran non verrouillable */ }
  allerPage("seance");
  $("#tuiles").classList.toggle("compact", !!t);
  $("#carte-seance").hidden = !t;
  if (t) preparerCarteSeance(t);
  majCommandes();
  dessinerGraphe();
}

$("#b-pause").onclick = () => {
  enPause = !enPause;
  $("#b-pause").textContent = enPause ? "Reprendre" : "Pause";
  signalerActivite();
};
$("#b-stop").onclick = () => terminer();

async function terminer(bravo = "") {
  const s = seance;
  seance = null;
  enPause = false;
  $("#b-pause").textContent = "Pause";
  $("#info-seance").textContent = "";
  $("#tuiles").classList.remove("compact");
  $("#carte-seance").hidden = true;
  verrou?.release().catch(() => {});
  majCommandes();
  majTuiles();
  dessinerProfil();
  if (!s) return;
  if (s.duree < DUREE_MIN) return message("Séance de moins de 10 s : non enregistrée");
  const moyenne = col => {
    const v = s.points.map(p => p[col]).filter(x => x);
    return v.length ? v.reduce((a, b) => a + b, 0) / v.length : null;
  };
  await bd("readwrite", st => st.add({
    debut: s.debut, duree: s.duree, distance: s.distance, calories: s.calories, points: s.points,
    puissance: moyenne(3), cadence: moyenne(2), fc: moyenne(4),
    activite: s.trajet ? `Trajet : ${s.trajet.nom}` : s.programme ? s.programme.nom : "Séance libre",
  }));
  message(`${bravo}Séance enregistrée : ${hms(s.duree)}, ${(s.distance / 1000).toFixed(2)} km, ${s.calories.toFixed(0)} kcal`);
  majHistorique();
}

function etapeDuProgramme(p, t) {  // [numero, resistance, secondes restantes dans l'etape] ou null si termine
  let fin = 0;
  for (let n = 0; n < p.etapes.length; n++) {
    fin += p.etapes[n][0];
    if (t < fin) return [n, p.etapes[n][1], fin - t];
  }
  return null;
}

const penteCourante = () => seance?.trajet && !enPause ? seance.trajet.penteA(seance.distance) : 0;

// Vitesse (km/h) d'un cycliste de 85 kg avec son velo, pour une puissance (W) et une pente (%) donnees.
function vitesseSurRoute(puissance, pente) {
  const roulement = 85 * 9.81 * (pente / 100 + 0.005), air = 0.5 * 1.2 * 0.45;  // N et N/(m/s)^2
  let bas = 0, haut = 20;  // m/s ; 72 km/h au plus
  for (let i = 0; i < 30; i++) {
    const v = (bas + haut) / 2;
    if (roulement * v + air * v ** 3 < puissance) bas = v; else haut = v;
  }
  return bas * 3.6;
}

function tic() {  // horloge de la seance : une fois par seconde
  const s = seance;
  if (!s || enPause || !appareil) return;
  s.duree++;
  const v = etat.vitesse || 0, p = etat.puissance;
  s.distance += v / 3.6;
  s.calories += p ? p / 1000 : 0.0028 * v;  // ~1 kcal par kJ mecanique ; estimation grossiere sans puissance
  s.points.push([s.duree, v, etat.cadence ?? null, p ?? null, etat.fc ?? null, etat.resistance ?? null, s.distance]);
  if (s.programme) {
    const etape = etapeDuProgramme(s.programme, s.duree);
    if (!etape) return terminer("Programme terminé, bravo ! ");
    const total = s.programme.etapes.reduce((a, e) => a + e[0], 0);
    if (etape[1] !== resVoulue) changerResistance(etape[1]);
    $("#info-seance").textContent = `${s.programme.nom} — étape ${etape[0] + 1}/${s.programme.etapes.length}, ` +
      `résistance ${etape[1]}, encore ${hms(etape[2])} (reste ${hms(total - s.duree)})`;
  }
  if (s.trajet) {
    const t = s.trajet;
    if (s.distance >= t.longueur) return terminer("Arrivée, bravo ! ");
    const pente = t.penteA(s.distance);
    const cible = Math.max(appareil.resMin, Math.min(appareil.resMax, resistancePourPente(pente)));
    if (isFinite(cible) && Math.abs(cible - resVoulue) >= ECART_MIN) changerResistance(cible);
    suivreSurCartes(t, s.distance);
    $("#info-seance").textContent = `${t.nom} — km ${(s.distance / 1000).toFixed(2)} / ${(t.longueur / 1000).toFixed(1)}, ` +
      `pente ${pente >= 0 ? "+" : ""}${pente.toFixed(1)} %, vitesse ${rapport}/${RAPPORTS}, altitude ${t.altitudeA(s.distance).toFixed(0)} m`;
    dessinerProfil();
  }
  majTuiles();
  dessinerGraphe();
}
setInterval(tic, 1000);

function signalerActivite() {  // le simulateur ne « pedale » qu'en seance
  if (appareil) appareil.enSeance = !!seance && !enPause;
}

function majCommandes() {
  const connecte = !!appareil, reglable = connecte && appareil.regle;
  signalerActivite();
  $("#b-moins").disabled = $("#b-plus").disabled = $("#curseur").disabled = !reglable;
  $("#b-depart").disabled = !connecte || !!seance;
  $("#b-rouler").disabled = !connecte || !!seance || !trajet;
  $("#b-pause").disabled = $("#b-stop").disabled = !seance;
  $("#choix-activite").disabled = !!seance;
  majRapport();
}

function majTuiles() {
  const fmt = (cle, chiffres = 0) => etat[cle] == null ? "--" : etat[cle].toFixed(chiffres);
  $("#t-vitesse").textContent = fmt("vitesse", 1);
  $("#t-cadence").textContent = fmt("cadence");
  $("#t-puissance").textContent = fmt("puissance");
  $("#t-fc").textContent = fmt("fc");
  $("#t-resistance").textContent = fmt("resistance");
  $("#t-duree").textContent = seance ? hms(seance.duree) : "--";
  $("#t-distance").textContent = seance ? (seance.distance / 1000).toFixed(2) : "--";
  $("#t-calories").textContent = seance ? seance.calories.toFixed(0) : "--";
}

// ------------------------------------------------------------- graphiques
function preparer(canvas) {  // ajuste la resolution du canvas a l'ecran et renvoie [contexte, largeur, hauteur]
  const r = canvas.getBoundingClientRect(), k = window.devicePixelRatio || 1;
  canvas.width = Math.max(1, r.width * k);
  canvas.height = Math.max(1, r.height * k);
  const c = canvas.getContext("2d");
  c.setTransform(k, 0, 0, k, 0, 0);
  c.font = "12px system-ui, sans-serif";
  return [c, r.width, r.height];
}
const assombrir = (couleur, part = 0.45) => "#" + [1, 3, 5].map((i, n) =>
  Math.round(parseInt(couleur.slice(i, i + 2), 16) * part + [0x1f, 0x26, 0x30][n] * (1 - part)).toString(16).padStart(2, "0")).join("");

function tranche(c, t, x, y, bas, debut, fin, couleur, pts) {  // aire sous le profil entre deux distances
  if (fin <= debut) return;
  const partie = [[debut, t.altitudeA(debut)], ...pts.filter(p => p[0] > debut && p[0] < fin), [fin, t.altitudeA(fin)]];
  c.beginPath();
  c.moveTo(x(debut), bas);
  for (const [d, a] of partie) c.lineTo(x(d), y(a));
  c.lineTo(x(fin), bas);
  c.fillStyle = couleur;
  c.fill();
}

// Courbes de la seance. Sur un trajet l'axe horizontal est la distance et le profil est en fond ;
// sinon c'est le temps, avec le programme en fond.
function dessinerGraphe(points = seance?.points, programme = seance?.programme, t = seance?.trajet) {
  const [c, larg, haut] = preparer($("#graphe"));
  c.clearRect(0, 0, larg, haut);
  if (!points || !points.length) {
    c.fillStyle = "#8b98a8";
    c.textAlign = "center";
    return c.fillText("Le graphique de la séance s'affichera ici", larg / 2, haut / 2);
  }
  const g = 8, d = larg - 8, h = 24, b = haut - 8, col = t ? 6 : 0;
  const duree = programme ? programme.etapes.reduce((s, e) => s + e[0], 0) : 0;
  const total = t ? t.longueur : Math.max(duree, points[points.length - 1][0], 60);
  const resMax = Math.max(appareil ? appareil.resMax : 16, ...points.map(p => p[5] || 0));
  const x = v => g + (d - g) * Math.min(v, total) / total;
  if (t) {
    const fait = Math.min(seance ? seance.distance : total, total), pts = t.profil(200);
    const mini = Math.min(...pts.map(p => p[1])), etendue = Math.max(Math.max(...pts.map(p => p[1])) - mini, 20);
    const y = a => b - (b - h) * 0.85 * (a - mini) / etendue - 4;
    tranche(c, t, x, y, b, fait, total, "#2a323f", pts);  // reste a parcourir : gris, sans devoiler la difficulte
    for (const [debut, fin, cat] of t.troncons()) {
      if (debut >= fait) break;
      tranche(c, t, x, y, b, debut, Math.min(fin, fait), assombrir(CATEGORIES[cat][1]), pts);
    }
    c.strokeStyle = "#e8edf3"; c.lineWidth = 2;
    c.beginPath(); c.moveTo(x(fait), h); c.lineTo(x(fait), b); c.stroke();
    c.fillStyle = "#27a85d";
    c.beginPath(); c.arc(x(fait), y(t.altitudeA(fait)), 6, 0, 7); c.fill(); c.stroke();
  } else if (programme) {
    let debut = 0;
    c.fillStyle = "#262e3a";
    for (const [dur, res] of programme.etapes) {
      const y = b - (b - h) * res / resMax;
      c.fillRect(x(debut), y, x(debut + dur) - x(debut), b - y);
      debut += dur;
    }
  }
  const pas = Math.max(1, Math.floor(points.length / Math.max(1, d - g)));
  const series = [["resistance", 5, resMax], ["fc", 4, 200], ["cadence", 2, 140],
                  ["puissance", 3, Math.max(100, Math.max(...points.map(p => p[3] || 0)) * 1.15)]];
  c.textAlign = "left";
  series.forEach(([nom, colonne, maxi], n) => {
    c.strokeStyle = c.fillStyle = COULEURS[nom];
    c.lineWidth = nom === "resistance" ? 1 : 2;
    c.beginPath();
    let premier = true;
    for (let i = 0; i < points.length; i += pas) {
      const p = points[i];
      if (p[colonne] == null) continue;
      const px = x(p[col]), py = b - (b - h) * Math.min(p[colonne], maxi) / maxi;
      premier ? c.moveTo(px, py) : c.lineTo(px, py);
      premier = false;
    }
    c.stroke();
    c.fillText("— " + nom, g + n * Math.min(90, (d - g - 60) / 4), 14);
  });
  c.fillStyle = "#8b98a8";
  c.textAlign = "right";
  c.fillText(t ? `${(total / 1000).toFixed(1)} km` : hms(total), d, 14);
}

function dessinerProfil() {  // profil d'altitude colore par difficulte (onglet Trajet)
  const [c, larg, haut] = preparer($("#profil"));
  c.clearRect(0, 0, larg, haut);
  const t = trajet;
  if (!t) {
    c.fillStyle = "#8b98a8";
    c.textAlign = "center";
    return c.fillText("Le profil d'altitude du trajet s'affichera ici", larg / 2, haut / 2);
  }
  const g = 6, d = larg - 6, h = 20, b = haut - 4, pts = t.profil(Math.max(2, Math.min(400, Math.floor(d - g))));
  const mini = Math.min(...pts.map(p => p[1])), maxi = Math.max(...pts.map(p => p[1])), etendue = Math.max(maxi - mini, 20);
  const x = v => g + (d - g) * v / t.longueur, y = a => b - (b - h) * (a - mini) / etendue;
  for (const [debut, fin, cat] of t.troncons()) tranche(c, t, x, y, b, debut, fin, CATEGORIES[cat][1], pts);
  if (seance && seance.trajet === t) {
    c.strokeStyle = "#e8edf3"; c.lineWidth = 2;
    c.beginPath(); c.moveTo(x(seance.distance), h - 4); c.lineTo(x(seance.distance), b); c.stroke();
  }
  c.fillStyle = "#8b98a8";
  c.textAlign = "left";
  c.fillText(`${mini.toFixed(0)} – ${maxi.toFixed(0)} m · ${(t.longueur / 1000).toFixed(1)} km · D+ ${t.denivele.toFixed(0)} m`, g, 13);
}

// ----------------------------------------------------------------- cartes
let satellite = false;
const cartes = {};  // "trajet" et "seance" : {carte, fond, calque}
function creerCarte(cle, element) {
  const carte = L.map(element, {zoomControl: cle === "trajet"}).setView([46.6, 2.5], 6);
  cartes[cle] = {carte, fond: L.tileLayer(...fondActuel()).addTo(carte), calque: L.layerGroup().addTo(carte)};
  return carte;
}
const fondActuel = () => { const [url, attribution] = FONDS[satellite ? "satellite" : "plan"]; return [url, {attribution, maxZoom: 19}]; };
const icone = L.divIcon({className: "", html: '<div class="moi"></div>', iconSize: [18, 18], iconAnchor: [9, 9]});

const carteTrajet = creerCarte("trajet", "carte");
let etapes = [], marqueurs = [], moi = null;
carteTrajet.on("click", e => {
  if (seance?.trajet) return;
  etapes.push([e.latlng.lat, e.latlng.lng]);
  marqueurs.push(L.marker(e.latlng).addTo(carteTrajet).bindTooltip(etapes.length === 1 ? "Départ" : String(etapes.length), {permanent: true}));
  $("#info-trajet").textContent = etapes.length === 1 ? "Posez au moins un autre point." : `${etapes.length} points posés : touchez « Calculer ».`;
});

function tracer(cle, t, debut = 0, fin = t.longueur) {  // trace coloree par difficulte entre deux distances
  const {calque} = cartes[cle];
  calque.clearLayers();
  for (const [d0, d1, cat] of t.troncons()) {
    const a = Math.max(d0, debut), b = Math.min(d1, fin);
    if (b > a) L.polyline(t.pointsEntre(a, b), {color: CATEGORIES[cat][1], weight: 6}).addTo(calque);
  }
}

function effacerTrajet() {
  marqueurs.forEach(m => m.remove());
  marqueurs = [];
  etapes = [];
  cartes.trajet.calque.clearLayers();
  trajet = null;
  $("#choix-trajet").value = "";
  $("#info-trajet").textContent = "Touchez la carte pour poser le départ, les passages et l'arrivée.";
  dessinerProfil();
  majActivites();
  majCommandes();
}

function afficherTrajet(t) {
  trajet = t;
  tracer("trajet", t);
  carteTrajet.fitBounds(L.latLngBounds(t.points.map(p => [p[0], p[1]])), {padding: [20, 20]});
  $("#info-trajet").textContent = `${t.nom} : ${(t.longueur / 1000).toFixed(1)} km, dénivelé + ${t.denivele.toFixed(0)} m`;
  dessinerProfil();
  majActivites();
  $("#choix-activite").value = "t0";  // preselectionne dans l'onglet Seance
  majCommandes();
}

function preparerCarteSeance(t) {
  if (!cartes.seance) creerCarte("seance", "carte-seance");
  const {carte} = cartes.seance;
  setTimeout(() => {  // la carte vient d'apparaitre : elle doit recalculer sa taille
    carte.invalidateSize();
    carte.setView(t.positionA(0), 16);
    suivreSurCartes(t, 0);
  }, 50);
}

function suivreSurCartes(t, distance) {
  const ici = t.positionA(distance);
  if (cartes.seance) {  // carte de la seance : seulement le chemin parcouru et les prochains metres
    tracer("seance", t, 0, distance + VISIBLE_DEVANT);
    L.marker(ici, {icon: icone, interactive: false}).addTo(cartes.seance.calque);
    cartes.seance.carte.panTo(ici, {animate: true, duration: 0.8});
  }
  moi?.remove();
  moi = L.marker(ici, {icon: icone, interactive: false}).addTo(carteTrajet);
}

$("#b-nouveau").onclick = () => { if (!seance?.trajet) effacerTrajet(); };
$("#b-annuler-point").onclick = () => { if (etapes.length && !seance?.trajet) { etapes.pop(); marqueurs.pop().remove(); } };
$("#b-calculer").onclick = async () => {
  if (seance?.trajet) return;
  if (etapes.length < 2) return void ($("#info-trajet").textContent = "Posez au moins deux points sur la carte (départ et arrivée).");
  $("#b-calculer").disabled = true;
  $("#info-trajet").textContent = "Calcul de l'itinéraire vélo…";
  try {
    afficherTrajet(await calculerItineraire(etapes));
  } catch (e) {
    $("#info-trajet").textContent = `Itinéraire impossible : ${e.message}`;
  }
  $("#b-calculer").disabled = false;
};
$("#b-gpx").onclick = () => $("#fichier-gpx").click();
$("#b-exporter-gpx").onclick = async () => {
  if (!trajet) return message("Affichez d'abord un trajet (itinéraire calculé ou trajet enregistré)");
  const fichier = new File([ecrireGpx(trajet)], nomDeFichier(trajet.nom) + ".gpx", {type: "application/gpx+xml"});
  if (navigator.canShare?.({files: [fichier]})) {  // telephone : menu de partage (e-mail, Drive…)
    try { return await navigator.share({files: [fichier], title: trajet.nom}); }
    catch (e) { if (e.name === "AbortError") return; }  // partage annule ; autre erreur : on telecharge
  }
  const lien = document.createElement("a");
  lien.href = URL.createObjectURL(fichier);
  lien.download = fichier.name;
  lien.click();
  setTimeout(() => URL.revokeObjectURL(lien.href), 5000);
  message(`Trajet exporté : ${fichier.name}`);
};
$("#fichier-gpx").onchange = async e => {
  const f = e.target.files[0];
  e.target.value = "";
  if (!f || seance?.trajet) return;
  try {
    const t = lireGpx(await f.text(), f.name.replace(/\.gpx$/i, ""));
    effacerTrajet();
    afficherTrajet(t);
    if (!t.points.some(p => p[2])) alert("Ce fichier ne contient pas d'altitudes : la résistance restera constante.");
  } catch (err) {
    alert(`Fichier illisible : ${err.message}`);
  }
};
$("#b-satellite").onclick = () => {
  satellite = !satellite;
  $("#b-satellite").textContent = satellite ? "Plan" : "Satellite";
  for (const c of Object.values(cartes)) { c.fond.remove(); c.fond = L.tileLayer(...fondActuel()).addTo(c.carte); c.fond.bringToBack(); }
};
$("#b-aller").onclick = async () => {
  const lieu = $("#adresse").value.trim();
  if (!lieu) return;
  try {
    const r = await (await fetch(`https://nominatim.openstreetmap.org/search?format=json&limit=1&q=${encodeURIComponent(lieu)}`)).json();
    if (!r.length) throw new Error();
    carteTrajet.setView([+r[0].lat, +r[0].lon], 13);
  } catch (e) {
    $("#info-trajet").textContent = `Lieu introuvable : ${lieu}`;
  }
};
$("#adresse").onkeydown = e => { if (e.key === "Enter") $("#b-aller").click(); };

function majListeTrajets() {
  const choix = $("#choix-trajet");
  choix.innerHTML = "";
  choix.add(new Option("Mes trajets…", ""));
  for (const nom of Object.keys(trajets).sort()) choix.add(new Option(nom, nom));
  choix.value = trajet && trajets[trajet.nom] ? trajet.nom : "";
}
const sauverTrajets = () => stock.ecrire("trajets", Object.fromEntries(Object.entries(trajets).map(([nom, t]) =>
  [nom, t.points.map(p => [+p[0].toFixed(6), +p[1].toFixed(6), +(p[2] || 0).toFixed(1)])])));
$("#choix-trajet").onchange = e => {
  if (!e.target.value || seance?.trajet) return;
  const t = trajets[e.target.value];
  effacerTrajet();
  afficherTrajet(t);
  majListeTrajets();
};
$("#b-enregistrer-trajet").onclick = () => {
  if (!trajet) return void ($("#info-trajet").textContent = "Calculez d'abord un itinéraire.");
  const nom = prompt("Nom du trajet", trajet.nom)?.trim();
  if (!nom) return;
  trajet = trajets[nom] = new Trajet(nom, trajet.points);
  try { sauverTrajets(); } catch (e) { return alert("Mémoire du navigateur pleine : supprimez d'anciens trajets."); }
  majListeTrajets();
  majActivites();
  $("#info-trajet").textContent = `Trajet « ${nom} » enregistré.`;
};
$("#b-supprimer-trajet").onclick = () => {
  const nom = $("#choix-trajet").value;
  if (!nom || !confirm(`Supprimer le trajet « ${nom} » ?`)) return;
  delete trajets[nom];
  sauverTrajets();
  effacerTrajet();
  majListeTrajets();
};
for (const id of ["res-plat", "res-pct", "type-velo"]) {
  $("#" + id).value = stock.lire(id, $("#" + id).value);
  $("#" + id).onchange = e => stock.ecrire(id, e.target.value);
}

// ------------------------------------------------------------- programmes
function majListeProgrammes(choisi = -1) {
  const choix = $("#choix-programme");
  choix.innerHTML = "";
  programmes.forEach((p, i) => choix.add(new Option(p.nom, i)));
  if (choisi >= 0) choix.value = choisi;
  montrerProgramme();
  majActivites();
}
function montrerProgramme() {
  const p = programmes[+$("#choix-programme").value];
  if (!p) return;
  $("#nom-prog").value = p.nom;
  $("#texte-prog").value = p.etapes.map(e => `${+(e[0] / 60).toFixed(3)} ${e[1]}`).join("\n");
  $("#resume-prog").textContent = `${p.etapes.length} étapes, ${hms(p.etapes.reduce((s, e) => s + e[0], 0))}`;
}
function lireEtapes() {  // « x N » repete la ligne et la suivante N fois
  const lignes = $("#texte-prog").value.replace(/,/g, ".").split("\n").map(l => l.trim().split(/\s+/)).filter(l => l[0]);
  const une = l => [Math.round(parseFloat(l[0]) * 60), Math.round(parseFloat(l[1]))], etapes = [];
  for (let i = 0; i < lignes.length; i++) {
    const l = lignes[i];
    if (l[2] && l[2].toLowerCase().startsWith("x")) {
      const fois = parseInt(l[2].slice(1) || l[3]), bloc = [une(l)];
      if (i + 1 < lignes.length) bloc.push(une(lignes[++i]));
      for (let k = 0; k < fois; k++) etapes.push(...bloc);
    } else etapes.push(une(l));
  }
  if (!etapes.length || etapes.some(e => !(e[0] > 0) || !(e[1] >= 0))) throw new Error();
  return etapes;
}
$("#choix-programme").onchange = montrerProgramme;
$("#b-nouveau-prog").onclick = () => {
  $("#nom-prog").value = "Mon programme";
  $("#texte-prog").value = "5 3\n1 8 x5\n1 3\n5 2";
  $("#resume-prog").textContent = "";
};
$("#b-enregistrer-prog").onclick = () => {
  const nom = $("#nom-prog").value.trim();
  let etapes;
  try { etapes = lireEtapes(); } catch (e) { return alert("Format invalide : chaque ligne doit être « minutes résistance »."); }
  if (!nom) return alert("Donnez un nom au programme.");
  let i = programmes.findIndex(p => p.nom === nom);
  if (i < 0) i = programmes.push({nom, etapes}) - 1; else programmes[i] = {nom, etapes};
  stock.ecrire("programmes", programmes);
  majListeProgrammes(i);
};
$("#b-supprimer-prog").onclick = () => {
  const i = +$("#choix-programme").value;
  if (!programmes[i] || !confirm(`Supprimer « ${programmes[i].nom} » ?`)) return;
  programmes.splice(i, 1);
  stock.ecrire("programmes", programmes);
  majListeProgrammes();
};

// ------------------------------------------------------------- historique
async function majHistorique() {
  const seances = (await bd("readonly", st => st.getAll())).reverse(), liste = $("#liste-seances");
  $("#cumul").textContent = `${seances.length} séances · ${hms(seances.reduce((s, x) => s + x.duree, 0))} · ` +
    `${(seances.reduce((s, x) => s + x.distance, 0) / 1000).toFixed(1)} km · ${seances.reduce((s, x) => s + x.calories, 0).toFixed(0)} kcal`;
  liste.innerHTML = "";
  for (const s of seances) {
    const bloc = document.createElement("div"), date = new Date(s.debut);
    bloc.className = "seance";
    const titre = document.createElement("h3"), detail = document.createElement("p"), boutons = document.createElement("div");
    titre.textContent = `${date.toLocaleDateString("fr-FR")} ${date.toLocaleTimeString("fr-FR", {hour: "2-digit", minute: "2-digit"})} — ${s.activite}`;
    detail.textContent = [hms(s.duree), `${(s.distance / 1000).toFixed(2)} km`, `${s.calories.toFixed(0)} kcal`,
      s.puissance ? `${s.puissance.toFixed(0)} W` : null, s.cadence ? `${s.cadence.toFixed(0)} tr/min` : null,
      s.fc ? `${s.fc.toFixed(0)} bpm` : null].filter(Boolean).join(" · ");
    boutons.className = "ligne";
    const bouton = (texte, action) => { const b = document.createElement("button"); b.textContent = texte; b.onclick = action; boutons.append(b); };
    bouton("Graphique", () => {
      if (seance) return alert("Terminez la séance en cours pour afficher une ancienne séance.");
      allerPage("seance");
      dessinerGraphe(s.points, null, null);
    });
    bouton("Exporter TCX", () => exporterTcx(s));
    bouton("Supprimer", async () => {
      if (!confirm("Supprimer définitivement cette séance ?")) return;
      await bd("readwrite", st => st.delete(s.id));
      majHistorique();
    });
    bloc.append(titre, detail, boutons);
    liste.append(bloc);
  }
}

function exporterTcx(s) {  // format TCX, importable dans Strava ou Garmin Connect
  const depart = new Date(s.debut), iso = d => d.toISOString().replace(/\.\d+Z$/, "Z");
  const pts = s.points.map(([t, v, cad, p, fc, , dist]) =>
    `<Trackpoint><Time>${iso(new Date(depart.getTime() + t * 1000))}</Time><DistanceMeters>${dist.toFixed(1)}</DistanceMeters>` +
    (fc ? `<HeartRateBpm><Value>${Math.round(fc)}</Value></HeartRateBpm>` : "") +
    (cad != null ? `<Cadence>${Math.round(cad)}</Cadence>` : "") +
    `<Extensions><ns3:TPX><ns3:Speed>${((v || 0) / 3.6).toFixed(2)}</ns3:Speed>` +
    (p != null ? `<ns3:Watts>${Math.round(p)}</ns3:Watts>` : "") + `</ns3:TPX></Extensions></Trackpoint>`).join("\n");
  const xml = `<?xml version="1.0" encoding="UTF-8"?>
<TrainingCenterDatabase xmlns="http://www.garmin.com/xmlschemas/TrainingCenterDatabase/v2" xmlns:ns3="http://www.garmin.com/xmlschemas/ActivityExtension/v2">
<Activities><Activity Sport="Biking"><Id>${iso(depart)}</Id><Lap StartTime="${iso(depart)}">
<TotalTimeSeconds>${s.duree}</TotalTimeSeconds><DistanceMeters>${s.distance.toFixed(1)}</DistanceMeters>
<Calories>${Math.round(s.calories)}</Calories><Intensity>Active</Intensity><TriggerMethod>Manual</TriggerMethod>
<Track>
${pts}
</Track></Lap></Activity></Activities></TrainingCenterDatabase>`;
  const lien = document.createElement("a");
  lien.href = URL.createObjectURL(new Blob([xml], {type: "application/vnd.garmin.tcx+xml"}));
  lien.download = `seance_${s.debut.slice(0, 16).replace(/[:T]/g, "-")}.tcx`;
  lien.click();
  setTimeout(() => URL.revokeObjectURL(lien.href), 5000);
}

// ------------------------------------------------------------- diagnostic
setInterval(() => {
  if ($("#diagnostic").open && appareil?.diagnostic) $("#texte-diag").textContent = appareil.diagnostic();
}, 1000);
$("#b-copier-diag").onclick = async () => {
  try { await navigator.clipboard.writeText($("#texte-diag").textContent); message("Diagnostic copié"); }
  catch (e) { message("Copie impossible : sélectionnez le texte à la main"); }
};

// ------------------------------------------------------------- navigation
function allerPage(nom) {
  document.querySelectorAll(".page").forEach(p => p.classList.toggle("active", p.id === "page-" + nom));
  document.querySelectorAll("nav button").forEach(b => b.classList.toggle("active", b.dataset.page === nom));
  if (nom === "trajet") { carteTrajet.invalidateSize(); dessinerProfil(); }
  if (nom === "seance") { cartes.seance?.carte.invalidateSize(); dessinerGraphe(); }
  if (nom === "historique") majHistorique();
}
document.querySelectorAll("nav button").forEach(b => { b.onclick = () => allerPage(b.dataset.page); });
window.addEventListener("resize", () => { dessinerGraphe(); dessinerProfil(); });
document.addEventListener("visibilitychange", async () => {  // le verrou d'ecran saute quand on quitte l'onglet
  if (document.visibilityState === "visible" && seance) try { verrou = await navigator.wakeLock?.request("screen"); } catch (e) { /* tant pis */ }
});
window.addEventListener("beforeunload", e => { if (seance) e.preventDefault(); });

if (!navigator.bluetooth) {
  $("#choix-appareil").value = "simulateur";
  message("Bluetooth indisponible dans ce navigateur : simulateur seulement");
}
majListeProgrammes();
majListeTrajets();
majCommandes();
dessinerGraphe();
