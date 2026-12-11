"""Import STEP avec normalisation forcée en millimètres (fichiers fournisseurs en mètres ou en pouces)."""
from __future__ import annotations

import pytest

from src.core import geometry as geo
from src.core.step_io import configure_step_units, import_cad, import_step, solids_count


def _write_step(shape, path, unit: str) -> None:
    from OCP.IFSelect import IFSelect_ReturnStatus
    from OCP.Interface import Interface_Static
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer

    configure_step_units()
    Interface_Static.SetCVal_s("write.step.unit", unit)
    try:
        w = STEPControl_Writer()
        w.Transfer(shape, STEPControl_AsIs)
        assert w.Write(str(path)) == IFSelect_ReturnStatus.IFSelect_RetDone
    finally:
        configure_step_units()


@pytest.mark.parametrize("unit,factor", [("MM", 1.0), ("M", 0.001), ("INCH", 1 / 25.4)])
def test_step_units_normalized_to_mm(tmp_path, unit, factor):
    shape = geo.box(40, 20, 10)
    path = tmp_path / f"fournisseur_{unit}.step"
    _write_step(shape, path, unit)
    text = path.read_text(encoding="latin-1")
    if unit == "M":
        assert ".METRE." in text and "SI_UNIT(.MILLI.,.METRE.)" not in text.replace(" ", "")
    res = import_step(path)
    size = geo.bounds_size(geo.precise_bounds(res.shape))
    assert size == pytest.approx((40, 20, 10), abs=1e-3)
    assert solids_count(res.shape) == 1


def test_import_cad_dispatch_brep_and_iges(tmp_path):
    shape = geo.safe_cut(geo.box(10, 10, 4), [geo.cylinder(2, 10, (5, 5, -1))])
    brep = tmp_path / "p.brep"
    geo.write_brep(shape, brep)
    res = import_cad(brep)
    assert geo.volume_and_centroid(res.shape)[0] == pytest.approx(geo.volume_and_centroid(shape)[0])
    from OCP.IGESControl import IGESControl_Writer

    iges = tmp_path / "p.igs"
    w = IGESControl_Writer("MM", 1)
    w.AddShape(shape)
    w.ComputeModel()
    assert w.Write(str(iges))
    res = import_cad(iges)
    assert geo.bounds_size(geo.precise_bounds(res.shape)) == pytest.approx((10, 10, 4), abs=1e-2)


def test_import_unknown_extension(tmp_path):
    p = tmp_path / "x.obj"
    p.write_text("v 0 0 0")
    with pytest.raises(Exception):
        import_cad(p)
