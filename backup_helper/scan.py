"""Scan d'un disque, tri des fichiers et sélection à transférer vers la cible."""
from __future__ import annotations

import hashlib
import os
import time
from dataclasses import dataclass, field
from datetime import datetime

from . import fsutil

# À la racine d'un disque : système et programmes.
SYSTEM_AT_ROOT = {
    "windows", "windows.old", "program files", "program files (x86)", "programdata",
    "recovery", "perflogs", "msocache", "$winreagent", "$windows.~bt", "$windows.~ws",
    "$sysreset", "config.msi", "pagefile.sys", "hiberfil.sys", "swapfile.sys", "dumpstack.log.tmp",
}
# Partout : données techniques qui se régénèrent.
SYSTEM_ANYWHERE = {"appdata", "node_modules", "__pycache__"}

TODO, PARTIAL, DONE, IGNORED = "todo", "partial", "done", "ignored"


def is_system(name: str, parent: str) -> bool:
    low = name.lower()
    if low in SYSTEM_ANYWHERE or low.startswith("ntuser."):
        return True
    return low in SYSTEM_AT_ROOT and os.path.dirname(parent) == parent


def file_id(name: str, size: int, mtime_ns: int) -> str:
    return hashlib.blake2b(f"{name}|{size}|{mtime_ns}".encode("utf-8", "surrogatepass"),
                           digest_size=6).hexdigest()


@dataclass(eq=False)
class Folder:
    path: str
    files: dict = field(default_factory=dict)     # nom -> (taille, mtime_ns)
    children: list = field(default_factory=list)  # Folder
    parent: "Folder | None" = None
    ignored: bool = False
    scanned: bool = True
    todo: set = field(default_factory=set)        # fichiers directs restant à sauvegarder
    # Fichiers directs sélectionnés -> dossier coché par l'utilisateur (None : fichier
    # coché seul). L'arborescence est recopiée à partir de ce dossier.
    picked: dict = field(default_factory=dict)
    # Totaux, sous-dossiers compris et dossiers ignorés exclus.
    total: int = 0
    pending: int = 0
    size: int = 0
    latest: int = 0
    n_picked: int = 0
    picked_size: int = 0

    @property
    def state(self) -> str:
        if self.ignored:
            return IGNORED
        if self.pending == 0:
            return DONE
        return TODO if self.pending == self.total else PARTIAL

    def add_up(self) -> None:
        """Recalcule les totaux d'après les fichiers directs et les sous-dossiers."""
        self.total, self.pending = len(self.files), len(self.todo)
        self.size = sum(s for s, _ in self.files.values())
        self.latest = max((m for _, m in self.files.values()), default=0)
        self.n_picked = len(self.picked)
        self.picked_size = sum(self.files[n][0] for n in self.picked)
        for c in self.children:
            if not c.ignored:
                self.total += c.total
                self.pending += c.pending
                self.size += c.size
                self.latest = max(self.latest, c.latest)
                self.n_picked += c.n_picked
                self.picked_size += c.picked_size

    def subtree(self, ignored=False) -> list["Folder"]:
        """Ce dossier et ses descendants, parents d'abord."""
        out, stack = [], [self]
        while stack:
            node = stack.pop()
            if node.ignored and not ignored:
                continue
            out.append(node)
            stack.extend(node.children)
        return out


class Checklist:
    def __init__(self, marks: dict, ignored: list):
        self.marks = marks      # fichiers déclarés sauvegardés
        self.ignored = ignored
        self.roots: list[Folder] = []
        self.errors: list[str] = []
        self.known: dict = {}   # contenu de la cible : (nom, taille) -> dates

    # -- scan
    def scan(self, roots: list[str], exclude: list[str], cancel=None, progress=None, known=None) -> None:
        kept: list[str] = []
        for r in sorted({os.path.abspath(r) for r in roots}, key=len):
            if not any(fsutil.is_inside(r, k) for k in kept):
                kept.append(r)
        excluded = {fsutil.path_key(p) for p in exclude}
        ignored = {fsutil.path_key(p) for p in self.ignored}
        found, errors, folders, files, last = [], [], 0, 0, 0.0
        for r in kept:
            if any(fsutil.is_inside(r, p) for p in exclude):
                errors.append(f"{r} : fait partie de la cible ou d'un disque de sauvegarde")
                continue
            top = Folder(r)
            found.append(top)
            stack = [top]
            while stack:
                fsutil.check(cancel)
                node = stack.pop()
                if fsutil.path_key(node.path) in ignored:
                    node.ignored, node.scanned = True, False
                    continue
                folders += 1
                if progress and time.monotonic() - last > 0.1:
                    last = time.monotonic()
                    progress(f"Scan : {folders} dossiers, {files} fichiers – {node.path}")
                try:
                    with os.scandir(fsutil.lp(node.path)) as it:
                        entries = list(it)
                except OSError as e:
                    errors.append(f"{node.path} : {e.strerror or e}")
                    continue
                for e in entries:
                    try:
                        if is_system(e.name, node.path) or fsutil.is_junk(e.name) or fsutil.is_link(e):
                            continue
                        if e.is_dir(follow_symlinks=False):
                            full = os.path.join(node.path, e.name)
                            if fsutil.path_key(full) not in excluded:
                                child = Folder(full, parent=node)
                                node.children.append(child)
                                stack.append(child)
                        elif e.is_file(follow_symlinks=False):
                            st = e.stat(follow_symlinks=False)
                            node.files[e.name] = (st.st_size, st.st_mtime_ns)
                            files += 1
                    except OSError as err:
                        errors.append(f"{os.path.join(node.path, e.name)} : {err.strerror or err}")
        if progress:
            progress(f"Tri de {files} fichiers…")
        self.known = known or {}
        for root in found:
            self._refresh(root)
        self.roots, self.errors = found, errors

    # -- états
    def _is_saved(self, name, sig, mark: set) -> bool:
        if file_id(name, *sig) in mark:
            return True
        dates = self.known.get((fsutil.rel_key(name), sig[0]), ())
        return any(abs(d - sig[1]) <= fsutil.MTIME_TOLERANCE_NS for d in dates)

    def _refresh(self, node: Folder) -> None:
        """Réévalue un dossier et ses descendants, puis les totaux des parents."""
        for n in reversed(node.subtree(ignored=True)):
            mark = set(self.marks.get(fsutil.path_key(n.path), {}).get("files", ()))
            n.todo = {f for f, sig in n.files.items() if not self._is_saved(f, sig, mark)}
            n.picked = {f: a for f, a in n.picked.items() if f in n.todo and not n.ignored}
            n.add_up()
        self._up(node.parent)

    @staticmethod
    def _up(node: Folder | None) -> None:
        while node is not None:
            node.add_up()
            node = node.parent

    # -- sélection à transférer
    def pick(self, node: Folder, name: str | None = None) -> None:
        """Coche ou décoche un dossier entier, ou un seul de ses fichiers."""
        if node.ignored:
            return
        if name is not None:
            if name in node.picked:
                del node.picked[name]
            elif name in node.todo:
                node.picked[name] = None
            self._up(node)
            return
        select = node.n_picked < node.pending
        for n in reversed(node.subtree()):
            n.picked = dict.fromkeys(n.todo, node) if select else {}
            n.add_up()
        self._up(node.parent)

    def selection(self) -> list[tuple[Folder, str, str]]:
        """(dossier, nom, chemin relatif à créer dans la destination)."""
        out = []
        for root in self.roots:
            for n in root.subtree():
                for name, anchor in n.picked.items():
                    rel = name
                    if anchor is not None:
                        inside = os.path.relpath(os.path.join(n.path, name), anchor.path)
                        rel = os.path.join(os.path.basename(anchor.path), inside)
                    out.append((n, name, rel))
        return out

    # -- « déjà sauvegardé »
    def mark_files(self, node: Folder, names, refresh=True) -> None:
        key = fsutil.path_key(node.path)
        ids = set(self.marks.get(key, {}).get("files", ()))
        present = {n: file_id(n, *sig) for n, sig in node.files.items()}
        ids = (ids & set(present.values())) | {present[n] for n in names}
        self.marks[key] = {"at": datetime.now().isoformat(timespec="minutes"), "files": sorted(ids)}
        if refresh:
            self._refresh(node)

    def mark_done(self, node: Folder) -> None:
        for n in node.subtree():
            if n.todo:
                self.mark_files(n, n.todo, refresh=False)
        self._refresh(node)

    def unmark(self, node: Folder) -> None:
        for n in node.subtree():
            self.marks.pop(fsutil.path_key(n.path), None)
        self._refresh(node)

    def transferred(self, done: list[tuple[Folder, str, tuple]]) -> None:
        """Enregistre les fichiers dont la copie dans la cible est vérifiée."""
        by_node: dict[int, tuple] = {}
        for node, name, sig in done:
            node.files[name] = sig
            by_node.setdefault(id(node), (node, []))[1].append(name)
        for node, names in by_node.values():
            self.mark_files(node, names)

    # -- dossiers ignorés
    def ignore(self, node: Folder) -> None:
        if not node.ignored:
            node.ignored = True
            self.ignored.append(node.path)
            self._refresh(node)

    def unignore(self, node: Folder) -> bool:
        """Renvoie True si un nouveau scan est nécessaire pour voir le contenu."""
        key = fsutil.path_key(node.path)
        self.ignored[:] = [p for p in self.ignored if fsutil.path_key(p) != key]
        node.ignored = False
        self._refresh(node)
        return not node.scanned
