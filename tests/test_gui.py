"""Parcours complet dans la vraie fenêtre, sur des dossiers temporaires."""
import os
import time
from pathlib import Path

import pytest

tk = pytest.importorskip("tkinter")
from backup_helper import gui, scan  # noqa: E402
from backup_helper.store import Store  # noqa: E402


def put(base, rel, data="x", t=1_700_000_000):
    p = Path(base, rel)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(data)
    os.utime(p, (t, t))


def shot(app, name):
    if out := os.environ.get("SHOTS"):
        from PIL import ImageGrab
        app.update()
        time.sleep(.2)
        app.update()
        ImageGrab.grab().save(Path(out, name + ".png"))


@pytest.fixture
def app(tmp_path, monkeypatch):
    asked = []
    for f in ("showinfo", "showwarning", "showerror", "askyesno"):
        monkeypatch.setattr(gui.messagebox, f, lambda *a, f=f, **k: asked.append((f, a)) or True)
    drive, d1, d2, pc = (tmp_path / n for n in ("Mon Drive", "Disque1", "Disque2", "PC"))
    put(drive, "Archives/Budget/2026.csv", "x" * 5000)
    put(drive, "Archives/Photos/été.jpg", "y" * 90000)
    put(drive, "Archives/Budget/Suivi.gsheet", '{"doc_id": "id"}')
    put(d1, "Archives/Budget/2026.csv", "ancien", 1_600_000_000)
    put(d1, "Archives/Vieux/oublié.txt")
    d2.mkdir()
    put(pc, "Documents/Budget/2026.csv", "x" * 5000)
    put(pc, "Documents/Notes/idée.txt", "pas archivé")
    put(pc, "Jeux/partie.sav")
    store = Store(str(tmp_path / "cfg"))
    for s, p in zip(store.config["supports"], (drive, d1, d2)):
        s["path"] = str(p)
    store.config.update(roots=["Archives"], scan_roots=[str(pc)])
    try:
        a = gui.App(store)
    except tk.TclError as e:
        pytest.skip(f"pas d'écran : {e}")
    a.asked, a.pc, a.d1, a.d2 = asked, pc, d1, d2
    a.geometry("1120x740+0+0")
    pump(a)
    yield a
    a.destroy()


def pump(app, seconds=0.5, limit=20):
    """Laisse tourner l'interface jusqu'à la fin des tâches."""
    end, quiet = time.time() + limit, time.time() + seconds
    while time.time() < quiet:
        app.update()
        if app.busy:
            quiet = time.time() + seconds
        assert time.time() < end, "tâche bloquée"
        time.sleep(.01)


def select(app, name):
    for iid, n in app.nodes.items():
        if os.path.basename(n.path) == name:
            app.tree.focus(iid)
            app.tree.selection_set(iid)
            return n
    raise AssertionError(name)


def test_checklist(app):
    app.start_scan()
    pump(app)
    select(app, "Documents")
    app.tree.item(app.tree.focus(), open=True)
    app._expand(app.tree.focus())
    app.asked.clear()
    select(app, "Budget")
    app.toggle_done()
    pump(app)
    assert not app.asked  # tout est dans l'archive : aucune alerte
    n = select(app, "Notes")
    app.toggle_done()
    pump(app)
    assert "idée.txt" in app.asked[0][1][1]  # non archivé : confirmation demandée
    assert n.state == scan.DONE
    select(app, "Jeux")
    app.toggle_ignore()
    app.filter.set("Tout")
    app.fill_checklist()
    app.asked.clear()
    shot(app, "checklist")
    assert Store(app.store.dir).config["ignored"] == [str(app.pc / "Jeux")]


def test_sync(app):
    app.tabs.select(1)
    app.start_verify()
    pump(app)
    for g in app.groups:
        app.diff.item(g, open=True)
        app._expand_diff(g)
    shot(app, "sync")
    assert not app.reports["Disque dur 1"].complete
    app.start_copy()
    pump(app)
    assert (app.d2 / "Archives/Photos/été.jpg").stat().st_size == 90000
    assert (app.d1 / "Archives/Budget/2026.csv").stat().st_size == 5000
    assert (app.d1 / "Archives/Vieux/oublié.txt").exists()
    left = {a.kind for r in app.reports.values() for a in r.actions}
    assert left == {"export", "extra"}
    # Sans export Google, l'outil ne prétend pas que tout est complet.
    assert not app.store.state["last_ok"]
    app.google = type("G", (), {"alive": True, "reset": lambda s: None,
                                "lookup": lambda s, p: ("id", 1_700_000_000 * 10**9),
                                "export": lambda s, i, m: b"PK"})()
    app.start_verify()
    pump(app)
    app.start_copy()
    pump(app)
    assert all(r.complete for r in app.reports.values())
    assert set(app.store.state["last_ok"]) == {"Disque dur 1", "Disque dur 2"}
    shot(app, "sync_ok")


def test_unplugged_disk_is_not_claimed_ok(app):
    import shutil
    shutil.rmtree(app.d2)
    app.start_verify()
    pump(app)
    assert "Non vérifié : Disque dur 2" in app.sync_info.cget("text")
    app.tabs.select(2)
    shot(app, "settings")
