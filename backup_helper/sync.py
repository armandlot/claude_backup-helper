"""Comparaison des supports et copie des écarts validés. Ne supprime jamais rien."""
from __future__ import annotations

import os
from dataclasses import dataclass, field

from . import fsutil
from .fsutil import rel_key

# Raccourcis Google : extension locale -> (type MIME d'export, extension exportée).
GOOGLE_EXPORT = {
    ".gdoc": ("application/vnd.openxmlformats-officedocument.wordprocessingml.document", ".docx"),
    ".gsheet": ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", ".xlsx"),
    ".gslides": ("application/vnd.openxmlformats-officedocument.presentationml.presentation", ".pptx"),
    ".gdraw": ("application/pdf", ".pdf"),
}
GOOGLE_OTHER = {".gform", ".gsite", ".gmap", ".gscript", ".gjam", ".gtable", ".glink", ".gvid",
                ".gshortcut", ".gnote"}
EXPORT_TAG = " (export Google)"
MTIME_TOLERANCE_NS = 2_000_000_000  # exFAT/FAT arrondissent à 2 secondes

MISSING, OUTDATED, EXPORT, EXTRA, NEWER, DAMAGED = (
    "missing", "outdated", "export", "extra", "newer", "damaged")
# Cochés d'office : uniquement ce qui va de la référence vers les copies.
SAFE_KINDS = {MISSING, OUTDATED, EXPORT}


class SyncError(Exception):
    pass


@dataclass
class Entry:
    rel: str
    size: int
    mtime: int

    @property
    def sig(self):
        return self.size, self.mtime


@dataclass
class Tree:
    base: str
    files: dict = field(default_factory=dict)      # clé -> Entry
    google: dict = field(default_factory=dict)     # clé -> Entry (raccourcis exportables)
    unsupported: list = field(default_factory=list)
    errors: list = field(default_factory=list)
    unreadable: list = field(default_factory=list)  # clés de dossiers ou fichiers illisibles

    def abs(self, rel: str) -> str:
        return os.path.join(self.base, rel)

    def uncertain(self, key: str) -> bool:
        """Vrai si l'absence de ce fichier peut venir d'une erreur de lecture."""
        return any(key == u or key.startswith(u + "/") for u in self.unreadable)


@dataclass
class Action:
    kind: str
    support: str       # support concerné par l'écart
    rel: str
    src: str
    dst: str
    src_sig: tuple
    dst_sig: tuple | None
    checked: bool = False
    google_id: str = ""

    @property
    def size(self) -> int:
        return 0 if self.kind == EXPORT else self.src_sig[0]


@dataclass
class Report:
    support: str
    files: int = 0
    actions: list = field(default_factory=list)
    errors: list = field(default_factory=list)
    unverified: list = field(default_factory=list)  # exports Google dont la fraîcheur est inconnue

    @property
    def complete(self) -> bool:
        """Tout le contenu de la référence est présent, identique et vérifié."""
        return not self.errors and not self.unverified and all(a.kind == EXTRA for a in self.actions)


def list_tree(base: str, roots: list[str], must_exist: bool, cancel=None, progress=None) -> Tree:
    tree = Tree(base)
    for root in roots:
        top = os.path.join(base, root)
        if not os.path.isdir(fsutil.lp(top)):
            if must_exist:
                raise SyncError(f"Dossier de référence introuvable : {top}")
            continue
        stack = [root]
        while stack:
            fsutil.check(cancel)
            rel_dir = stack.pop()
            if progress:
                progress(f"Lecture de {tree.abs(rel_dir)}")
            try:
                with os.scandir(fsutil.lp(tree.abs(rel_dir))) as it:
                    entries = list(it)
            except OSError as e:
                tree.errors.append(f"{tree.abs(rel_dir)} : {e.strerror or e}")
                tree.unreadable.append(rel_key(rel_dir))
                continue
            for e in entries:
                rel = os.path.join(rel_dir, e.name)
                try:
                    if fsutil.is_junk(e.name):
                        continue
                    if fsutil.is_link(e):
                        tree.errors.append(f"{tree.abs(rel)} : lien non suivi, contenu non vérifié")
                        tree.unreadable.append(rel_key(rel))
                    elif e.is_dir(follow_symlinks=False):
                        stack.append(rel)
                    else:
                        st = e.stat(follow_symlinks=False)
                        entry = Entry(rel, st.st_size, st.st_mtime_ns)
                        ext = os.path.splitext(e.name)[1].lower()
                        if ext in GOOGLE_EXPORT:
                            tree.google[rel_key(rel)] = entry
                        elif ext in GOOGLE_OTHER:
                            tree.unsupported.append(rel)
                        else:
                            tree.files[rel_key(rel)] = entry
                except OSError as err:
                    tree.errors.append(f"{tree.abs(rel)} : {err.strerror or err}")
                    tree.unreadable.append(rel_key(rel))
    return tree


def export_rel(rel: str) -> str:
    stem, ext = os.path.splitext(rel)
    return stem + EXPORT_TAG + GOOGLE_EXPORT[ext.lower()][1]


def compare(ref: Tree, tree: Tree, support: str, identical: dict, deep=False,
            google=None, cancel=None, progress=None) -> Report:
    """Écarts entre la référence et un support.

    `identical` retient les contenus déjà comparés dont seules les dates
    diffèrent, pour ne pas les relire à chaque fois. `google`, s'il est fourni,
    donne la date de modification réelle des Google Docs.
    """
    rep = Report(support, files=len(tree.files), errors=list(tree.errors))

    def add(kind, rel, src, dst, src_sig, dst_sig, **kw):
        rep.actions.append(Action(kind, support, rel, src, dst, src_sig, dst_sig,
                                  checked=kind in SAFE_KINDS, **kw))

    for i, (key, r) in enumerate(ref.files.items()):
        fsutil.check(cancel)
        if progress and i % 50 == 0:
            progress(f"{support} : {i}/{len(ref.files)} – {r.rel}")
        src, d = ref.abs(r.rel), tree.files.get(key)
        if d is None:
            if not tree.uncertain(key):
                add(MISSING, r.rel, src, tree.abs(r.rel), r.sig, None)
            continue
        dst = tree.abs(d.rel)
        same_date = abs(r.mtime - d.mtime) <= MTIME_TOLERANCE_NS
        same = r.size == d.size
        if same and (deep or not same_date):
            memo, sig = f"{support}|{key}", [r.size, r.mtime, d.mtime]
            if deep or identical.get(memo) != sig:
                try:
                    same = fsutil.hash_file(src, cancel) == fsutil.hash_file(dst, cancel)
                except OSError as e:
                    rep.errors.append(f"{r.rel} : {e.strerror or e}")
                    continue
                if same and not same_date:
                    identical[memo] = sig
                elif not same:
                    identical.pop(memo, None)
        if same:
            continue
        if same_date:
            add(DAMAGED, r.rel, src, dst, r.sig, d.sig)
        elif r.mtime > d.mtime:
            add(OUTDATED, r.rel, src, dst, r.sig, d.sig)
        else:
            add(NEWER, r.rel, dst, src, d.sig, r.sig)

    exports = set()
    for key, g in ref.google.items():
        fsutil.check(cancel)
        rel = export_rel(g.rel)
        ekey = rel_key(rel)
        exports.add(ekey)
        d = tree.files.get(ekey)
        if d is None and tree.uncertain(ekey):
            continue
        if google is None:
            if d is None:
                add(EXPORT, rel, ref.abs(g.rel), tree.abs(rel), g.sig, None)
            else:
                rep.unverified.append(rel)
            continue
        if progress:
            progress(f"Google : {g.rel}")
        try:
            file_id, modified = google.lookup(ref.abs(g.rel))
        except Exception as e:
            rep.errors.append(f"{g.rel} : {e}")
            continue
        if d is None or d.mtime + MTIME_TOLERANCE_NS < modified:
            add(EXPORT, rel, ref.abs(g.rel), tree.abs(d.rel if d else rel), (0, modified),
                d.sig if d else None, google_id=file_id)

    for key, d in tree.files.items():
        if key not in ref.files and key not in exports and not ref.uncertain(key):
            add(EXTRA, d.rel, tree.abs(d.rel), ref.abs(d.rel), d.sig, None)
    return rep


def index(tree: Tree) -> set:
    """(nom, taille) de tous les fichiers archivés."""
    return {(rel_key(os.path.basename(e.rel)), e.size) for e in tree.files.values()}


def check_space(actions: list[Action], bases: dict) -> list[str]:
    """Messages d'alerte si un support n'a pas la place. `bases` : nom -> chemin."""
    out = []
    for name, base in bases.items():
        need = sum(a.size for a in actions if fsutil.is_inside(a.dst, base))
        free = fsutil.free_space(base)
        if need > free:
            out.append(f"{name} : il faut {human(need)}, il reste {human(free)}.")
    return out


def execute(actions: list[Action], google=None, cancel=None, progress=None):
    """Applique les actions. Renvoie (nombre de réussites, erreurs)."""
    done, errors, cache = 0, [], {}
    total = sum(a.size for a in actions)
    copied = 0

    for i, a in enumerate(actions, 1):
        fsutil.check(cancel)

        def on_bytes(n):
            nonlocal copied
            copied += n
            if progress:
                progress(f"{i}/{len(actions)} – {human(copied)} sur {human(total)} – {a.rel}")

        on_bytes(0)
        try:
            if a.kind == EXPORT:
                if google is None or not a.google_id:
                    raise fsutil.CopyError("connexion Google nécessaire, puis nouvelle vérification")
                if a.google_id not in cache:
                    cache.clear()  # un seul document en mémoire à la fois
                    ext = os.path.splitext(a.src)[1].lower()
                    cache[a.google_id] = google.export(a.google_id, GOOGLE_EXPORT[ext][0])
                fsutil.write_verified(cache[a.google_id], a.dst, a.src_sig[1], a.dst_sig)
            else:
                fsutil.copy_verified(a.src, a.dst, a.src_sig, a.dst_sig, cancel, on_bytes)
            done += 1
        except fsutil.Cancelled:
            raise
        except Exception as e:
            errors.append(f"{a.dst} : {getattr(e, 'strerror', None) or e}")
    return done, errors


def human(n: float) -> str:
    for unit in ("o", "Ko", "Mo", "Go"):
        if n < 1024:
            return f"{n:.0f} {unit}" if unit in ("o", "Ko") else f"{n:.1f} {unit}".replace(".", ",")
        n /= 1024
    return f"{n:.1f} To".replace(".", ",")
