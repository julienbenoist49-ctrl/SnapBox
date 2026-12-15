"""Processus de calcul : résultats, annulation, plantage et fichiers partiels. L'interface ne doit jamais attendre."""
from __future__ import annotations

import threading
import time

import pytest

from src.core import commands as C
from src.core import geometry as geo
from src.core.exporters.projection import VIEWS
from src.core.exporters.subset import visible_keep
from src.core.machining import hole_op
from src.core.step_io import import_cad
from src.core.tasks import document_state
from src.core.worker import Cancelled, Worker, WorkerError, partial_path


@pytest.fixture(scope="module")
def worker():
    w = Worker()
    yield w
    w.stop()


@pytest.fixture
def plate(document):
    cmd = C.InsertGenerated("plate", {"width": 120, "height": 80, "thickness": 4})
    document.execute(cmd)
    document.execute(C.AddOp(cmd.created_id, hole_op((10.0, 5.0, 4.0), (0, 0, -1), (1, 0, 0), diameter=12.0)))
    return document, cmd.created_id


def view(doc, exact=False):
    z, x, title = VIEWS["top"]
    return {"state": document_state(doc, visible_keep(doc)), "dir": z, "xdir": x, "hidden": True, "title": title, "exact": exact}


def test_projection_and_export_in_the_background(worker, plate, tmp_path):
    doc, _pid = plate
    steps = []
    drawing = worker.run("project", view(doc), lambda f, text: steps.append((f, text)))
    x0, y0, x1, y1 = drawing.bounds(False)
    assert (x1 - x0, y1 - y0) == pytest.approx((120.0, 80.0), abs=0.01) and steps and all(0.0 <= f <= 1.0 for f, _t in steps)
    path = tmp_path / "platine.step"
    worker.run("export", {"state": document_state(doc, visible_keep(doc)), "path": str(path), "format": "step"})
    assert path.is_file() and not partial_path(path).exists()
    assert geo.volume_and_centroid(import_cad(path).shape)[0] == pytest.approx(doc.provider.volume(doc.assembly.part(_pid))[0], rel=1e-4)


def test_unwritable_destination_is_explained_and_leaves_nothing(worker, plate, tmp_path):
    doc, _pid = plate
    folder = tmp_path / "sorties"
    folder.mkdir()
    existing = folder / "plan.step"
    existing.write_text("version précédente", encoding="utf-8")
    with pytest.raises(WorkerError):
        worker.run("export", {"state": document_state(doc, visible_keep(doc)), "path": str(folder / "absent" / "x" / "p.step"), "format": "step"})
    with pytest.raises(WorkerError):
        worker.run("export", {"state": document_state(doc, visible_keep(doc)), "path": str(existing), "format": "inconnu"})
    assert existing.read_text(encoding="utf-8") == "version précédente" and [p.name for p in folder.iterdir()] == ["plan.step"]


def test_cancel_is_immediate_and_the_next_request_works(plate):
    doc, _pid = plate
    w = Worker()
    try:
        w.run("project", view(doc))
        timer = threading.Timer(0.02, w.cancel)
        many = {"state": {"broken": True}, **view(doc, exact=True)}
        for i in range(120):
            doc.execute(C.InsertGenerated("plate", {"width": 40 + i, "height": 30, "thickness": 2}))
        many["state"] = document_state(doc, visible_keep(doc))
        timer.start()
        t0 = time.perf_counter()
        with pytest.raises(Cancelled):
            w.run("project", many)
        assert time.perf_counter() - t0 < 5.0
        token = threading.Event()
        token.set()
        with pytest.raises(Cancelled):
            w.run("project", view(doc), token=token)
        assert w.run("project", {**view(doc), "state": document_state(doc, {_pid: None})}).entities
    finally:
        w.stop()


def test_a_crash_in_the_process_is_an_error_not_a_crash_of_the_application(plate):
    doc, _pid = plate
    w = Worker()
    try:
        w.run("project", view(doc))
        w._process.kill()
        w._process.wait(10)
        try:
            w.run("project", view(doc))
        except WorkerError:
            pass
        assert w.run("project", view(doc)).entities, "un nouveau processus prend le relais"
    finally:
        w.stop()
    assert w._process is None or w._process.poll() is not None
