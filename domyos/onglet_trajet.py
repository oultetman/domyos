"""Onglet « Trajet » : carte OpenStreetMap, itineraire, profil et resistance selon la pente.

Classe a melanger dans Application (elle utilise self.file, self.seance, self.appareil...).
"""
from __future__ import annotations

import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from tkintermapview import TkinterMapView

from . import seance as S
from . import trajet as T

CARTE, TEXTE, DISCRET = "#1f2630", "#e8edf3", "#8b98a8"
VISIBLE_DEVANT = 300.0  # en seance, la carte ne devoile que les 300 m a venir
ECART_MIN = 0.75  # on ne change la resistance que si la cible s'eloigne d'au moins 0,75 niveau


class OngletTrajet:
    def _onglet_trajet(self, onglets: ttk.Notebook) -> None:
        page = ttk.Frame(onglets, padding=10)
        onglets.add(page, text="Trajet")
        self.trajets = T.charger_trajets()
        self.trajet: T.Trajet | None = None
        self.etapes_carte: list[tuple[float, float]] = []
        self.marqueurs: list = []
        self.traces: list = []  # un trait par troncon de difficulte
        self.moi = None  # marqueur de position pendant la seance
        self.moi_seance = None  # idem sur la carte de l'onglet Seance
        self.traces_seance: list = []  # troncons deja devoiles sur la carte de l'onglet Seance
        self.partiel_seance = None  # troncon en cours de decouverte

        haut = ttk.Frame(page)
        haut.pack(fill="x")
        self.adresse = ttk.Entry(haut, width=26)
        self.adresse.pack(side="left")
        self.adresse.bind("<Return>", lambda _e: self._chercher_adresse())
        ttk.Button(haut, text="Aller à ce lieu", command=self._chercher_adresse).pack(side="left", padx=(4, 14))
        self.b_calcul = ttk.Button(haut, text="Calculer l'itinéraire", style="Go.TButton", command=self._calculer)
        self.b_calcul.pack(side="left")
        ttk.Button(haut, text="Annuler le point", command=self._annuler_point).pack(side="left", padx=4)
        ttk.Button(haut, text="Effacer", command=self._effacer_trajet).pack(side="left")
        ttk.Button(haut, text="Importer un GPX…", command=self._importer_gpx).pack(side="left", padx=4)

        ligne2 = ttk.Frame(page)
        ligne2.pack(fill="x", pady=6)
        ttk.Label(ligne2, text="Mes trajets").pack(side="left")
        self.choix_trajet = ttk.Combobox(ligne2, state="readonly", width=28, values=sorted(self.trajets))
        self.choix_trajet.pack(side="left", padx=6)
        self.choix_trajet.bind("<<ComboboxSelected>>", lambda _e: self._ouvrir_trajet())
        self.nom_trajet = ttk.Entry(ligne2, width=22)
        self.nom_trajet.pack(side="left")
        ttk.Button(ligne2, text="Enregistrer", command=self._enregistrer_trajet).pack(side="left", padx=4)
        ttk.Button(ligne2, text="Supprimer", command=self._supprimer_trajet).pack(side="left")
        self.info_trajet = tk.StringVar(value="Cliquez sur la carte pour poser le départ, les passages et l'arrivée.")
        ttk.Label(ligne2, textvariable=self.info_trajet, style="Discret.TLabel").pack(side="left", padx=12)

        bas = ttk.Frame(page)
        bas.pack(side="bottom", fill="x", pady=(6, 0))
        ttk.Label(bas, text="Résistance à plat").pack(side="left")
        self.res_plat = tk.IntVar(value=4)
        ttk.Spinbox(bas, from_=1, to=32, width=4, textvariable=self.res_plat).pack(side="left", padx=(4, 12))
        ttk.Label(bas, text="Niveaux par % de pente").pack(side="left")
        self.res_par_pct = tk.DoubleVar(value=1.0)
        ttk.Spinbox(bas, from_=0.1, to=5, increment=0.1, width=4, format="%.1f",
                    textvariable=self.res_par_pct).pack(side="left", padx=(4, 16))
        self.b_depart_t = ttk.Button(bas, text="Rouler ce trajet", style="Go.TButton", command=self._demarrer_trajet)
        self.b_depart_t.pack(side="left")
        self.b_pause_t = ttk.Button(bas, text="Pause", command=self._pause)
        self.b_pause_t.pack(side="left", padx=6)
        self.b_stop_t = ttk.Button(bas, text="Terminer", command=self._terminer)
        self.b_stop_t.pack(side="left")
        self.direct_trajet = tk.StringVar()
        ttk.Label(page, textvariable=self.direct_trajet, font=("Segoe UI Semibold", 12)).pack(side="bottom", anchor="w", pady=(6, 0))

        self.profil = tk.Canvas(page, bg=CARTE, highlightthickness=0, height=110)
        self.profil.pack(side="bottom", fill="x", pady=(6, 0))
        self.profil.bind("<Configure>", lambda _e: self._dessiner_profil())

        self.carte = TkinterMapView(page, corner_radius=0)
        self.carte.pack(fill="both", expand=True)
        self.carte.set_position(46.6, 2.5)  # France entiere
        self.carte.set_zoom(6)
        self.carte.add_left_click_map_command(self._clic_carte)
        self._maj_commandes()

    # ------------------------------------------------------------ edition
    def _trajet_en_cours(self) -> bool:
        return self.seance is not None and self.seance.trajet is not None

    def _chercher_adresse(self) -> None:
        lieu = self.adresse.get().strip()
        if not lieu:
            return
        try:
            trouve = self.carte.set_address(lieu)
        except Exception:
            trouve = None
        if trouve is None or trouve is False:
            self.info_trajet.set(f"Lieu introuvable : {lieu}")
        else:
            self.carte.set_zoom(13)

    def _clic_carte(self, coords: tuple[float, float]) -> None:
        if self._trajet_en_cours():
            return
        # les boutons + / - de la carte declenchent aussi ce rappel : on ignore leur zone (coin haut gauche)
        toile = self.carte.canvas
        x, y = toile.winfo_pointerx() - toile.winfo_rootx(), toile.winfo_pointery() - toile.winfo_rooty()
        if x < 60 and y < 100:
            return
        self.etapes_carte.append(coords)
        n = len(self.etapes_carte)
        self.marqueurs.append(self.carte.set_marker(coords[0], coords[1], text="Départ" if n == 1 else str(n)))
        self.info_trajet.set("Posez au moins un autre point." if n == 1 else
                             f"{n} points posés : cliquez sur « Calculer l'itinéraire ».")

    def _annuler_point(self) -> None:
        if self.etapes_carte and not self._trajet_en_cours():
            self.etapes_carte.pop()
            self.marqueurs.pop().delete()

    def _effacer_trajet(self) -> None:
        if self._trajet_en_cours():
            return
        for m in self.marqueurs:
            m.delete()
        self.marqueurs.clear()
        self.etapes_carte.clear()
        for trait in self.traces:
            trait.delete()
        self.traces.clear()
        self.trajet = None
        self.choix_trajet.set("")
        self.info_trajet.set("Cliquez sur la carte pour poser le départ, les passages et l'arrivée.")
        self._dessiner_profil()
        self._maj_liste_programmes()
        self._maj_commandes()

    def _calculer(self) -> None:
        if self._trajet_en_cours():
            return
        if len(self.etapes_carte) < 2:
            self.info_trajet.set("Posez au moins deux points sur la carte (départ et arrivée).")
            return
        self.b_calcul.configure(state="disabled")
        self.info_trajet.set("Calcul de l'itinéraire vélo…")
        etapes = list(self.etapes_carte)

        def travail() -> None:
            try:
                self.file.put(("itineraire", T.calculer_itineraire(etapes)))
            except Exception as e:  # reseau, service indisponible, point hors route...
                self.file.put(("itineraire", e))

        threading.Thread(target=travail, daemon=True).start()

    def _recu_itineraire(self, resultat) -> None:
        self.b_calcul.configure(state="normal")
        if isinstance(resultat, Exception):
            self.info_trajet.set(f"Itinéraire impossible : {resultat}")
            return
        self._afficher_trajet(resultat)

    def _importer_gpx(self) -> None:
        if self._trajet_en_cours():
            return
        chemin = filedialog.askopenfilename(filetypes=[("Trace GPX", "*.gpx")])
        if not chemin:
            return
        try:
            trajet = T.charger_gpx(chemin)
        except Exception as e:
            messagebox.showerror("GPX", f"Fichier illisible : {e}")
            return
        self._effacer_trajet()
        self._afficher_trajet(trajet)
        if not trajet.a_des_altitudes:
            messagebox.showwarning("GPX", "Ce fichier ne contient pas d'altitudes : la résistance restera constante.")

    @staticmethod
    def _ligne_trajet(trajet: T.Trajet) -> list[tuple[float, float]]:
        """Points (lat, lon) de la trace, alleges pour l'affichage."""
        pas = max(1, len(trajet.points) // 1500)
        return [(p[0], p[1]) for p in trajet.points[::pas]] + [trajet.points[-1][:2]]

    def _afficher_trajet(self, trajet: T.Trajet) -> None:
        self.trajet = trajet
        for trait in self.traces:
            trait.delete()
        self.traces = [self.carte.set_path(trajet.points_entre(debut, fin), color=T.CATEGORIES[cat][1], width=5)
                       for debut, fin, cat in trajet.troncons()]
        ligne = self._ligne_trajet(trajet)
        lats, lons = [p[0] for p in ligne], [p[1] for p in ligne]
        marge = 0.0005  # evite une boite vide pour un trajet rectiligne
        self.carte.fit_bounding_box((max(lats) + marge, min(lons) - marge), (min(lats) - marge, max(lons) + marge))
        self.nom_trajet.delete(0, "end")
        self.nom_trajet.insert(0, trajet.nom)
        self.info_trajet.set(f"{trajet.nom} : {trajet.longueur / 1000:.1f} km, dénivelé + {trajet.denivele:.0f} m")
        self._dessiner_profil()
        self._maj_liste_programmes()
        self.choix_programme.current(1 + len(self.programmes))  # preselectionne dans l'onglet Seance
        self._maj_commandes()

    # ------------------------------------------------------- mes trajets
    def _ouvrir_trajet(self) -> None:
        if self._trajet_en_cours():
            return
        nom = self.choix_trajet.get()
        self._effacer_trajet()
        self.choix_trajet.set(nom)
        self._afficher_trajet(self.trajets[nom])

    def _enregistrer_trajet(self) -> None:
        nom = self.nom_trajet.get().strip()
        if not self.trajet or not nom:
            self.info_trajet.set("Calculez d'abord un itinéraire et donnez-lui un nom.")
            return
        self.trajet = T.Trajet(nom, self.trajet.points)
        self.trajets[nom] = self.trajet
        T.enregistrer_trajets(self.trajets)
        self.choix_trajet.configure(values=sorted(self.trajets))
        self.choix_trajet.set(nom)
        self._maj_liste_programmes()
        self.choix_programme.current(1 + len(self.programmes))
        self.info_trajet.set(f"Trajet « {nom} » enregistré.")

    def _supprimer_trajet(self) -> None:
        nom = self.choix_trajet.get()
        if nom in self.trajets and messagebox.askyesno("Trajet", f"Supprimer le trajet « {nom} » ?"):
            del self.trajets[nom]
            T.enregistrer_trajets(self.trajets)
            self.choix_trajet.configure(values=sorted(self.trajets))
            self._effacer_trajet()

    # -------------------------------------------------------------- seance
    def _demarrer_trajet(self) -> None:
        if not self.appareil or not self.trajet or self.seance:
            return
        self.seance = S.Seance(trajet=self.trajet)
        self.en_pause = False
        depart = self.trajet.points[0]
        self.moi = self.carte.set_marker(depart[0], depart[1], text="Vous",
                                         marker_color_circle="#1f8f4e", marker_color_outside="#27a85d")
        # carte a cote des courbes, dans l'onglet Seance : elle suit le cycliste
        self.zone_seance.columnconfigure(1, weight=2, uniform="zone")
        self.carte_seance.grid()
        self._devoiler(0.0)
        self.moi_seance = self.carte_seance.set_marker(depart[0], depart[1], marker_color_circle="#1f8f4e",
                                                       marker_color_outside="#27a85d")
        self.carte_seance.set_position(depart[0], depart[1])
        self.carte_seance.set_zoom(15)
        self._onglets.select(0)
        self._maj_commandes()

    def _resistance_pour(self, pente: float) -> float:
        try:
            return self.res_plat.get() + pente * self.res_par_pct.get()
        except tk.TclError:  # champ en cours de saisie
            return float(self.res_voulue)

    def _tic_trajet(self, s: S.Seance) -> bool:
        """Avance sur le trajet ; renvoie True quand l'arrivee est atteinte."""
        t = s.trajet
        if s.distance >= t.longueur:
            return True
        pente = t.pente_a(s.distance)
        cible = max(self.appareil.res_min, min(self.appareil.res_max, self._resistance_pour(pente)))
        if abs(cible - self.res_voulue) >= ECART_MIN:
            self._changer_resistance(round(cible))
        ici = t.position_a(s.distance)
        self.moi.set_position(*ici)
        self.moi_seance.set_position(*ici)
        self.carte_seance.set_position(*ici)
        self._devoiler(s.distance)
        self.info_programme.set(
            f"{t.nom} — km {s.distance / 1000:.2f} / {t.longueur / 1000:.1f}, pente {pente:+.1f} %, "
            f"altitude {t.altitude_a(s.distance):.0f} m, reste {(t.longueur - s.distance) / 1000:.1f} km")
        e = self.etat
        self.direct_trajet.set(
            f"km {s.distance / 1000:.2f} / {t.longueur / 1000:.1f}   ·   pente {pente:+.1f} %   ·   "
            f"altitude {t.altitude_a(s.distance):.0f} m   ·   résistance {self.res_voulue}   ·   "
            f"{e.get('vitesse') or 0:.1f} km/h   ·   {e.get('puissance') or 0:.0f} W   ·   {e.get('cadence') or 0:.0f} tr/min")
        self._dessiner_profil()
        return False

    def _devoiler(self, distance: float) -> None:
        """Carte de l'onglet Seance : ne montre que le chemin parcouru et les prochains metres."""
        t = self.seance.trajet
        horizon = min(t.longueur, distance + VISIBLE_DEVANT)
        troncons = t.troncons()
        while len(self.traces_seance) < len(troncons) and troncons[len(self.traces_seance)][1] <= horizon:
            debut, fin, cat = troncons[len(self.traces_seance)]
            self.traces_seance.append(
                self.carte_seance.set_path(t.points_entre(debut, fin), color=T.CATEGORIES[cat][1], width=6))
        if self.partiel_seance:
            self.partiel_seance.delete()
            self.partiel_seance = None
        if len(self.traces_seance) < len(troncons):
            debut, _fin, cat = troncons[len(self.traces_seance)]
            if horizon - debut > 1:
                self.partiel_seance = self.carte_seance.set_path(
                    t.points_entre(debut, horizon), color=T.CATEGORIES[cat][1], width=6)

    def _fin_trajet(self) -> None:
        """Nettoyage quand la seance s'arrete (appele par _terminer)."""
        if self.moi:
            self.moi.delete()
            self.moi = None
        if self.moi_seance:
            self.moi_seance.delete()
            self.moi_seance = None
            for trait in self.traces_seance + ([self.partiel_seance] if self.partiel_seance else []):
                trait.delete()
            self.traces_seance.clear()
            self.partiel_seance = None
            self.carte_seance.grid_remove()
            self.zone_seance.columnconfigure(1, weight=0, uniform="")
        self.direct_trajet.set("")
        self._dessiner_profil()

    def _maj_commandes_trajet(self, connecte: bool, en_seance: bool) -> None:
        pret = connecte and not en_seance and self.trajet is not None
        self.b_depart_t.configure(state="normal" if pret else "disabled")
        self.b_pause_t.configure(state="normal" if en_seance else "disabled")
        self.b_stop_t.configure(state="normal" if en_seance else "disabled")

    # -------------------------------------------------------------- profil
    def _dessiner_profil(self) -> None:
        c = self.profil
        c.delete("all")
        larg, haut = c.winfo_width(), c.winfo_height()
        t = self.trajet
        if not t or larg < 50:
            c.create_text(larg / 2, haut / 2, fill=DISCRET, text="Le profil d'altitude du trajet s'affichera ici")
            return
        g, d, h, b = 8, larg - 8, 20, haut - 6
        pts = t.profil(max(2, min(600, int(d - g))))
        mini, maxi = min(a for _, a in pts), max(a for _, a in pts)
        etendue = max(maxi - mini, 20)

        def xy(dist: float, alt: float) -> tuple[float, float]:
            return g + (d - g) * dist / t.longueur, b - (b - h) * (alt - mini) / etendue

        fait = self.seance.distance if self._trajet_en_cours() else 0
        for debut, fin, cat in t.troncons():  # une tranche par troncon, de la couleur de sa difficulte
            partie = [(debut, t.altitude_a(debut)), *[p for p in pts if debut < p[0] < fin], (fin, t.altitude_a(fin))]
            coords = [v for p in partie for v in xy(*p)]
            c.create_polygon(xy(debut, mini)[0], b, *coords, xy(fin, mini)[0], b, fill=T.CATEGORIES[cat][1], outline="")
        x = d
        for _maxi, couleur, libelle in reversed(T.CATEGORIES):  # legende, a droite
            texte = c.create_text(x, 9, anchor="e", fill=couleur, font=("Segoe UI", 9), text="■ " + libelle)
            x = c.bbox(texte)[0] - 10
        if fait:
            x = xy(min(fait, t.longueur), mini)[0]
            c.create_line(x, h - 6, x, b, fill=TEXTE, width=2)
        c.create_text(g + 2, 9, anchor="w", fill=DISCRET, font=("Segoe UI", 9),
                      text=f"{mini:.0f} m – {maxi:.0f} m   ·   {t.longueur / 1000:.1f} km   ·   D+ {t.denivele:.0f} m")
