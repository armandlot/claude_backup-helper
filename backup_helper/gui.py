"""Interface : checklist, synchronisation, réglages."""
from __future__ import annotations

import os
import queue
import subprocess
import sys
import threading
import tkinter as tk
from datetime import datetime
from tkinter import filedialog, messagebox, simpledialog, ttk

from . import fsutil, google, scan, sync, transfer
from .store import Store

BG, CARD, INK, MUTED, LINE = "#f5f6f8", "#ffffff", "#1d2530", "#5d6878", "#d9dee6"
ACCENT, GOOD, WARN, BAD = "#2457a6", "#1b7a43", "#9a5b00", "#b3261e"
MAX_ROWS = 1000

NO_SCAN = "Choisis un disque ou un dossier, puis clique sur « Scanner »."
KIND_LABEL = {
    sync.MISSING: "Fichiers manquants, à copier",
    sync.OUTDATED: "Fichiers périmés, à mettre à jour",
    sync.EXPORT: "Google Docs à exporter en Word / Excel",
    sync.EXTRA: "En plus ici, absents de la cible (cocher pour les y recopier)",
    sync.NEWER: "Plus récents ici que dans la cible (cocher pour mettre la cible à jour)",
    sync.DAMAGED: "Même date mais contenu différent, à examiner (cocher pour reprendre la cible)",
}
KIND_ORDER = list(KIND_LABEL)


def when(ns: int) -> str:
    try:
        return datetime.fromtimestamp(ns / 1e9).strftime("%d/%m/%Y") if ns else ""
    except (OSError, OverflowError, ValueError):
        return ""


def nice_iso(iso: str) -> str:
    return datetime.fromisoformat(iso).strftime("%d/%m/%Y %H:%M") if iso else ""


def label_of(i: int, support: dict) -> str:
    return "Cible backup" if i == 0 else support["name"]


def number(n: int) -> str:
    return f"{n:,}".replace(",", " ")


class App(tk.Tk):
    def __init__(self, store: Store | None = None):
        super().__init__()
        self.store = store or Store()
        self.title("Assistant de sauvegarde")
        self.geometry("1120x740")
        self.minsize(900, 600)
        self.configure(bg=BG)
        self.checklist = scan.Checklist(self.store.state["marks"], self.store.config["ignored"])
        self.google: google.Google | None = None
        self.reports: dict[str, sync.Report] = {}
        self.bases: dict[str, str] = {}
        self.queue: queue.Queue = queue.Queue()
        self.cancel = threading.Event()
        self.busy = False
        self.live = None
        self.closing = False
        self.job_buttons: list[ttk.Button] = []
        self._style()
        self._build()
        self.protocol("WM_DELETE_WINDOW", self._close)
        self.after(100, self._poll)
        self.after(200, self._startup)

    # --- mise en page ------------------------------------------------------
    def _style(self):
        s = ttk.Style(self)
        s.theme_use("clam")
        font = ("Segoe UI", 10)
        s.configure(".", font=font, background=BG, foreground=INK, bordercolor=LINE,
                    lightcolor=BG, darkcolor=BG)
        s.configure("Card.TFrame", background=CARD)
        s.configure("Card.TLabel", background=CARD)
        s.configure("Muted.TLabel", foreground=MUTED)
        s.configure("Title.TLabel", font=("Segoe UI", 12, "bold"))
        s.configure("TButton", padding=(12, 6), background=CARD)
        s.map("TButton", background=[("disabled", BG), ("active", "#e8edf5")],
              foreground=[("disabled", "#98a1ae")])
        s.configure("Main.TButton", background=ACCENT, foreground="#ffffff")
        s.map("Main.TButton", background=[("disabled", "#b9c4d6"), ("active", "#1b4484")],
              foreground=[("disabled", "#ffffff")])
        s.configure("TNotebook", background=BG, borderwidth=0)
        s.configure("TNotebook.Tab", padding=(18, 8), background=BG)
        s.map("TNotebook.Tab", background=[("selected", CARD)], padding=[("selected", (18, 8))],
              expand=[("selected", (0, 0, 0, 0))])
        for bar in ("Vertical.TScrollbar", "Horizontal.TProgressbar"):
            s.configure(bar, troughcolor=BG, background="#c3cddb", bordercolor=LINE)
        s.map("Vertical.TScrollbar", background=[("disabled", BG)])
        s.map("TCombobox", fieldbackground=[("readonly", CARD)])
        s.configure("Treeview", rowheight=27, background=CARD, fieldbackground=CARD)
        s.configure("Treeview.Heading", font=("Segoe UI", 9, "bold"), padding=6, background="#e9edf3")
        s.map("Treeview", background=[("selected", "#d6e2f5")], foreground=[("selected", INK)])
        self.option_add("*TCombobox*Listbox.font", font)

    def _build(self):
        bottom = ttk.Frame(self, padding=(14, 6, 14, 10))
        bottom.pack(side="bottom", fill="x")
        self.stop = ttk.Button(bottom, text="Interrompre", command=self.cancel.set, state="disabled")
        self.stop.pack(side="right")
        self.bar = ttk.Progressbar(bottom, mode="indeterminate", length=130)
        self.bar.pack(side="right", padx=10)
        self.status = ttk.Label(bottom, text="Prêt.", style="Muted.TLabel", width=20)
        self.status.pack(side="left", fill="x", expand=True)
        self.tabs = ttk.Notebook(self)
        self.tabs.pack(fill="both", expand=True, padx=14, pady=(12, 0))
        self._build_checklist()
        self._build_sync()
        self._build_settings()

    def _tab(self, title):
        f = ttk.Frame(self.tabs, padding=14)
        self.tabs.add(f, text=title)
        return f

    def _button(self, parent, text, command, main=False, **pack):
        b = ttk.Button(parent, text=text, command=command, style="Main.TButton" if main else "TButton")
        b.pack(**({"side": "left", "padx": (0, 8)} | pack))
        self.job_buttons.append(b)
        return b

    @staticmethod
    def _table(parent, columns, tree_title, tree_width):
        box = ttk.Frame(parent)
        box.pack(fill="both", expand=True, pady=(10, 0))
        t = ttk.Treeview(box, columns=[c[0] for c in columns], selectmode="browse")
        t.heading("#0", text=tree_title, anchor="w")
        t.column("#0", width=tree_width, stretch=True)
        for key, title, width, anchor in columns:
            t.heading(key, text=title, anchor=anchor)
            t.column(key, width=width, anchor=anchor, stretch=False)
        sb = ttk.Scrollbar(box, command=t.yview)
        t.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        t.pack(side="left", fill="both", expand=True)
        return t

    def _build_checklist(self):
        f = self._tab("1. Trier un disque")
        top = ttk.Frame(f)
        top.pack(fill="x")
        ttk.Label(top, text="Cible backup :").pack(side="left")
        self.target_label = ttk.Label(top, font=("Segoe UI", 10, "bold"))
        self.target_label.pack(side="left", padx=(6, 12))
        self._button(top, "Changer…", lambda: self.pick_support(0))
        line = ttk.Frame(f)
        line.pack(fill="x", pady=(10, 0))
        ttk.Label(line, text="Disque ou dossier à scanner :").pack(side="left", padx=(0, 6))
        self.source = ttk.Combobox(line, width=44, postcommand=self._list_sources)
        self.source.pack(side="left", padx=(0, 8))
        self._button(line, "Parcourir…", self.pick_source)
        self._button(line, "Scanner", self.start_scan, main=True)
        bar = ttk.Frame(f)
        bar.pack(fill="x", pady=(12, 0))
        self.transfer_btn = self._button(bar, "Transférer la sélection…", self.start_transfer, main=True)
        self._button(bar, "Marquer déjà sauvegardé / annuler", self.toggle_done)
        self._button(bar, "Toujours ignorer / rétablir", self.toggle_ignore)
        self._button(bar, "Ouvrir", self.open_folder)
        self.filter = ttk.Combobox(bar, values=["À traiter", "Tout", "Ignorés"], state="readonly", width=11)
        self.filter.set("À traiter")
        self.filter.pack(side="right")
        self.filter.bind("<<ComboboxSelected>>", lambda e: self.fill_checklist())
        ttk.Label(bar, text="Afficher").pack(side="right", padx=6)
        self.check_info = ttk.Label(f, text=NO_SCAN, wraplength=1040)
        self.check_info.pack(anchor="w", pady=(10, 0))
        ttk.Label(f, text="Clic sur un dossier : déplier ou replier. Clic sur un fichier : cocher ou décocher. "
                          "Double clic : ouvrir dans l'Explorateur.", style="Muted.TLabel",
                  font=("Segoe UI", 9)).pack(side="bottom", anchor="w", pady=(6, 0))
        self.tree = self._table(f, [
            ("pick", "Transférer", 90, "center"), ("state", "État", 170, "w"),
            ("total", "Fichiers", 80, "e"), ("size", "Taille", 90, "e"),
            ("latest", "Modifié le", 100, "e")], "Dossiers et fichiers", 430)
        for tag, color in ((scan.DONE, GOOD), (scan.PARTIAL, WARN), (scan.IGNORED, MUTED)):
            self.tree.tag_configure(tag, foreground=color)
        self.tree.bind("<<TreeviewOpen>>", lambda e: self._expand(self.tree.focus()))
        self.tree.bind("<ButtonPress-1>", self._tree_press)
        self.tree.bind("<ButtonRelease-1>", self._tree_release)
        self.tree.bind("<Double-Button-1>", self._tree_double)
        self.tree.bind("<Triple-Button-1>", lambda e: "break")
        self._pressed = ""  # ligne où le clic en cours a commencé
        self._undo = None   # annule le simple clic si un second suit
        self.tree.bind("<space>", lambda e: self.toggle_pick(self.tree.focus()) or "break")
        # ligne -> (dossier, nom du fichier ou None)
        self.lines: dict[str, tuple] = {}

    def _build_sync(self):
        f = self._tab("2. Synchronisation des supports")
        self.cards = ttk.Frame(f)
        self.cards.pack(fill="x", pady=(0, 12))
        bar = ttk.Frame(f)
        bar.pack(fill="x")
        self._button(bar, "Vérifier les supports", self.start_verify, main=True)
        self.copy_btn = self._button(bar, "Copier les éléments cochés", self.start_copy)
        self.google_btn = self._button(bar, "Connecter Google", self.start_google)
        self.deep = tk.BooleanVar()
        ttk.Checkbutton(bar, text="Contrôle complet du contenu (plus long)", variable=self.deep).pack(side="left")
        self.sync_info = ttk.Label(f, text="Branche tes disques, puis lance une vérification.")
        self.sync_info.pack(anchor="w", pady=(10, 0))
        self.diff = self._table(f, [("size", "Taille", 100, "e")], "Écarts", 700)
        self.diff.tag_configure("group", font=("Segoe UI", 10, "bold"))
        self.diff.tag_configure("error", foreground=BAD)
        self.diff.bind("<<TreeviewOpen>>", lambda e: self._expand_diff(self.diff.focus()))
        self.diff.bind("<ButtonRelease-1>", self._diff_click)
        self.diff.bind("<space>", lambda e: self._toggle_action(self.diff.focus()) or "break")
        self.groups: dict[str, list] = {}
        self.rows: dict[str, sync.Action] = {}

    def _build_settings(self):
        f = self._tab("3. Réglages")
        head = ttk.Frame(f)
        head.pack(fill="x")
        ttk.Label(head, text="Cible et disques de sauvegarde", style="Title.TLabel").pack(side="left")
        self._button(head, "Ajouter un disque de sauvegarde…", self.add_support, side="right")
        ttk.Label(f, text="La cible backup contient tous tes fichiers rangés. Les disques de sauvegarde en reçoivent une copie : "
                          "n'y mets pas les disques à trier.",
                  style="Muted.TLabel").pack(anchor="w", pady=(0, 6))
        self.support_grid = ttk.Frame(f)
        self.support_grid.pack(fill="x")
        self.support_grid.columnconfigure(1, weight=1)
        self.support_buttons: list[ttk.Button] = []
        lists = ttk.Frame(f)
        lists.pack(fill="both", expand=True, pady=(14, 0))
        self.lists = {}
        for col, (key, title, hint, add) in enumerate((
                ("roots", "Dossiers de la cible", "Se limiter à ceux-ci. Vide : toute la cible.", self.add_root),
                ("ignored", "Dossiers ignorés", "Jamais proposés pendant le tri.", self.add_ignored),
                ("scan_skip", "Noms exclus du tri", "« \\Nom » : seulement à la racine.",
                 lambda: self.add_name("scan_skip")),
                ("always_skip", "Noms exclus partout", "Tri et synchronisation. « * » admis.",
                 lambda: self.add_name("always_skip")))):
            lists.columnconfigure(col, weight=1, uniform="l")
            box = ttk.Frame(lists)
            box.grid(row=0, column=col, sticky="nsew", padx=(0 if col == 0 else 10, 0))
            ttk.Label(box, text=title, style="Title.TLabel").pack(anchor="w")
            ttk.Label(box, text=hint, style="Muted.TLabel", font=("Segoe UI", 9)).pack(anchor="w")
            btns = ttk.Frame(box)
            btns.pack(side="bottom", fill="x", pady=(6, 0))
            self._button(btns, "Ajouter…", add)
            self._button(btns, "Retirer", lambda k=key: self.remove_item(k))
            lb = tk.Listbox(box, height=6, width=10, relief="flat", highlightthickness=1, highlightbackground=LINE,
                            bg=CARD, fg=INK, font=("Segoe UI", 10), selectbackground="#d6e2f5",
                            selectforeground=INK, exportselection=False)
            lb.pack(fill="both", expand=True, pady=(6, 0))
            self.lists[key] = lb
        lists.rowconfigure(0, weight=1)
        g = ttk.Frame(f)
        g.pack(fill="x", pady=(16, 0))
        ttk.Label(g, text="Export des Google Docs", style="Title.TLabel").pack(anchor="w")
        self.client_label = ttk.Label(g, style="Muted.TLabel")
        self.client_label.pack(side="left", pady=6)
        self._button(g, "Choisir le fichier client Google…", self.pick_client, side="right")

    # --- tâches de fond ----------------------------------------------------
    def run_job(self, label, work, done, live=None):
        """`work(progress)` tourne dans un fil ; `done(resultat)` dans l'interface."""
        if self.busy:
            return
        self.busy = True
        self.live = live
        self.cancel.clear()
        for b in self.job_buttons + self.support_buttons:
            b.configure(state="disabled")
        self.stop.configure(state="normal")
        self.bar.start(12)
        self.status.configure(text=label)
        if live:
            live.configure(text=label)

        def target():
            try:
                self.queue.put(("done", done, work(lambda m: self.queue.put(("progress", m)))))
            except fsutil.Cancelled:
                self.queue.put(("cancelled",))
            except Exception as e:
                self.queue.put(("error", str(e) or type(e).__name__))
        threading.Thread(target=target, daemon=True).start()

    def _poll(self):
        try:
            self._handle_queue()
        except Exception as e:  # une erreur d'affichage ne doit pas figer la fenêtre
            if not self.closing:
                messagebox.showerror("Assistant de sauvegarde", f"Erreur inattendue : {e}")
        finally:
            if not self.closing or self.busy:
                self.after(100, self._poll)

    def _handle_queue(self):
        message, end = None, None
        try:
            while end is None:
                item = self.queue.get_nowait()
                if item[0] == "progress":
                    message = item[1]
                else:
                    end = item
        except queue.Empty:
            pass
        if message:
            self.status.configure(text=message)
            if self.live:
                self.live.configure(text=message)
        if end:
            self.busy = False
            self.bar.stop()
            self.stop.configure(state="disabled")
            for b in self.job_buttons + self.support_buttons:
                b.configure(state="normal")
            self.refresh_cards()
            if self.closing:
                self.destroy()
                return
            self.status.configure(text={"cancelled": "Interrompu.", "error": "Échec."}.get(end[0], "Terminé."))
            if self.live and end[0] != "done":
                self.live.configure(text=self.status.cget("text"))
            if end[0] == "error":
                messagebox.showerror("Assistant de sauvegarde", end[1])
            elif end[0] == "done":
                end[1](end[2])

    def _close(self):
        if not self.busy:
            self.destroy()
        elif messagebox.askyesno("Quitter ?", "Une opération est en cours. L'interrompre et quitter ?"):
            self.closing = True
            self.cancel.set()

    def _startup(self):
        for w in self.store.warnings:
            messagebox.showwarning("Réglages", w)
        self.source.set(self.store.config["scan_path"] or next(
            (d for d, _ in fsutil.available_drives()), ""))
        self.refresh_settings()
        self.refresh_cards()
        self.store.save_config()

    @property
    def target_name(self):
        return self.store.config["supports"][0]["name"]

    def roots(self):
        """Dossiers concernés, relatifs à la cible ; toute la cible par défaut."""
        return list(self.store.config["roots"]) or [""]

    def name_filter(self, scanning=False):
        c = self.store.config
        return fsutil.NameFilter(c["always_skip"], c["scan_skip"] if scanning else [])

    def locate_all(self) -> dict[str, str]:
        out = {}
        for s in self.store.config["supports"]:
            p = fsutil.locate(s["path"], s["serial"])
            if p:
                out[s["name"]] = p
        return out

    def refresh_cards(self):
        self.bases = self.locate_all()
        path = self.store.config["supports"][0]["path"]
        self.target_label.configure(
            text=(path + ("" if self.target_name in self.bases else "  (non accessible)")) if path else "non choisie",
            foreground=INK if self.target_name in self.bases else BAD)
        for w in self.cards.winfo_children():
            w.destroy()
        for i in range(self.cards.grid_size()[0]):
            self.cards.columnconfigure(i, weight=0, uniform="")
        for i, s in enumerate(self.store.config["supports"]):
            self.cards.columnconfigure(i, weight=1, uniform="c")
            card = ttk.Frame(self.cards, style="Card.TFrame", padding=12)
            card.grid(row=0, column=i, sticky="nsew", padx=(0 if i == 0 else 10, 0))
            name = s["name"]
            ttk.Label(card, text=label_of(i, s),
                      style="Card.TLabel", font=("Segoe UI", 11, "bold")).pack(anchor="w")
            text, color = self.support_status(i, name, s["path"])
            ttk.Label(card, text=text, style="Card.TLabel", foreground=color,
                      wraplength=300).pack(anchor="w", pady=(4, 0))
            last = self.store.state["last_ok"].get(name)
            if i:
                ttk.Label(card, text="Dernière vérification sans écart : " + (nice_iso(last) or "jamais"),
                          style="Card.TLabel", foreground=MUTED, font=("Segoe UI", 9)).pack(anchor="w")

    def support_status(self, i, name, path):
        if not path:
            return "À configurer dans les réglages", WARN
        if name not in self.bases:
            return "Non connecté", MUTED
        rep = self.reports.get(name)
        if i == 0:
            return f"Connecté – {self.bases[name]}", GOOD
        if rep is None:
            return f"Connecté, à vérifier – {self.bases[name]}", INK
        if rep.complete:
            extra = len(rep.actions)
            return "✔ Complet et synchronisé" + (f" (+ {number(extra)} fichiers en plus)" if extra else ""), GOOD
        n = sum(a.kind != sync.EXTRA for a in rep.actions)
        parts = [f"{number(n)} écart(s)"] if n else []
        if rep.unverified:
            parts.append(f"{len(rep.unverified)} export(s) Google à vérifier")
        if rep.errors:
            parts.append(f"{len(rep.errors)} erreur(s) de lecture")
        return "Incomplet : " + ", ".join(parts), BAD

    # --- tri d'un disque --------------------------------------------------
    def _list_sources(self):
        self.source.configure(values=[d + (f"   ({label})" if label else "")
                                      for d, label in fsutil.available_drives()])

    def _source_path(self):
        text = self.source.get().strip().strip('"')
        for d, label in fsutil.available_drives():
            if label and text == f"{d}   ({label})":
                return d
        return text + "\\" if fsutil.WINDOWS and len(text) == 2 and text[1] == ":" else text

    def pick_source(self):
        if p := self._ask_dir("Disque ou dossier à scanner"):
            self.source.set(p)

    def start_scan(self):
        path = self._source_path()
        if not path or not os.path.isabs(path) or not os.path.isdir(fsutil.lp(path)):
            messagebox.showinfo("Scan", "Choisis d'abord le disque ou le dossier à scanner.")
            return
        self.refresh_cards()
        target = self.bases.get(self.target_name)
        if target and fsutil.is_inside(path, target):
            messagebox.showinfo("Scan", f"{path}\n\nCet emplacement est dans ta cible backup ({target}). Choisis un autre "
                                        "disque ou dossier à trier, ou change la cible.")
            return
        for s in list(self.store.config["supports"][1:]):
            base = self.bases.get(s["name"])
            if base and fsutil.is_inside(path, base):
                if not messagebox.askyesno(
                        "Disque réglé comme sauvegarde", f"Dans les réglages, « {s['name']} » est placé sur {base}. "
                        "C'est donc un disque qui reçoit une copie de la cible, pas un disque à trier.\n\n"
                        f"Le retirer des disques de sauvegarde et scanner {path} ?\nAucun fichier n'est touché."):
                    return
                self.remove_support(s)
        exclude = list(self.bases.values())
        if target is None and not messagebox.askyesno(
                "Pas de cible", "La cible backup n'est pas choisie ou pas accessible : les fichiers déjà sauvegardés "
                                "ne pourront pas être reconnus.\n\nScanner quand même ?"):
            return
        self.store.config["scan_path"] = path
        self.store.save_config()
        roots, skip, scan_skip = self.roots(), self.name_filter(), self.name_filter(scanning=True)

        def work(p):
            known = sync.index(sync.list_tree(target, roots, True, self.cancel, p, skip)) if target else None
            self.checklist.scan([path], exclude, self.cancel, p, known, scan_skip)

        self.checklist.roots = []
        self.fill_checklist()
        self.run_job("Scan en cours…", work, lambda _: self.fill_checklist(opened={path}), live=self.check_info)

    def _visible(self, node):
        mode = self.filter.get()
        if mode == "Ignorés":
            return node.ignored or any(self._visible(c) for c in node.children)
        if mode == "À traiter":
            return not node.ignored and node.pending > 0
        return node.ignored or node.total > 0

    def _shown_files(self, node):
        mode = self.filter.get()
        if node.ignored or mode == "Ignorés":
            return []
        return sorted(node.todo if mode == "À traiter" else node.files, key=str.casefold)

    def fill_checklist(self, opened=None):
        opened = {fsutil.path_key(p) for p in opened or ()}
        opened |= {fsutil.path_key(n.path) for i, (n, f) in self.lines.items() if f is None and self.tree.item(i, "open")}
        sel = self.lines.get(self.tree.focus())
        self.tree.delete(*self.tree.get_children())
        self.lines.clear()
        for r in self.checklist.roots:
            self._add_node("", r)
        for iid in self.tree.get_children():
            self._reopen(iid, opened, sel)
        self._update_info()

    def _update_info(self):
        roots = [r for r in self.checklist.roots if not r.ignored]
        n, size = sum(r.n_picked for r in roots), sum(r.picked_size for r in roots)
        self.transfer_btn.configure(text=f"Transférer la sélection ({number(n)})…" if n else "Transférer la sélection…")
        if not self.checklist.roots:
            self.check_info.configure(text="⚠ " + "\n".join(self.checklist.errors[:3])
                                      if self.checklist.errors else NO_SCAN)
            return
        total, pending = sum(r.total for r in roots), sum(r.pending for r in roots)
        text = f"{number(total)} fichiers trouvés, {number(total - pending)} déjà sauvegardés, {number(pending)} à traiter."
        if n:
            text += f"  Sélection : {number(n)} fichiers, {fsutil.human(size)}."
        if self.checklist.errors:
            text += f"  ⚠ {number(len(self.checklist.errors))} élément(s) illisible(s), non comptés."
        self.check_info.configure(text=text)

    def _reopen(self, iid, opened, sel):
        if iid not in self.lines:
            return
        node, name = self.lines[iid]
        if sel and sel[0] is node and sel[1] == name:
            self.tree.selection_set(iid)
            self.tree.focus(iid)
        if name is None and fsutil.path_key(node.path) in opened:
            self.tree.item(iid, open=True)
            self._expand(iid)
            for c in self.tree.get_children(iid):
                self._reopen(c, opened, sel)

    def _line_values(self, node, name):
        """(étiquette de couleur, valeurs des colonnes)."""
        if name is not None:
            size, mtime = node.files[name]
            saved = name not in node.todo
            box = "" if saved else "☑" if name in node.picked else "☐"
            return (scan.DONE if saved else scan.TODO,
                    (box, "Sauvegardé" if saved else "À traiter", "", fsutil.human(size), when(mtime)))
        if node.ignored:
            return scan.IGNORED, ("", "Ignoré", "", "", "")
        box = "" if not node.pending else "☐" if not node.n_picked else "☑" if node.n_picked == node.pending else "◪"
        state = "Sauvegardé" if not node.pending else f"{number(node.pending)} à traiter"
        return node.state, (box, state, number(node.total), fsutil.human(node.size), when(node.latest))

    def _add_node(self, parent, node):
        if not self._visible(node):
            return
        name = node.path if node.parent is None else os.path.basename(node.path)
        tag, values = self._line_values(node, None)
        iid = self.tree.insert(parent, "end", text="  📁 " + name, tags=(tag,), values=values)
        self.lines[iid] = node, None
        if any(self._visible(c) for c in node.children) or self._shown_files(node):
            self.tree.insert(iid, "end", text="…")

    def _expand(self, iid):
        if iid not in self.lines:
            return
        node, name = self.lines[iid]
        kids = self.tree.get_children(iid)
        if name is not None or len(kids) != 1 or kids[0] in self.lines:
            return
        self.tree.delete(kids[0])
        for c in sorted(node.children, key=lambda c: c.path.casefold()):
            self._add_node(iid, c)
        files = self._shown_files(node)
        for f in files[:MAX_ROWS]:
            tag, values = self._line_values(node, f)
            self.lines[self.tree.insert(iid, "end", text="  " + f, tags=(tag,), values=values)] = node, f
        if len(files) > MAX_ROWS:
            self.tree.insert(iid, "end", text=f"  … et {number(len(files) - MAX_ROWS)} autres fichiers "
                                              "(cocher le dossier les inclut)")

    def _zone(self, event):
        """(ligne, zone) sous la souris ; zone : « box », « arrow », « name » ou vide."""
        iid = self.tree.identify_row(event.y)
        region = self.tree.identify_region(event.x, event.y)
        if iid not in self.lines or region not in ("tree", "cell"):
            return "", ""
        if self.tree.identify_column(event.x) == "#1":
            return iid, "box"
        return iid, "arrow" if "indicator" in self.tree.identify_element(event.x, event.y) else "name"

    def _tree_press(self, event):
        self._pressed = self._zone(event)[0]
        self._undo = None

    def _tree_release(self, event):
        iid, zone = self._zone(event)
        if not iid or iid != self._pressed or zone == "arrow":  # la flèche est gérée par Tk
            return
        self._pressed = ""
        if zone == "box" or self.lines[iid][1] is not None:
            self.toggle_pick(iid)
            if zone == "name":
                self._undo = lambda: self.toggle_pick(iid)
        else:
            self._toggle_open(iid)
            self._undo = lambda: self._toggle_open(iid)

    def _tree_double(self, event):
        iid, zone = self._zone(event)
        if zone == "arrow":
            return None
        if zone == "box":  # deux clics rapides : cocher puis décocher
            self._pressed = iid
        elif iid:
            self._pressed = ""
            if self._undo:
                self._undo()
            self._undo = None
            self.show_in_explorer(*self.lines[iid])
        return "break"

    def _toggle_open(self, iid):
        opening = not self.tree.item(iid, "open")
        self.tree.item(iid, open=opening)
        if opening:
            self._expand(iid)

    def toggle_pick(self, iid):
        if self.busy or iid not in self.lines:
            return
        self.checklist.pick(*self.lines[iid])
        for i, line in self.lines.items():
            tag, values = self._line_values(*line)
            self.tree.item(i, values=values, tags=(tag,))
        self._update_info()

    def _selected(self):
        line = self.lines.get(self.tree.focus())
        if line is None:
            messagebox.showinfo("Tri", "Clique d'abord sur une ligne du tableau.")
        return line

    def toggle_done(self):
        if self.busy or (line := self._selected()) is None or line[0].ignored:
            return
        node, name = line
        path = node.path if name is None else os.path.join(node.path, name)
        if name in node.todo if name is not None else node.pending:
            n = 1 if name is not None else node.pending
            if not messagebox.askyesno(
                    "Déjà sauvegardé ?", f"{path}\n\n{number(n)} fichier(s) ne seront plus proposés, sauf s'ils sont "
                    "modifiés. Rien n'est copié : l'outil n'a pas retrouvé ces fichiers à l'identique dans la cible."):
                return
            if name is None:
                self.checklist.mark_done(node)
            else:
                self.checklist.mark_files(node, [name])
        else:
            if not messagebox.askyesno("Annuler le marquage ?", f"Remettre « {node.path} » à traiter ?\n\nLes fichiers "
                                       "retrouvés à l'identique dans la cible resteront « Sauvegardé »."):
                return
            self.checklist.unmark(node)
        self.store.save_state()
        self.fill_checklist()

    def toggle_ignore(self):
        if (line := self._selected()) is None:
            return
        node, name = line
        if name is not None:
            messagebox.showinfo("Ignorer", "Seuls les dossiers peuvent être ignorés. Pour un fichier, "
                                           "utilise « Marquer déjà sauvegardé ».")
            return
        rescan = False
        if node.ignored:
            rescan = self.checklist.unignore(node)
        else:
            self.checklist.ignore(node)
        self.store.save_config()
        self.refresh_settings()
        self.fill_checklist()
        if rescan:
            self.start_scan()

    def open_folder(self):
        if (line := self._selected()) is not None:
            self.show_in_explorer(*line)

    def show_in_explorer(self, node, name=None):
        """Ouvre un dossier, ou l'emplacement d'un fichier avec celui-ci sélectionné."""
        path = node.path if name is None else os.path.join(node.path, name)
        if not os.path.exists(fsutil.lp(path)):
            messagebox.showerror("Ouverture", f"{path}\n\nCet élément n'existe plus. Relance un scan.")
            return
        try:
            if fsutil.WINDOWS and name is not None:
                subprocess.Popen(f'explorer /select,"{path}"')
            elif fsutil.WINDOWS:
                os.startfile(path)
            else:
                subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", node.path])
        except OSError as e:
            messagebox.showerror("Ouverture", f"{path}\n{e.strerror or e}")

    # --- transfert vers la cible -------------------------------------------
    def start_transfer(self):
        chosen = self.checklist.selection()
        if not chosen:
            messagebox.showinfo("Transfert", "Coche d'abord des dossiers ou des fichiers dans la colonne « Transférer ».")
            return
        self.refresh_cards()
        target = self.bases.get(self.target_name)
        if not target:
            messagebox.showinfo("Transfert", "Choisis d'abord la cible backup, en haut de cet onglet.")
            return
        # La dernière destination utilisée pour ce dossier du PC est proposée d'office.
        key = fsutil.path_key(chosen[0][0].path)
        memory = self.store.state["destinations"]
        size = sum(n.files[f][0] for n, f, _ in chosen)
        dest = DestinationDialog(self, target, self.roots(), memory.get(key, ""),
                                 f"{number(len(chosen))} fichier(s), {fsutil.human(size)}", chosen[0][2]).result
        if dest is None:
            return
        for node, _, _ in chosen:
            memory[fsutil.path_key(node.path)] = dest
        self.store.save_state()
        folder = os.path.join(target, dest)
        self.run_job("Préparation…", lambda p: transfer.prepare(chosen, folder, self.cancel, p),
                     lambda plan: self._confirm_transfer(plan, target, folder))

    def _confirm_transfer(self, plan, target, folder):
        mode = transfer.KEEP_BOTH
        if plan.conflict:
            newer = f"\nAttention : {number(plan.newer_in_target)} sont plus récents dans la cible." if plan.newer_in_target else ""
            names = "\n".join("• " + i.name for i in plan.conflict[:6])
            answer = messagebox.askyesnocancel(
                "Fichiers déjà présents", f"{number(len(plan.conflict))} fichier(s) existent déjà dans la destination avec "
                f"un contenu différent :\n\n{names}{newer}\n\nOui : remplacer ceux de la cible\n"
                "Non : garder les deux (copie renommée)\nAnnuler : ne rien transférer", default="no")
            if answer is None:
                return
            mode = transfer.REPLACE if answer else transfer.KEEP_BOTH
        need = sum(i.sig[0] for i in plan.new + plan.conflict)
        if need > fsutil.free_space(target):
            messagebox.showerror("Place insuffisante", f"Il faut {fsutil.human(need)} sur la cible, il reste "
                                                       f"{fsutil.human(fsutil.free_space(target))}.")
            return
        count = len(plan.new) + len(plan.conflict)
        same = f"\n{number(len(plan.present))} fichier(s) y sont déjà à l'identique." if plan.present else ""
        if count and not messagebox.askyesno(
                "Lancer le transfert ?", f"Copier {number(count)} fichier(s), {fsutil.human(need)}, vers :\n{folder}{same}\n\n"
                                         "Les originaux restent sur ton PC."):
            return

        def done(result):
            ok, errors, stopped = result
            self.checklist.transferred([(i.node, i.name, i.sig) for i in ok])
            self.store.save_state()
            self.reports = {}
            self.fill_diff()
            self.refresh_cards()
            self.fill_checklist()
            text = f"{number(len(ok))} fichier(s) dans la cible" + (", transfert interrompu." if stopped else ".")
            if errors:
                messagebox.showwarning("Transfert", f"{text}\n{number(len(errors))} échec(s) :\n\n" + "\n".join(errors[:10]))
            self.status.configure(text=text + " Pense à synchroniser tes disques (onglet 2).")
        self.run_job("Transfert…", lambda p: transfer.execute(plan, mode, self.cancel, p), done)

    # --- synchronisation ---------------------------------------------------
    def start_verify(self):
        if not self.store.config["supports"][0]["path"]:
            messagebox.showinfo("Réglages", "Choisis d'abord la cible backup.")
            self.tabs.select(2)
            return
        self.bases = self.locate_all()
        supports = self.store.config["supports"]
        ref_name = supports[0]["name"]
        if ref_name not in self.bases:
            messagebox.showerror("Cible backup", "La cible n'est pas accessible. Si elle est sur Google Drive, vérifie que "
                                                 "l'application Google Drive est lancée.")
            return
        targets = {s["name"]: self.bases[s["name"]] for s in supports[1:] if s["name"] in self.bases}
        if not targets:
            messagebox.showinfo("Disques", "Aucun disque de sauvegarde n'est branché. Ajoute-les dans les réglages si besoin.")
            return
        roots, deep, skip = self.roots(), self.deep.get(), self.name_filter()
        client = self.google if self.google and self.google.alive else None
        base, identical = self.bases[ref_name], self.store.state["identical"]

        def work(p):
            if client:
                client.reset()
            ref = sync.list_tree(base, roots, True, self.cancel, p, skip)
            reports = {}
            for name, path in targets.items():
                tree = sync.list_tree(path, roots, False, self.cancel, p, skip)
                reports[name] = sync.compare(ref, tree, name, identical, deep, client, self.cancel, p)
                reports[name].errors[:0] = ref.errors
            return ref, reports

        self.reports = {}
        self.fill_diff()
        self.run_job("Vérification…", work, self._verified)

    def _verified(self, result):
        ref, self.reports = result
        now = datetime.now().isoformat(timespec="minutes")
        for name, rep in self.reports.items():
            if rep.complete:
                self.store.state["last_ok"][name] = now
        self.store.save_state()
        self.refresh_cards()
        self.fill_diff()
        absent = [s["name"] for s in self.store.config["supports"][1:] if s["name"] not in self.reports]
        text = f"{number(len(ref.files))} fichiers dans la cible."
        if ref.google:
            text += f" {number(len(ref.google))} Google Docs à exporter sur les disques."
        if ref.unsupported:
            text += f" ⚠ {number(len(ref.unsupported))} fichier(s) Google non exportables (formulaires, cartes…)."
        if absent:
            text += f" Non vérifié : {', '.join(absent)}."
        if not absent and all(r.complete for r in self.reports.values()):
            text = f"✔ La cible et {number(len(self.reports))} disque(s) de sauvegarde sont complets et synchronisés. " + text
        self.sync_info.configure(text=text)

    def fill_diff(self):
        self.diff.delete(*self.diff.get_children())
        self.groups.clear()
        self.rows.clear()
        for name, rep in self.reports.items():
            top = self.diff.insert("", "end", text=name, open=True, tags=("group",))
            for title, items in (("Erreurs de lecture", rep.errors),
                                 ("Exports Google dont la date reste à vérifier (connecter Google)", rep.unverified)):
                if items:
                    g = self.diff.insert(top, "end", text=f"⚠  {title} ({number(len(items))})", tags=("error",))
                    for m in items[:MAX_ROWS]:
                        self.diff.insert(g, "end", text=m)
            for kind in KIND_ORDER:
                acts = [a for a in rep.actions if a.kind == kind]
                if acts:
                    g = self.diff.insert(top, "end", values=(
                        "" if kind == sync.EXPORT else fsutil.human(sum(a.size for a in acts)),))
                    self.groups[g] = acts
                    self._label_group(g)
                    self.diff.insert(g, "end", text="…")
            if not self.diff.get_children(top):
                self.diff.insert(top, "end", text="✔  Aucun écart")

    def _label_group(self, g):
        acts = self.groups[g]
        n = sum(a.checked for a in acts)
        box = "☑" if n == len(acts) else "☐" if n == 0 else "◪"
        self.diff.item(g, text=f"{box}  {KIND_LABEL[acts[0].kind]} ({number(n)} / {number(len(acts))})")

    def _expand_diff(self, g):
        kids = self.diff.get_children(g)
        if g not in self.groups or len(kids) != 1 or kids[0] in self.rows:
            return
        self.diff.delete(kids[0])
        acts = self.groups[g]
        for a in acts[:MAX_ROWS]:
            iid = self.diff.insert(g, "end", text=self._row_text(a),
                                   values=("" if a.kind == sync.EXPORT else fsutil.human(a.size),))
            self.rows[iid] = a
        if len(acts) > MAX_ROWS:
            self.diff.insert(g, "end", text=f"… et {number(len(acts) - MAX_ROWS)} autres (la case du groupe s'y applique)")

    @staticmethod
    def _row_text(a):
        return f"{'☑' if a.checked else '☐'}  {a.rel}"

    def _diff_click(self, event):
        if "indicator" not in self.diff.identify_element(event.x, event.y):
            self._toggle_action(self.diff.identify_row(event.y))

    def _toggle_action(self, iid):
        if self.busy:
            return
        if iid in self.rows:
            self.rows[iid].checked = not self.rows[iid].checked
            self.diff.item(iid, text=self._row_text(self.rows[iid]))
            self._label_group(self.diff.parent(iid))
        elif iid in self.groups:
            value = not all(a.checked for a in self.groups[iid])
            for a in self.groups[iid]:
                a.checked = value
            for c in self.diff.get_children(iid):
                if c in self.rows:
                    self.diff.item(c, text=self._row_text(self.rows[c]))
            self._label_group(iid)

    def start_copy(self):
        acts = [a for r in self.reports.values() for a in r.actions if a.checked]
        if not acts:
            messagebox.showinfo("Copie", "Rien n'est coché. Lance d'abord une vérification.")
            return
        client = self.google if self.google and self.google.alive else None
        exports = [a for a in acts if a.kind == sync.EXPORT]
        if exports and (client is None or any(not a.google_id for a in exports)):
            if not messagebox.askyesno(
                    "Google Docs", f"{len(exports)} export(s) Google ne peuvent pas être faits : connecte Google "
                                   "puis relance une vérification.\n\nCopier seulement les autres fichiers ?"):
                return
            acts = [a for a in acts if a.kind != sync.EXPORT]
            if not acts:
                return
        short = sync.check_space(acts, self.bases)
        if short:
            messagebox.showerror("Place insuffisante", "\n".join(short))
            return
        replaced = sum(a.dst_sig is not None for a in acts)
        lines = [f"{number(sum(fsutil.is_inside(a.dst, b) for a in acts))} fichier(s) vers {n}"
                 for n, b in self.bases.items() if any(fsutil.is_inside(a.dst, b) for a in acts)]
        msg = "\n".join(lines) + f"\n\nVolume : {fsutil.human(sum(a.size for a in acts))}"
        if replaced:
            msg += f"\n{number(replaced)} fichier(s) existant(s) seront remplacés."
        if not messagebox.askyesno("Lancer la copie ?", msg + "\nAucun fichier ne sera supprimé."):
            return

        def done(result):
            ok, errors = result
            if errors:
                messagebox.showwarning("Copie", f"{number(ok)} copie(s) réussie(s), {number(len(errors))} échec(s) :\n\n"
                                       + "\n".join(errors[:10]))
            self.start_verify()
        self.run_job("Copie…", lambda p: sync.execute(acts, client, self.cancel, p), done)

    def start_google(self):
        path = self.store.config["google_client"]
        if not path:
            messagebox.showinfo("Google", "Il faut d'abord choisir le fichier client Google dans les réglages. "
                                          "Le README explique comment l'obtenir.")
            self.tabs.select(2)
            return

        def done(client):
            self.google = client
            messagebox.showinfo("Google", "Connecté pour environ une heure. Relance une vérification.")
        self.run_job("Connexion : termine dans ton navigateur…", lambda p: google.connect(path, self.cancel), done)

    # --- réglages ----------------------------------------------------------
    def refresh_settings(self):
        c = self.store.config
        for w in self.support_grid.winfo_children():
            w.destroy()
        self.support_buttons = []
        for i, s in enumerate(c["supports"]):
            ttk.Label(self.support_grid, text=label_of(i, s)).grid(row=i, column=0, sticky="w", padx=(0, 14), pady=3)
            ttk.Label(self.support_grid, text=s["path"] or "Non choisi", background=CARD, padding=(8, 5)).grid(
                row=i, column=1, sticky="ew", pady=3)
            actions = [("Choisir…", lambda i=i: self.pick_support(i))]
            if i:
                actions.append(("Retirer", lambda i=i: self.ask_remove_support(i)))
            for col, (text, command) in enumerate(actions, 2):
                b = ttk.Button(self.support_grid, text=text, command=command,
                               state="disabled" if self.busy else "normal")
                b.grid(row=i, column=col, padx=(8, 0))
                self.support_buttons.append(b)
        for key, lb in self.lists.items():
            lb.delete(0, "end")
            for item in c[key] or []:
                lb.insert("end", item)
        self.client_label.configure(text=c["google_client"] or "Aucun fichier client choisi (facultatif, voir le README).")

    def _forget_scan(self):
        """La cible a changé : le tri affiché ne vaut plus."""
        self.checklist.roots, self.checklist.errors = [], []
        self.fill_checklist()

    def _changed(self):
        self.store.save_config()
        self.reports = {}
        self.fill_diff()
        self.refresh_settings()
        self.refresh_cards()

    def _ask_dir(self, title, start=None):
        p = filedialog.askdirectory(title=title, initialdir=start, mustexist=True)
        return os.path.abspath(p) if p else None

    def pick_support(self, i):
        supports = self.store.config["supports"]
        p = self._ask_dir(f"Dossier : {label_of(i, supports[i])}")
        if not p:
            return
        serial = fsutil.volume_serial(p) if i else None  # le volume virtuel du Drive n'est pas stable
        for j, s in enumerate(supports):
            if j != i and s["path"]:
                if fsutil.is_inside(p, s["path"]) or fsutil.is_inside(s["path"], p):
                    messagebox.showerror("Supports", f"Ce dossier chevauche celui de « {label_of(j, s)} ».")
                    return
                if serial and serial == s["serial"] and not messagebox.askyesno(
                        "Même disque", f"Ce dossier est sur le même disque que « {label_of(j, s)} » : une panne "
                                       "détruirait les deux copies.\n\nLe choisir quand même ?", default="no"):
                    return
        if i and fsutil.on_system_drive(p) and not messagebox.askyesno(
                "Disque de Windows", f"{p} est sur le disque de Windows, pas sur un disque externe. Un disque de sauvegarde "
                                     "reçoit une copie de la cible ; pour trier ce disque, utilise plutôt l'onglet 1.\n\n"
                                     "Le choisir quand même ?", default="no"):
            return
        supports[i].update(path=p, serial=serial)
        self.store.state["last_ok"].pop(supports[i]["name"], None)
        # Les comparaisons mémorisées ne valent que pour l'ancien emplacement.
        self.store.state["identical"].clear()
        self.store.save_state()
        if i == 0:
            self._forget_scan()
        self._changed()

    def add_support(self):
        supports = self.store.config["supports"]
        name = (simpledialog.askstring("Disque de sauvegarde", "Nom de ce disque :", parent=self) or "").strip()
        if not name:
            return
        if name.casefold() in {label_of(i, s).casefold() for i, s in enumerate(supports)} | {supports[0]["name"].casefold()}:
            messagebox.showerror("Disque de sauvegarde", "Ce nom est déjà pris.")
            return
        supports.append({"name": name, "path": "", "serial": None})
        self._changed()
        self.pick_support(len(supports) - 1)

    def ask_remove_support(self, i):
        s = self.store.config["supports"][i]
        if messagebox.askyesno("Retirer ?", f"Retirer « {s['name']} » des disques de sauvegarde ?\nAucun fichier n'est touché."):
            self.remove_support(s)

    def remove_support(self, support):
        self.store.config["supports"].remove(support)
        self.store.state["last_ok"].pop(support["name"], None)
        self.store.state["identical"].clear()
        self.store.save_state()
        self._changed()

    def add_name(self, key):
        name = (simpledialog.askstring("Nom à exclure", "Nom de fichier ou de dossier (« * » admis) :", parent=self) or "").strip()
        names = self.store.config[key]
        if name and name.casefold() not in {n.casefold() for n in names}:
            names.append(name)
            self._changed()

    def add_root(self):
        ref = self.store.config["supports"][0]["path"]
        if not ref:
            messagebox.showinfo("Réglages", "Choisis d'abord la cible backup.")
            return
        p = self._ask_dir("Dossier de la cible", ref)
        if not p:
            return
        if not fsutil.is_inside(p, ref) or fsutil.path_key(p) == fsutil.path_key(ref):
            messagebox.showerror("Réglages", f"Choisis un dossier situé dans {ref}.")
            return
        roots = self.store.config["roots"]
        if any(fsutil.is_inside(p, os.path.join(ref, r)) or fsutil.is_inside(os.path.join(ref, r), p) for r in roots):
            messagebox.showerror("Réglages", "Ce dossier est déjà couvert par la liste.")
            return
        roots.append(os.path.relpath(p, ref))
        self._forget_scan()
        self.store.state["last_ok"].clear()
        self.store.save_state()
        self._changed()

    def add_ignored(self):
        self._add_path("ignored", "Dossier à toujours ignorer")

    def _add_path(self, key, title):
        p = self._ask_dir(title)
        if p and fsutil.path_key(p) not in {fsutil.path_key(x) for x in self.store.config[key]}:
            self.store.config[key].append(p)
            self._changed()

    def remove_item(self, key):
        sel = self.lists[key].curselection()
        if sel:
            del self.store.config[key][sel[0]]
            if key == "roots":
                self._forget_scan()
            self._changed()

    def pick_client(self):
        p = filedialog.askopenfilename(title="Fichier client Google", filetypes=[("JSON", "*.json")])
        if p:
            try:
                google.load_client(p)
            except google.GoogleError as e:
                messagebox.showerror("Google", str(e))
                return
            self.store.config["google_client"] = os.path.abspath(p)
            self._changed()


class DestinationDialog(tk.Toplevel):
    """Choix du dossier d'archivage. `result` : chemin relatif à la cible, ou None."""

    def __init__(self, app, target, roots, start, summary, example):
        super().__init__(app, bg=BG)
        self.app, self.target, self.example, self.result = app, target, example, None
        self.title("Où ranger la sélection ?")
        self.geometry("640x560")
        self.transient(app)
        ttk.Label(self, text=f"{summary} à ranger dans la cible backup", style="Title.TLabel",
                  padding=(14, 12, 14, 0)).pack(anchor="w")
        bottom = ttk.Frame(self, padding=14)
        bottom.pack(side="bottom", fill="x")
        ttk.Button(bottom, text="Nouveau dossier…", command=self.new_folder).pack(side="left")
        ttk.Button(bottom, text="Annuler", command=self.destroy).pack(side="right")
        self.ok = ttk.Button(bottom, text="Ranger ici", style="Main.TButton", command=self.accept)
        self.ok.pack(side="right", padx=8)
        self.preview = ttk.Label(self, style="Muted.TLabel", padding=(14, 0), wraplength=600)
        self.preview.pack(side="bottom", anchor="w")
        box = ttk.Frame(self, padding=(14, 0))
        box.pack(fill="both", expand=True)
        self.tree = App._table(box, [], "Dossier de destination", 560)
        self.tree.bind("<<TreeviewOpen>>", lambda e: self.expand(self.tree.focus()))
        self.tree.bind("<<TreeviewSelect>>", lambda e: self.show())
        self.rels: dict[str, str] = {}
        for r in roots:
            iid = self.add("", r, r or target)
            self.tree.item(iid, open=True)
            self.expand(iid)
        self.go_to(start)
        self.grab_set()
        app.wait_window(self)

    def add(self, parent, rel, label):
        iid = self.tree.insert(parent, "end", text="  📁 " + label)
        self.rels[iid] = rel
        self.tree.insert(iid, "end", text="…")
        return iid

    def expand(self, iid):
        kids = self.tree.get_children(iid)
        if len(kids) != 1 or kids[0] in self.rels:
            return
        self.tree.delete(kids[0])
        rel, skip = self.rels[iid], self.app.name_filter()
        try:
            with os.scandir(fsutil.lp(os.path.join(self.target, rel))) as it:
                names = [e.name for e in it if e.is_dir() and not skip(e.name) and not fsutil.is_link(e)]
        except OSError as e:
            messagebox.showerror("Dossier illisible", e.strerror or str(e), parent=self)
            return
        for n in sorted(names, key=str.casefold):
            self.add(iid, os.path.join(rel, n), n)

    def go_to(self, rel):
        """Ouvre l'arborescence jusqu'au dossier donné."""
        level, best = self.tree.get_children(), None
        while True:
            step = next((i for i in level if i in self.rels and fsutil.is_inside(
                os.path.join(self.target, rel), os.path.join(self.target, self.rels[i]))), None)
            if step is None:
                break
            best = step
            if fsutil.rel_key(self.rels[step]) == fsutil.rel_key(rel):
                break
            self.tree.item(step, open=True)
            self.expand(step)
            level = self.tree.get_children(step)
        best = best or next(iter(self.tree.get_children()), None)
        if best:
            self.tree.selection_set(best)
            self.tree.focus(best)
            self.tree.see(best)

    def current(self):
        sel = self.tree.selection()
        return sel[0] if sel and sel[0] in self.rels else None

    def show(self):
        iid = self.current()
        self.ok.configure(state="normal" if iid else "disabled")
        self.preview.configure(text="Exemple : " + os.path.join(self.target, self.rels[iid], self.example) if iid else "")

    def new_folder(self):
        iid = self.current()
        if iid is None:
            return
        name = (simpledialog.askstring("Nouveau dossier", "Nom du dossier :", parent=self) or "").strip()
        if not name:
            return
        if set(name) & set('<>:"/\\|?*') or name.endswith("."):
            messagebox.showerror("Nouveau dossier", "Ce nom contient un caractère interdit par Windows.", parent=self)
            return
        self.tree.item(iid, open=True)
        self.expand(iid)
        rel = os.path.join(self.rels[iid], name)
        try:
            os.mkdir(fsutil.lp(os.path.join(self.target, rel)))
        except FileExistsError:
            pass
        except OSError as e:
            messagebox.showerror("Nouveau dossier", e.strerror or str(e), parent=self)
            return
        new = next((c for c in self.tree.get_children(iid)
                    if fsutil.rel_key(self.rels[c]) == fsutil.rel_key(rel)), None) or self.add(iid, rel, name)
        self.tree.selection_set(new)
        self.tree.focus(new)
        self.tree.see(new)

    def accept(self):
        if iid := self.current():
            self.result = self.rels[iid]
            self.destroy()


def main():
    if fsutil.WINDOWS:
        import ctypes
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except (AttributeError, OSError):
            pass
        ctypes.windll.kernel32.SetErrorMode(1)  # pas d'alerte système pour un lecteur vide
    App().mainloop()
