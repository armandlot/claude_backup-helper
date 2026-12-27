"""Interface : checklist, synchronisation, réglages."""
from __future__ import annotations

import os
import queue
import subprocess
import sys
import threading
import tkinter as tk
from datetime import datetime
from tkinter import filedialog, messagebox, ttk

from . import fsutil, google, scan, sync
from .store import Store

BG, CARD, INK, MUTED, LINE = "#f5f6f8", "#ffffff", "#1d2530", "#5d6878", "#d9dee6"
ACCENT, GOOD, WARN, BAD = "#2457a6", "#1b7a43", "#9a5b00", "#b3261e"
MAX_ROWS = 1000

STATE_LABEL = {scan.TODO: "☐  À faire", scan.PARTIAL: "◪  À compléter",
               scan.DONE: "☑  Fait", scan.IGNORED: "–  Ignoré"}
KIND_LABEL = {
    sync.MISSING: "Fichiers manquants, à copier",
    sync.OUTDATED: "Fichiers périmés, à mettre à jour",
    sync.EXPORT: "Google Docs à exporter en Word / Excel",
    sync.EXTRA: "En plus ici, absents de la référence (cocher pour les y recopier)",
    sync.NEWER: "Plus récents ici que dans la référence (cocher pour mettre la référence à jour)",
    sync.DAMAGED: "Même date mais contenu différent, à examiner (cocher pour reprendre la référence)",
}
KIND_ORDER = list(KIND_LABEL)


def when(ns: int) -> str:
    try:
        return datetime.fromtimestamp(ns / 1e9).strftime("%d/%m/%Y") if ns else ""
    except (OSError, OverflowError, ValueError):
        return ""


def nice_iso(iso: str) -> str:
    return datetime.fromisoformat(iso).strftime("%d/%m/%Y %H:%M") if iso else ""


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
        f = self._tab("1. Checklist du PC")
        ttk.Label(f, text="Range tes fichiers dans la structure d'archivage de ton Drive, puis coche le dossier ici.",
                  style="Muted.TLabel").pack(anchor="w", pady=(0, 10))
        bar = ttk.Frame(f)
        bar.pack(fill="x")
        self._button(bar, "Scanner le PC", self.start_scan, main=True)
        self._button(bar, "Cocher / décocher", self.toggle_done)
        self._button(bar, "Toujours ignorer / rétablir", self.toggle_ignore)
        self._button(bar, "Voir les fichiers à traiter", self.show_pending)
        self._button(bar, "Ouvrir le dossier", self.open_folder)
        self.filter = ttk.Combobox(bar, values=["À traiter", "Tout", "Ignorés"], state="readonly", width=11)
        self.filter.set("À traiter")
        self.filter.pack(side="right")
        self.filter.bind("<<ComboboxSelected>>", lambda e: self.fill_checklist())
        ttk.Label(bar, text="Afficher").pack(side="right", padx=6)
        self.check_info = ttk.Label(f, text="Aucun scan pour l'instant.")
        self.check_info.pack(anchor="w", pady=(10, 0))
        self.tree = self._table(f, [
            ("state", "Backup", 130, "w"), ("pending", "À sauvegarder", 115, "e"),
            ("total", "Fichiers", 85, "e"), ("size", "Taille", 90, "e"),
            ("latest", "Modifié le", 95, "e"), ("done", "Coché le", 130, "e")], "Dossier", 380)
        for tag, color in ((scan.DONE, GOOD), (scan.PARTIAL, WARN), (scan.IGNORED, MUTED)):
            self.tree.tag_configure(tag, foreground=color)
        self.tree.bind("<<TreeviewOpen>>", lambda e: self._expand(self.tree.focus()))
        self.tree.bind("<ButtonRelease-1>", self._tree_click)
        self.tree.bind("<space>", lambda e: self.toggle_done() or "break")
        self.nodes: dict[str, scan.Folder] = {}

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
        ttk.Label(f, text="Supports", style="Title.TLabel").pack(anchor="w")
        ttk.Label(f, text="Choisis sur chaque support le dossier qui contient ta structure d'archivage. "
                          "Le Drive sert de référence (par exemple G:\\Mon Drive).",
                  style="Muted.TLabel").pack(anchor="w", pady=(0, 6))
        grid = ttk.Frame(f)
        grid.pack(fill="x")
        grid.columnconfigure(1, weight=1)
        self.path_labels = []
        for i, s in enumerate(self.store.config["supports"]):
            ttk.Label(grid, text=s["name"]).grid(row=i, column=0, sticky="w", padx=(0, 14), pady=3)
            lab = ttk.Label(grid, background=CARD, padding=(8, 5))
            lab.grid(row=i, column=1, sticky="ew", pady=3)
            self.path_labels.append(lab)
            b = ttk.Button(grid, text="Choisir…", command=lambda i=i: self.pick_support(i))
            b.grid(row=i, column=2, padx=(8, 0))
            self.job_buttons.append(b)
        lists = ttk.Frame(f)
        lists.pack(fill="both", expand=True, pady=(14, 0))
        self.lists = {}
        for col, (key, title, add) in enumerate((
                ("roots", "Dossiers d'archivage à synchroniser", self.add_root),
                ("scan_roots", "Emplacements du PC à scanner", self.add_scan_root),
                ("ignored", "Dossiers toujours ignorés", self.add_ignored))):
            lists.columnconfigure(col, weight=1, uniform="l")
            box = ttk.Frame(lists)
            box.grid(row=0, column=col, sticky="nsew", padx=(0 if col == 0 else 10, 0))
            ttk.Label(box, text=title, style="Title.TLabel").pack(anchor="w")
            btns = ttk.Frame(box)
            btns.pack(side="bottom", fill="x", pady=(6, 0))
            self._button(btns, "Ajouter…", add)
            self._button(btns, "Retirer", lambda k=key: self.remove_item(k))
            lb = tk.Listbox(box, height=6, relief="flat", highlightthickness=1, highlightbackground=LINE,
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
    def run_job(self, label, work, done):
        """`work(progress)` tourne dans un fil ; `done(resultat)` dans l'interface."""
        if self.busy:
            return
        self.busy = True
        self.cancel.clear()
        for b in self.job_buttons:
            b.configure(state="disabled")
        self.stop.configure(state="normal")
        self.bar.start(12)
        self.status.configure(text=label)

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
        if end:
            self.busy = False
            self.bar.stop()
            self.stop.configure(state="disabled")
            for b in self.job_buttons:
                b.configure(state="normal")
            self.refresh_cards()
            if self.closing:
                self.destroy()
                return
            self.status.configure(text={"cancelled": "Interrompu.", "error": "Échec."}.get(end[0], "Terminé."))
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
        if self.store.config["scan_roots"] is None:
            self.store.config["scan_roots"] = fsutil.default_scan_roots()
            self.store.save_config()
        self.refresh_settings()
        self.refresh_cards()
        if not self.configured():
            self.tabs.select(2)

    # --- supports ----------------------------------------------------------
    def configured(self):
        c = self.store.config
        return bool(c["supports"][0]["path"] and c["roots"])

    def locate_all(self) -> dict[str, str]:
        out = {}
        for s in self.store.config["supports"]:
            p = fsutil.locate(s["path"], s["serial"])
            if p:
                out[s["name"]] = p
        return out

    def refresh_cards(self):
        self.bases = self.locate_all()
        for w in self.cards.winfo_children():
            w.destroy()
        for i, s in enumerate(self.store.config["supports"]):
            self.cards.columnconfigure(i, weight=1, uniform="c")
            card = ttk.Frame(self.cards, style="Card.TFrame", padding=12)
            card.grid(row=0, column=i, sticky="nsew", padx=(0 if i == 0 else 10, 0))
            name = s["name"]
            ttk.Label(card, text=name + (" (référence)" if i == 0 else ""),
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

    # --- checklist ---------------------------------------------------------
    def start_scan(self):
        roots = self.store.config["scan_roots"]
        if not roots:
            messagebox.showinfo("Scan", "Ajoute d'abord un emplacement à scanner dans les réglages.")
            return
        exclude = []
        self.bases = self.locate_all()
        system = fsutil.path_key(os.environ.get("SystemDrive", "C:") + os.sep)
        for base in self.bases.values():
            exclude.append(base)
            # Un disque de sauvegarde n'a pas à être scanné, même hors de son dossier d'archive.
            if fsutil.WINDOWS and fsutil.path_key(fsutil.drive_root(base)) != system:
                exclude.append(fsutil.drive_root(base))
        self.run_job("Scan en cours…",
                     lambda p: self.checklist.scan(roots, exclude, self.cancel, p),
                     lambda _: self.fill_checklist())

    def _visible(self, node):
        mode = self.filter.get()
        if mode == "Ignorés":
            return node.ignored or any(self._visible(c) for c in node.children)
        if mode == "À traiter":
            return not node.ignored and node.pending > 0
        return node.ignored or node.total > 0

    def fill_checklist(self):
        opened = {self.nodes[i].path for i in self.nodes if self.tree.item(i, "open")}
        sel = self.nodes.get(self.tree.focus())
        self.tree.delete(*self.tree.get_children())
        self.nodes.clear()
        for r in self.checklist.roots:
            self._add_node("", r)
        if not opened and len(self.checklist.roots) == 1:
            opened = {self.checklist.roots[0].path}
        for iid in list(self.tree.get_children()):
            self._reopen(iid, opened, sel.path if sel else None)
        total = sum(r.total for r in self.checklist.roots if not r.ignored)
        pending = sum(r.pending for r in self.checklist.roots if not r.ignored)
        text = f"{number(total - pending)} fichiers cochés sur {number(total)}, {number(pending)} à traiter."
        if self.checklist.errors:
            text += f"  ⚠ {number(len(self.checklist.errors))} élément(s) illisible(s), non comptés."
        self.check_info.configure(text=text if self.checklist.roots else "Aucun scan pour l'instant.")

    def _reopen(self, iid, opened, selected):
        node = self.nodes[iid]
        if node.path == selected:
            self.tree.selection_set(iid)
            self.tree.focus(iid)
        if node.path in opened:
            self.tree.item(iid, open=True)
            self._expand(iid)
            for c in self.tree.get_children(iid):
                self._reopen(c, opened, selected)

    def _add_node(self, parent, node):
        if not self._visible(node):
            return
        name = node.path if node.parent is None else os.path.basename(node.path)
        blank = node.ignored
        iid = self.tree.insert(parent, "end", text="  " + name, tags=(node.state,), values=(
            STATE_LABEL[node.state], "" if blank else number(node.pending),
            "" if blank else number(node.total), "" if blank else sync.human(node.size),
            "" if blank else when(node.latest), "" if blank else nice_iso(self.checklist.done_at(node))))
        self.nodes[iid] = node
        if any(self._visible(c) for c in node.children):
            self.tree.insert(iid, "end", text="…")

    def _expand(self, iid):
        node = self.nodes.get(iid)
        if node is None:
            return
        kids = self.tree.get_children(iid)
        if len(kids) == 1 and kids[0] not in self.nodes:
            self.tree.delete(kids[0])
            for c in sorted(node.children, key=lambda c: c.path.casefold()):
                self._add_node(iid, c)

    def _tree_click(self, event):
        if self.tree.identify_column(event.x) == "#1" and self.tree.identify_row(event.y) in self.nodes:
            self.toggle_done()

    def _selected(self):
        node = self.nodes.get(self.tree.focus())
        if node is None:
            messagebox.showinfo("Checklist", "Sélectionne d'abord un dossier.")
        return node

    def toggle_done(self):
        if self.busy or (node := self._selected()) is None or node.ignored:
            return
        if node.state == scan.DONE:
            if not messagebox.askyesno("Décocher ?", f"Remettre « {node.path} » et ses sous-dossiers à faire ?"):
                return
            self.checklist.unmark(node)
            self._after_mark()
            return
        self.bases = self.locate_all()
        ref = self.bases.get(self.store.config["supports"][0]["name"])
        if not ref or not self.store.config["roots"]:
            if messagebox.askyesno("Référence non connectée",
                                   "Impossible de vérifier que ces fichiers sont bien dans l'archive.\n\n"
                                   "Cocher quand même ?", default="no"):
                self._mark(node)
            return
        roots = self.store.config["roots"]

        def work(p):
            tree = sync.list_tree(ref, roots, True, self.cancel, p)
            return self.checklist.missing_from(node, sync.index(tree)), len(tree.errors)

        def done(result):
            missing, errors = result
            if missing:
                shown = "\n".join("• " + os.path.basename(m) for m in missing[:8])
                more = f"\n… et {number(len(missing) - 8)} autres" if len(missing) > 8 else ""
                note = "\n\nCertains dossiers de l'archive sont illisibles." if errors else ""
                if not messagebox.askyesno(
                        "Fichiers introuvables dans l'archive",
                        f"{number(len(missing))} fichier(s) de ce dossier n'ont pas été retrouvés dans "
                        f"l'archive (même nom, même taille) :\n\n{shown}{more}{note}\n\n"
                        "C'est normal si tu les as renommés ou laissés de côté. Cocher quand même ?",
                        default="no"):
                    return
            self._mark(node)
        self.run_job("Recherche des fichiers dans l'archive…", work, done)

    def _mark(self, node):
        self.checklist.mark_done(node)
        self._after_mark()

    def _after_mark(self):
        self.store.save_state()
        self.fill_checklist()

    def toggle_ignore(self):
        if (node := self._selected()) is None:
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

    def show_pending(self):
        if (node := self._selected()) is None:
            return
        files = self.checklist.all_pending(node)
        win = tk.Toplevel(self)
        win.title(f"À sauvegarder – {node.path}")
        win.geometry("820x480")
        ttk.Label(win, padding=10, text=f"{number(len(files))} fichier(s)" + (
            f", {number(MAX_ROWS)} premiers affichés" if len(files) > MAX_ROWS else "")).pack(anchor="w")
        text = tk.Text(win, wrap="none", relief="flat", font=("Segoe UI", 10), padx=10, pady=6)
        sb = ttk.Scrollbar(win, command=text.yview)
        text.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        text.pack(fill="both", expand=True)
        text.insert("1.0", "\n".join(files[:MAX_ROWS]))
        text.configure(state="disabled")

    def open_folder(self):
        if (node := self._selected()) is None:
            return
        try:
            if fsutil.WINDOWS:
                os.startfile(node.path)
            else:
                subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", node.path])
        except OSError as e:
            messagebox.showerror("Ouverture", f"{node.path}\n{e.strerror or e}")

    # --- synchronisation ---------------------------------------------------
    def start_verify(self):
        if not self.configured():
            messagebox.showinfo("Réglages", "Choisis d'abord le Drive et les dossiers d'archivage dans les réglages.")
            self.tabs.select(2)
            return
        self.bases = self.locate_all()
        supports = self.store.config["supports"]
        ref_name = supports[0]["name"]
        if ref_name not in self.bases:
            messagebox.showerror("Référence", "Le Drive n'est pas accessible. Vérifie que Google Drive "
                                              "pour ordinateur est lancé.")
            return
        targets = {s["name"]: self.bases[s["name"]] for s in supports[1:] if s["name"] in self.bases}
        if not targets:
            messagebox.showinfo("Disques", "Aucun disque dur configuré n'est branché.")
            return
        roots, deep = list(self.store.config["roots"]), self.deep.get()
        client = self.google if self.google and self.google.alive else None
        base, identical = self.bases[ref_name], self.store.state["identical"]

        def work(p):
            if client:
                client.reset()
            ref = sync.list_tree(base, roots, True, self.cancel, p)
            reports = {}
            for name, path in targets.items():
                tree = sync.list_tree(path, roots, False, self.cancel, p)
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
        text = f"{number(len(ref.files))} fichiers dans la référence."
        if ref.google:
            text += f" {number(len(ref.google))} Google Docs à exporter sur les disques."
        if ref.unsupported:
            text += f" ⚠ {number(len(ref.unsupported))} fichier(s) Google non exportables (formulaires, cartes…)."
        if absent:
            text += f" Non vérifié : {', '.join(absent)}."
        if not absent and all(r.complete for r in self.reports.values()):
            text = "✔ Les 3 supports sont complets et synchronisés. " + text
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
                        "" if kind == sync.EXPORT else sync.human(sum(a.size for a in acts)),))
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
                                   values=("" if a.kind == sync.EXPORT else sync.human(a.size),))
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
        msg = "\n".join(lines) + f"\n\nVolume : {sync.human(sum(a.size for a in acts))}"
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
        for lab, s in zip(self.path_labels, c["supports"]):
            lab.configure(text=s["path"] or "Non choisi")
        for key, lb in self.lists.items():
            lb.delete(0, "end")
            for item in c[key] or []:
                lb.insert("end", item)
        self.client_label.configure(text=c["google_client"] or "Aucun fichier client choisi (facultatif, voir le README).")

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
        p = self._ask_dir(f"Dossier de {supports[i]['name']}")
        if not p:
            return
        serial = fsutil.volume_serial(p) if i else None  # le volume virtuel du Drive n'est pas stable
        for j, s in enumerate(supports):
            if j != i and s["path"]:
                if fsutil.is_inside(p, s["path"]) or fsutil.is_inside(s["path"], p):
                    messagebox.showerror("Supports", f"Ce dossier chevauche celui de « {s['name']} ».")
                    return
                if serial and serial == s["serial"] and not messagebox.askyesno(
                        "Même disque", f"Ce dossier est sur le même disque que « {s['name']} » : une panne "
                                       "détruirait les deux copies.\n\nLe choisir quand même ?", default="no"):
                    return
        supports[i].update(path=p, serial=serial)
        self.store.state["last_ok"].pop(supports[i]["name"], None)
        # Les comparaisons mémorisées ne valent que pour l'ancien emplacement.
        self.store.state["identical"].clear()
        self.store.save_state()
        self._changed()

    def add_root(self):
        ref = self.store.config["supports"][0]["path"]
        if not ref:
            messagebox.showinfo("Réglages", "Choisis d'abord l'emplacement du Drive.")
            return
        p = self._ask_dir("Dossier d'archivage", ref)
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
        self.store.state["last_ok"].clear()
        self.store.save_state()
        self._changed()

    def add_scan_root(self):
        self._add_path("scan_roots", "Emplacement à scanner")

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


def main():
    if fsutil.WINDOWS:
        import ctypes
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except (AttributeError, OSError):
            pass
    App().mainloop()
