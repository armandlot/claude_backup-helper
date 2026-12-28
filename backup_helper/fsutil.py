"""Accès disque : chemins longs, parcours, volumes, copie vérifiée."""
from __future__ import annotations

import ctypes
import fnmatch
import hashlib
import os
import re
import shutil
import string
import sys
import unicodedata

WINDOWS = sys.platform == "win32"
CHUNK = 1024 * 1024
PART_SUFFIX = ".bhpart"

MTIME_TOLERANCE_NS = 2_000_000_000  # exFAT/FAT arrondissent à 2 secondes


class Cancelled(Exception):
    """L'utilisateur a interrompu l'opération."""


class CopyError(Exception):
    """La copie n'a pas pu être faite ou vérifiée ; la destination est intacte."""


def lp(path: str) -> str:
    """Préfixe Windows levant la limite de 260 caractères."""
    if not WINDOWS or path.startswith("\\\\?\\"):
        return path
    path = os.path.abspath(path)
    if path.startswith("\\\\"):
        return "\\\\?\\UNC\\" + path[2:]
    return "\\\\?\\" + path


def path_key(path: str) -> str:
    """Clé de comparaison d'un chemin absolu."""
    return os.path.normcase(os.path.normpath(path))


def rel_key(rel: str) -> str:
    """Clé d'un chemin relatif, indépendante de la casse et de la forme Unicode."""
    return unicodedata.normalize("NFC", rel.replace("\\", "/")).casefold()


def is_inside(path: str, parent: str) -> bool:
    p, q = path_key(path), path_key(parent)
    return p == q or p.startswith(q.rstrip(os.sep) + os.sep)


class NameFilter:
    """Noms à passer, d'après les listes des réglages.

    `*` et `?` sont admis. Un nom précédé de `\\` ne vaut qu'à la racine d'un disque.
    Les fichiers de copie en cours de l'outil sont toujours passés.
    """

    def __init__(self, *lists):
        names = [n.strip().casefold() for names in lists for n in names if n.strip().strip("\\/")]
        self._root = self._compile([n[1:] for n in names if n[0] in "\\/"])
        self._any = self._compile([n for n in names if n[0] not in "\\/"] + ["*" + PART_SUFFIX])

    @staticmethod
    def _compile(names):
        plain = {n for n in names if not set(n) & set("*?")}
        # `[` est un caractère ordinaire dans un nom de fichier.
        globs = [fnmatch.translate(n.replace("[", "[[]")) for n in names if n not in plain]
        return plain, re.compile("|".join(globs) or r"(?!)")

    def __call__(self, name: str, at_drive_root: bool = False) -> bool:
        low = name.casefold()
        plain, globs = self._any
        if low in plain or globs.match(low):
            return True
        if not at_drive_root:
            return False
        plain, globs = self._root
        return low in plain or bool(globs.match(low))


def is_link(entry: os.DirEntry) -> bool:
    """Lien symbolique ou jonction (OneDrive n'en est pas un : il est parcouru)."""
    return entry.is_symlink() or (hasattr(entry, "is_junction") and entry.is_junction())


def check(cancel) -> None:
    if cancel is not None and cancel.is_set():
        raise Cancelled()


def hash_file(path: str, cancel=None) -> str:
    h = hashlib.blake2b(digest_size=32)
    with open(lp(path), "rb") as f:
        while chunk := f.read(CHUNK):
            check(cancel)
            h.update(chunk)
    return h.hexdigest()


def stat_sig(path: str):
    """(taille, mtime_ns), ou None si le fichier n'existe pas."""
    try:
        st = os.stat(lp(path))
    except FileNotFoundError:
        return None
    return st.st_size, st.st_mtime_ns


def _install(tmp: str, dst: str, digest: str, mtime_ns: int, expect_dst, cancel) -> None:
    """Relit le fichier temporaire puis le met en place."""
    if hash_file(tmp, cancel) != digest:
        raise CopyError("la relecture ne correspond pas à l'original")
    os.utime(lp(tmp), ns=(mtime_ns, mtime_ns))
    if stat_sig(dst) != expect_dst:
        raise CopyError("la destination a changé depuis la vérification")
    os.replace(lp(tmp), lp(dst))


def _remove_quietly(path: str) -> None:
    try:
        os.remove(lp(path))
    except OSError:
        pass


def copy_verified(src: str, dst: str, expect_src, expect_dst, cancel=None, on_bytes=None) -> None:
    """Copie via un fichier temporaire, relu avant de prendre sa place définitive.

    `expect_*` sont les signatures vues à la vérification : si l'un des deux
    fichiers a bougé depuis, rien n'est écrasé.
    """
    if stat_sig(src) != expect_src:
        raise CopyError("l'original a changé depuis la vérification")
    if stat_sig(dst) != expect_dst:
        raise CopyError("la destination a changé depuis la vérification")
    os.makedirs(lp(os.path.dirname(dst)), exist_ok=True)
    tmp = dst + PART_SUFFIX
    try:
        h = hashlib.blake2b(digest_size=32)
        with open(lp(src), "rb") as fi, open(lp(tmp), "wb") as fo:
            while chunk := fi.read(CHUNK):
                check(cancel)
                h.update(chunk)
                fo.write(chunk)
                if on_bytes:
                    on_bytes(len(chunk))
            fo.flush()
            os.fsync(fo.fileno())
        if stat_sig(src) != expect_src:
            raise CopyError("l'original a changé pendant la copie")
        _install(tmp, dst, h.hexdigest(), expect_src[1], expect_dst, cancel)
    except BaseException:
        _remove_quietly(tmp)
        raise


def write_verified(data: bytes, dst: str, mtime_ns: int, expect_dst) -> None:
    os.makedirs(lp(os.path.dirname(dst)), exist_ok=True)
    tmp = dst + PART_SUFFIX
    try:
        with open(lp(tmp), "wb") as fo:
            fo.write(data)
            fo.flush()
            os.fsync(fo.fileno())
        digest = hashlib.blake2b(data, digest_size=32).hexdigest()
        _install(tmp, dst, digest, mtime_ns, expect_dst, None)
    except BaseException:
        _remove_quietly(tmp)
        raise


def free_space(path: str) -> int:
    return shutil.disk_usage(path).free


# --- Volumes ---------------------------------------------------------------

def _volume_info(root: str):
    """(numéro de série, nom) du volume, ou (None, '')."""
    if not WINDOWS:
        return None, ""
    label = ctypes.create_unicode_buffer(261)
    serial = ctypes.c_uint32()
    ok = ctypes.windll.kernel32.GetVolumeInformationW(
        ctypes.c_wchar_p(root), label, 261, ctypes.byref(serial), None, None, None, 0)
    return (f"{serial.value:08X}", label.value) if ok else (None, "")


def drive_root(path: str) -> str:
    return os.path.splitdrive(os.path.abspath(path))[0] + os.sep


def volume_serial(path: str):
    return _volume_info(drive_root(path))[0]


def on_system_drive(path: str) -> bool:
    """Vrai si le dossier est sur le disque de Windows (d'après Windows lui-même)."""
    system = os.environ.get("SystemDrive")
    return bool(WINDOWS and system and path_key(drive_root(path)) == path_key(system + os.sep))


def drive_letters() -> list[str]:
    if not WINDOWS:
        return []
    mask = ctypes.windll.kernel32.GetLogicalDrives()
    return [f"{c}:\\" for i, c in enumerate(string.ascii_uppercase) if mask >> i & 1]


def available_drives() -> list[tuple[str, str]]:
    """(chemin, nom) des disques lisibles, hors lecteurs CD."""
    if not WINDOWS:
        return [(os.path.expanduser("~"), "")]
    cdrom, out = 5, []
    for d in drive_letters():
        if ctypes.windll.kernel32.GetDriveTypeW(ctypes.c_wchar_p(d)) != cdrom:
            serial, label = _volume_info(d)
            if serial:
                out.append((d, label))
    return out


def locate(path: str, serial: str | None) -> str | None:
    """Retrouve un dossier même si la lettre du disque a changé.

    Avec un numéro de série connu, un autre disque ayant pris la même lettre
    n'est jamais accepté à sa place.
    """
    if not path:
        return None
    if not serial or not WINDOWS:
        return path if os.path.isdir(lp(path)) else None
    tail = os.path.splitdrive(path)[1]
    for root in [drive_root(path)] + drive_letters():
        if _volume_info(root)[0] == serial:
            candidate = root.rstrip("\\") + tail
            return candidate if os.path.isdir(lp(candidate)) else None
    return None


def human(n: float) -> str:
    for unit in ("o", "Ko", "Mo", "Go"):
        if n < 1024:
            return f"{n:.0f} {unit}" if unit in ("o", "Ko") else f"{n:.1f} {unit}".replace(".", ",")
        n /= 1024
    return f"{n:.1f} To".replace(".", ",")
