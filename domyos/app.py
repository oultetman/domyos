"""Interface graphique (tkinter) de Domyos Trainer."""
from __future__ import annotations

import queue
import tkinter as tk
from datetime import datetime
from tkinter import filedialog, messagebox, ttk

from . import seance as S
from . import trajet as T
from .appareils import Appareil, Mesure, Simulateur, Trouve, VeloDomyos, VeloFtms, scanner
from .ble import BoucleBle
from tkintermapview import TkinterMapView
from .onglet_trajet import OngletTrajet

SIMULATEUR = "Simulateur (démo sans appareil)"
FOND, CARTE, TEXTE, DISCRET = "#14181f", "#1f2630", "#e8edf3", "#8b98a8"
COULEURS = {"puissance": "#f5a524", "cadence": "#4cc2ff", "fc": "#ff5c7a", "resistance": "#5b6675"}
TUILES = [("vitesse", "Vitesse", "km/h"), ("cadence", "Cadence", "tr/min"), ("puissance", "Puissance", "W"),
          ("fc", "Cardio", "bpm"), ("duree", "Durée", ""), ("distance", "Distance", "km"),
          ("calories", "Énergie", "kcal"), ("resistance", "Résistance", "niveau")]
DUREE_MIN = 10  # en dessous, la seance n'est pas enregistree


def hms(secondes: float) -> str:
    s = int(secondes)
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60:02d}:{s % 60:02d}"


def vitesse_sur_route(puissance: float, pente: float) -> float:
    """Vitesse (km/h) d'un cycliste de 85 kg avec son velo, pour une puissance (W) et une pente (%) donnees."""
    roulement, air = 85 * 9.81 * (pente / 100 + 0.005), 0.5 * 1.2 * 0.45
    bas, haut = 0.0, 20.0  # m/s ; 72 km/h au plus
    for _ in range(30):
        v = (bas + haut) / 2
        if roulement * v + air * v ** 3 < puissance:
            bas = v
        else:
            haut = v
    return bas * 3.6


class Application(OngletTrajet, tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Domyos Trainer")
        self.geometry("1080x720")
        self.minsize(900, 600)
        self.configure(bg=FOND)

        self.file: queue.Queue = queue.Queue()  # evenements venant du fil Bluetooth
        self.ble = BoucleBle()
        self.ble.start()
        self.appareil: Appareil | None = None
        self.trouves: dict[str, Trouve] = {}
        self.etat: dict = {}  # dernieres valeurs recues
        self.seance: S.Seance | None = None
        self.en_pause = False
        self.res_voulue = 1
        self.programmes = S.charger_programmes()

        self._style()
        onglets = ttk.Notebook(self)
        onglets.pack(fill="both", expand=True, padx=8, pady=8)
        self._onglet_seance(onglets)
        self._onglet_trajet(onglets)
        self._onglet_programmes(onglets)
        self._onglet_historique(onglets)

        self.protocol("WM_DELETE_WINDOW", self._quitter)
        self.after(150, self._vider_file)
        self.after(1000, self._tic)

    # ------------------------------------------------------------ apparence
    def _style(self) -> None:
        st = ttk.Style(self)
        st.theme_use("clam")
        st.configure(".", background=FOND, foreground=TEXTE, fieldbackground=CARTE, font=("Segoe UI", 10))
        st.configure("TNotebook", background=FOND, borderwidth=0)
        st.configure("TNotebook.Tab", background=CARTE, foreground=DISCRET, padding=(16, 7))
        st.map("TNotebook.Tab", background=[("selected", FOND)], foreground=[("selected", TEXTE)])
        st.configure("TButton", background=CARTE, foreground=TEXTE, padding=(10, 6), borderwidth=0)
        st.map("TButton", background=[("active", "#2c3644"), ("disabled", FOND)], foreground=[("disabled", "#56606e")])
        st.configure("Go.TButton", background="#1f8f4e")
        st.map("Go.TButton", background=[("active", "#27a85d"), ("disabled", FOND)])
        st.configure("Carte.TFrame", background=CARTE)
        st.configure("Titre.TLabel", background=CARTE, foreground=DISCRET, font=("Segoe UI", 10))
        st.configure("Valeur.TLabel", background=CARTE, foreground=TEXTE, font=("Segoe UI Semibold", 30))
        st.configure("Unite.TLabel", background=CARTE, foreground=DISCRET, font=("Segoe UI", 9))
        st.configure("Discret.TLabel", foreground=DISCRET)
        st.configure("TCombobox", arrowcolor=TEXTE, selectbackground=CARTE, selectforeground=TEXTE)
        st.map("TCombobox", fieldbackground=[("readonly", CARTE)], foreground=[("readonly", TEXTE)])
        st.configure("Treeview", background=CARTE, fieldbackground=CARTE, foreground=TEXTE, rowheight=26, borderwidth=0)
        st.configure("Treeview.Heading", background=FOND, foreground=DISCRET, borderwidth=0)
        st.map("Treeview", background=[("selected", "#2f4b6e")])
        self.option_add("*TCombobox*Listbox.background", CARTE)
        self.option_add("*TCombobox*Listbox.foreground", TEXTE)

    # -------------------------------------------------------- onglet seance
    def _onglet_seance(self, onglets: ttk.Notebook) -> None:
        page = ttk.Frame(onglets, padding=10)
        onglets.add(page, text="Séance")

        barre = ttk.Frame(page)
        barre.pack(fill="x")
        self.choix_appareil = ttk.Combobox(barre, state="readonly", values=[SIMULATEUR], width=52)
        self.choix_appareil.current(0)
        self.choix_appareil.pack(side="left")
        self.b_scan = ttk.Button(barre, text="Rechercher", command=self._scanner)
        self.b_scan.pack(side="left", padx=6)
        self.b_connexion = ttk.Button(barre, text="Connecter", command=self._basculer_connexion)
        self.b_connexion.pack(side="left")
        self.message = tk.StringVar(value="Non connecté")
        ttk.Label(barre, textvariable=self.message, style="Discret.TLabel").pack(side="left", padx=12)

        grille = ttk.Frame(page)
        grille.pack(fill="x", pady=10)
        self.grille_tuiles = grille
        self.valeurs: dict[str, tk.StringVar] = {}
        for n, (cle, titre, unite) in enumerate(TUILES):
            carte = ttk.Frame(grille, style="Carte.TFrame", padding=(14, 8))
            carte.grid(row=n // 4, column=n % 4, sticky="nsew", padx=4, pady=4)
            grille.columnconfigure(n % 4, weight=1, uniform="tuile")
            ttk.Label(carte, text=titre, style="Titre.TLabel").pack(anchor="w")
            self.valeurs[cle] = tk.StringVar(value="--")
            ttk.Label(carte, textvariable=self.valeurs[cle], style="Valeur.TLabel").pack(anchor="w")
            ttk.Label(carte, text=unite, style="Unite.TLabel").pack(anchor="w")

        commandes = ttk.Frame(page)
        commandes.pack(fill="x")
        self.commandes_seance = commandes
        ttk.Label(commandes, text="Résistance").pack(side="left")
        self.b_moins = ttk.Button(commandes, text="−", width=4, command=lambda: self._changer_resistance(self.res_voulue - 1))
        self.b_moins.pack(side="left", padx=(8, 2))
        self.curseur = ttk.Scale(commandes, from_=1, to=16, length=220, command=self._curseur_bouge)
        self.curseur.pack(side="left", padx=4)
        self.b_plus = ttk.Button(commandes, text="+", width=4, command=lambda: self._changer_resistance(self.res_voulue + 1))
        self.b_plus.pack(side="left", padx=(2, 20))

        ttk.Label(commandes, text="Programme").pack(side="left")
        self.choix_programme = ttk.Combobox(commandes, state="readonly", width=34)
        self.choix_programme.pack(side="left", padx=8)
        self.b_depart = ttk.Button(commandes, text="Démarrer", style="Go.TButton", command=self._demarrer)
        self.b_depart.pack(side="left")
        self.b_pause = ttk.Button(commandes, text="Pause", command=self._pause, state="disabled")
        self.b_pause.pack(side="left", padx=6)
        self.b_stop = ttk.Button(commandes, text="Terminer", command=self._terminer, state="disabled")
        self.b_stop.pack(side="left")

        self.info_programme = tk.StringVar()
        ttk.Label(page, textvariable=self.info_programme, style="Discret.TLabel").pack(anchor="w", pady=(8, 0))
        self.stats_video = tk.StringVar()  # chiffres en une ligne, quand la video remplace les tuiles
        self.l_stats = ttk.Label(page, textvariable=self.stats_video, font=("Segoe UI Semibold", 16))
        zone = ttk.Frame(page)  # courbes a gauche, carte a droite pendant un trajet
        zone.pack(fill="both", expand=True, pady=(6, 0))
        zone.rowconfigure(0, weight=1)
        zone.columnconfigure(0, weight=3, uniform="zone")
        self.zone_seance = zone
        self.graphe = tk.Canvas(zone, bg=CARTE, highlightthickness=0)
        self.graphe.grid(row=0, column=0, sticky="nsew")
        self.vue = (0.0, 1.0)  # portion de l'axe horizontal affichee (zoom)
        self.vue_suivie = True  # la vue zoomee suit la position pendant la seance
        self.position_graphe = 0.0
        self.graphe_histo: tuple | None = None  # seance de l'historique affichee
        self._x_glisse = 0
        outils = ttk.Frame(self.graphe)
        outils.place(relx=1.0, x=-6, y=3, anchor="ne")
        for texte, action in (("+", lambda: self._zoomer(0.6)), ("−", lambda: self._zoomer(1 / 0.6)),
                              ("⟲", self._vue_entiere)):
            tk.Button(outils, text=texte, command=action, width=2, bd=0, bg="#2c3644", fg=TEXTE, cursor="hand2",
                      activebackground="#3a4656", activeforeground=TEXTE, font=("Segoe UI", 9)).pack(side="left", padx=1)
        self.graphe.bind("<MouseWheel>", self._molette_graphe)
        self.graphe.bind("<ButtonPress-1>", lambda e: setattr(self, "_x_glisse", e.x))
        self.graphe.bind("<B1-Motion>", self._glisser_graphe)
        self.graphe.bind("<Double-Button-1>", lambda _e: self._vue_entiere())
        self.carte_seance = TkinterMapView(zone, corner_radius=0, width=200, height=200)
        self.carte_seance.grid(row=0, column=1, sticky="nsew", padx=(8, 0))
        self.carte_seance.grid_remove()  # affichee seulement pendant un trajet
        self.cadre_video = tk.Frame(zone, bg="black")  # VLC dessine dedans pendant un trajet filme
        self.bind("<F11>", lambda _e: self.attributes("-fullscreen", not self.attributes("-fullscreen")))
        self.bind("<Escape>", lambda _e: self.attributes("-fullscreen", False))
        self.graphe.bind("<Configure>", lambda _e: self._redessiner())
        self._maj_liste_programmes()
        self._maj_commandes()

    # ----------------------------------------------------------- connexion
    def _scanner(self) -> None:
        self.b_scan.configure(state="disabled")
        self.message.set("Recherche Bluetooth en cours (8 s)…")
        futur = self.ble.soumettre(scanner())
        futur.add_done_callback(lambda f: self.file.put(("scan", f.exception() or f.result())))

    def _basculer_connexion(self) -> None:
        if self.appareil:
            if self.seance and not messagebox.askyesno("Séance en cours", "Terminer et enregistrer la séance ?"):
                return
            if self.seance:
                self._terminer()
            self._deconnecter()
            return
        libelle = self.choix_appareil.get()
        if libelle == SIMULATEUR:
            appareil = Simulateur(self._evenement)
        else:
            trouve = self.trouves[libelle]
            appareil = (VeloFtms if trouve.protocole == "ftms" else VeloDomyos)(self._evenement, trouve)
        self.b_connexion.configure(state="disabled")
        self.message.set("Connexion…")
        futur = self.ble.soumettre(appareil.connecter())
        futur.add_done_callback(lambda f: self.file.put(("connexion", (appareil, f.exception()))))

    def _deconnecter(self) -> None:
        if self.appareil:
            self.ble.soumettre(self.appareil.deconnecter())
        self.appareil = None
        self.etat.clear()
        self.b_connexion.configure(text="Connecter")
        self.message.set("Non connecté")
        self._maj_commandes()
        self._maj_tuiles()

    def _evenement(self, genre: str, valeur) -> None:
        """Appele depuis le fil Bluetooth : on ne touche pas a tkinter ici."""
        self.file.put((genre, valeur))

    def _vider_file(self) -> None:
        try:
            while True:
                genre, valeur = self.file.get_nowait()
                getattr(self, f"_recu_{genre}")(valeur)
        except queue.Empty:
            pass
        self.after(150, self._vider_file)

    def _recu_scan(self, resultat) -> None:
        self.b_scan.configure(state="normal")
        if isinstance(resultat, BaseException):
            self.message.set(f"Recherche impossible : {resultat}")
            return
        self.trouves = {t.libelle: t for t in resultat}
        self.choix_appareil.configure(values=[*self.trouves, SIMULATEUR])
        self.choix_appareil.current(0)
        self.message.set(f"{len(resultat)} appareil(s) de fitness trouvé(s)" if resultat else
                         "Aucun appareil trouvé : pédalez pour le réveiller et fermez les autres applis")

    def _recu_connexion(self, valeur) -> None:
        appareil, erreur = valeur
        self.b_connexion.configure(state="normal")
        if erreur:
            self.message.set(f"Connexion impossible : {erreur}")
            return
        self.appareil = appareil
        self.b_connexion.configure(text="Déconnecter")
        self.message.set(f"Connecté à {appareil.nom}" + ("" if appareil.regle_resistance else " (résistance manuelle)"))
        self.curseur.configure(from_=appareil.res_min, to=appareil.res_max)
        self.res_voulue = appareil.res_min
        self.curseur.set(self.res_voulue)
        self._maj_commandes()

    def _recu_mesure(self, m: Mesure) -> None:
        for cle, valeur in vars(m).items():
            if valeur is not None:
                self.etat[cle] = valeur
        s, a = self.seance, self.appareil
        if a and a.vitesse_calculee and m.puissance is not None:
            pente = s.trajet.pente_a(s.distance) if s and s.trajet and not self.en_pause else 0.0
            self.etat["vitesse"] = vitesse_sur_route(m.puissance, pente) if m.cadence else 0.0
        if a:
            a.affiche = {"vitesse": self.etat.get("vitesse") or 0, "calories": s.calories if s else 0,
                         "secondes": s.duree if s else 0, "distance": s.distance if s else 0}
        self._maj_tuiles()

    def _recu_etat(self, texte: str) -> None:
        self.message.set(texte)

    def _recu_deconnecte(self, _valeur) -> None:
        if self.seance:
            self.en_pause = True
            self._texte_pause("Reprendre")
        self.appareil = None
        self.b_connexion.configure(text="Connecter")
        self.message.set("Connexion perdue — reconnectez l'appareil pour reprendre")
        self._maj_commandes()

    # ---------------------------------------------------------- resistance
    def _curseur_bouge(self, valeur: str) -> None:
        niveau = round(float(valeur))
        if niveau != self.res_voulue:
            self._changer_resistance(niveau, depuis_curseur=True)

    def _changer_resistance(self, niveau: int, depuis_curseur: bool = False) -> None:
        if not self.appareil:
            return
        niveau = max(self.appareil.res_min, min(self.appareil.res_max, niveau))
        self.res_voulue = niveau
        if not depuis_curseur:
            self.curseur.set(niveau)
        self.etat.setdefault("resistance", niveau)
        futur = self.ble.soumettre(self.appareil.regler_resistance(niveau))
        futur.add_done_callback(lambda f: f.exception() and self.file.put(("etat", f"Résistance : {f.exception()}")))

    # -------------------------------------------------------------- seance
    def _programme_choisi(self) -> S.Programme | None:
        n = self.choix_programme.current()
        return self.programmes[n - 1] if 0 < n <= len(self.programmes) else None

    def _trajets_proposes(self) -> list:
        """Trajets offerts dans la liste « Programme » : celui affiche sur la carte, puis les enregistres."""
        actuel = getattr(self, "trajet", None)
        autres = [t for nom, t in sorted(getattr(self, "trajets", {}).items()) if not actuel or nom != actuel.nom]
        return ([actuel] if actuel else []) + autres

    def _demarrer(self) -> None:
        n = self.choix_programme.current() - 1 - len(self.programmes)
        if n >= 0:  # un trajet est choisi : meme depart que « Rouler ce trajet »
            trajet = self._trajets_proposes()[n]
            if trajet is not self.trajet:
                self._effacer_trajet()
                self._afficher_trajet(trajet)
            self._demarrer_trajet()
            return
        self._nouvelle_vue()
        self.seance = S.Seance(programme=self._programme_choisi())
        self.en_pause = False
        self._maj_commandes()

    def _disposer_seance(self, mode: str) -> None:
        """Agence le bas de l'onglet Seance : "simple" (courbes), "carte" (courbes + carte) ou
        "video" (grande video a gauche, carte et courbes a droite, chiffres sur une ligne)."""
        z = self.zone_seance
        for w in (self.graphe, self.carte_seance, self.cadre_video):
            w.grid_forget()
        for i in (0, 1):
            z.rowconfigure(i, weight=0, uniform="")
            z.columnconfigure(i, weight=0, uniform="")
        if mode == "video":
            z.columnconfigure(0, weight=5, uniform="zone")
            z.columnconfigure(1, weight=2, uniform="zone")
            z.rowconfigure(0, weight=1, uniform="rangs")
            z.rowconfigure(1, weight=1, uniform="rangs")
            self.cadre_video.grid(row=0, column=0, rowspan=2, sticky="nsew")
            self.carte_seance.grid(row=0, column=1, sticky="nsew", padx=(8, 0))
            self.graphe.grid(row=1, column=1, sticky="nsew", padx=(8, 0), pady=(8, 0))
            self.grille_tuiles.pack_forget()
            self.l_stats.pack(anchor="w", pady=(8, 0), before=z)
            return
        z.rowconfigure(0, weight=1)
        z.columnconfigure(0, weight=3, uniform="zone")
        self.graphe.grid(row=0, column=0, sticky="nsew")
        if mode == "carte":
            z.columnconfigure(1, weight=2, uniform="zone")
            self.carte_seance.grid(row=0, column=1, sticky="nsew", padx=(8, 0))
        self.l_stats.pack_forget()
        if not self.grille_tuiles.winfo_manager():
            self.grille_tuiles.pack(fill="x", pady=10, before=self.commandes_seance)

    def _nouvelle_vue(self) -> None:
        """Au depart d'une seance : graphique entier, sans seance d'historique."""
        self.vue, self.vue_suivie, self.graphe_histo = (0.0, 1.0), True, None

    def _texte_pause(self, texte: str) -> None:
        self.b_pause.configure(text=texte)
        self.b_pause_t.configure(text=texte)

    def _signaler_activite(self) -> None:
        """Dit a l'appareil si une seance tourne (le simulateur ne « pedale » qu'en seance)."""
        if self.appareil:
            self.appareil.en_seance = self.seance is not None and not self.en_pause
        if getattr(self, "lecteur", None) and (self.seance is None or self.en_pause or not self.appareil):
            self.lecteur.pause()

    def _pause(self) -> None:
        self.en_pause = not self.en_pause
        self._signaler_activite()
        self._texte_pause("Reprendre" if self.en_pause else "Pause")

    def _terminer(self, bravo: str = "") -> None:
        s, self.seance = self.seance, None
        self._texte_pause("Pause")
        self.info_programme.set("")
        self._fin_trajet()
        self._maj_commandes()
        if s and s.duree >= DUREE_MIN:
            S.enregistrer_seance(s)
            self._maj_historique()
            self.message.set(bravo + f"Séance enregistrée : {hms(s.duree)}, {s.distance / 1000:.2f} km, {s.calories:.0f} kcal")
        elif s:
            self.message.set("Séance de moins de 10 s : non enregistrée")

    def _tic(self) -> None:
        """Horloge de la seance : une fois par seconde."""
        self.after(1000, self._tic)
        s = self.seance
        if not s or self.en_pause or not self.appareil:
            return
        s.tic(self.etat)
        if s.trajet and self._tic_trajet(s):
            self._terminer("Arrivée, bravo ! ")
            return
        if s.programme:
            etape = s.programme.etape_a(s.duree)
            if etape is None:
                self._terminer("Programme terminé, bravo ! ")
                return
            numero, resistance, reste = etape
            if resistance != self.res_voulue:
                self._changer_resistance(resistance)
            self.info_programme.set(
                f"{s.programme.nom} — étape {numero + 1}/{len(s.programme.etapes)}, résistance {resistance}, "
                f"encore {hms(reste)} (reste {hms(s.programme.duree - s.duree)} au total)")
        self._maj_tuiles()
        self._dessiner()

    # ----------------------------------------------------------- affichage
    def _maj_commandes(self) -> None:
        connecte, en_seance = self.appareil is not None, self.seance is not None
        self._signaler_activite()
        reglable = "normal" if connecte and self.appareil.regle_resistance else "disabled"
        for w in (self.b_moins, self.b_plus, self.curseur):
            w.configure(state=reglable)
        self.b_depart.configure(state="normal" if connecte and not en_seance else "disabled")
        self.b_pause.configure(state="normal" if en_seance else "disabled")
        self.b_stop.configure(state="normal" if en_seance else "disabled")
        self.choix_programme.configure(state="disabled" if en_seance else "readonly")
        if hasattr(self, "b_depart_t"):
            self._maj_commandes_trajet(connecte, en_seance)

    def _maj_tuiles(self) -> None:
        e, s = self.etat, self.seance

        def fmt(cle: str, motif: str) -> str:
            return motif.format(e[cle]) if e.get(cle) is not None else "--"

        self.valeurs["vitesse"].set(fmt("vitesse", "{:.1f}"))
        self.valeurs["cadence"].set(fmt("cadence", "{:.0f}"))
        self.valeurs["puissance"].set(fmt("puissance", "{:.0f}"))
        self.valeurs["fc"].set(fmt("fc", "{:.0f}"))
        self.valeurs["resistance"].set(fmt("resistance", "{:.0f}"))
        self.valeurs["duree"].set(hms(s.duree) if s else "--")
        self.valeurs["distance"].set(f"{s.distance / 1000:.2f}" if s else "--")
        self.valeurs["calories"].set(f"{s.calories:.0f}" if s else "--")

    # ------------------------------------------------- zoom du graphique
    def _redessiner(self) -> None:
        """Redessine ce que le graphique montrait : la seance en cours, ou une seance de l'historique."""
        if self.seance or not self.graphe_histo:
            self._dessiner()
        else:
            self._dessiner(*self.graphe_histo)

    def _zoomer(self, facteur: float, pivot: float | None = None) -> None:
        """facteur < 1 rapproche, > 1 eloigne ; pivot = point (0 a 1 sur l'axe entier) qui reste en place."""
        v0, v1 = self.vue
        largeur = v1 - v0
        if pivot is None:  # boutons : autour de la position actuelle en seance, sinon du centre
            pivot = self.position_graphe if self.seance and v0 <= self.position_graphe <= v1 else (v0 + v1) / 2
        nouvelle = max(0.02, min(1.0, largeur * facteur))
        v0 = max(0.0, min(1.0 - nouvelle, pivot - (pivot - v0) / largeur * nouvelle))
        self.vue = (v0, v0 + nouvelle)
        self.vue_suivie = True
        self._redessiner()

    def _vue_entiere(self) -> None:
        self.vue, self.vue_suivie = (0.0, 1.0), True
        self._redessiner()

    def _molette_graphe(self, e) -> None:
        g, d = 12, self.graphe.winfo_width() - 12
        v0, v1 = self.vue
        self._zoomer(0.8 if e.delta > 0 else 1.25, v0 + (v1 - v0) * min(1.0, max(0.0, (e.x - g) / max(d - g, 1))))

    def _glisser_graphe(self, e) -> None:
        """Deplace la vue zoomee en faisant glisser la souris."""
        v0, v1 = self.vue
        largeur = v1 - v0
        v0 = max(0.0, min(1.0 - largeur, v0 - (e.x - self._x_glisse) / max(self.graphe.winfo_width() - 24, 1) * largeur))
        self._x_glisse = e.x
        if (v0, v0 + largeur) != self.vue:
            self.vue, self.vue_suivie = (v0, v0 + largeur), False  # l'utilisateur a choisi sa vue : on ne suit plus
            self._redessiner()

    def _dessiner(self, points: list[tuple] | None = None, programme: S.Programme | None = None) -> None:
        """Trace puissance, cadence, cardio et resistance de la seance (ou d'une seance de l'historique)."""
        c = self.graphe
        c.delete("all")
        if points is None and self.seance:
            points, programme = self.seance.points, self.seance.programme
        elif points is not None:
            self.graphe_histo = (points, programme)
        larg, haut = c.winfo_width(), c.winfo_height()
        if not points or larg < 50:
            c.create_text(larg / 2, haut / 2, fill=DISCRET, text="Le graphique de la séance s'affichera ici")
            return
        g, d, h, b = 12, larg - 12, 26, haut - 12
        en_direct = self.seance is not None and points is self.seance.points
        trajet = self.seance.trajet if en_direct else None
        # sur un trajet l'axe horizontal est la distance (les courbes se posent sur le profil), sinon le temps
        col_x = 6 if trajet else 0
        total = trajet.longueur if trajet else max(programme.duree if programme else 0, points[-1][0], 60)
        res_max = max([self.appareil.res_max if self.appareil else 16] + [p[5] or 0 for p in points])

        v0, v1 = self.vue
        if en_direct:  # vue zoomee : elle suit la position tant qu'on ne l'a pas deplacee a la main
            self.position_graphe = min(1.0, (self.seance.distance if trajet else points[-1][0]) / total)
            largeur = v1 - v0
            if self.vue_suivie and largeur < 1 and not v0 <= self.position_graphe <= v1 - 0.1 * largeur:
                v0 = max(0.0, min(1.0 - largeur, self.position_graphe - 0.6 * largeur))
                v1 = v0 + largeur
                self.vue = (v0, v1)
        debut_vu, fin_vu = v0 * total, v1 * total

        def x(t: float) -> float:
            return g + (d - g) * (min(t, total) / total - v0) / (v1 - v0)

        if trajet:
            self._fond_profil(c, trajet, x, h, b, debut_vu, fin_vu)
        if programme:  # profil prevu, en fond
            t = 0
            for duree, res in programme.etapes:
                y = b - (b - h) * res / res_max
                if t < fin_vu and t + duree > debut_vu:
                    c.create_rectangle(x(max(t, debut_vu)), y, x(min(t + duree, fin_vu)), b, fill="#262e3a", outline="")
                t += duree
        marge = (fin_vu - debut_vu) * 0.02
        visibles = [p for p in points if debut_vu - marge <= p[col_x] <= fin_vu + marge]
        pas = max(1, len(visibles) // max(1, int(d - g)))
        etroit = d - g < 520  # graphique reduit (a cote de la video) : legende en colonne, pas de plage affichee
        series = (("resistance", 5, res_max), ("fc", 4, 200), ("cadence", 2, 140),
                  ("puissance", 3, max(100, max(p[3] or 0 for p in points) * 1.15)))
        for n, (nom, colonne, maxi) in enumerate(series):
            coords = []
            for p in visibles[::pas]:
                if p[colonne] is not None:
                    coords += [x(p[col_x]), b - (b - h) * min(p[colonne], maxi) / maxi]
            if len(coords) >= 4:
                c.create_line(*coords, fill=COULEURS[nom], width=2 if nom != "resistance" else 1)
            c.create_text(g + 4 + n * (100 if etroit is False else 0), 12 + (0 if etroit is False else n * 14), anchor="w",
                          fill=COULEURS[nom], text="— " + nom, font=("Segoe UI", 9))

        def unite(v: float) -> str:
            return f"{v / 1000:.1f} km" if trajet else hms(v)

        if not etroit or (v0, v1) != (0.0, 1.0):
            c.create_text(d - 96, 12, anchor="e", fill=DISCRET, font=("Segoe UI", 9),
                          text=unite(total) if (v0, v1) == (0.0, 1.0) else f"{unite(debut_vu)} → {unite(fin_vu)}")
        if (v0, v1) != (0.0, 1.0):  # reglette : ou se trouve la vue dans l'ensemble
            c.create_line(g, haut - 4, d, haut - 4, fill="#2a323f", width=3)
            c.create_line(g + (d - g) * v0, haut - 4, g + (d - g) * v1, haut - 4, fill=DISCRET, width=3)
        if en_direct and not trajet and v0 <= self.position_graphe <= v1:
            # repere « vous etes ici » (sur un trajet, _fond_profil le dessine)
            c.create_line(x(points[-1][0]), h, x(points[-1][0]), b, fill=TEXTE, dash=(3, 3))

    def _fond_profil(self, c: tk.Canvas, t, x, h: float, b: float, debut_vu: float, fin_vu: float) -> None:
        """Fond du graphique pendant un trajet : profil d'altitude, partie parcourue coloree, position."""
        fait = min(self.seance.distance, t.longueur)
        ensemble = t.profil(300)  # echelle verticale : toujours celle du trajet entier
        mini = min(a for _, a in ensemble)
        etendue = max(max(a for _, a in ensemble) - mini, 20)
        pts = [(dist, t.altitude_a(dist)) for dist in (debut_vu + (fin_vu - debut_vu) * k / 299 for k in range(300))]

        def y(alt: float) -> float:
            return b - (b - h) * 0.85 * (alt - mini) / etendue - 4

        def tranche(debut: float, fin: float, couleur: str) -> None:
            debut, fin = max(debut, debut_vu), min(fin, fin_vu)
            if fin <= debut:
                return
            partie = [(debut, t.altitude_a(debut)), *[p for p in pts if debut < p[0] < fin], (fin, t.altitude_a(fin))]
            c.create_polygon(x(debut), b, *[v for dist, alt in partie for v in (x(dist), y(alt))], x(fin), b,
                             fill=couleur, outline="")

        tranche(fait, t.longueur, "#2a323f")  # reste a parcourir : gris, sans devoiler la difficulte
        for debut, fin, cat in t.troncons():
            if debut >= fait:
                break
            tranche(debut, min(fin, fait), self._assombrir(T.CATEGORIES[cat][1]))
        if not debut_vu <= fait <= fin_vu:
            return
        xf, yf = x(fait), y(t.altitude_a(fait))
        a_gauche = xf < (x(debut_vu) + x(fin_vu)) / 2
        c.create_line(xf, h, xf, b, fill=TEXTE, width=2)
        c.create_oval(xf - 6, yf - 6, xf + 6, yf + 6, fill="#27a85d", outline=TEXTE, width=2)
        c.create_text(xf + 10 if a_gauche else xf - 10, h + 8, fill=TEXTE, font=("Segoe UI", 9),
                      anchor="w" if a_gauche else "e", text=f"km {fait / 1000:.2f} · {t.altitude_a(fait):.0f} m")

    @staticmethod
    def _assombrir(couleur: str, part: float = 0.45) -> str:
        """Melange une couleur avec le fond, pour que les courbes restent lisibles par-dessus."""
        fond = (0x1f, 0x26, 0x30)
        rvb = [int(couleur[i:i + 2], 16) for i in (1, 3, 5)]
        return "#" + "".join(f"{round(v * part + f * (1 - part)):02x}" for v, f in zip(rvb, fond))

    # ---------------------------------------------------- onglet programmes
    def _onglet_programmes(self, onglets: ttk.Notebook) -> None:
        page = ttk.Frame(onglets, padding=10)
        onglets.add(page, text="Programmes")
        gauche = ttk.Frame(page)
        gauche.pack(side="left", fill="y")
        self.liste_prog = tk.Listbox(gauche, width=34, bg=CARTE, fg=TEXTE, selectbackground="#2f4b6e",
                                     highlightthickness=0, borderwidth=0, exportselection=False, font=("Segoe UI", 10))
        self.liste_prog.pack(fill="y", expand=True)
        self.liste_prog.bind("<<ListboxSelect>>", lambda _e: self._montrer_programme())
        ttk.Button(gauche, text="Nouveau", command=self._nouveau_programme).pack(fill="x", pady=(8, 0))

        droite = ttk.Frame(page, padding=(14, 0))
        droite.pack(side="left", fill="both", expand=True)
        ttk.Label(droite, text="Nom du programme").pack(anchor="w")
        self.nom_prog = ttk.Entry(droite)
        self.nom_prog.pack(fill="x", pady=(2, 10))
        ttk.Label(droite, text="Étapes : une par ligne, « minutes résistance » (ex. 5 3, ou 0.5 10 pour 30 s). "
                               "« x10 » en fin de ligne groupe la ligne avec la suivante et répète les deux 10 fois.",
                  style="Discret.TLabel", wraplength=560, justify="left").pack(anchor="w")
        self.texte_prog = tk.Text(droite, height=16, bg=CARTE, fg=TEXTE, insertbackground=TEXTE,
                                  borderwidth=0, font=("Consolas", 11))
        self.texte_prog.pack(fill="both", expand=True, pady=6)
        boutons = ttk.Frame(droite)
        boutons.pack(fill="x")
        ttk.Button(boutons, text="Enregistrer", style="Go.TButton", command=self._enregistrer_programme).pack(side="left")
        ttk.Button(boutons, text="Supprimer", command=self._supprimer_programme).pack(side="left", padx=6)
        self.resume_prog = tk.StringVar()
        ttk.Label(boutons, textvariable=self.resume_prog, style="Discret.TLabel").pack(side="left", padx=10)
        self._maj_liste_programmes()

    def _maj_liste_programmes(self) -> None:
        choisi = self.choix_programme.get()
        valeurs = ["Séance libre", *[f"{p.nom} ({hms(p.duree)})" for p in self.programmes],
                   *[f"Trajet : {t.nom} ({t.longueur / 1000:.1f} km)" for t in self._trajets_proposes()]]
        self.choix_programme.configure(values=valeurs)
        if choisi in valeurs:
            self.choix_programme.set(choisi)
        else:
            self.choix_programme.current(0)
        if hasattr(self, "liste_prog"):
            self.liste_prog.delete(0, "end")
            for p in self.programmes:
                self.liste_prog.insert("end", p.nom)

    def _montrer_programme(self) -> None:
        choix = self.liste_prog.curselection()
        if not choix:
            return
        p = self.programmes[choix[0]]
        self.nom_prog.delete(0, "end")
        self.nom_prog.insert(0, p.nom)
        self.texte_prog.delete("1.0", "end")
        self.texte_prog.insert("1.0", "\n".join(f"{d / 60:g} {r}" for d, r in p.etapes))
        self.resume_prog.set(f"{len(p.etapes)} étapes, {hms(p.duree)}")

    def _nouveau_programme(self) -> None:
        self.liste_prog.selection_clear(0, "end")
        self.nom_prog.delete(0, "end")
        self.nom_prog.insert(0, "Mon programme")
        self.texte_prog.delete("1.0", "end")
        self.texte_prog.insert("1.0", "5 3\n1 8 x5\n1 3\n5 2")
        self.resume_prog.set("")

    def _lire_etapes(self) -> list[tuple[int, int]]:
        """Analyse le texte ; « x N » repete la ligne et la suivante N fois."""
        lignes = [l.split() for l in self.texte_prog.get("1.0", "end").replace(",", ".").splitlines() if l.strip()]
        etapes, i = [], 0
        while i < len(lignes):
            mots = lignes[i]
            un = (round(float(mots[0]) * 60), int(float(mots[1])))
            if len(mots) >= 3 and mots[2].lower().startswith("x"):
                fois = int(mots[2][1:] or mots[3])
                bloc = [un]
                if i + 1 < len(lignes):
                    i += 1
                    bloc.append((round(float(lignes[i][0]) * 60), int(float(lignes[i][1]))))
                etapes += bloc * fois
            else:
                etapes.append(un)
            i += 1
        if not etapes or any(d <= 0 or r < 0 for d, r in etapes):
            raise ValueError
        return etapes

    def _enregistrer_programme(self) -> None:
        nom = self.nom_prog.get().strip()
        try:
            etapes = self._lire_etapes()
        except (ValueError, IndexError):
            messagebox.showerror("Programme", "Format invalide : chaque ligne doit être « minutes résistance ».")
            return
        if not nom:
            messagebox.showerror("Programme", "Donnez un nom au programme.")
            return
        nouveau = S.Programme(nom, etapes)
        existants = [n for n, p in enumerate(self.programmes) if p.nom == nom]
        if existants:
            self.programmes[existants[0]] = nouveau
        else:
            self.programmes.append(nouveau)
        S.enregistrer_programmes(self.programmes)
        self._maj_liste_programmes()
        self.resume_prog.set(f"Enregistré : {len(etapes)} étapes, {hms(nouveau.duree)}")

    def _supprimer_programme(self) -> None:
        choix = self.liste_prog.curselection()
        if choix and messagebox.askyesno("Programme", f"Supprimer « {self.programmes[choix[0]].nom} » ?"):
            del self.programmes[choix[0]]
            S.enregistrer_programmes(self.programmes)
            self._maj_liste_programmes()

    # ---------------------------------------------------- onglet historique
    def _onglet_historique(self, onglets: ttk.Notebook) -> None:
        page = ttk.Frame(onglets, padding=10)
        onglets.add(page, text="Historique")
        colonnes = [("date", "Date", 150), ("duree", "Durée", 80), ("distance", "Distance", 90), ("kcal", "kcal", 70),
                    ("puissance", "Puiss. moy.", 90), ("cadence", "Cad. moy.", 90), ("fc", "FC moy.", 80),
                    ("programme", "Programme", 240)]
        self.table = ttk.Treeview(page, columns=[c[0] for c in colonnes], show="headings", selectmode="browse")
        for cle, titre, largeur in colonnes:
            self.table.heading(cle, text=titre)
            self.table.column(cle, width=largeur, anchor="w" if cle in ("date", "programme") else "e")
        self.table.pack(fill="both", expand=True)
        bas = ttk.Frame(page)
        bas.pack(fill="x", pady=(8, 0))
        ttk.Button(bas, text="Voir le graphique", command=self._voir_seance).pack(side="left")
        ttk.Button(bas, text="Exporter en TCX (Strava…)", command=self._exporter).pack(side="left", padx=6)
        ttk.Button(bas, text="Supprimer", command=self._supprimer_seance).pack(side="left")
        self.cumul = tk.StringVar()
        ttk.Label(bas, textvariable=self.cumul, style="Discret.TLabel").pack(side="right")
        self._onglets = onglets
        self._maj_historique()

    def _maj_historique(self) -> None:
        if not hasattr(self, "table"):
            return
        self.table.delete(*self.table.get_children())
        lignes = S.lister_seances()
        for ident, debut, duree, distance, kcal, puissance, cadence, fc, programme in lignes:
            self.table.insert("", "end", iid=str(ident), values=(
                datetime.fromisoformat(debut).strftime("%d/%m/%Y %H:%M"), hms(duree), f"{distance / 1000:.2f} km",
                f"{kcal:.0f}", f"{puissance:.0f} W" if puissance else "–", f"{cadence:.0f}" if cadence else "–",
                f"{fc:.0f}" if fc else "–", programme or "Séance libre"))
        self.cumul.set(f"{len(lignes)} séances · {hms(sum(l[2] for l in lignes))} · "
                       f"{sum(l[3] for l in lignes) / 1000:.1f} km · {sum(l[4] for l in lignes):.0f} kcal")

    def _selection(self) -> int | None:
        choix = self.table.selection()
        if not choix:
            messagebox.showinfo("Historique", "Sélectionnez d'abord une séance.")
            return None
        return int(choix[0])

    def _voir_seance(self) -> None:
        ident = self._selection()
        if ident is None:
            return
        if self.seance:
            messagebox.showinfo("Historique", "Terminez la séance en cours pour afficher une ancienne séance.")
            return
        self._onglets.select(0)
        self.update_idletasks()
        self.vue, self.vue_suivie = (0.0, 1.0), True
        self._dessiner(points=S.points_seance(ident))

    def _exporter(self) -> None:
        ident = self._selection()
        if ident is None:
            return
        chemin = filedialog.asksaveasfilename(defaultextension=".tcx", filetypes=[("Fichier TCX", "*.tcx")],
                                              initialfile=f"seance_{ident}.tcx")
        if chemin:
            S.exporter_tcx(ident, chemin)
            self.message.set(f"Séance exportée : {chemin}")

    def _supprimer_seance(self) -> None:
        ident = self._selection()
        if ident is not None and messagebox.askyesno("Historique", "Supprimer définitivement cette séance ?"):
            S.supprimer_seance(ident)
            self._maj_historique()

    # -------------------------------------------------------------- sortie
    def _quitter(self) -> None:
        if self.seance:
            if not messagebox.askyesno("Quitter", "Terminer et enregistrer la séance en cours, puis quitter ?"):
                return
            self._terminer()
        if self.appareil:
            try:
                self.ble.soumettre(self.appareil.deconnecter()).result(timeout=3)
            except Exception:
                pass
        self.destroy()


def lancer() -> None:
    Application().mainloop()
