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
    store.config["supports"] = [{"name": n, "path": str(p), "serial": None} for n, p in (
        ("Google Drive", drive), ("Disque dur 1", d1), ("Disque dur 2", d2))]
    store.config.update(roots=["Archives"], scan_path=str(pc))
    if os.name != "nt" and not os.environ.get("DISPLAY"):
        pytest.skip("pas d'écran")
    for attempt in range(3):  # Tk échoue parfois à se recréer dans un même processus Windows
        try:
            a = gui.App(store)
            break
        except tk.TclError:
            if attempt == 2:
                raise
            time.sleep(1)
    a.asked, a.pc, a.d1, a.d2, a.drive = asked, pc, d1, d2, drive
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


def line(app, name):
    """Déplie tout et renvoie la ligne d'un dossier ou d'un fichier."""
    for _ in range(4):
        for iid, (n, f) in list(app.lines.items()):
            if f is None:
                app.tree.item(iid, open=True)
                app._expand(iid)
    return next(i for i, (n, f) in app.lines.items() if (f or os.path.basename(n.path)) == name)


def test_sort_and_transfer(app, monkeypatch):
    app.start_scan()
    pump(app)
    root = app.checklist.roots[0]
    assert root.total == 3 and root.pending == 2  # le budget est déjà dans la cible
    app.tree.focus(line(app, "Jeux"))
    app.toggle_ignore()
    assert Store(app.store.dir).config["ignored"] == [str(app.pc / "Jeux")]
    app.toggle_pick(line(app, "Notes"))
    app.filter.set("Tout")
    app.fill_checklist()
    line(app, "Notes")
    shot(app, "tri")
    monkeypatch.setattr(gui.simpledialog, "askstring", lambda *a, **k: "Écrits")

    def drive_dialog():
        d = next(w for w in app.winfo_children() if isinstance(w, gui.DestinationDialog))
        d.new_folder()
        shot(app, "destination")
        d.accept()
    app.after(300, drive_dialog)
    app.start_transfer()
    pump(app)
    assert (app.drive / "Archives/Écrits/Notes/idée.txt").read_text() == "pas archivé"
    assert (app.pc / "Documents/Notes/idée.txt").exists()
    assert root.state == scan.DONE
    assert set(app.store.state["destinations"].values()) == {os.path.join("Archives", "Écrits")}


def test_scan_disk_holding_the_target(app):
    """Cible et disque scanné sur le même disque : tout est scanné sauf la cible."""
    app.source.set(str(app.pc.parent))
    app.start_scan()
    pump(app)
    names = {os.path.basename(c.path) for c in app.checklist.roots[0].children}
    assert "PC" in names and not names & {"Mon Drive", "Disque1", "Disque2"}


def test_disk_wrongly_set_as_backup_can_be_scanned(app, monkeypatch):
    """Cas réel : le disque à trier était enregistré comme disque de sauvegarde."""
    app.store.config["supports"][1]["path"] = str(app.pc)
    app.source.set(str(app.pc))
    monkeypatch.setattr(gui.messagebox, "askyesno", lambda *a, **k: app.asked.append(a) or False)
    app.start_scan()
    assert "« Disque dur 1 »" in app.asked[-1][1] and not app.busy
    assert len(app.store.config["supports"]) == 3
    monkeypatch.setattr(gui.messagebox, "askyesno", lambda *a, **k: True)
    app.start_scan()
    pump(app)
    assert app.checklist.roots[0].total == 3
    assert [s["name"] for s in Store(app.store.dir).config["supports"]] == ["Google Drive", "Disque dur 2"]


def test_settings_are_editable(app, monkeypatch, tmp_path):
    (tmp_path / "Disque3").mkdir()
    monkeypatch.setattr(gui.simpledialog, "askstring", lambda *a, **k: "Coffre")
    monkeypatch.setattr(gui.filedialog, "askdirectory", lambda **k: str(tmp_path / "Disque3"))
    app.add_support()
    assert app.store.config["supports"][-1]["path"] == str(tmp_path / "Disque3") and "Coffre" in app.bases
    app.ask_remove_support(3)
    assert "Coffre" not in app.bases
    monkeypatch.setattr(gui.simpledialog, "askstring", lambda *a, **k: "Jeux")
    app.add_name("scan_skip")
    app.start_scan()
    pump(app)
    assert app.checklist.roots[0].total == 2


def test_mouse(app, monkeypatch):
    opened = []
    monkeypatch.setattr(app, "show_in_explorer", lambda n, f=None: opened.append(f or os.path.basename(n.path)))
    app.start_scan()
    pump(app)
    clock = [10_000]

    def click(name, times=1, column="#0"):
        iid = next(i for i, (n, f) in app.lines.items() if (f or os.path.basename(n.path)) == name)
        app.tree.see(iid)
        app.update()
        x, y, w, h = app.tree.bbox(iid, column)
        x, y = x + (w // 2 if column != "#0" else 150), y + h // 2
        clock[0] += 5000  # assez loin du clic précédent pour ne pas former un double clic
        for _ in range(times):
            clock[0] += 50
            app.tree.event_generate("<ButtonPress-1>", x=x, y=y, time=clock[0])
            app.tree.event_generate("<ButtonRelease-1>", x=x, y=y, time=clock[0] + 10)
        app.update()
        return iid
    docs = click("Documents")
    assert app.tree.item(docs, "open")
    click("Documents")
    assert not app.tree.item(docs, "open") and not opened
    click("Documents", 2)  # ouvre l'Explorateur sans changer le dépliage
    assert opened == ["Documents"] and not app.tree.item(docs, "open")
    click("Documents")
    click("Notes")
    root = app.checklist.roots[0]
    iid = click("idée.txt")
    assert root.n_picked == 1 and app.tree.focus() == iid and app.tree.selection() == (iid,)
    click("idée.txt", 2)  # la coche ne bouge pas
    assert opened == ["Documents", "idée.txt"] and root.n_picked == 1
    click("idée.txt", 3)
    assert len(opened) == 3 and root.n_picked == 1
    click("idée.txt")
    assert root.n_picked == 0
    click("Documents", column="#1")  # la case d'un dossier coche, sans déplier ni ouvrir
    assert root.n_picked == 1 and app.tree.item(docs, "open")
    click("Documents", 2, column="#1")
    assert root.n_picked == 1 and len(opened) == 3


def test_scan_never_fails_silently(app):
    for bad in ("", "Z:/absent", str(app.drive / "Archives")):
        app.asked.clear()
        app.source.set(bad)
        app.start_scan()
        assert app.asked and not app.busy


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
