"""Filet de sécurité : une erreur imprévue est journalisée et signalée, jamais propagée ; l'OCC défaillant est contenu."""
from __future__ import annotations

import pytest

from src.core import commands as C
from src.core import crashlog
from src.core import geometry as geo
from src.core.machining import hole_op
from src.core.paths import get_crash_log_path


@pytest.fixture()
def notices():
    out: list[str] = []
    crashlog._last.clear()
    crashlog.set_notifier(out.append)
    path = get_crash_log_path()
    path.unlink(missing_ok=True)
    yield out
    crashlog.set_notifier(None)
    path.unlink(missing_ok=True)


def test_guarded_logs_notifies_and_continues(notices):
    @crashlog.guarded("Clic dans la vue 3D", default="repli")
    def boom(value):
        raise RuntimeError(f"acteur supprimé {value}")

    assert boom(1) == "repli"
    assert boom(1) == "repli"  # répétition immédiate : ni second message ni seconde trace
    assert len(notices) == 1 and "Clic dans la vue 3D" in notices[0] and "acteur supprimé 1" in notices[0]
    log = get_crash_log_path().read_text(encoding="utf-8")
    assert log.count("RuntimeError: acteur supprimé 1") == 1 and "Traceback" in log


def test_failing_notifier_is_harmless(notices):
    def bad(_text):
        raise ValueError("barre d'état détruite")

    crashlog.set_notifier(bad)
    assert crashlog.log_exception("Contexte", RuntimeError("x"))


def test_boolean_on_null_shape_is_a_clean_error():
    from OCP.TopoDS import TopoDS_Shape

    null = TopoDS_Shape()
    with pytest.raises(geo.GeometryError):
        geo.safe_cut(null, [geo.box(1, 1, 1)])
    block = geo.box(10, 10, 10)
    assert geo.safe_cut(block, [null, None]) is block, "outils vides : rien à retirer"
    assert geo.safe_common(null, null) is None


def test_occ_exception_never_escapes(monkeypatch, notices, document):
    """Un booléen OCC qui lève une exception native : la commande est refusée, la pièce et l'historique restent intacts."""
    cmd = C.InsertGenerated("plate", {"width": 50, "height": 40, "thickness": 3})
    document.execute(cmd)
    part = document.assembly.part(cmd.created_id)
    volume = document.provider.volume(part)[0]
    op = hole_op((0.0, 0.0, 3.0), (0, 0, -1), (1, 0, 0), diameter=6.0)

    class Broken:
        def __init__(self, *_a):
            raise RuntimeError("Standard_NullObject")

    monkeypatch.setattr(geo, "BRepAlgoAPI_Cut", Broken)
    with pytest.raises(C.CommandError):
        document.execute(C.AddOp(part.id, op))
    part = document.assembly.part(part.id)
    assert part.ops == [] and document.provider.volume(part)[0] == pytest.approx(volume)
    monkeypatch.undo()
    document.execute(C.AddOp(part.id, op))
    assert document.provider.volume(document.assembly.part(part.id))[0] < volume


def test_cut_removing_everything_is_refused(document):
    cmd = C.InsertGenerated("plate", {"width": 20, "height": 20, "thickness": 3})
    document.execute(cmd)
    with pytest.raises(C.CommandError):
        document.execute(C.AddOp(cmd.created_id, hole_op((0.0, 0.0, 3.0), (0, 0, -1), (1, 0, 0), diameter=80.0)))
    assert document.assembly.part(cmd.created_id).ops == []


def test_failing_listener_does_not_break_the_command(notices, document):
    def listener(_part_ids=None):
        raise RuntimeError("arborescence détruite")

    document.listeners.append(listener)
    cmd = C.InsertGenerated("plate", {"width": 20, "height": 20, "thickness": 3})
    document.execute(cmd)
    assert cmd.created_id in document.assembly.nodes
    assert notices
