"""Exports complets : STEP AP214 hiérarchisé, IGES/BREP, SVG (mm, groupes Visio), DXF R2000, 3MF, STL, GLB, BOM."""
from __future__ import annotations

import csv
import json
import struct
import xml.etree.ElementTree as ET
import zipfile

import pytest

from src.core import commands as C
from src.core import geometry as geo
from src.core.exporters import (VIEWS, bom_rows, export_3mf, export_bom_csv, export_dxf, export_glb, export_parts,
                                export_step_assembly, export_stl, export_svg, project_document)
from src.core.exporters.step_export import SCHEMAS
from src.core.step_io import import_step


@pytest.fixture()
def finished(assembled):
    doc = assembled["doc"]
    doc.execute(C.DrillFootprint(assembled["rj"], assembled["plate"], 0.2))
    doc.execute(C.SetColor([assembled["screw"]], (0.9, 0.1, 0.1, 1.0)))
    g = C.GroupNodes([assembled["screw"], assembled["board"]], "Sous-ensemble carte")
    doc.execute(g)
    assembled["group"] = g.group_id
    return assembled


# ---------------------------------------------------------------------------------------------- STEP
def _xcaf_tree(path):
    from OCP.IFSelect import IFSelect_ReturnStatus
    from OCP.STEPCAFControl import STEPCAFControl_Reader
    from OCP.TCollection import TCollection_ExtendedString
    from OCP.TDataStd import TDataStd_Name
    from OCP.TDocStd import TDocStd_Document
    from OCP.TDF import TDF_Label
    from OCP.XCAFApp import XCAFApp_Application
    from OCP.XCAFDoc import XCAFDoc_DocumentTool

    from src.core.occ import LabelSequence

    app = XCAFApp_Application.GetApplication_s()
    doc = TDocStd_Document(TCollection_ExtendedString("XmlOcaf"))
    app.InitDocument(doc)
    r = STEPCAFControl_Reader()
    r.SetNameMode(True)
    r.SetColorMode(True)
    assert r.ReadFile(str(path)) == IFSelect_ReturnStatus.IFSelect_RetDone
    assert r.Transfer(doc)
    st = XCAFDoc_DocumentTool.ShapeTool_s(doc.Main())

    def name(label):
        attr = TDataStd_Name()
        return attr.Get().ToExtString() if label.FindAttribute(TDataStd_Name.GetID_s(), attr) else ""

    names = []

    def walk(label, depth):
        names.append((depth, name(label)))
        ref = TDF_Label()
        target = ref if st.GetReferredShape_s(label, ref) else label
        if st.IsAssembly_s(target):
            comps = LabelSequence()
            st.GetComponents_s(target, comps)
            for i in range(1, comps.Length() + 1):
                walk(comps.Value(i), depth + 1)

    free = LabelSequence()
    st.GetFreeShapes(free)
    for i in range(1, free.Length() + 1):
        walk(free.Value(i), 0)
    return names


@pytest.mark.parametrize("schema", list(SCHEMAS))
def test_step_assembly_hierarchy(finished, tmp_path, schema):
    doc = finished["doc"]
    path = export_step_assembly(doc, tmp_path / f"projet_{schema}.step", schema=schema)
    text = path.read_text(encoding="latin-1")
    assert "FILE_SCHEMA" in text
    if schema == "AP214":
        assert "AUTOMOTIVE_DESIGN" in text.upper()
    tree = _xcaf_tree(path)
    labels = [n for _d, n in tree]
    assert any("Sous-ensemble carte" in n for n in labels)
    assert any("Connecteur RJ45" in n for n in labels)
    assert any("Platine" in n for n in labels)
    assert max(d for d, _ in tree) >= 2, "sous-assemblage imbriqué conservé"


def test_step_reimport_geometry_and_colors(finished, tmp_path):
    doc = finished["doc"]
    path = export_step_assembly(doc, tmp_path / "projet.step")
    res = import_step(path)
    total = sum(doc.provider.volume(p)[0] for p in doc.assembly.parts())
    assert geo.volume_and_centroid(res.shape)[0] == pytest.approx(total, rel=1e-3)
    assert len(res.face_colors) > 10
    b_doc = doc.scene_bounds()
    assert geo.precise_bounds(res.shape) == pytest.approx(b_doc, abs=0.5)


@pytest.mark.parametrize("fmt", ["step", "iges", "brep"])
def test_export_single_machined_part(finished, tmp_path, fmt):
    doc, plate = finished["doc"], finished["plate"]
    ext = {"step": ".step", "iges": ".igs", "brep": ".brep"}[fmt]
    path = export_parts(doc, [plate], tmp_path / f"facade{ext}", fmt, "world")
    assert path.exists() and path.stat().st_size > 0
    from src.core.step_io import import_cad

    back = import_cad(path)
    vol_part = doc.provider.volume(doc.assembly.part(plate))[0]
    assert geo.volume_and_centroid(back.shape)[0] == pytest.approx(vol_part, rel=2e-3)


# ---------------------------------------------------------------------------------------------- SVG / DXF
def test_svg_is_calibrated_in_mm_with_visio_groups(finished, tmp_path):
    doc = finished["doc"]
    drawing = project_document(doc, "top", hidden=True, axes=True)
    path = export_svg(drawing, tmp_path / "dessus.svg")
    root = ET.parse(path).getroot()
    ns = "{http://www.w3.org/2000/svg}"
    w, h = root.get("width"), root.get("height")
    assert w.endswith("mm") and h.endswith("mm")
    vb = [float(v) for v in root.get("viewBox").split()]
    assert vb[2] == pytest.approx(float(w[:-2])) and vb[3] == pytest.approx(float(h[:-2]))
    ids = {g.get("id") for g in root.iter(f"{ns}g")}
    assert {"contours", "percages", "axes", "aretes_cachees"} <= ids
    # platine 160 × 100 visible en vue de dessus (+ marges)
    assert float(w[:-2]) >= 160 and float(h[:-2]) >= 100
    percages = next(g for g in root.iter(f"{ns}g") if g.get("id") == "percages")
    assert len(list(percages)) >= 2


@pytest.mark.parametrize("view", list(VIEWS))
def test_all_views_project(finished, view):
    d = project_document(finished["doc"], view)
    assert d.bounds() is not None


def test_dxf_r2000_readable_by_ezdxf(finished, tmp_path):
    ezdxf = pytest.importorskip("ezdxf")
    doc = finished["doc"]
    path = export_dxf(project_document(doc, "top", ids=[finished["plate"]], axes=True), tmp_path / "decoupe.dxf")
    dxf = ezdxf.readfile(path)
    assert dxf.dxfversion == "AC1015"
    auditor = dxf.audit()
    assert not auditor.has_errors
    layers = {layer.dxf.name for layer in dxf.layers}
    assert {"CONTOURS", "PERCAGES", "AXES"} <= layers
    types = {e.dxftype() for e in dxf.modelspace()}
    assert {"LINE", "CIRCLE"} <= types
    circles = [e for e in dxf.modelspace() if e.dxftype() == "CIRCLE" and e.dxf.layer == "PERCAGES"]
    assert any(abs(c.dxf.radius - 1.8) < 1e-3 for c in circles)  # trous Ø3.2 + jeu 0,2 mm


# ---------------------------------------------------------------------------------------------- maillages
def test_stl_binary_global_and_per_part(finished, tmp_path):
    doc = finished["doc"]
    paths = export_stl(doc, tmp_path / "assemblage.stl")
    data = paths[0].read_bytes()
    n = struct.unpack_from("<I", data, 80)[0]
    assert n > 100 and len(data) == 84 + 50 * n
    per = export_stl(doc, tmp_path / "pieces", per_part=True)
    assert len(per) == len(list(doc.assembly.parts()))
    assert all(p.suffix == ".stl" for p in per)


def test_3mf_structure_units_colors(finished, tmp_path):
    doc = finished["doc"]
    path = export_3mf(doc, tmp_path / "impression.3mf")
    with zipfile.ZipFile(path) as z:
        names = set(z.namelist())
        assert {"[Content_Types].xml", "_rels/.rels", "3D/3dmodel.model"} <= names
        model = ET.fromstring(z.read("3D/3dmodel.model"))
    assert model.get("unit") == "millimeter"
    ns = "{http://schemas.microsoft.com/3dmanufacturing/core/2015/02}"
    objects = list(model.iter(f"{ns}object"))
    assert len(objects) == len(list(doc.assembly.parts()))
    xml = ET.tostring(model).decode()
    assert "colorgroup" in xml or "basematerials" in xml


def test_glb_structure(finished, tmp_path):
    doc = finished["doc"]
    path = export_glb(doc, tmp_path / "vue.glb")
    data = path.read_bytes()
    magic, version, length = struct.unpack_from("<4sII", data, 0)
    assert magic == b"glTF" and version == 2 and length == len(data)
    json_len, json_type = struct.unpack_from("<I4s", data, 12)
    assert json_type == b"JSON"
    gltf = json.loads(data[20:20 + json_len])
    assert gltf["asset"]["version"] == "2.0"
    assert len(gltf["meshes"]) >= 4 and gltf["materials"]
    bin_len, bin_type = struct.unpack_from("<I4s", data, 20 + json_len)
    assert bin_type == b"BIN\x00"


# ---------------------------------------------------------------------------------------------- BOM
def test_bom_aggregates_and_csv(finished, tmp_path):
    doc = finished["doc"]
    dup = C.Duplicate([finished["screw"]], (5, 0, 0))
    doc.execute(dup)
    rows = bom_rows(doc)
    screws = [r for r in rows if "M3x10" in r.designation]
    assert len(screws) == 1 and screws[0].quantity == 2
    assert screws[0].source == "Visserie"
    assert screws[0].total_mass == pytest.approx(2 * screws[0].unit_mass)
    assert any(r.source == "Bibliothèque" and r.reference == "SBX-RJ45-P01" for r in rows)
    path = export_bom_csv(doc, tmp_path / "nomenclature.csv")
    raw = path.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")  # UTF-8 BOM pour Excel
    reader = list(csv.reader(raw.decode("utf-8-sig").splitlines(), delimiter=";"))
    header = reader[0]
    for col in ("Quantité", "Désignation", "Référence", "Fabricant", "Fournisseur", "URL", "Masse unitaire (g)", "Masse totale (g)"):
        assert col in header
    assert len(reader) == len(rows) + 1
    mass_col = header.index("Masse totale (g)")
    assert "," in reader[1][mass_col]


# ---------------------------------------------------------------------------------------------- fenêtre Export 2D
def test_project_parts_takes_exactly_the_checked_parts(finished):
    from src.core import commands as C
    from src.core.exporters.projection import project_parts

    doc, plate = finished["doc"], finished["plate"]
    doc.execute(C.SetVisible([plate], False))
    d, x, _label = VIEWS["top"]
    b = project_parts(doc, [plate], d, x, hidden=False).bounds()
    assert (b[2] - b[0], b[3] - b[1]) == pytest.approx((160.0, 100.0), abs=0.05), "une pièce cochée est tracée même masquée en 3D"


def test_hidden_edges_under_visible_ones_are_not_drawn_twice(document):
    """Vue de dessus d'une platine : le contour du dessous est exactement sous celui du dessus."""
    from src.core import commands as C
    from src.core.machining import hole_op

    cmd = C.InsertGenerated("plate", {"width": 60, "height": 40, "thickness": 5})
    document.execute(cmd)
    document.execute(C.AddOp(cmd.created_id, hole_op((10.0, 5.0, 5.0), (0, 0, -1), (1, 0, 0), diameter=8.0)))
    dr = project_document(document, "top", hidden=True, axes=False)
    assert len(dr.layer("contours")) == 4 and len(dr.layer("percages")) == 1
    assert dr.layer("aretes_cachees") == []
    side = project_document(document, "front", hidden=True, axes=False)
    assert side.layer("aretes_cachees"), "les génératrices du trou restent visibles en pointillés de profil"


def test_dimension_texts_fit_on_the_sheet_and_layers_can_be_flat(finished, tmp_path):
    dr = project_document(finished["doc"], "top", hidden=False, dimensions=True)
    x0, y0, x1, y1 = dr.bounds()
    for text in (e for e in dr.entities if type(e).__name__ == "Text2D"):
        width = 0.6 * text.height * len(text.text)
        left = text.x - {"start": 0.0, "middle": 0.5, "end": 1.0}[text.anchor] * width
        assert x0 - 1e-9 <= left and left + width <= x1 + 1e-9 and y0 - 1e-9 <= text.y <= y1
    ns = "{http://www.w3.org/2000/svg}"
    grouped = ET.parse(export_svg(dr, tmp_path / "g.svg")).getroot()
    flat = ET.parse(export_svg(dr, tmp_path / "f.svg", grouped=False)).getroot()
    assert list(grouped.iter(f"{ns}g")) and not list(flat.iter(f"{ns}g"))

    def strokes(root):
        return sum(1 for e in root.iter() if e.tag in (f"{ns}line", f"{ns}circle", f"{ns}path"))

    assert strokes(grouped) == strokes(flat) > 0
    assert all(e.get("stroke") for e in flat.iter(f"{ns}line"))


def _overall(drawing) -> set[str]:
    """Textes des deux cotes d'encombrement (sans les diamètres)."""
    return {e.text for e in drawing.entities if type(e).__name__ == "Text2D" and not e.text.startswith("Ø")}


def test_overall_dimensions_ignore_axis_crosses(document):
    """Une vis seule : la croix d'axes dépasse de la tête, la cote d'encombrement doit rester celle de la tête (Ø 5,5)."""
    from src.core import commands as C

    document.execute(C.InsertGenerated("fastener", {"type": "iso4762", "size": "M3", "length": 10}))
    plain = project_document(document, "top", hidden=False, axes=False, dimensions=True)
    crossed = project_document(document, "top", hidden=False, axes=True, dimensions=True)
    assert _overall(plain) == _overall(crossed) == {"5.50"}


def test_overall_dimensions_with_a_hole_open_on_the_edge(document):
    """Trou débordant du bord : l'arc visible est rentrant, le plan garde les dimensions réelles de la platine."""
    from src.core import commands as C
    from src.core.machining import hole_op

    cmd = C.InsertGenerated("plate", {"width": 60, "height": 40, "thickness": 5})
    document.execute(cmd)
    document.execute(C.AddOp(cmd.created_id, hole_op((30.0, 5.0, 5.0), (0, 0, -1), (1, 0, 0), diameter=12.0)))
    drawing = project_document(document, "top", hidden=False, axes=True, dimensions=True)
    assert _overall(drawing) == {"60.00", "40.00"}
    x0, y0, x1, y1 = project_document(document, "top", hidden=False, axes=False).bounds()
    assert (x1 - x0, y1 - y0) == pytest.approx((60.0, 40.0), abs=1e-6)
