"""Import CAO (STEP / IGES / BREP) avec normalisation forcée en millimètres et lecture des couleurs XCAF."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from OCP.IFSelect import IFSelect_RetDone
from OCP.Interface import Interface_Static
from OCP.Quantity import Quantity_Color
from OCP.STEPCAFControl import STEPCAFControl_Reader
from OCP.STEPControl import STEPControl_Reader
from OCP.TCollection import TCollection_ExtendedString
from OCP.TDataStd import TDataStd_Name
from OCP.TDF import TDF_Label
from OCP.TDocStd import TDocStd_Document
from OCP.TopLoc import TopLoc_Location
from OCP.TopoDS import TopoDS_Shape
from OCP.XCAFApp import XCAFApp_Application
from OCP.XCAFDoc import XCAFDoc_ColorType, XCAFDoc_DocumentTool, XCAFDoc_ShapeTool

from .geometry import GeometryError, make_compound, read_brep
from .materials import RGBA
from .occ import LabelSequence, indexed_map, iter_shapes, unique_shapes

CAD_EXTENSIONS = (".step", ".stp", ".iges", ".igs", ".brep", ".brp")


@dataclass
class ImportResult:
    shape: TopoDS_Shape
    face_colors: dict[int, RGBA] = field(default_factory=dict)
    name: str = ""
    warnings: list[str] = field(default_factory=list)

    @property
    def dominant_color(self) -> RGBA | None:
        if not self.face_colors:
            return None
        counts: dict[RGBA, int] = {}
        for c in self.face_colors.values():
            counts[c] = counts.get(c, 0) + 1
        return max(counts, key=counts.get)


def configure_step_units() -> None:
    """Force l'unité cible OpenCASCADE en millimètres (fichiers fournisseurs en m ou en pouces)."""
    Interface_Static.SetCVal_s("xstep.cascade.unit", "MM")
    Interface_Static.SetIVal_s("read.step.product.mode", 1)
    Interface_Static.SetCVal_s("write.step.unit", "MM")


def _new_document() -> TDocStd_Document:
    app = XCAFApp_Application.GetApplication_s()
    doc = TDocStd_Document(TCollection_ExtendedString("XmlOcaf"))
    app.InitDocument(doc)
    try:
        XCAFDoc_DocumentTool.SetLengthUnit_s(doc, 0.001)  # 1 unité = 1 mm
    except Exception:  # pragma: no cover - selon version OCCT
        pass
    return doc


def _label_name(label) -> str:
    attr = TDataStd_Name()
    if label.FindAttribute(TDataStd_Name.GetID_s(), attr):
        return attr.Get().ToExtString()
    return ""


def _label_color(color_tool, label) -> RGBA | None:
    """Couleur (RGBA, espace sRGB) attachée à un label XCAF, surface puis générique."""
    from OCP.Quantity import Quantity_ColorRGBA, Quantity_TOC_sRGB
    from OCP.XCAFDoc import XCAFDoc_ColorTool

    getter = getattr(XCAFDoc_ColorTool, "GetColor_s", None)
    for ctype in (XCAFDoc_ColorType.XCAFDoc_ColorSurf, XCAFDoc_ColorType.XCAFDoc_ColorGen):
        rgba = Quantity_ColorRGBA()
        try:
            ok = getter(label, ctype, rgba) if getter is not None else color_tool.GetColor(label, ctype, rgba)
        except Exception:
            continue
        if ok:
            r, g, b = rgba.GetRGB().Values(Quantity_TOC_sRGB)
            return (round(r, 4), round(g, 4), round(b, 4), round(rgba.Alpha(), 4))
    return None


def _collect(shape_tool, color_tool, label, loc: TopLoc_Location, inherited: RGBA | None, shapes: list, colored: list) -> None:
    if XCAFDoc_ShapeTool.IsAssembly_s(label):
        comps = LabelSequence()
        XCAFDoc_ShapeTool.GetComponents_s(label, comps, False)
        for i in range(1, comps.Length() + 1):
            comp = comps.Value(i)
            ref = TDF_Label()
            if not XCAFDoc_ShapeTool.GetReferredShape_s(comp, ref):
                continue
            comp_loc = XCAFDoc_ShapeTool.GetLocation_s(comp)
            color = _label_color(color_tool, comp) or inherited
            _collect(shape_tool, color_tool, ref, loc.Multiplied(comp_loc), color, shapes, colored)
        return
    shape = XCAFDoc_ShapeTool.GetShape_s(label)
    if shape is None or shape.IsNull():
        return
    located = shape.Moved(loc) if not loc.IsIdentity() else shape
    shapes.append(located)
    body = inherited or _label_color(color_tool, label)
    if body is not None:
        colored.append((located, body))
    subs = LabelSequence()
    XCAFDoc_ShapeTool.GetSubShapes_s(label, subs)
    for i in range(1, subs.Length() + 1):
        sub = subs.Value(i)
        color = _label_color(color_tool, sub)
        if color is None:
            continue
        sub_shape = XCAFDoc_ShapeTool.GetShape_s(sub)
        if sub_shape is None or sub_shape.IsNull():
            continue
        colored.append((sub_shape.Moved(loc) if not loc.IsIdentity() else sub_shape, color))


def import_step(path: str | Path) -> ImportResult:
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(path)
    configure_step_units()
    doc = _new_document()
    reader = STEPCAFControl_Reader()
    reader.SetColorMode(True)
    reader.SetNameMode(True)
    reader.SetLayerMode(False)
    status = reader.ReadFile(str(path))
    if status != IFSelect_RetDone:
        raise GeometryError(f"lecture STEP impossible : {path.name}")
    if not reader.Transfer(doc):
        return _import_step_plain(path)
    shape_tool = XCAFDoc_DocumentTool.ShapeTool_s(doc.Main())
    color_tool = XCAFDoc_DocumentTool.ColorTool_s(doc.Main())
    roots = LabelSequence()
    shape_tool.GetFreeShapes(roots)
    shapes: list = []
    colored: list = []
    name = ""
    for i in range(1, roots.Length() + 1):
        label = roots.Value(i)
        name = name or _label_name(label)
        _collect(shape_tool, color_tool, label, TopLoc_Location(), None, shapes, colored)
    if not shapes:
        raise GeometryError(f"aucune géométrie dans {path.name}")
    result_shape = shapes[0] if len(shapes) == 1 else make_compound(shapes)
    face_map = indexed_map(result_shape, "face")
    face_colors: dict[int, RGBA] = {}
    for shp, color in colored:  # corps d'abord, faces ensuite (surcharge)
        for face in iter_shapes(shp, "face"):
            idx = face_map.FindIndex(face)
            if idx > 0:
                face_colors[idx - 1] = color
    return ImportResult(result_shape, face_colors, name or path.stem)


def _import_step_plain(path: Path) -> ImportResult:
    configure_step_units()
    reader = STEPControl_Reader()
    if reader.ReadFile(str(path)) != IFSelect_RetDone:
        raise GeometryError(f"lecture STEP impossible : {path.name}")
    reader.TransferRoots()
    shape = reader.OneShape()
    if shape.IsNull():
        raise GeometryError(f"aucune géométrie dans {path.name}")
    return ImportResult(shape, {}, path.stem, ["couleurs non lues (lecteur simple)"])


def import_iges(path: str | Path) -> ImportResult:
    from OCP.IGESControl import IGESControl_Reader

    Interface_Static.SetCVal_s("xstep.cascade.unit", "MM")
    reader = IGESControl_Reader()
    if reader.ReadFile(str(path)) != IFSelect_RetDone:
        raise GeometryError(f"lecture IGES impossible : {Path(path).name}")
    reader.TransferRoots()
    shape = reader.OneShape()
    if shape.IsNull():
        raise GeometryError("IGES vide")
    return ImportResult(shape, {}, Path(path).stem)


def import_cad(path: str | Path) -> ImportResult:
    ext = Path(path).suffix.lower()
    if ext in (".step", ".stp"):
        return import_step(path)
    if ext in (".iges", ".igs"):
        return import_iges(path)
    if ext in (".brep", ".brp"):
        return ImportResult(read_brep(path), {}, Path(path).stem)
    raise GeometryError(f"format non pris en charge : {ext}")


def solids_count(shape: TopoDS_Shape) -> int:
    return len(unique_shapes(shape, "solid"))
