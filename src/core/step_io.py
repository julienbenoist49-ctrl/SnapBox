"""Import CAO (STEP / IGES / BREP) avec normalisation forcée en millimètres et lecture des couleurs XCAF."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
from OCP.IFSelect import IFSelect_RetDone
from OCP.Interface import Interface_Static
from OCP.Quantity import Quantity_Color
from OCP.STEPCAFControl import STEPCAFControl_Reader
from OCP.STEPControl import STEPControl_Reader
from OCP.TCollection import TCollection_ExtendedString
from OCP.TDataStd import TDataStd_Name
from OCP.TDF import TDF_Label
from OCP.TDocStd import TDocStd_Document
from OCP.TopAbs import TopAbs_FACE
from OCP.TopLoc import TopLoc_Location
from OCP.TopoDS import TopoDS_Shape
from OCP.XCAFApp import XCAFApp_Application
from OCP.XCAFDoc import XCAFDoc_ColorType, XCAFDoc_DocumentTool, XCAFDoc_ShapeTool

from . import bodies as bd
from .bodies import KINDS, SubBody
from .geometry import GeometryError, make_compound, orient_solids, read_brep, unmeshable_faces
from .materials import RGBA
from .occ import LabelSequence, indexed_map, iter_shapes, unique_shapes

CAD_EXTENSIONS = (".step", ".stp", ".iges", ".igs", ".brep", ".brp")


@dataclass
class ImportResult:
    shape: TopoDS_Shape
    face_colors: dict[int, RGBA] = field(default_factory=dict)
    name: str = ""
    warnings: list[str] = field(default_factory=list)
    bodies: list[SubBody] = field(default_factory=list)  # arborescence interne (noms, hiérarchie, couleurs d'origine)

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


def _select_codepage(path: Path) -> None:
    """Codage des noms du fichier : UTF-8, sinon Windows 1252 (la norme impose l'ASCII, beaucoup de logiciels l'ignorent)."""
    try:
        path.read_bytes().decode("utf-8")
        codepage = "UTF8"
    except UnicodeDecodeError:
        codepage = "CP1252"
    Interface_Static.SetCVal_s("read.step.codepage", codepage)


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
    """Nom d'un label XCAF. ``FindAttribute`` sur un label sans nom est une violation d'accès dans OCP : tester avant."""
    if not label.IsAttribute(TDataStd_Name.GetID_s()):
        return ""
    attr = TDataStd_Name()
    return attr.Get().ToExtString() if label.FindAttribute(TDataStd_Name.GetID_s(), attr) else ""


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


class _TreeReader:
    """Parcourt l'arbre XCAF : formes placées, noms, couleurs et hiérarchie des sous-pièces."""

    def __init__(self, color_tool):
        self.color_tool = color_tool
        self.shapes: list[TopoDS_Shape] = []
        self.colored: list[tuple[TopoDS_Shape, RGBA]] = []  # corps d'abord, faces ensuite (surcharge)
        self.face_colored: list[tuple[TopoDS_Shape, RGBA]] = []
        self.bodies: list[SubBody] = []
        self.solids: dict[str, TopoDS_Shape] = {}  # feuille -> forme placée, pour retrouver ses faces

    def _add(self, name: str, parent: str | None, kind: str, color: RGBA | None, shape=None) -> str:
        names = {b.name for b in self.bodies if b.parent == parent}
        base = name = " ".join(name.split()) or KINDS[kind]
        n = 2
        while name in names:
            name, n = f"{base} ({n})", n + 1
        body = SubBody(f"b{len(self.bodies) + 1}", name, parent, kind, color=color)
        self.bodies.append(body)
        if shape is not None:
            self.solids[body.id] = shape
        return body.id

    def read(self, label, loc: TopLoc_Location, inherited: RGBA | None, parent: str | None = None, name: str = "") -> None:
        name = _label_name(label) or name
        if XCAFDoc_ShapeTool.IsAssembly_s(label):
            group = self._add(name, parent, "assembly", None)
            comps = LabelSequence()
            XCAFDoc_ShapeTool.GetComponents_s(label, comps, False)
            for i in range(1, comps.Length() + 1):
                comp = comps.Value(i)
                ref = TDF_Label()
                if not XCAFDoc_ShapeTool.GetReferredShape_s(comp, ref):
                    continue
                color = _label_color(self.color_tool, comp) or inherited
                self.read(ref, loc.Multiplied(XCAFDoc_ShapeTool.GetLocation_s(comp)), color, group, _label_name(comp))
            return
        shape = XCAFDoc_ShapeTool.GetShape_s(label)
        if shape is None or shape.IsNull():
            return
        place = _placer(shape, loc)
        located = place(shape)
        self.shapes.append(located)
        body = inherited or _label_color(self.color_tool, label)
        if body is not None:
            self.colored.append((located, body))
        subs = LabelSequence()
        XCAFDoc_ShapeTool.GetSubShapes_s(label, subs)
        details: list[tuple[TopoDS_Shape, str, RGBA | None]] = []
        for i in range(1, subs.Length() + 1):
            sub = subs.Value(i)
            sub_shape = XCAFDoc_ShapeTool.GetShape_s(sub)
            if sub_shape is None or sub_shape.IsNull():
                continue
            color = _label_color(self.color_tool, sub)
            details.append((place(sub_shape), _label_name(sub), color))
            if color is not None:
                is_face = sub_shape.ShapeType() == TopAbs_FACE
                (self.face_colored if is_face else self.colored).append((details[-1][0], color))
        self._leaves(located, name, parent, body, details)

    def _leaves(self, shape, name: str, parent: str | None, color: RGBA | None, details) -> None:
        pieces = [("solid", s) for s in unique_shapes(shape, "solid")] or [("surface", shape)]
        if len(pieces) == 1:
            self._add(name, parent, pieces[0][0], color, pieces[0][1])
            return
        group = self._add(name, parent, "part", color)
        for i, (kind, piece) in enumerate(pieces, start=1):
            own = next(((n, c) for s, n, c in details if s.IsSame(piece)), ("", None))
            self._add(own[0] or f"Corps {i}", group, kind, own[1] or color, piece)


def _placer(shape: TopoDS_Shape, loc: TopLoc_Location):
    """Fonction qui met une sous-forme de ``shape`` à sa place dans l'assemblage.

    Une ``TopLoc_Location`` ne porte qu'un déplacement. Avec une symétrie ou une échelle, la garder retournerait les
    normales de toutes les faces (pièces noires) : la géométrie est alors réellement transformée.
    """
    if loc.IsIdentity():
        return lambda s: s
    trsf = loc.Transformation()
    if not trsf.IsNegative() and abs(trsf.ScaleFactor() - 1.0) < 1e-9:
        return lambda s: s.Moved(loc)
    copy = BRepBuilderAPI_Transform(shape, trsf, True)
    return lambda s: copy.Shape() if s.IsSame(shape) else copy.ModifiedShape(s)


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
    _select_codepage(path)  # après la création du lecteur, qui déclare ce réglage
    status = reader.ReadFile(str(path))
    if status != IFSelect_RetDone:
        raise GeometryError(f"lecture STEP impossible : {path.name}")
    if not reader.Transfer(doc):
        return _import_step_plain(path)
    shape_tool = XCAFDoc_DocumentTool.ShapeTool_s(doc.Main())
    roots = LabelSequence()
    shape_tool.GetFreeShapes(roots)
    tree = _TreeReader(XCAFDoc_DocumentTool.ColorTool_s(doc.Main()))
    name = ""
    for i in range(1, roots.Length() + 1):
        name = name or _label_name(roots.Value(i))
        tree.read(roots.Value(i), TopLoc_Location(), None)
    if not tree.shapes:
        raise GeometryError(f"aucune géométrie dans {path.name}")
    shape = tree.shapes[0] if len(tree.shapes) == 1 else make_compound(tree.shapes)
    face_map = indexed_map(shape, "face")
    face_colors: dict[int, RGBA] = {}
    for shp, color in tree.colored + tree.face_colored:
        for face in iter_shapes(shp, "face"):
            idx = face_map.FindIndex(face)
            if idx > 0:
                face_colors[idx - 1] = color
    for body in tree.bodies:
        if body.is_leaf:
            body.faces = sorted({face_map.FindIndex(f) - 1 for f in iter_shapes(tree.solids[body.id], "face")} - {-1})
    result = ImportResult(shape, face_colors, name or path.stem, bodies=[b for b in tree.bodies if not b.is_leaf or b.faces])
    return _checked(result)


def _checked(result: ImportResult) -> ImportResult:
    """Contrôle commun aux imports : solides à l'envers remis à l'endroit, faces impossibles à mailler signalées."""
    fixed = orient_solids(result.shape)
    if fixed:
        result.warnings.append(f"{fixed} solide(s) aux normales inversées : corrigé(s)")
    missing = unmeshable_faces(result.shape)
    if missing:
        result.warnings.append(f"{len(missing)} face(s) du fichier ne peuvent pas être affichées (géométrie incomplète)")
    return result


def _import_step_plain(path: Path) -> ImportResult:
    configure_step_units()
    reader = STEPControl_Reader()
    if reader.ReadFile(str(path)) != IFSelect_RetDone:
        raise GeometryError(f"lecture STEP impossible : {path.name}")
    reader.TransferRoots()
    shape = reader.OneShape()
    if shape.IsNull():
        raise GeometryError(f"aucune géométrie dans {path.name}")
    return _checked(ImportResult(shape, {}, path.stem, ["couleurs non lues (lecteur simple)"], bd.from_shape(shape)))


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
    return _checked(ImportResult(shape, {}, Path(path).stem, bodies=bd.from_shape(shape)))


def import_cad(path: str | Path) -> ImportResult:
    ext = Path(path).suffix.lower()
    if ext in (".step", ".stp"):
        return import_step(path)
    if ext in (".iges", ".igs"):
        return import_iges(path)
    if ext in (".brep", ".brp"):
        shape = read_brep(path)
        return _checked(ImportResult(shape, {}, Path(path).stem, bodies=bd.from_shape(shape)))
    raise GeometryError(f"format non pris en charge : {ext}")


def solids_count(shape: TopoDS_Shape) -> int:
    return len(unique_shapes(shape, "solid"))
