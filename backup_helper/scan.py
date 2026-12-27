"""Scan du PC et checklist « backup fait »."""
from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass, field
from datetime import datetime

from . import fsutil

# À la racine d'un disque : système et programmes.
SYSTEM_AT_ROOT = {
    "windows", "windows.old", "program files", "program files (x86)", "programdata",
    "$recycle.bin", "system volume information", "recovery", "perflogs", "msocache",
    "$winreagent", "$windows.~bt", "$windows.~ws", "$sysreset", "config.msi",
    "pagefile.sys", "hiberfil.sys", "swapfile.sys", "dumpstack.log.tmp",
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


@dataclass
class Folder:
    path: str
    files: dict = field(default_factory=dict)     # nom -> (taille, mtime_ns)
    children: list = field(default_factory=list)  # Folder
    parent: "Folder | None" = None
    ignored: bool = False
    scanned: bool = True
    # Totaux, sous-dossiers compris et dossiers ignorés exclus.
    total: int = 0
    pending: int = 0
    size: int = 0
    latest: int = 0

    @property
    def state(self) -> str:
        if self.ignored:
            return IGNORED
        if self.pending == 0:
            return DONE
        return TODO if self.pending == self.total else PARTIAL

    def walk(self):
        """Ce dossier et ses descendants non ignorés."""
        stack = [self]
        while stack:
            node = stack.pop()
            if node.ignored:
                continue
            yield node
            stack.extend(node.children)


class Checklist:
    def __init__(self, marks: dict, ignored: list):
        self.marks = marks
        self.ignored = ignored
        self.roots: list[Folder] = []
        self.errors: list[str] = []

    # -- scan
    def scan(self, roots: list[str], exclude: list[str], cancel=None, progress=None) -> None:
        kept: list[str] = []
        for r in sorted({os.path.abspath(r) for r in roots}, key=len):
            if not any(fsutil.is_inside(r, k) for k in kept):
                kept.append(r)
        excluded = {fsutil.path_key(p) for p in exclude}
        ignored = {fsutil.path_key(p) for p in self.ignored}
        found, errors, count = [], [], 0
        for r in kept:
            if fsutil.path_key(r) in excluded:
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
                count += 1
                if progress and count % 200 == 0:
                    progress(f"{count} dossiers lus – {node.path}")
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
                        full = os.path.join(node.path, e.name)
                        if e.is_dir(follow_symlinks=False):
                            if fsutil.path_key(full) not in excluded:
                                child = Folder(full, parent=node)
                                node.children.append(child)
                                stack.append(child)
                        elif e.is_file(follow_symlinks=False):
                            st = e.stat(follow_symlinks=False)
                            node.files[e.name] = (st.st_size, st.st_mtime_ns)
                    except OSError as err:
                        errors.append(f"{os.path.join(node.path, e.name)} : {err.strerror or err}")
        self.roots, self.errors = found, errors
        self.recompute()

    # -- états
    def pending_files(self, node: Folder) -> list[str]:
        """Fichiers directs du dossier, nouveaux ou modifiés depuis la coche."""
        mark = self.marks.get(fsutil.path_key(node.path))
        if not mark:
            return list(node.files)
        known = set(mark["files"])
        return [n for n, (s, m) in node.files.items() if file_id(n, s, m) not in known]

    def recompute(self) -> None:
        for root in self.roots:
            for node in reversed(list(self._preorder(root))):
                node.total = len(node.files)
                node.pending = len(self.pending_files(node))
                node.size = sum(s for s, _ in node.files.values())
                node.latest = max((m for _, m in node.files.values()), default=0)
                for c in node.children:
                    if not c.ignored:
                        node.total += c.total
                        node.pending += c.pending
                        node.size += c.size
                        node.latest = max(node.latest, c.latest)

    @staticmethod
    def _preorder(root: Folder):
        stack = [root]
        while stack:
            node = stack.pop()
            yield node
            stack.extend(node.children)

    def all_pending(self, node: Folder) -> list[str]:
        """Chemins complets restant à sauvegarder, sous-dossiers compris."""
        return [os.path.join(n.path, f) for n in node.walk() for f in self.pending_files(n)]

    # -- actions
    def mark_done(self, node: Folder) -> None:
        now = datetime.now().isoformat(timespec="minutes")
        for n in node.walk():
            if n.files:
                self.marks[fsutil.path_key(n.path)] = {
                    "at": now, "files": [file_id(f, s, m) for f, (s, m) in n.files.items()]}
        self.recompute()

    def unmark(self, node: Folder) -> None:
        for n in node.walk():
            self.marks.pop(fsutil.path_key(n.path), None)
        self.recompute()

    def done_at(self, node: Folder) -> str:
        return max((self.marks[k]["at"] for n in node.walk()
                    if (k := fsutil.path_key(n.path)) in self.marks), default="")

    def ignore(self, node: Folder) -> None:
        if not node.ignored:
            node.ignored = True
            self.ignored.append(node.path)
            self.recompute()

    def unignore(self, node: Folder) -> bool:
        """Renvoie True si un nouveau scan est nécessaire pour voir le contenu."""
        key = fsutil.path_key(node.path)
        self.ignored[:] = [p for p in self.ignored if fsutil.path_key(p) != key]
        node.ignored = False
        self.recompute()
        return not node.scanned

    def missing_from(self, node: Folder, index: set) -> list[str]:
        """Fichiers à sauvegarder dont ni le nom ni la taille ne se retrouvent dans l'archive."""
        return [os.path.join(n.path, f) for n in node.walk() for f in self.pending_files(n)
                if (fsutil.rel_key(f), n.files[f][0]) not in index]
