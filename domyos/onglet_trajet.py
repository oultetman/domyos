"""Onglet « Trajet » : carte OpenStreetMap, itineraire, profil et resistance selon la pente.

Classe a melanger dans Application (elle utilise self.file, self.seance, self.appareil...).
"""
from __future__ import annotations

import dataclasses
import os
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

from tkintermapview import TkinterMapView

from . import seance as S
from . import mapillary as M
from . import trajet as T
from . import video as V

CARTE, TEXTE, DISCRET = "#1f2630", "#e8edf3", "#8b98a8"
FONDS = {  # fonds de carte : plan OpenStreetMap ou photos aeriennes Esri World Imagery
    False: "https://tile.openstreetmap.org/{z}/{x}/{y}.png",
    True: "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
}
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
        self.lecteur: V.LecteurVideo | None = None  # video du trajet pendant la seance

        haut = ttk.Frame(page)
        haut.pack(fill="x")
        ttk.Button(haut, text="Nouveau", command=self._nouveau_trajet).pack(side="left", padx=(0, 14))
        self.adresse = ttk.Entry(haut, width=26)
        self.adresse.pack(side="left")
        self.adresse.bind("<Return>", lambda _e: self._chercher_adresse())
        ttk.Button(haut, text="Aller à ce lieu", command=self._chercher_adresse).pack(side="left", padx=(4, 14))
        self.b_calcul = ttk.Button(haut, text="Calculer l'itinéraire", style="Go.TButton", command=self._calculer)
        self.b_calcul.pack(side="left")
        ttk.Button(haut, text="Annuler le point", command=self._annuler_point).pack(side="left", padx=4)
        ttk.Button(haut, text="Importer un GPX…", command=self._importer_gpx).pack(side="left", padx=4)
        ttk.Button(haut, text="Exporter en GPX…", command=self._exporter_gpx).pack(side="left")
        self.satellite = False
        self.b_satellite = ttk.Button(haut, text="Vue satellite", command=self._basculer_satellite)
        self.b_satellite.pack(side="right")
        # le meme bouton, pose sur la carte de l'onglet Seance
        self.b_satellite_seance = tk.Button(
            self.carte_seance, text="Satellite", command=self._basculer_satellite, bd=0, bg="#2c3644", fg=TEXTE,
            activebackground="#3a4656", activeforeground=TEXTE, cursor="hand2", font=("Segoe UI", 9), padx=8, pady=2)
        self.b_satellite_seance.place(relx=1.0, x=-8, y=8, anchor="ne")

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

        ligne3 = ttk.Frame(page)  # video filmee sur le trajet
        ligne3.pack(fill="x", pady=(0, 6))
        ttk.Label(ligne3, text="Vidéo").pack(side="left")
        ttk.Button(ligne3, text="Associer une vidéo…", command=self._associer_video).pack(side="left", padx=6)
        self.b_mapillary = ttk.Button(ligne3, text="Créer depuis Mapillary…", command=self._creer_mapillary)
        self.b_mapillary.pack(side="left", padx=(0, 6))
        self.b_caler = ttk.Button(ligne3, text="Caler la vidéo…", command=self._caler_video)
        self.b_caler.pack(side="left")
        ttk.Label(ligne3, text="Décalage (s)").pack(side="left", padx=(12, 4))
        self.decalage = tk.DoubleVar(value=0.0)
        self.champ_decalage = ttk.Spinbox(ligne3, from_=-36000, to=36000, increment=0.5, width=8, format="%.1f",
                                          textvariable=self.decalage, command=self._decalage_change)
        self.champ_decalage.pack(side="left")
        self.champ_decalage.bind("<Return>", lambda _e: self._decalage_change())
        self.champ_decalage.bind("<FocusOut>", lambda _e: self._decalage_change())
        self.b_retirer = ttk.Button(ligne3, text="Retirer", command=self._retirer_video)
        self.b_retirer.pack(side="left", padx=6)
        self.info_video = tk.StringVar()
        ttk.Label(ligne3, textvariable=self.info_video, style="Discret.TLabel").pack(side="left", padx=6)
        self._maj_video()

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

    def _basculer_satellite(self) -> None:
        """Passe les deux cartes du plan aux photos satellite, ou l'inverse."""
        self.satellite = not self.satellite
        for carte in (self.carte, self.carte_seance):
            carte.set_tile_server(FONDS[self.satellite], max_zoom=19)
        self.b_satellite.configure(text="Vue plan" if self.satellite else "Vue satellite")
        self.b_satellite_seance.configure(text="Plan" if self.satellite else "Satellite")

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

    def _nouveau_trajet(self) -> None:
        """Repart d'une carte vide pour tracer un autre trajet (les trajets enregistres sont conserves)."""
        if self._trajet_en_cours():
            self.info_trajet.set("Terminez la séance en cours avant de créer un nouveau trajet.")
            return
        self._effacer_trajet()
        self.nom_trajet.delete(0, "end")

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
        self._maj_video()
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

    def _exporter_gpx(self) -> None:
        if not self.trajet:
            messagebox.showinfo("GPX", "Affichez d'abord un trajet : itinéraire calculé ou trajet enregistré.")
            return
        nom = "".join(c if c.isalnum() or c in " -_" else "_" for c in self.trajet.nom).strip() or "trajet"
        chemin = filedialog.asksaveasfilename(defaultextension=".gpx", initialfile=nom + ".gpx",
                                              filetypes=[("Trace GPX", "*.gpx")])
        if not chemin:
            return
        try:
            T.ecrire_gpx(self.trajet, chemin)
        except OSError as e:
            messagebox.showerror("GPX", f"Enregistrement impossible : {e}")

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
        self._maj_video()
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
        self.trajet = dataclasses.replace(self.trajet, nom=nom)  # garde les horaires et la video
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

    # --------------------------------------------------------------- video
    def _maj_video(self) -> None:
        """Met a jour la ligne « Video » selon le trajet affiche."""
        t = self.trajet
        a_video = bool(t and t.video)
        self.b_caler.configure(state="normal" if a_video else "disabled")
        self.b_retirer.configure(state="normal" if a_video else "disabled")
        self.champ_decalage.configure(state="normal" if a_video else "disabled")
        self.decalage.set(t.decalage if a_video else 0.0)
        if not V.disponible():
            self.info_video.set("VLC n'est pas installé : pas de vidéo possible")
        elif not t:
            self.info_video.set("")
        elif a_video:
            manque = "" if os.path.exists(t.video) else "  (fichier introuvable !)"
            self.info_video.set(os.path.basename(t.video) + manque)
        elif t.temps:
            self.info_video.set("aucune — ce trajet est horodaté, vous pouvez lui associer sa vidéo")
        else:
            self.info_video.set("impossible ici : il faut un GPX enregistré pendant le tournage")

    def _sauver_si_enregistre(self) -> None:
        if self.trajet and self.trajets.get(self.trajet.nom) is self.trajet:
            T.enregistrer_trajets(self.trajets)

    def _associer_video(self) -> None:
        t = self.trajet
        if self._trajet_en_cours() or not V.disponible():
            return
        if not t or not t.temps:
            messagebox.showinfo("Vidéo", "Importez d'abord le fichier GPX enregistré pendant le tournage "
                                         "(bouton « Importer un GPX… ») : ses horaires servent à synchroniser la vidéo.")
            return
        fichiers = filedialog.askopenfilenames(
            title="Vidéo du trajet (plusieurs fichiers = morceaux d'un même tournage)",
            filetypes=[("Vidéos", "*.mp4 *.mov *.mkv *.avi *.m4v"), ("Tous les fichiers", "*.*")])
        if not fichiers:
            return
        self.info_video.set("Assemblage des morceaux…" if len(fichiers) > 1 else "Lecture de la vidéo…")

        def travail() -> None:
            try:
                chemin = V.assembler(list(fichiers)) if len(fichiers) > 1 else fichiers[0]
                self.file.put(("video", (t, chemin, V.estimer_decalage(chemin, t.depart, t.temps[-1]))))
            except Exception as e:
                self.file.put(("video", e))

        threading.Thread(target=travail, daemon=True).start()

    def _recu_video(self, resultat) -> None:
        if isinstance(resultat, Exception):
            self._maj_video()
            messagebox.showerror("Vidéo", f"Impossible d'utiliser cette vidéo : {resultat}")
            return
        t, chemin, estimation = resultat
        t.video, t.decalage = chemin, estimation if estimation is not None else 0.0
        self._sauver_si_enregistre()
        if t is self.trajet:
            self._maj_video()
            if estimation is None:
                self.info_video.set(os.path.basename(chemin) + " — calage automatique impossible : "
                                                               "cliquez sur « Caler la vidéo… »")
            else:
                self.info_video.set(os.path.basename(chemin) + " — calée d'après les dates ; "
                                                               "vérifiez avec « Caler la vidéo… »")

    def _creer_mapillary(self) -> None:
        """Fabrique la video du trajet affiche a partir des photos de rue Mapillary."""
        t = self.trajet
        if self._trajet_en_cours() or not V.disponible():
            return
        if not t:
            messagebox.showinfo("Mapillary", "Tracez ou ouvrez d'abord un trajet.")
            return
        if t.video and not messagebox.askyesno("Mapillary", "Ce trajet a déjà une vidéo. La remplacer par une vidéo "
                                                            "fabriquée avec les photos Mapillary ?"):
            return
        jeton = M.lire_jeton()
        if not jeton:
            jeton = simpledialog.askstring(
                "Jeton Mapillary", "Collez votre jeton d'accès Mapillary (« Client Token »).\n\n"
                f"Il s'obtient gratuitement sur {M.PAGE_JETON} : créez un compte, puis\n"
                "« Register application », et copiez le « Client Token » de l'application.\n"
                "Il sera conservé sur ce PC, dans le dossier donnees.", parent=self)
            if not jeton or not jeton.strip():
                return
            M.enregistrer_jeton(jeton)
            jeton = jeton.strip()
        self.b_mapillary.configure(state="disabled")
        self.info_video.set("Recherche des photos Mapillary…")

        def travail() -> None:
            try:
                resultat = M.creer_video(t, jeton, lambda m: self.file.put(("progression_video", m)))
                self.file.put(("mapillary", (t, *resultat)))
            except Exception as e:
                self.file.put(("mapillary", e))

        threading.Thread(target=travail, daemon=True).start()

    def _recu_progression_video(self, message: str) -> None:
        self.info_video.set(message)

    def _recu_mapillary(self, resultat) -> None:
        self.b_mapillary.configure(state="normal")
        if isinstance(resultat, Exception):
            self._maj_video()
            if "jeton" in str(resultat):
                M.enregistrer_jeton("")  # il sera redemande au prochain essai
            messagebox.showerror("Mapillary", f"Vidéo non créée : {resultat}")
            return
        t, chemin, nombre, couvert = resultat
        t.video, t.temps, t.decalage, t.depart = chemin, M.horaires(t), 0.0, None
        self._sauver_si_enregistre()
        if t is self.trajet:
            self._maj_video()
            self.info_video.set(f"{nombre} photos, {couvert:.0%} du trajet couvert — © contributeurs Mapillary, CC BY-SA")

    def _decalage_change(self) -> None:
        try:
            valeur = float(self.decalage.get())
        except (tk.TclError, ValueError):
            return
        if self.trajet and self.trajet.video and valeur != self.trajet.decalage:
            self.trajet.decalage = valeur
            self._sauver_si_enregistre()

    def _retirer_video(self) -> None:
        if self.trajet and not self._trajet_en_cours():
            self.trajet.video, self.trajet.decalage = None, 0.0
            self._sauver_si_enregistre()
            self._maj_video()

    def _caler_video(self) -> None:
        """Fenetre de calage : on montre l'instant du film ou l'on se met a rouler."""
        t = self.trajet
        if not t or not t.video or self._trajet_en_cours():
            return
        if not os.path.exists(t.video):
            messagebox.showerror("Vidéo", f"Fichier introuvable :\n{t.video}")
            return
        f = tk.Toplevel(self)
        f.title("Caler la vidéo sur le trajet")
        f.configure(bg="#14181f")
        f.geometry("1000x660")
        f.transient(self)
        ttk.Label(f, wraplength=960, justify="left", text=(
            "Amenez la vidéo à l'instant précis où vous commencez à rouler, puis validez. "
            f"D'après le GPX, vous démarrez {t.premier_mouvement():.0f} s après le début de l'enregistrement de la trace.")
                  ).pack(anchor="w", padx=12, pady=(10, 6))
        ecran = tk.Frame(f, bg="black")
        ecran.pack(fill="both", expand=True, padx=12)
        f.update()
        lecteur = V.LecteurVideo(ecran)
        lecteur.ouvrir(t.video, max(0.0, t.premier_mouvement() + t.decalage))
        instant = tk.DoubleVar(value=lecteur.position)
        texte = tk.StringVar()
        en_lecture = [False]

        def aller(valeur: float) -> None:
            valeur = min(max(valeur, 0.0), lecteur.duree)
            instant.set(valeur)
            lecteur.aller(valeur)
            texte.set(f"{int(valeur) // 60:02d}:{valeur % 60:04.1f} / {int(lecteur.duree) // 60:02d}:{lecteur.duree % 60:02.0f}")

        def lecture() -> None:
            en_lecture[0] = not en_lecture[0]
            lecteur.pause(not en_lecture[0])
            b_lecture.configure(text="Pause" if en_lecture[0] else "Lecture")

        def suivi() -> None:
            if not f.winfo_exists():
                return
            if en_lecture[0]:
                instant.set(lecteur.position)
                texte.set(f"{int(instant.get()) // 60:02d}:{instant.get() % 60:04.1f} / "
                          f"{int(lecteur.duree) // 60:02d}:{lecteur.duree % 60:02.0f}")
            f.after(250, suivi)

        def fermer(valider: bool) -> None:
            if valider:
                t.decalage = round((lecteur.position if en_lecture[0] else instant.get()) - t.premier_mouvement(), 1)
                self._sauver_si_enregistre()
                self._maj_video()
            lecteur.fermer()
            f.destroy()

        ttk.Scale(f, from_=0, to=max(lecteur.duree, 1), variable=instant,
                  command=lambda v: aller(float(v))).pack(fill="x", padx=12, pady=(8, 2))
        barre = ttk.Frame(f)
        barre.pack(fill="x", padx=12, pady=(2, 12))
        for libelle, pas in (("−10 s", -10), ("−1 s", -1), ("−0,2 s", -0.2), ("+0,2 s", 0.2), ("+1 s", 1), ("+10 s", 10)):
            ttk.Button(barre, text=libelle, width=7, command=lambda p=pas: aller(instant.get() + p)).pack(side="left", padx=2)
        b_lecture = ttk.Button(barre, text="Lecture", command=lecture)
        b_lecture.pack(side="left", padx=10)
        ttk.Label(barre, textvariable=texte).pack(side="left")
        ttk.Button(barre, text="Annuler", command=lambda: fermer(False)).pack(side="right")
        ttk.Button(barre, text="C'est ici que je démarre", style="Go.TButton",
                   command=lambda: fermer(True)).pack(side="right", padx=6)
        f.protocol("WM_DELETE_WINDOW", lambda: fermer(False))
        aller(instant.get())
        suivi()

    # -------------------------------------------------------------- seance
    def _demarrer_trajet(self) -> None:
        if not self.appareil or not self.trajet or self.seance:
            return
        self._nouvelle_vue()
        self.seance = S.Seance(trajet=self.trajet)
        self.en_pause = False
        depart = self.trajet.points[0]
        self.moi = self.carte.set_marker(depart[0], depart[1], text="Vous",
                                         marker_color_circle="#1f8f4e", marker_color_outside="#27a85d")
        # carte a cote des courbes, dans l'onglet Seance : elle suit le cycliste ; avec la video si le trajet est filme
        avec_video = bool(self.trajet.video and self.trajet.temps and V.disponible() and os.path.exists(self.trajet.video))
        self._disposer_seance("video" if avec_video else "carte")
        self._onglets.select(0)
        if avec_video:
            self.update_idletasks()  # VLC a besoin d'une fenetre deja affichee
            try:
                self.lecteur = V.LecteurVideo(self.cadre_video)
                self.lecteur.ouvrir(self.trajet.video, self.trajet.instant_video(0.0))
            except Exception as e:
                self.lecteur = None
                self._disposer_seance("carte")
                self.message.set(f"Vidéo illisible : {e}")
        elif self.trajet.video:
            self.message.set("Vidéo introuvable ou VLC absent : séance sans vidéo")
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
        if self.lecteur:
            self.lecteur.suivre(t.instant_video(s.distance), (e.get("vitesse") or 0) / 3.6, t.vitesse_filmee(s.distance))
            fc = f"{e['fc']:.0f} bpm   ·   " if e.get("fc") else ""
            self.stats_video.set(
                f"{e.get('vitesse') or 0:.1f} km/h   ·   {e.get('puissance') or 0:.0f} W   ·   "
                f"{e.get('cadence') or 0:.0f} tr/min   ·   {fc}résistance {self.res_voulue}   ·   "
                f"{s.distance / 1000:.2f} km   ·   {s.duree // 60:02d}:{s.duree % 60:02d}   ·   {s.calories:.0f} kcal")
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
            if self.lecteur:
                self.lecteur.fermer()
                self.lecteur = None
            self.stats_video.set("")
            self._disposer_seance("simple")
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
