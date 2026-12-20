// Trajets : distances, altitude lissee, pente, troncons de difficulte, itineraire BRouter, GPX.
"use strict";

const FENETRE_PENTE = 60, PENTE_MAX = 20, PAS_TRONCON = 100;
// difficulte selon la pente : [pente maximale en %, couleur, libelle]
const CATEGORIES = [[-2, "#3d8bfd", "descente"], [2, "#2fb344", "plat"], [5, "#e6c029", "2–5 %"],
                    [8, "#f08c2e", "5–8 %"], [12, "#e03131", "8–12 %"], [Infinity, "#9c36b5", "> 12 %"]];
const categorie = pente => CATEGORIES.findIndex(c => pente < c[0]);

function metres(a, b) {  // haversine entre deux points [lat, lon]
  const r = Math.PI / 180, dla = (b[0] - a[0]) * r, dlo = (b[1] - a[1]) * r;
  const h = Math.sin(dla / 2) ** 2 + Math.cos(a[0] * r) * Math.cos(b[0] * r) * Math.sin(dlo / 2) ** 2;
  return 12742000 * Math.asin(Math.sqrt(h));
}

class Trajet {
  constructor(nom, points) {  // points : [[lat, lon, altitude], ...]
    this.nom = nom;
    this.points = points;
    this.cumul = [0];
    for (let i = 1; i < points.length; i++) this.cumul.push(this.cumul[i - 1] + metres(points[i - 1], points[i]));
    // lissage : les altitudes SRTM font des marches d'escalier
    this.alt = points.map((_, i) => {
      const part = points.slice(Math.max(0, i - 2), i + 3);
      return part.reduce((s, p) => s + (p[2] || 0), 0) / part.length;
    });
    this.longueur = this.cumul[this.cumul.length - 1];
    this.denivele = this.alt.reduce((s, a, i) => i ? s + Math.max(0, a - this.alt[i - 1]) : 0, 0);
    this._troncons = null;
  }

  _interpoler(d) {
    d = Math.min(Math.max(d, 0), this.longueur);
    let bas = 0, haut = this.cumul.length - 1;  // dernier indice dont le cumul est <= d
    while (bas < haut) {
      const m = (bas + haut + 1) >> 1;
      if (this.cumul[m] <= d) bas = m; else haut = m - 1;
    }
    const i = Math.min(bas, this.points.length - 2), seg = this.cumul[i + 1] - this.cumul[i];
    return [i, seg ? (d - this.cumul[i]) / seg : 0];
  }

  positionA(d) {
    const [i, f] = this._interpoler(d), a = this.points[i], b = this.points[i + 1];
    return [a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f];
  }

  altitudeA(d) {
    const [i, f] = this._interpoler(d);
    return this.alt[i] + (this.alt[i + 1] - this.alt[i]) * f;
  }

  penteA(d) {  // en %, positive en montee
    const debut = Math.max(0, d - FENETRE_PENTE), fin = Math.min(this.longueur, d + FENETRE_PENTE);
    if (fin - debut < 1) return 0;
    const pente = 100 * (this.altitudeA(fin) - this.altitudeA(debut)) / (fin - debut);
    return Math.max(-PENTE_MAX, Math.min(PENTE_MAX, pente));
  }

  troncons() {  // [[debut, fin, categorie], ...] de difficulte homogene
    if (this._troncons) return this._troncons;
    const r = [];
    let debut = 0;
    while (debut < this.longueur) {
      let fin = Math.min(this.longueur, debut + PAS_TRONCON);
      if (this.longueur - fin < PAS_TRONCON / 2) fin = this.longueur;
      const cat = categorie(100 * (this.altitudeA(fin) - this.altitudeA(debut)) / Math.max(fin - debut, 1));
      if (r.length && r[r.length - 1][2] === cat) r[r.length - 1][1] = fin; else r.push([debut, fin, cat]);
      debut = fin;
    }
    return (this._troncons = r);
  }

  pointsEntre(d0, d1) {  // [[lat, lon], ...] de la trace entre deux distances
    const milieu = [];
    for (let i = 0; i < this.points.length; i++)
      if (this.cumul[i] > d0 && this.cumul[i] < d1) milieu.push([this.points[i][0], this.points[i][1]]);
    return [this.positionA(d0), ...milieu, this.positionA(d1)];
  }

  profil(n, debut = 0, fin = this.longueur) {  // n points [distance, altitude] regulierement espaces
    return Array.from({length: n}, (_, k) => {
      const d = debut + (fin - debut) * k / (n - 1);
      return [d, this.altitudeA(d)];
    });
  }
}

async function calculerItineraire(etapes) {  // etapes : [[lat, lon], ...] -> Trajet (velo, avec altitudes)
  const lonlats = etapes.map(e => `${e[1].toFixed(6)},${e[0].toFixed(6)}`).join("|");
  const url = `https://brouter.de/brouter?lonlats=${encodeURIComponent(lonlats)}&profile=trekking&alternativeidx=0&format=geojson`;
  for (let essai = 0; ; essai++) {  // le serveur public refuse parfois une demande quand il est charge
    const rep = await fetch(url);
    if (rep.ok) {
      const coords = (await rep.json()).features[0].geometry.coordinates;
      if (coords.length < 2) throw new Error("itinéraire vide");
      return new Trajet("Itinéraire", coords.map(c => [c[1], c[0], c[2] || 0]));
    }
    const detail = (await rep.text()).trim().slice(0, 200);
    if (essai === 2 || !detail.includes("watchdog")) throw new Error(detail || `erreur ${rep.status} du service d'itinéraire`);
    await new Promise(r => setTimeout(r, 2000));
  }
}

function lireGpx(texte, nom) {
  const doc = new DOMParser().parseFromString(texte, "application/xml");
  let noeuds = [...doc.getElementsByTagNameNS("*", "trkpt")];
  if (!noeuds.length) noeuds = [...doc.getElementsByTagNameNS("*", "rtept")];
  const points = noeuds.map(n => {
    const ele = n.getElementsByTagNameNS("*", "ele")[0];
    return [parseFloat(n.getAttribute("lat")), parseFloat(n.getAttribute("lon")), ele ? parseFloat(ele.textContent) || 0 : 0];
  }).filter(p => isFinite(p[0]) && isFinite(p[1]));
  if (points.length < 2) throw new Error("aucune trace dans ce fichier GPX");
  // le nom inscrit dans le fichier (celui du trajet exporte) passe avant le nom du fichier
  const titre = [...doc.getElementsByTagNameNS("*", "name")].find(n => /^(trk|rte)$/.test(n.parentNode.localName));
  return new Trajet(titre?.textContent.trim() || nom, points);
}

function ecrireGpx(trajet) {  // texte GPX 1.1 du trajet, lisible par les deux applis et les autres applis de velo
  const xml = t => String(t).replace(/[<>&"]/g, c => ({"<": "&lt;", ">": "&gt;", "&": "&amp;", '"': "&quot;"})[c]);
  const pts = trajet.points.map(p =>
    `<trkpt lat="${p[0].toFixed(6)}" lon="${p[1].toFixed(6)}"><ele>${(p[2] || 0).toFixed(1)}</ele></trkpt>`).join("\n");
  return `<?xml version="1.0" encoding="UTF-8"?>
<gpx version="1.1" creator="Domyos Trainer" xmlns="http://www.topografix.com/GPX/1/1">
<trk><name>${xml(trajet.nom)}</name><trkseg>
${pts}
</trkseg></trk>
</gpx>
`;
}

const nomDeFichier = nom => (nom.normalize("NFD").replace(/[\u0300-\u036f]/g, "").replace(/[^A-Za-z0-9]+/g, "_")
  .replace(/^_|_$/g, "") || "trajet");
