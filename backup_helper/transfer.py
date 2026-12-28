"""Copie d'une sélection du PC vers un dossier de la cible."""
from __future__ import annotations

import os
from dataclasses import dataclass, field

from . import fsutil
from .fsutil import path_key

REPLACE, KEEP_BOTH = "replace", "keep_both"


@dataclass
class Item:
    node: object
    name: str
    src: str
    dst: str
    sig: tuple
    dst_sig: tuple | None = None


@dataclass
class Plan:
    new: list = field(default_factory=list)
    present: list = field(default_factory=list)   # contenu déjà identique
    conflict: list = field(default_factory=list)  # même nom, contenu différent
    errors: list = field(default_factory=list)

    @property
    def newer_in_target(self) -> int:
        return sum(i.dst_sig[1] > i.sig[1] for i in self.conflict)


def free_name(path: str, taken: set) -> str:
    stem, ext = os.path.splitext(path)
    n = 2
    while path_key(path) in taken or os.path.lexists(fsutil.lp(path)):
        path = f"{stem} ({n}){ext}"
        n += 1
    return path


def prepare(selection, dest: str, cancel=None, progress=None) -> Plan:
    """Répartit la sélection : à copier, déjà présent, en conflit. N'écrit rien."""
    plan, taken = Plan(), set()
    for i, (node, name, rel) in enumerate(selection):
        fsutil.check(cancel)
        if progress and i % 20 == 0:
            progress(f"Préparation {i}/{len(selection)} – {name}")
        src, dst = os.path.join(node.path, name), os.path.join(dest, rel)
        try:
            sig = fsutil.stat_sig(src)
            if sig is None:
                plan.errors.append(f"{src} : n'existe plus")
                continue
            # Deux fichiers sélectionnés portant le même nom : on garde les deux.
            if path_key(dst) in taken:
                dst = free_name(dst, taken)
            taken.add(path_key(dst))
            item = Item(node, name, src, dst, sig, fsutil.stat_sig(dst))
            if item.dst_sig is None:
                plan.new.append(item)
            elif os.path.isdir(fsutil.lp(dst)):
                plan.errors.append(f"{dst} : un dossier porte déjà ce nom")
            elif item.dst_sig[0] == sig[0] and fsutil.hash_file(src, cancel) == fsutil.hash_file(dst, cancel):
                plan.present.append(item)
            else:
                plan.conflict.append(item)
        except OSError as e:
            plan.errors.append(f"{src} : {e.strerror or e}")
    return plan


def execute(plan: Plan, on_conflict: str, cancel=None, progress=None):
    """Copie et relit chaque fichier. Renvoie (réussis, erreurs, interrompu)."""
    done, errors = list(plan.present), list(plan.errors)
    items = plan.new + plan.conflict
    taken = {path_key(i.dst) for i in items + plan.present}
    total, copied = sum(i.sig[0] for i in items), 0
    for n, item in enumerate(items, 1):
        def on_bytes(size):
            nonlocal copied
            copied += size
            if progress:
                progress(f"{n}/{len(items)} – {fsutil.human(copied)} sur {fsutil.human(total)} – {item.name}")
        try:
            on_bytes(0)
            if item.dst_sig is not None and on_conflict == KEEP_BOTH:
                item.dst = free_name(item.dst, taken)
                item.dst_sig = None
                taken.add(path_key(item.dst))
            fsutil.copy_verified(item.src, item.dst, item.sig, item.dst_sig, cancel, on_bytes)
            done.append(item)
        except fsutil.Cancelled:
            return done, errors, True
        except Exception as e:
            errors.append(f"{item.src} : {getattr(e, 'strerror', None) or e}")
    return done, errors, False
