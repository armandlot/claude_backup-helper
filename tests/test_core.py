import hashlib
import json
import os
import threading
import urllib.parse
import urllib.request
from pathlib import Path

import pytest

from backup_helper import fsutil, google, scan, sync, transfer
from backup_helper.store import DEFAULT_CONFIG, Store

R = "Archives"
SKIP = fsutil.NameFilter(DEFAULT_CONFIG["always_skip"], DEFAULT_CONFIG["scan_skip"])


def put(base, rel, data="x", t=1_700_000_000):
    p = Path(base, rel)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(data)
    os.utime(p, (t, t))
    return p


@pytest.fixture
def two(tmp_path):
    ref, d = tmp_path / "ref", tmp_path / "d1"
    (ref / R).mkdir(parents=True)
    d.mkdir()
    return ref, d


def diff(ref, d, **kw):
    kw.setdefault("identical", {})
    return sync.compare(sync.list_tree(str(ref), [R], True), sync.list_tree(str(d), [R], False), "D1", **kw)


def kinds(rep):
    return {a.rel.replace("\\", "/").split("/", 1)[1]: a.kind for a in rep.actions}


# --- synchronisation

def test_full_cycle(two):
    ref, d = two
    put(ref, f"{R}/été/a.txt", "a")
    put(ref, f"{R}/b.txt", "new", 1_700_000_500)
    put(d, f"{R}/b.txt", "old")
    put(d, f"{R}/extra.txt")
    rep = diff(ref, d)
    assert kinds(rep) == {"été/a.txt": "missing", "b.txt": "outdated", "extra.txt": "extra"}
    assert not rep.complete
    todo = [a for a in rep.actions if a.checked]
    assert {a.kind for a in todo} == {"missing", "outdated"}
    assert sync.execute(todo) == (2, [])
    rep = diff(ref, d, deep=True)
    assert rep.complete and kinds(rep) == {"extra.txt": "extra"}
    assert (d / R / "extra.txt").exists() and not (ref / R / "extra.txt").exists()
    assert not list(d.rglob("*" + fsutil.PART_SUFFIX))


def test_newer_copy_never_overwritten_by_default(two):
    ref, d = two
    put(ref, f"{R}/a", "old")
    put(d, f"{R}/a", "newer", 1_700_009_000)
    a, = diff(ref, d).actions
    assert a.kind == "newer" and not a.checked
    assert sync.execute([a]) == (1, [])
    assert (ref / R / "a").read_text() == "newer"


def test_same_content_other_date_is_remembered(two, monkeypatch):
    ref, d = two
    put(ref, f"{R}/a", "same")
    put(d, f"{R}/a", "same", 1_600_000_000)
    memo = {}
    assert diff(ref, d, identical=memo).complete
    monkeypatch.setattr(fsutil, "hash_file", lambda *a: pytest.fail("relu"))
    assert diff(ref, d, identical=memo).complete


def test_silent_corruption_found_by_deep_check(two):
    ref, d = two
    put(ref, f"{R}/a", "good")
    put(d, f"{R}/a", "baad")
    assert diff(ref, d).complete
    a, = diff(ref, d, deep=True).actions
    assert a.kind == "damaged" and not a.checked


def test_missing_reference_is_an_error_not_an_empty_archive(two):
    ref, d = two
    put(d, f"{R}/a")
    (ref / R).rmdir()
    with pytest.raises(sync.SyncError):
        diff(ref, d)


def test_unreadable_folder_is_not_reported_missing(two, monkeypatch):
    ref, d = two
    put(ref, f"{R}/sub/a")
    put(d, f"{R}/sub/a")
    real = os.scandir

    def scandir(p):
        if os.fspath(p).endswith("sub") and "d1" in os.fspath(p):
            raise PermissionError(13, "refusé")
        return real(p)
    monkeypatch.setattr(os, "scandir", scandir)
    rep = diff(ref, d)
    assert rep.actions == [] and rep.errors and not rep.complete


def test_change_after_check_blocks_copy(two):
    ref, d = two
    put(ref, f"{R}/a", "one", 1_700_000_500)
    put(d, f"{R}/a", "zero")
    a, = diff(ref, d).actions
    put(d, f"{R}/a", "touched meanwhile", 1_700_000_900)
    done, errors = sync.execute([a])
    assert done == 0 and len(errors) == 1
    assert (d / R / "a").read_text() == "touched meanwhile"


def test_failed_readback_keeps_old_copy(two, monkeypatch):
    ref, d = two
    put(ref, f"{R}/a", "new", 1_700_000_500)
    put(d, f"{R}/a", "old!")
    a, = diff(ref, d).actions
    monkeypatch.setattr(fsutil, "hash_file", lambda *x: "mauvais")
    assert sync.execute([a])[0] == 0
    assert (d / R / "a").read_text() == "old!"
    assert not list(d.rglob("*" + fsutil.PART_SUFFIX))


def test_cancel_leaves_nothing_partial(two):
    ref, d = two
    put(ref, f"{R}/a")
    a, = diff(ref, d).actions
    stop = threading.Event()
    with pytest.raises(fsutil.Cancelled):
        sync.execute([a], cancel=stop, progress=lambda m: stop.set())
    assert not [p for p in d.rglob("*") if p.is_file()]


def test_long_paths(two):
    ref, d = two
    rel = os.path.join(R, *["dossier-assez-long-%02d" % i for i in range(15)], "f.txt")
    src = fsutil.lp(str(ref / rel))
    os.makedirs(os.path.dirname(src))
    with open(src, "w") as f:
        f.write("x")
    assert sync.execute(diff(ref, d).actions) == (1, [])
    assert diff(ref, d, deep=True).complete


def test_space(two, monkeypatch):
    ref, d = two
    put(ref, f"{R}/a", "x" * 100)
    monkeypatch.setattr(fsutil, "free_space", lambda p: 10)
    assert len(sync.check_space(diff(ref, d).actions, {"ref": str(ref), "d": str(d)})) == 1


# --- Google

class FakeGoogle:
    modified = 1_700_000_000 * 10**9

    def lookup(self, stub):
        return "id1", self.modified

    def export(self, file_id, mime):
        return b"PK-data"


def test_google_docs(two):
    ref, d = two
    put(ref, f"{R}/Budget.gsheet", json.dumps({"doc_id": "id1"}))
    put(ref, f"{R}/F.gform", "{}")
    a, = diff(ref, d).actions
    assert a.kind == "export"
    assert sync.execute([a])[0] == 0  # sans connexion, rien n'est écrit
    g = FakeGoogle()
    assert sync.execute(diff(ref, d, google=g).actions, google=g) == (1, [])
    assert (d / R / "Budget (export Google).xlsx").read_bytes() == b"PK-data"
    assert diff(ref, d, google=g).complete
    offline = diff(ref, d)
    assert not offline.complete and len(offline.unverified) == 1 and not offline.actions
    g.modified += 10**12
    assert [a.kind for a in diff(ref, d, google=g).actions] == ["export"]


def test_oauth_flow(tmp_path, monkeypatch):
    client = tmp_path / "c.json"
    client.write_text(json.dumps({"installed": {"client_id": "cid", "client_secret": "sec"}}))
    seen = {}

    def browser(url):
        q = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(url).query).items()}
        seen.update(q)

        def visit():
            for state in ("faux", q["state"]):
                try:
                    urllib.request.urlopen(f"{q['redirect_uri']}?code=C&state={state}", timeout=5).read()
                except urllib.error.HTTPError as e:
                    seen["rejected"] = e.code
        threading.Thread(target=visit).start()

    class Reply:
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def read(self, *a): return json.dumps({"access_token": "T", "expires_in": 3600, "scope": google.SCOPE}).encode()

    class Opener:
        def open(self, req, timeout):
            body = dict(urllib.parse.parse_qsl(req.data.decode()))
            digest = hashlib.sha256(body["code_verifier"].encode()).digest()
            assert google.base64.urlsafe_b64encode(digest).rstrip(b"=").decode() == seen["code_challenge"]
            assert body["code"] == "C"
            return Reply()
    monkeypatch.setattr(google, "_opener", Opener())
    g = google.connect(str(client), timeout=10, open_browser=browser)
    assert g.alive and seen["rejected"] == 400


def test_token_not_sent_to_other_host():
    req = urllib.request.Request("https://docs.google.com/x", headers={"Authorization": "Bearer T"})
    h = google._Redirect()
    assert not h.redirect_request(req, None, 302, "", {}, "https://ailleurs.example/x").has_header("Authorization")
    assert h.redirect_request(req, None, 302, "", {}, "https://docs.google.com/y").has_header("Authorization")


def test_read_stub(tmp_path):
    p = tmp_path / "a.gdoc"
    p.write_text(json.dumps({"url": "https://docs.google.com/open?id=abcdefghijklmnopqrstuvwx"}))
    assert google.read_stub(str(p)) == "abcdefghijklmnopqrstuvwx"
    p.write_text("cassé")
    assert google.read_stub(str(p)) is None


# --- tri et transfert

def node(cl, name):
    return next(n for r in cl.roots for n in r.subtree(ignored=True) if os.path.basename(n.path) == name)


@pytest.fixture
def pc(tmp_path):
    base = tmp_path / "pc"
    put(base, "Docs/a.txt", "a")
    put(base, "Docs/sub/b.txt", "bb")
    put(base, "Jeux/c.txt", "ccc")
    put(base, "AppData/z.txt")
    put(base, "Cible/z.txt")
    return base


def scanned(pc, marks, ignored, known=None):
    cl = scan.Checklist(marks, ignored)
    cl.scan([str(pc), str(pc / "Docs")], [str(pc / "Cible")], known=known, skip=SKIP)
    return cl


def test_scan_marks_and_ignores(pc):
    marks, ignored = {}, []
    cl = scanned(pc, marks, ignored)
    root, = cl.roots
    assert root.total == root.pending == 3
    cl.mark_done(node(cl, "Docs"))
    assert root.state == scan.PARTIAL and node(cl, "sub").state == scan.DONE
    cl.ignore(node(cl, "Jeux"))
    assert root.state == scan.DONE
    # Une suppression ne redemande rien ; un nouveau fichier, si.
    (pc / "Docs/a.txt").unlink()
    assert scanned(pc, marks, ignored).roots[0].state == scan.DONE
    put(pc, "Docs/sub/new.txt", "n")
    cl = scanned(pc, marks, ignored)
    assert node(cl, "sub").todo == {"new.txt"} and cl.roots[0].pending == 1
    j = node(cl, "Jeux")
    assert j.ignored and cl.unignore(j) and ignored == []
    assert node(scanned(pc, marks, ignored), "Jeux").state == scan.TODO


def test_scan_of_the_target_itself_is_explained(pc):
    cl = scan.Checklist({}, [])
    cl.scan([str(pc / "Cible")], [str(pc / "Cible")])
    assert not cl.roots and cl.errors


def test_files_already_in_target_are_recognised(pc):
    known = sync.index(sync.list_tree(str(pc / "Docs"), [""], True))
    cl = scanned(pc, {}, [], known)
    assert node(cl, "Docs").state == scan.DONE and node(cl, "Jeux").state == scan.TODO
    put(pc, "Docs/a.txt", "z", 1_800_000_000)  # même taille, autre date
    assert node(scanned(pc, {}, [], known), "Docs").todo == {"a.txt"}


def test_selection_keeps_the_ticked_folder_name(pc):
    cl = scanned(pc, {}, [])
    docs, sub, jeux = node(cl, "Docs"), node(cl, "sub"), node(cl, "Jeux")

    def rels():
        return sorted(r.replace(os.sep, "/") for _, _, r in cl.selection())
    cl.pick(sub)
    assert rels() == ["sub/b.txt"] and cl.roots[0].n_picked == 1
    cl.pick(docs)
    assert rels() == ["Docs/a.txt", "Docs/sub/b.txt"]
    cl.pick(docs, "a.txt")
    cl.pick(jeux, "c.txt")
    assert rels() == ["Docs/sub/b.txt", "c.txt"] and cl.roots[0].picked_size == 5
    cl.ignore(jeux)
    assert rels() == ["Docs/sub/b.txt"]
    cl.pick(sub)
    assert rels() == [] and cl.roots[0].n_picked == 0


def run(cl, dest, mode=transfer.KEEP_BOTH):
    plan = transfer.prepare(cl.selection(), str(dest))
    ok, errors, stopped = transfer.execute(plan, mode)
    assert not errors and not stopped
    cl.transferred([(i.node, i.name, i.sig) for i in ok])
    return plan


def test_transfer(pc, tmp_path):
    dest = tmp_path / "cible"
    marks = {}
    cl = scanned(pc, marks, [])
    cl.pick(node(cl, "Docs"))
    run(cl, dest)
    assert (dest / "Docs/sub/b.txt").read_text() == "bb" and (pc / "Docs/sub/b.txt").exists()
    assert node(cl, "Docs").state == scan.DONE and not cl.selection()
    assert scanned(pc, marks, []).roots[0].pending == 1


@pytest.mark.parametrize("mode,main,second", [("replace", "NEW!", None), ("keep_both", "old", "NEW!")])
def test_transfer_conflicts(pc, tmp_path, mode, main, second):
    dest = tmp_path / "cible"
    put(dest, "Docs/a.txt", "old")
    put(dest, "Docs/sub/b.txt", "bb", 1_500_000_000)  # même contenu, autre date
    put(pc, "Docs/a.txt", "NEW!")
    cl = scanned(pc, {}, [])
    cl.pick(node(cl, "Docs"))
    plan = run(cl, dest, mode)
    assert (len(plan.new), len(plan.present), len(plan.conflict)) == (0, 1, 1)
    assert (dest / "Docs/a.txt").read_text() == main
    other = dest / "Docs/a (2).txt"
    assert (other.read_text() if other.exists() else None) == second
    assert cl.roots[0].pending == 1


def test_same_name_twice_in_selection(pc, tmp_path):
    put(pc, "Jeux/a.txt", "autre")
    cl = scanned(pc, {}, [])
    cl.pick(node(cl, "Docs"), "a.txt")
    cl.pick(node(cl, "Jeux"), "a.txt")
    run(cl, tmp_path / "cible", transfer.REPLACE)
    assert sorted(p.read_text() for p in (tmp_path / "cible").iterdir()) == ["a", "autre"]


def test_interrupted_transfer_marks_only_finished_files(pc, tmp_path):
    cl = scanned(pc, {}, [])
    cl.pick(cl.roots[0])
    plan = transfer.prepare(cl.selection(), str(tmp_path / "cible"))
    stop = threading.Event()
    ok, _, stopped = transfer.execute(plan, transfer.KEEP_BOTH, stop,
                                      lambda m: m.startswith("2/") and stop.set())
    cl.transferred([(i.node, i.name, i.sig) for i in ok])
    assert stopped and len(ok) == 1 and cl.roots[0].pending == 2


def test_whole_target_without_root_list(two):
    ref, d = two
    put(ref, "a.txt")
    put(ref, "System Volume Information/x")
    rep = sync.compare(sync.list_tree(str(ref), [""], True, skip=SKIP), sync.list_tree(str(d), [""], False), "D1", {})
    assert [a.rel for a in rep.actions] == ["a.txt"]
    assert sync.execute(rep.actions) == (1, [])


def test_name_filter():
    f = fsutil.NameFilter(["\\Windows", "~$*", "a[1].txt", "*[x]*", " ", "\\"])
    assert f("windows", True) and not f("Windows")
    assert f("~$doc.docx") and f("A[1].TXT") and not f("a1.txt") and f("b[X].c") and not f("x")
    assert f("copie" + fsutil.PART_SUFFIX) and fsutil.NameFilter()("c" + fsutil.PART_SUFFIX)
    assert not f("doc") and not f("", True)


def test_nothing_is_skipped_beyond_the_settings(pc):
    cl = scan.Checklist({}, [])
    cl.scan([str(pc)], [])
    assert {os.path.basename(c.path) for c in cl.roots[0].children} == {"Docs", "Jeux", "AppData", "Cible"}


def test_store_keeps_corrupt_file(tmp_path):
    s = Store(str(tmp_path))
    s.config["roots"].append("é")
    s.save_config()
    assert Store(str(tmp_path)).config["roots"] == ["é"]
    (tmp_path / "config.json").write_text("{cassé")
    s = Store(str(tmp_path))
    assert s.config["roots"] == [] and s.warnings and list(tmp_path.glob("*illisible*"))


@pytest.mark.skipif(not fsutil.WINDOWS, reason="Windows seulement")
def test_volume_identity(tmp_path):
    serial = fsutil.volume_serial(str(tmp_path))
    assert serial
    assert fsutil.locate(str(tmp_path), serial)
    assert fsutil.locate(str(tmp_path), "00000000") is None
    assert any(d.upper().startswith("C:") for d, _ in fsutil.available_drives())
