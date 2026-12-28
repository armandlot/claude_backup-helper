"""Réglages et mémoire de l'outil (JSON, hors du dépôt)."""
from __future__ import annotations

import json
import os
import sys
import time


def data_dir() -> str:
    base = os.environ.get("BACKUP_HELPER_DATA")
    if not base:
        if sys.platform == "win32":
            base = os.path.join(os.environ["APPDATA"], "BackupHelper")
        else:
            base = os.path.expanduser("~/.config/backup-helper")
    return base


DEFAULT_CONFIG = {
    # Le premier support est la cible : c'est là que tous les fichiers sont rangés.
    # Les suivants, ajoutés dans les réglages, en reçoivent la copie.
    "supports": [{"name": "Cible backup", "path": "", "serial": None}],
    "roots": [],          # limite à certains dossiers de la cible ; vide : toute la cible
    "scan_path": "",      # dernier disque ou dossier scanné
    "ignored": [],        # dossiers du PC à toujours ignorer
    # Listes de départ, modifiables dans les réglages (voir fsutil.NameFilter).
    "scan_skip": [
        "\\Windows", "\\Windows.old", "\\Program Files", "\\Program Files (x86)", "\\ProgramData",
        "\\Recovery", "\\PerfLogs", "\\MSOCache", "\\Config.Msi", "\\$WinREAgent", "\\$Windows.~*",
        "\\$SysReset", "\\pagefile.sys", "\\hiberfil.sys", "\\swapfile.sys", "\\DumpStack.log*",
        "AppData", "NTUSER.*", "node_modules", "__pycache__"],
    "always_skip": [
        "Thumbs.db", "desktop.ini", ".DS_Store", "~$*", "$RECYCLE.BIN", "System Volume Information",
        ".tmp.drivedownload", ".tmp.driveupload"],
    "google_client": "",  # chemin du JSON téléchargé depuis Google Cloud
}
DEFAULT_STATE = {
    "marks": {},      # dossier -> {"at", "files"} : ce qui a été coché
    "destinations": {},  # dossier du PC -> dernière destination dans la cible
    "identical": {},  # contenus déjà comparés, aux dates différentes
    "last_ok": {},    # support -> date de la dernière vérification sans écart
}


class Store:
    def __init__(self, directory: str | None = None):
        self.dir = directory or data_dir()
        os.makedirs(self.dir, exist_ok=True)
        self.warnings: list[str] = []
        self.config = self._load("config.json", DEFAULT_CONFIG)
        self.state = self._load("state.json", DEFAULT_STATE)

    def _load(self, name: str, default: dict) -> dict:
        data = json.loads(json.dumps(default))
        path = os.path.join(self.dir, name)
        try:
            with open(path, encoding="utf-8") as f:
                loaded = json.load(f)
            if not isinstance(loaded, dict):
                raise ValueError("format inattendu")
            data.update(loaded)
        except FileNotFoundError:
            pass
        except ValueError:
            kept = f"{path}.illisible-{int(time.time())}"
            os.replace(path, kept)
            self.warnings.append(f"{name} était illisible. Il est conservé ici : {kept}")
        return data

    def _save(self, name: str, data: dict) -> None:
        path = os.path.join(self.dir, name)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)

    def save_config(self) -> None:
        self._save("config.json", self.config)

    def save_state(self) -> None:
        self._save("state.json", self.state)
