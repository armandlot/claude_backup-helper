"""Export des Google Docs. Lecture seule ; aucun jeton n'est écrit sur le disque."""
from __future__ import annotations

import base64
import hashlib
import json
import re
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from os.path import basename, dirname, splitext

from . import fsutil

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
API = "https://www.googleapis.com/drive/v3/files"
SCOPE = "https://www.googleapis.com/auth/drive.readonly"
STUB_MIME = {".gdoc": "document", ".gsheet": "spreadsheet", ".gslides": "presentation",
             ".gdraw": "drawing"}


class GoogleError(Exception):
    pass


class _Redirect(urllib.request.HTTPRedirectHandler):
    """Ne transmet pas le jeton à un autre hôte lors d'une redirection."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None and new.host != req.host:
            new.remove_header("Authorization")
        return new


_opener = urllib.request.build_opener(_Redirect)


def load_client(path: str) -> tuple[str, str]:
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)["installed"]
        return data["client_id"], data["client_secret"]
    except (OSError, ValueError, KeyError, TypeError):
        raise GoogleError("Fichier client Google illisible. Il doit venir d'un client de type "
                          "« Application de bureau ».") from None


def connect(client_path: str, cancel=None, timeout=180, open_browser=webbrowser.open) -> "Google":
    """Connexion dans le navigateur (PKCE + state, retour sur 127.0.0.1)."""
    client_id, client_secret = load_client(client_path)
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(32)
    answer: dict = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            url = urllib.parse.urlparse(self.path)
            q = {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}
            ok = url.path == "/" and secrets.compare_digest(q.get("state", "").encode(), state.encode())
            if ok:
                answer.update(q)
            self.send_response(200 if ok else 400)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(("Vous pouvez fermer cet onglet et revenir à l'assistant."
                              if ok else "Requête refusée.").encode())

        def log_message(self, *args):  # l'URL contient le code : jamais de journal
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    server.timeout = 0.5
    try:
        redirect = f"http://127.0.0.1:{server.server_port}/"
        open_browser(AUTH_URL + "?" + urllib.parse.urlencode({
            "client_id": client_id, "redirect_uri": redirect, "response_type": "code",
            "scope": SCOPE, "state": state, "code_challenge": challenge,
            "code_challenge_method": "S256", "prompt": "select_account"}))
        end = time.monotonic() + timeout
        while not answer:
            fsutil.check(cancel)
            if time.monotonic() > end:
                raise GoogleError("Pas de réponse de Google : connexion abandonnée.")
            server.handle_request()
    finally:
        server.server_close()
    if "code" not in answer:
        raise GoogleError("Connexion Google refusée ou annulée.")
    body = urllib.parse.urlencode({
        "client_id": client_id, "client_secret": client_secret, "code": answer["code"],
        "code_verifier": verifier, "grant_type": "authorization_code",
        "redirect_uri": redirect}).encode()
    try:
        with _opener.open(urllib.request.Request(TOKEN_URL, data=body), timeout=30) as r:
            token = json.load(r)
    except urllib.error.HTTPError as e:
        raise GoogleError(f"Google a refusé la connexion (erreur {e.code}).") from None
    except OSError:
        raise GoogleError("Google est injoignable.") from None
    if SCOPE not in token.get("scope", "").split():
        raise GoogleError("L'accès en lecture au Drive n'a pas été accordé.")
    return Google(token["access_token"], time.time() + int(token.get("expires_in", 3600)))


class Google:
    """Accès valable environ une heure, gardé en mémoire uniquement."""

    def __init__(self, token: str, expires: float):
        self._token = token
        self._expires = expires
        self._seen: dict = {}

    @property
    def alive(self) -> bool:
        return time.time() < self._expires - 60

    def reset(self) -> None:
        """À appeler avant chaque vérification, pour relire les dates."""
        self._seen.clear()

    def _get(self, url: str) -> bytes:
        if not self.alive:
            raise GoogleError("connexion Google expirée, reconnectez-vous")
        req = urllib.request.Request(url, headers={"Authorization": "Bearer " + self._token})
        for attempt in range(4):
            try:
                with _opener.open(req, timeout=120) as r:
                    return r.read()
            except urllib.error.HTTPError as e:
                reason = ""
                try:
                    reason = json.load(e)["error"]["errors"][0]["reason"]
                except (ValueError, KeyError, IndexError, TypeError):
                    pass
                retry = e.code in (429, 500, 502, 503) or "ateLimitExceeded" in reason
                if retry and attempt < 3:
                    time.sleep(2 ** attempt)
                    continue
                raise GoogleError(f"erreur Google {e.code} {reason}".strip()) from None
            except OSError:
                if attempt < 3:
                    time.sleep(2 ** attempt)
                    continue
                raise GoogleError("Google est injoignable") from None

    def _api(self, suffix: str, **params) -> dict:
        params["supportsAllDrives"] = "true"
        return json.loads(self._get(f"{API}{suffix}?{urllib.parse.urlencode(params)}"))

    def lookup(self, stub: str) -> tuple[str, int]:
        """(identifiant, date de modification en ns) du document derrière un raccourci."""
        if stub not in self._seen:
            file_id = read_stub(stub) or self._search(stub)
            meta = self._api("/" + urllib.parse.quote(file_id, safe=""), fields="modifiedTime,trashed")
            if meta.get("trashed"):
                raise GoogleError("le document est dans la corbeille Google")
            when = datetime.fromisoformat(meta["modifiedTime"].replace("Z", "+00:00"))
            self._seen[stub] = file_id, int(when.timestamp() * 1000) * 1_000_000
        return self._seen[stub]

    def _search(self, stub: str) -> str:
        """Secours si le raccourci est illisible : même nom, même dossier parent."""
        def esc(s):
            return s.replace("\\", "\\\\").replace("'", "\\'")
        name, ext = splitext(basename(stub))
        q = (f"name = '{esc(name)}' and trashed = false and "
             f"mimeType = 'application/vnd.google-apps.{STUB_MIME[ext.lower()]}'")
        found = self._api("", q=q, fields="files(id,parents)", pageSize="50").get("files", [])
        parent = basename(dirname(stub))
        hits = [f["id"] for f in found for p in f.get("parents", [])
                if self._api("/" + p, fields="name")["name"] == parent]
        if len(hits) != 1:
            raise GoogleError("document Google introuvable ou ambigu")
        return hits[0]

    def export(self, file_id: str, mime: str) -> bytes:
        path = "/" + urllib.parse.quote(file_id, safe="")
        try:
            data = self._get(f"{API}{path}/export?" + urllib.parse.urlencode({"mimeType": mime}))
        except GoogleError as e:
            if "exportSizeLimitExceeded" not in str(e):
                raise
            # Au-delà de 10 Mo, Google fournit un lien de téléchargement direct.
            link = self._api(path, fields="exportLinks").get("exportLinks", {}).get(mime, "")
            if urllib.parse.urlparse(link).hostname != "docs.google.com":
                raise GoogleError("document trop volumineux pour l'export") from None
            data = self._get(link)
        if not data.startswith(b"%PDF" if mime == "application/pdf" else b"PK"):
            raise GoogleError("Google n'a pas renvoyé un document valide")
        return data


def read_stub(path: str) -> str | None:
    """Identifiant contenu dans un .gdoc/.gsheet, ou None."""
    try:
        with open(fsutil.lp(path), encoding="utf-8") as f:
            data = json.loads(f.read(65536))
        if data.get("doc_id"):
            return data["doc_id"]
        m = re.search(r"(?:[?&]id=|/d/)([\w-]{20,})", data.get("url", ""))
        return m and m.group(1)
    except (OSError, ValueError, AttributeError, TypeError):
        return None
