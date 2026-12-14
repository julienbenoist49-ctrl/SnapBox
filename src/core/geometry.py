"""Outils B-Rep OpenCASCADE (OCP) : primitives, booléens sécurisés, propriétés, topologie, maillage."""
from __future__ import annotations

import math
import os
import tempfile
from dataclasses import dataclass, field
from typing import Iterable, Sequence

from OCP.BRep import BRep_Builder, BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Surface
from OCP.BRepAlgoAPI import BRepAlgoAPI_Common, BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse
from OCP.BRepBndLib import BRepBndLib
from OCP.BRepBuilderAPI import (
    BRepBuilderAPI_MakeEdge,
    BRepBuilderAPI_MakeFace,
    BRepBuilderAPI_MakePolygon,
    BRepBuilderAPI_MakeWire,
    BRepBuilderAPI_Transform,
)
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepFilletAPI import BRepFilletAPI_MakeFillet, BRepFilletAPI_MakeFillet2d
from OCP.BRepGProp import BRepGProp
from OCP.BRepLib import BRepLib, BRepLib_ToolTriangulatedShape
from OCP.BRepMesh import BRepMesh_IncrementalMesh
from OCP.BRepOffsetAPI import BRepOffsetAPI_MakeOffset
from OCP.BRepPrimAPI import (
    BRepPrimAPI_MakeBox,
    BRepPrimAPI_MakeCone,
    BRepPrimAPI_MakeCylinder,
    BRepPrimAPI_MakePrism,
    BRepPrimAPI_MakeSphere,
)
from OCP.BRepTools import BRepTools
from OCP.Bnd import Bnd_Box
from OCP.GC import GC_MakeArcOfCircle
from OCP.GCPnts import GCPnts_TangentialDeflection
from OCP.GeomAbs import (
    GeomAbs_Circle,
    GeomAbs_Cone,
    GeomAbs_Cylinder,
    GeomAbs_Intersection,
    GeomAbs_Line,
    GeomAbs_Plane,
    GeomAbs_Sphere,
)
from OCP.GProp import GProp_GProps
from OCP.ShapeFix import ShapeFix_Face, ShapeFix_Shape
from OCP.TopLoc import TopLoc_Location
from OCP.TopoDS import TopoDS_Compound, TopoDS_Shape
from OCP.gp import gp_Ax2, gp_Circ, gp_Dir, gp_Pnt, gp_Vec

from . import crashlog
from . import transform as tf
from .occ import indexed_map, is_reversed, iter_shapes, make_list, unique_shapes

Vec = tf.Vec


class GeometryError(RuntimeError):
    """Erreur de construction ou d'opération géométrique."""


# ------------------------------------------------------------------ conversions
def pnt(p: Sequence[float]) -> gp_Pnt:
    return gp_Pnt(float(p[0]), float(p[1]), float(p[2]))


def gdir(d: Sequence[float]) -> gp_Dir:
    d = tf.normalize(d)
    return gp_Dir(d[0], d[1], d[2])


def gvec(v: Sequence[float]) -> gp_Vec:
    return gp_Vec(float(v[0]), float(v[1]), float(v[2]))


def ax2(origin: Sequence[float], zdir: Sequence[float] = (0, 0, 1), xdir: Sequence[float] | None = None) -> gp_Ax2:
    x, _y, z = tf.orthonormal_frame(zdir, xdir)
    return gp_Ax2(pnt(origin), gdir(z), gdir(x))


def xyz(p) -> Vec:
    return (p.X(), p.Y(), p.Z())


# ------------------------------------------------------------------ sérialisation BRep
def shape_to_bytes(shape: TopoDS_Shape) -> bytes:
    fd, tmp = tempfile.mkstemp(suffix=".brep")
    os.close(fd)
    try:
        if not BRepTools.Write_s(shape, tmp):
            raise GeometryError("écriture BRep impossible")
        with open(tmp, "rb") as fh:
            return fh.read()
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def shape_from_bytes(data: bytes) -> TopoDS_Shape:
    fd, tmp = tempfile.mkstemp(suffix=".brep")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        shape = TopoDS_Shape()
        if not BRepTools.Read_s(shape, tmp, BRep_Builder()) or shape.IsNull():
            raise GeometryError("lecture BRep impossible")
        return shape
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def write_brep(shape: TopoDS_Shape, path) -> None:
    if not BRepTools.Write_s(shape, str(path)):
        raise GeometryError(f"écriture BRep impossible : {path}")


def read_brep(path) -> TopoDS_Shape:
    shape = TopoDS_Shape()
    if not BRepTools.Read_s(shape, str(path), BRep_Builder()) or shape.IsNull():
        raise GeometryError(f"lecture BRep impossible : {path}")
    return shape


# ------------------------------------------------------------------ propriétés
Bounds = tuple[float, float, float, float, float, float]


def bounds(shape: TopoDS_Shape, use_triangulation: bool = True) -> Bounds:
    box = Bnd_Box()
    BRepBndLib.Add_s(shape, box, use_triangulation)
    if box.IsVoid():
        return (0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
    lo, hi = box.CornerMin(), box.CornerMax()
    gap = box.GetGap()
    return (lo.X() + gap, lo.Y() + gap, lo.Z() + gap, hi.X() - gap, hi.Y() - gap, hi.Z() - gap)


def precise_bounds(shape: TopoDS_Shape) -> Bounds:
    box = Bnd_Box()
    try:
        BRepBndLib.AddOptimal_s(shape, box, False, False)
    except Exception:
        BRepBndLib.Add_s(shape, box, False)
    lo, hi = box.CornerMin(), box.CornerMax()
    return (lo.X(), lo.Y(), lo.Z(), hi.X(), hi.Y(), hi.Z())


def bounds_union(items: Iterable[Bounds]) -> Bounds | None:
    out = None
    for b in items:
        if out is None:
            out = list(b)
        else:
            out = [min(out[0], b[0]), min(out[1], b[1]), min(out[2], b[2]), max(out[3], b[3]), max(out[4], b[4]), max(out[5], b[5])]
    return tuple(out) if out else None


def bounds_size(b: Bounds) -> Vec:
    return (b[3] - b[0], b[4] - b[1], b[5] - b[2])


def bounds_center(b: Bounds) -> Vec:
    return ((b[0] + b[3]) / 2.0, (b[1] + b[4]) / 2.0, (b[2] + b[5]) / 2.0)


def bounds_overlap(a: Bounds, b: Bounds, tol: float = 0.0) -> bool:
    return not (
        a[3] < b[0] - tol or b[3] < a[0] - tol or a[4] < b[1] - tol or b[4] < a[1] - tol or a[5] < b[2] - tol or b[5] < a[2] - tol
    )


def volume_and_centroid(shape: TopoDS_Shape) -> tuple[float, Vec]:
    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, props)
    c = props.CentreOfMass()
    return abs(props.Mass()), xyz(c)


def surface_area(shape: TopoDS_Shape) -> float:
    props = GProp_GProps()
    BRepGProp.SurfaceProperties_s(shape, props)
    return props.Mass()


def mass_grams(volume_mm3: float, density_g_cm3: float) -> float:
    return volume_mm3 * density_g_cm3 / 1000.0


def is_valid(shape: TopoDS_Shape) -> bool:
    try:
        return BRepCheck_Analyzer(shape).IsValid()
    except Exception:
        return False


def fix_shape(shape: TopoDS_Shape) -> TopoDS_Shape:
    fixer = ShapeFix_Shape(shape)
    fixer.Perform()
    return fixer.Shape()


def count(shape: TopoDS_Shape, kind: str) -> int:
    return indexed_map(shape, kind).Extent()


# ------------------------------------------------------------------ placement
def moved(shape: TopoDS_Shape, matrix: tf.Mat) -> TopoDS_Shape:
    """Instance placée : partage le TShape de base (``TopLoc_Location``)."""
    if tf.is_close(matrix, tf.identity(), 1e-12):
        return shape
    return shape.Moved(TopLoc_Location(tf.to_gp_trsf(matrix)))


def transformed_copy(shape: TopoDS_Shape, matrix: tf.Mat) -> TopoDS_Shape:
    return BRepBuilderAPI_Transform(shape, tf.to_gp_trsf(matrix), True).Shape()


def make_compound(shapes: Iterable[TopoDS_Shape]) -> TopoDS_Compound:
    comp = TopoDS_Compound()
    builder = BRep_Builder()
    builder.MakeCompound(comp)
    for s in shapes:
        if s is not None and not s.IsNull():
            builder.Add(comp, s)
    return comp


# ------------------------------------------------------------------ booléens sécurisés
def _check_operand(shape, label: str):
    """Une forme nulle ou vide passée aux booléens OCCT provoque un plantage natif : on la refuse avant."""
    if shape is None or shape.IsNull() or count(shape, "face") == 0:
        raise GeometryError(f"opération booléenne « {label} » : forme d'entrée vide")
    return shape


def _run_boolean(op, label: str) -> TopoDS_Shape:
    """Exécute un booléen OCCT ; toute erreur native remontée par OCP devient une ``GeometryError``."""
    try:
        op.SetNonDestructive(True)  # la géométrie de base est partagée entre instances : jamais modifiée
        op.Build()
        has_errors = getattr(op, "HasErrors", None)
        if not op.IsDone() or (has_errors is not None and has_errors()):
            raise GeometryError(f"opération booléenne « {label} » en échec")
        result = op.Shape()
        if result is None or result.IsNull():
            raise GeometryError(f"opération booléenne « {label} » : résultat vide")
        return result
    except GeometryError:
        raise
    except Exception as exc:  # Standard_Failure, StdFail_NotDone…
        raise GeometryError(f"opération booléenne « {label} » en échec ({type(exc).__name__} : {exc})") from exc


def safe_cut(base: TopoDS_Shape, tools: Sequence[TopoDS_Shape], validate: bool = True) -> TopoDS_Shape:
    """Soustraction ``base - tools`` vérifiée (``IsDone`` + ``BRepCheck_Analyzer``)."""
    tools = [t for t in tools if t is not None and not t.IsNull()]
    if not tools:
        return base
    _check_operand(base, "découpe")
    op = BRepAlgoAPI_Cut()
    op.SetArguments(make_list([base]))
    op.SetTools(make_list(tools))
    op.SetRunParallel(True)
    result = _run_boolean(op, "découpe")
    if validate and not is_valid(result):
        fixed = fix_shape(result)
        if is_valid(fixed):
            return fixed
        # repli : opérations successives, plus robustes sur outils sécants
        current = base
        for tool in tools:
            step = BRepAlgoAPI_Cut()
            step.SetArguments(make_list([current]))
            step.SetTools(make_list([tool]))
            current = _run_boolean(step, "découpe")
        if not is_valid(current):
            current = fix_shape(current)
        return current
    return result


def cut_with_history(base: TopoDS_Shape, tools: Sequence[TopoDS_Shape]) -> tuple[TopoDS_Shape, dict[int, int] | None]:
    """Découpe + correspondance faces résultat -> faces du solide de base (couleurs conservées)."""
    tools = [t for t in tools if t is not None and not t.IsNull()]
    if not tools:
        return base, {i: i for i in range(len(unique_shapes(base, "face")))}
    _check_operand(base, "découpe")
    op = BRepAlgoAPI_Cut()
    op.SetArguments(make_list([base]))
    op.SetTools(make_list(tools))
    op.SetRunParallel(True)
    result = _run_boolean(op, "découpe")
    if not is_valid(result):
        return safe_cut(base, tools), None
    rmap = indexed_map(result, "face")
    fmap: dict[int, int] = {}
    for i, f in enumerate(unique_shapes(base, "face")):
        if op.IsDeleted(f):
            continue
        mods = list(op.Modified(f))
        if mods:
            for m in mods:
                j = rmap.FindIndex(m)
                if j > 0:
                    fmap[j - 1] = i
        else:
            j = rmap.FindIndex(f)
            if j > 0:
                fmap[j - 1] = i
    return result, fmap


def geometric_face_map(base: TopoDS_Shape, result: TopoDS_Shape, tol: float = 1e-4) -> dict[int, int]:
    """Repli : associe les faces par support géométrique (plan ou cylindre identique)."""
    bt, rt = ShapeTopology(base), ShapeTopology(result)
    out: dict[int, int] = {}
    for rf in rt.face_infos():
        for bf in bt.face_infos():
            if rf.kind != bf.kind:
                continue
            if rf.kind == "plane" and tf.dot(rf.normal, bf.normal) > 1 - 1e-9 and abs(tf.dot(tf.sub(rf.center, bf.center), bf.normal)) < tol:
                out[rf.index] = bf.index
                break
            if rf.kind == "cylinder" and abs(rf.radius - bf.radius) < tol and bf.axis_dir and rf.axis_dir \
                    and abs(abs(tf.dot(rf.axis_dir, bf.axis_dir)) - 1) < 1e-9:
                d = tf.sub(rf.axis_origin, bf.axis_origin)
                if tf.norm(tf.sub(d, tf.scale(bf.axis_dir, tf.dot(d, bf.axis_dir)))) < tol:
                    out[rf.index] = bf.index
                    break
    return out


def safe_common(a: TopoDS_Shape, b: TopoDS_Shape) -> TopoDS_Shape | None:
    """Intersection ``BRepAlgoAPI_Common`` ; ``None`` si l'opération échoue (jamais d'exception)."""
    try:
        op = BRepAlgoAPI_Common()
        op.SetArguments(make_list([_check_operand(a, "intersection")]))
        op.SetTools(make_list([_check_operand(b, "intersection")]))
        return _run_boolean(op, "intersection")
    except Exception as exc:
        crashlog.log_exception("Intersection booléenne", exc, notify=False)
        return None


def common_volume(a: TopoDS_Shape, b: TopoDS_Shape) -> float:
    res = safe_common(a, b)
    if res is None:
        return 0.0
    vol, _c = volume_and_centroid(res)
    return vol


def safe_fuse(shapes: Sequence[TopoDS_Shape]) -> TopoDS_Shape:
    shapes = [s for s in shapes if s is not None and not s.IsNull()]
    if not shapes:
        raise GeometryError("fusion sans forme")
    if len(shapes) == 1:
        return shapes[0]
    op = BRepAlgoAPI_Fuse()
    op.SetArguments(make_list(shapes[:1]))
    op.SetTools(make_list(shapes[1:]))
    return _run_boolean(op, "fusion")


# ------------------------------------------------------------------ primitives
def box(dx: float, dy: float, dz: float, origin: Sequence[float] = (0.0, 0.0, 0.0)) -> TopoDS_Shape:
    if min(dx, dy, dz) <= 0:
        raise GeometryError("dimensions de boîte invalides")
    return BRepPrimAPI_MakeBox(pnt(origin), float(dx), float(dy), float(dz)).Shape()


def box_centered(dx: float, dy: float, dz: float, z0: float = 0.0, center: Sequence[float] = (0.0, 0.0)) -> TopoDS_Shape:
    return box(dx, dy, dz, (center[0] - dx / 2.0, center[1] - dy / 2.0, z0))


def cylinder(radius: float, height: float, origin=(0.0, 0.0, 0.0), direction=(0.0, 0.0, 1.0)) -> TopoDS_Shape:
    if radius <= 0 or height <= 0:
        raise GeometryError("cylindre invalide")
    return BRepPrimAPI_MakeCylinder(ax2(origin, direction), float(radius), float(height)).Shape()


def cone(r1: float, r2: float, height: float, origin=(0.0, 0.0, 0.0), direction=(0.0, 0.0, 1.0)) -> TopoDS_Shape:
    return BRepPrimAPI_MakeCone(ax2(origin, direction), float(r1), float(r2), float(height)).Shape()


def sphere(radius: float, center=(0.0, 0.0, 0.0)) -> TopoDS_Shape:
    return BRepPrimAPI_MakeSphere(pnt(center), float(radius)).Shape()


def _frame_point(frame: tf.Mat, x: float, y: float) -> gp_Pnt:
    return pnt(tf.apply_point(frame, (x, y, 0.0)))


def polygon_face(points: Sequence[Sequence[float]], frame: tf.Mat = tf.identity()):
    poly = BRepBuilderAPI_MakePolygon()
    for x, y in points:
        poly.Add(_frame_point(frame, x, y))
    poly.Close()
    mk = BRepBuilderAPI_MakeFace(poly.Wire(), True)
    if not mk.IsDone():
        raise GeometryError("polygone invalide")
    return mk.Face()


def path_face(points: Sequence[Sequence[float]], frame: tf.Mat = tf.identity(), clearance: float = 0.0):
    """Face limitée par un contour de segments et d'arcs ``(x, y, bombement)`` ; ``clearance`` l'élargit tout autour."""
    wire = BRepBuilderAPI_MakeWire()
    for i, p in enumerate(points):
        q = points[(i + 1) % len(points)]
        a, b = _frame_point(frame, p[0], p[1]), _frame_point(frame, q[0], q[1])
        bulge = p[2] if len(p) > 2 else 0.0
        if abs(bulge) < 1e-7:
            wire.Add(BRepBuilderAPI_MakeEdge(a, b).Edge())
            continue
        sag = bulge * math.dist(p[:2], q[:2]) / 2.0
        dx, dy = q[0] - p[0], q[1] - p[1]
        norm = math.hypot(dx, dy)
        mid = _frame_point(frame, (p[0] + q[0]) / 2.0 + dy / norm * sag, (p[1] + q[1]) / 2.0 - dx / norm * sag)
        wire.Add(BRepBuilderAPI_MakeEdge(GC_MakeArcOfCircle(a, mid, b).Value()).Edge())
    if not wire.IsDone():
        raise GeometryError("contour ouvert ou invalide")
    outline = wire.Wire()
    if clearance > 1e-9:
        outline = _offset_wire(outline, clearance)
    mk = BRepBuilderAPI_MakeFace(outline, True)
    if not mk.IsDone():
        raise GeometryError("contour invalide")
    return mk.Face()


def _offset_wire(wire, distance: float):
    """Contour élargi (angles vifs conservés). Le sens du décalage dépend de celui du tracé : on garde le plus grand."""
    best = None
    for d in (distance, -distance):
        try:
            mk = BRepOffsetAPI_MakeOffset(BRepBuilderAPI_MakeFace(wire, True).Face(), GeomAbs_Intersection)
            mk.Perform(d)
            found = unique_shapes(mk.Shape(), "wire") if mk.IsDone() else []
        except Exception:
            continue
        if len(found) == 1:
            s = bounds_size(precise_bounds(found[0]))
            if best is None or sum(s) > best[0]:
                best = (sum(s), found[0])
    if best is None:
        raise GeometryError("jeu impossible à appliquer à ce contour")
    return best[1]


def circle_face(diameter: float, frame: tf.Mat = tf.identity()):
    origin = tf.get_translation(frame)
    circ = gp_Circ(ax2(origin, tf.axis_z(frame), tf.axis_x(frame)), diameter / 2.0)
    edge = BRepBuilderAPI_MakeEdge(circ).Edge()
    wire = BRepBuilderAPI_MakeWire(edge).Wire()
    return BRepBuilderAPI_MakeFace(wire, True).Face()


def rect_face(width: float, height: float, corner_radius: float = 0.0, frame: tf.Mat = tf.identity()):
    hw, hh = width / 2.0, height / 2.0
    face = polygon_face([(-hw, -hh), (hw, -hh), (hw, hh), (-hw, hh)], frame)
    r = min(corner_radius, hw - 1e-3, hh - 1e-3)
    if r > 1e-3:
        mk = BRepFilletAPI_MakeFillet2d(face)
        for v in unique_shapes(face, "vertex"):
            mk.AddFillet(v, r)
        mk.Build()
        if mk.IsDone():
            return mk.Shape()
    return face


def obround_face(width: float, height: float, frame: tf.Mat = tf.identity()):
    """Oblong (trou de rail DIN, boutonnière) : rectangle à extrémités demi-cercles."""
    r = min(width, height) / 2.0
    return rect_face(width, height, r - 1e-4, frame)


def hexagon_points(across_flats: float) -> list[tuple[float, float]]:
    radius = across_flats / math.sqrt(3.0)
    return [(radius * math.cos(math.radians(60 * i)), radius * math.sin(math.radians(60 * i))) for i in range(6)]


def prism(face, vector: Sequence[float]) -> TopoDS_Shape:
    return BRepPrimAPI_MakePrism(face, gvec(vector)).Shape()


def extrude_polygon(points, height: float, frame: tf.Mat = tf.identity()) -> TopoDS_Shape:
    face = polygon_face(points, frame)
    return prism(face, tf.scale(tf.axis_z(frame), height))


def hex_prism(across_flats: float, height: float, frame: tf.Mat = tf.identity()) -> TopoDS_Shape:
    return extrude_polygon(hexagon_points(across_flats), height, frame)


def fillet_edges(shape: TopoDS_Shape, edges, radius: float) -> TopoDS_Shape:
    edges = list(edges)
    if radius <= 0 or not edges:
        return shape
    mk = BRepFilletAPI_MakeFillet(shape)
    for e in edges:
        mk.Add(float(radius), e)
    try:
        mk.Build()
        if mk.IsDone():
            return mk.Shape()
    except Exception:
        pass
    return shape


def edges_parallel_to(shape: TopoDS_Shape, direction: Sequence[float], tol: float = 1e-6) -> list:
    d = tf.normalize(direction)
    out = []
    for e in unique_shapes(shape, "edge"):
        c = BRepAdaptor_Curve(e)
        if c.GetType() == GeomAbs_Line:
            ld = xyz(c.Line().Direction())
            if abs(abs(tf.dot(ld, d)) - 1.0) < tol:
                out.append(e)
    return out


def circular_edges_at_z(shape: TopoDS_Shape, z: float, tol: float = 1e-4) -> list:
    out = []
    for e in unique_shapes(shape, "edge"):
        c = BRepAdaptor_Curve(e)
        if c.GetType() == GeomAbs_Circle and abs(c.Circle().Location().Z() - z) < tol:
            out.append(e)
    return out


# ------------------------------------------------------------------ topologie
@dataclass
class FaceInfo:
    index: int
    kind: str  # "plane" | "cylinder" | "cone" | "sphere" | "other"
    area: float
    center: Vec
    normal: Vec | None = None  # normale extérieure (faces planes)
    xdir: Vec | None = None
    radius: float = 0.0
    axis_origin: Vec | None = None
    axis_dir: Vec | None = None
    uv_bounds: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)  # par rapport à center
    edges: list[int] = field(default_factory=list)


@dataclass
class EdgeInfo:
    index: int
    kind: str  # "line" | "circle" | "other"
    start: Vec
    end: Vec
    midpoint: Vec
    length: float
    center: Vec | None = None
    radius: float = 0.0
    axis: Vec | None = None
    full_circle: bool = False


def _sample_edge(edge, n: int = 12) -> list[Vec]:
    c = BRepAdaptor_Curve(edge)
    f, l = c.FirstParameter(), c.LastParameter()
    if c.GetType() == GeomAbs_Line:
        return [xyz(c.Value(f)), xyz(c.Value(l))]
    return [xyz(c.Value(f + (l - f) * i / n)) for i in range(n + 1)]


class ShapeTopology:
    """Analyse topologique déterministe d'un solide (faces, arêtes, sommets indexés)."""

    def __init__(self, shape: TopoDS_Shape):
        self.shape = shape
        self.faces = unique_shapes(shape, "face")
        self._edge_map = indexed_map(shape, "edge")
        self.edges = unique_shapes(shape, "edge")
        self.vertices = [xyz(BRep_Tool.Pnt_s(v)) for v in unique_shapes(shape, "vertex")]
        self._face_infos: list[FaceInfo] | None = None
        self._edge_infos: list[EdgeInfo] | None = None

    # -- arêtes
    def edge_infos(self) -> list[EdgeInfo]:
        if self._edge_infos is None:
            infos = []
            for i, e in enumerate(self.edges):
                infos.append(self._edge_info(i, e))
            self._edge_infos = infos
        return self._edge_infos

    def _edge_info(self, index: int, edge) -> EdgeInfo:
        c = BRepAdaptor_Curve(edge)
        f, l = c.FirstParameter(), c.LastParameter()
        start, end = xyz(c.Value(f)), xyz(c.Value(l))
        mid = xyz(c.Value((f + l) / 2.0))
        props = GProp_GProps()
        BRepGProp.LinearProperties_s(edge, props)
        length = props.Mass()
        kind = "other"
        info = EdgeInfo(index, kind, start, end, mid, length)
        t = c.GetType()
        if t == GeomAbs_Line:
            info.kind = "line"
        elif t == GeomAbs_Circle:
            circ = c.Circle()
            info.kind = "circle"
            info.center = xyz(circ.Location())
            info.radius = circ.Radius()
            info.axis = xyz(circ.Axis().Direction())
            info.full_circle = abs((l - f) - 2 * math.pi) < 1e-6
        return info

    def edge_index(self, edge) -> int:
        return self._edge_map.FindIndex(edge) - 1

    # -- faces
    def face_infos(self) -> list[FaceInfo]:
        if self._face_infos is None:
            self._face_infos = [self._face_info(i, f) for i, f in enumerate(self.faces)]
        return self._face_infos

    def face_info(self, index: int) -> FaceInfo:
        return self.face_infos()[index]

    def _face_info(self, index: int, face) -> FaceInfo:
        props = GProp_GProps()
        BRepGProp.SurfaceProperties_s(face, props)
        area = props.Mass()
        center = xyz(props.CentreOfMass())
        surf = BRepAdaptor_Surface(face)
        t = surf.GetType()
        edge_ids = sorted({self.edge_index(e) for e in iter_shapes(face, "edge")})
        info = FaceInfo(index, "other", area, center, edges=edge_ids)
        if t == GeomAbs_Plane:
            pl = surf.Plane()
            n = xyz(pl.Axis().Direction())
            if is_reversed(face):
                n = tf.scale(n, -1.0)
            info.kind = "plane"
            info.normal = tf.normalize(n)
            info.xdir = self._best_xdir(face, info.normal, xyz(pl.XAxis().Direction()))
            info.uv_bounds = self._uv_bounds(face, center, info.normal, info.xdir)
        elif t == GeomAbs_Cylinder:
            cyl = surf.Cylinder()
            info.kind = "cylinder"
            info.radius = cyl.Radius()
            ao = xyz(cyl.Location())
            ad = tf.normalize(xyz(cyl.Axis().Direction()))
            # projette le centre de gravité sur l'axe
            proj = tf.add(ao, tf.scale(ad, tf.dot(tf.sub(center, ao), ad)))
            info.axis_origin = proj
            info.axis_dir = ad
            info.center = proj
        elif t == GeomAbs_Cone:
            info.kind = "cone"
            cone_ = surf.Cone()
            info.axis_origin = xyz(cone_.Location())
            info.axis_dir = tf.normalize(xyz(cone_.Axis().Direction()))
        elif t == GeomAbs_Sphere:
            info.kind = "sphere"
            sph = surf.Sphere()
            info.radius = sph.Radius()
            info.axis_origin = xyz(sph.Location())
        return info

    def _best_xdir(self, face, normal: Vec, fallback: Vec) -> Vec:
        """Aligne l'axe x de la face sur sa plus longue arête rectiligne (bords de référence)."""
        best, best_len = None, 0.0
        for e in iter_shapes(face, "edge"):
            c = BRepAdaptor_Curve(e)
            if c.GetType() != GeomAbs_Line:
                continue
            p0, p1 = xyz(c.Value(c.FirstParameter())), xyz(c.Value(c.LastParameter()))
            length = tf.distance(p0, p1)
            if length > best_len + 1e-6:
                best, best_len = tf.normalize(tf.sub(p1, p0)), length
        x = best or fallback
        # direction canonique : composante dominante positive
        idx = max(range(3), key=lambda i: abs(x[i]))
        if x[idx] < 0:
            x = tf.scale(x, -1.0)
        x, _y, _z = tf.orthonormal_frame(normal, x)
        return x

    def _uv_bounds(self, face, center: Vec, normal: Vec, xdir: Vec) -> tuple[float, float, float, float]:
        ydir = tf.cross(normal, xdir)
        us, vs = [], []
        for e in iter_shapes(face, "edge"):
            for p in _sample_edge(e):
                d = tf.sub(p, center)
                us.append(tf.dot(d, xdir))
                vs.append(tf.dot(d, ydir))
        if not us:
            return (0.0, 0.0, 0.0, 0.0)
        return (min(us), max(us), min(vs), max(vs))

    def faces_of_edge(self, edge_index: int) -> list[int]:
        return [fi.index for fi in self.face_infos() if edge_index in fi.edges]

    def largest_planar_face(self, normal: Sequence[float] | None = None) -> FaceInfo | None:
        cands = [f for f in self.face_infos() if f.kind == "plane"]
        if normal is not None:
            n = tf.normalize(normal)
            cands = [f for f in cands if tf.dot(f.normal, n) > 0.999]
        return max(cands, key=lambda f: f.area) if cands else None

    def find_coplanar_face(self, origin: Sequence[float], normal: Sequence[float], tol: float = 1e-3) -> FaceInfo | None:
        """Retrouve une face plane par sa géométrie (anti-TNP) : même normale, même plan."""
        n = tf.normalize(normal)
        best = None
        for f in self.face_infos():
            if f.kind != "plane" or tf.dot(f.normal, n) < 0.9999:
                continue
            if abs(tf.dot(tf.sub(f.center, origin), n)) > tol:
                continue
            if best is None or f.area > best.area:
                best = f
        return best


# ------------------------------------------------------------------ maillage
@dataclass
class MeshData:
    positions: list[float] = field(default_factory=list)
    normals: list[float] = field(default_factory=list)
    indices: list[int] = field(default_factory=list)
    tri_faces: list[int] = field(default_factory=list)
    edges: list[list[Vec]] = field(default_factory=list)
    edge_ids: list[int] = field(default_factory=list)
    face_count: int = 0
    missing_faces: list[int] = field(default_factory=list)  # faces sans triangulation possible
    loose_faces: set[int] = field(default_factory=set)  # faces hors de tout solide : orientation à confirmer

    def flip_triangles(self, triangles: Iterable[int]) -> None:
        """Retourne des triangles et les normales de leurs sommets."""
        points: set[int] = set()
        for t in triangles:
            i = 3 * t
            self.indices[i + 1], self.indices[i + 2] = self.indices[i + 2], self.indices[i + 1]
            points.update(self.indices[i:i + 3])
        for p in points:
            for k in range(3 * p, 3 * p + 3):
                self.normals[k] = -self.normals[k]

    def without_faces(self, hidden: set[int], face_edges: Sequence[Iterable[int]]) -> "MeshData":
        """Vue partielle sans les faces ``hidden`` ni leurs arêtes propres ; les sommets restent partagés."""
        keep = [t for t, f in enumerate(self.tri_faces) if f not in hidden]
        shown = {e for f, es in enumerate(face_edges) if f not in hidden for e in es}
        owned = {e for es in face_edges for e in es}
        edges = [(p, e) for p, e in zip(self.edges, self.edge_ids) if e in shown or e not in owned]
        return MeshData(self.positions, self.normals, [i for t in keep for i in self.indices[3 * t:3 * t + 3]],
                        [self.tri_faces[t] for t in keep], [p for p, _e in edges], [e for _p, e in edges], self.face_count,
                        self.missing_faces, self.loose_faces)

    @property
    def n_points(self) -> int:
        return len(self.positions) // 3

    @property
    def n_triangles(self) -> int:
        return len(self.indices) // 3

    def bounds(self) -> Bounds:
        if not self.positions:
            return (0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
        xs, ys, zs = self.positions[0::3], self.positions[1::3], self.positions[2::3]
        return (min(xs), min(ys), min(zs), max(xs), max(ys), max(zs))


def ensure_mesh(shape: TopoDS_Shape, linear: float = 0.1, angular: float = 0.5) -> None:
    BRepMesh_IncrementalMesh(shape, float(linear), False, float(angular), True)


def _face_mesh(face, linear: float, angular: float):
    """Triangulation d'une face et sa position. Une face que le maillage global a laissée vide est reprise seule, plus
    finement, puis après réparation de ses contours."""
    loc = TopLoc_Location()
    tri = BRep_Tool.Triangulation_s(face, loc)
    if tri is not None and tri.NbTriangles() > 0:
        return tri, loc
    try:
        ensure_mesh(face, linear / 4.0, angular / 2.0)
        tri = BRep_Tool.Triangulation_s(face, loc)
        if tri is None or tri.NbTriangles() == 0:
            fixer = ShapeFix_Face(face)
            fixer.Perform()
            fixed = fixer.Face()
            ensure_mesh(fixed, linear, angular)
            tri = BRep_Tool.Triangulation_s(fixed, loc)
    except Exception as exc:
        crashlog.log_exception("Maillage d'une face", exc, notify=False)
        return None, loc
    return (tri, loc) if tri is not None and tri.NbTriangles() > 0 else (None, loc)


def unmeshable_faces(shape: TopoDS_Shape) -> list[int]:
    """Faces qu'aucune reprise ne permet de mailler (surface ou contour absents du fichier)."""
    diag = max(bounds_size(bounds(shape, False))) or 1.0
    linear = max(0.1, diag / 400.0)
    ensure_mesh(shape, linear, 0.5)
    return [i for i, f in enumerate(unique_shapes(shape, "face")) if _face_mesh(f, linear, 0.5)[0] is None]


def orient_solids(shape: TopoDS_Shape) -> int:
    """Remet à l'endroit, sur place, les solides fermés dont la matière est à l'extérieur. Retourne leur nombre."""
    fixed = 0
    for solid in unique_shapes(shape, "solid"):
        props = GProp_GProps()
        BRepGProp.VolumeProperties_s(solid, props)
        if props.Mass() < 0.0 and BRepLib.OrientClosedSolid_s(solid):
            fixed += 1
    return fixed


def tessellate(shape: TopoDS_Shape, linear: float = 0.1, angular: float = 0.5, with_edges: bool = True) -> MeshData:
    """Triangulation B-Rep -> tableaux à plat (sommets non partagés entre faces = arêtes vives).

    Les normales viennent de la surface exacte, pas d'une moyenne des triangles : les faces d'un même cylindre ou d'un
    congé se raccordent sans trait. Les triangles sont ensuite contrôlés solide par solide (voir :func:`_orient_mesh`).
    """
    ensure_mesh(shape, linear, angular)
    mesh = MeshData()
    faces = unique_shapes(shape, "face")
    mesh.face_count = len(faces)
    pos, nor, idx, tri_faces = mesh.positions, mesh.normals, mesh.indices, mesh.tri_faces
    for fi, face in enumerate(faces):
        tri, loc = _face_mesh(face, linear, angular)
        if tri is None:
            mesh.missing_faces.append(fi)
            continue
        trsf = None if loc.IsIdentity() else loc.Transformation()
        base = len(pos) // 3
        n_nodes = tri.NbNodes()
        local_pts = []
        for i in range(1, n_nodes + 1):
            p = tri.Node(i)
            if trsf is not None:
                p = p.Transformed(trsf)
            local_pts.append((p.X(), p.Y(), p.Z()))
        exact = _surface_normals(face, tri, trsf)
        acc = [[0.0, 0.0, 0.0] for _ in range(n_nodes)]
        # une position en miroir inverse le sens des triangles, comme une face retournée
        rev = is_reversed(face) != (trsf is not None and trsf.IsNegative())
        for t in range(1, tri.NbTriangles() + 1):
            a, b, c = tri.Triangle(t).Get()
            if rev:
                b, c = c, b
            a -= 1
            b -= 1
            c -= 1
            pa, pb, pc = local_pts[a], local_pts[b], local_pts[c]
            n = tf.cross(tf.sub(pb, pa), tf.sub(pc, pa))
            for k in (a, b, c):
                acc[k][0] += n[0]
                acc[k][1] += n[1]
                acc[k][2] += n[2]
            idx.extend((base + a, base + b, base + c))
            tri_faces.append(fi)
        for k, (p, n) in enumerate(zip(local_pts, acc)):
            pos.extend(p)
            e = exact[k] if exact is not None else None
            if e is None:
                nor.extend(tf.normalize(n))
            else:  # même côté que les triangles, quelle que soit l'orientation de la face
                s = 1.0 if e[0] * n[0] + e[1] * n[1] + e[2] * n[2] >= 0.0 else -1.0
                nor.extend((s * e[0], s * e[1], s * e[2]))
    _orient_mesh(shape, mesh)
    if with_edges:
        for ei, edge in enumerate(unique_shapes(shape, "edge")):
            if BRep_Tool.Degenerated_s(edge):
                continue
            pts = discretize_edge(edge, linear, angular)
            if len(pts) >= 2:
                mesh.edges.append(pts)
                mesh.edge_ids.append(ei)
    return mesh


def _surface_normals(face, tri, trsf) -> list[Vec | None] | None:
    """Normales exactes aux nœuds de la triangulation ; ``None`` pour un plan ou si la surface ne les donne pas."""
    try:
        if BRepAdaptor_Surface(face).GetType() == GeomAbs_Plane:
            return None  # la moyenne des triangles est déjà exacte
        BRepLib_ToolTriangulatedShape.ComputeNormals_s(face, tri)
        if not tri.HasNormals():
            return None
        out: list[Vec | None] = []
        for i in range(1, tri.NbNodes() + 1):
            d = tri.Normal(i)
            if trsf is not None:
                d = d.Transformed(trsf)
            n = (d.X(), d.Y(), d.Z())
            out.append(n if all(math.isfinite(v) for v in n) else None)
        return out
    except Exception:
        return None


def _orient_mesh(shape: TopoDS_Shape, mesh: MeshData) -> None:
    """Contrôle d'orientation : le maillage d'un solide fermé doit englober un volume positif, sinon il est retourné.

    Les faces qui n'appartiennent à aucun solide (surfaces importées) n'ont pas de « dedans » : elles sont signalées dans
    ``loose_faces`` et leur cohérence est rétablie au rendu par ``vtkPolyDataNormals``.
    """
    volumes = [0.0] * mesh.face_count
    pos, idx = mesh.positions, mesh.indices
    for t, f in enumerate(mesh.tri_faces):
        a, b, c = (3 * i for i in idx[3 * t:3 * t + 3])
        ax, ay, az, bx, by, bz, cx, cy, cz = *pos[a:a + 3], *pos[b:b + 3], *pos[c:c + 3]
        volumes[f] += ax * (by * cz - bz * cy) + ay * (bz * cx - bx * cz) + az * (bx * cy - by * cx)
    fmap = indexed_map(shape, "face")
    owned: set[int] = set()
    flip: set[int] = set()
    for solid in unique_shapes(shape, "solid"):
        faces = {fmap.FindIndex(f) - 1 for f in iter_shapes(solid, "face")}
        if sum(volumes[f] for f in faces) < 0.0 and not faces & owned:
            flip |= faces
        owned |= faces
    mesh.loose_faces = {f for f in range(mesh.face_count) if f not in owned}
    if flip:
        mesh.flip_triangles([t for t, f in enumerate(mesh.tri_faces) if f in flip])


def discretize_edge(edge, linear: float = 0.1, angular: float = 0.5) -> list[Vec]:
    curve = BRepAdaptor_Curve(edge)
    if curve.GetType() == GeomAbs_Line:
        return [xyz(curve.Value(curve.FirstParameter())), xyz(curve.Value(curve.LastParameter()))]
    try:
        disc = GCPnts_TangentialDeflection(curve, float(angular), float(linear), 2)
        return [xyz(disc.Value(i)) for i in range(1, disc.NbPoints() + 1)]
    except Exception:
        f, l = curve.FirstParameter(), curve.LastParameter()
        return [xyz(curve.Value(f + (l - f) * i / 24)) for i in range(25)]


def line_intersections(shape: TopoDS_Shape, origin: Sequence[float], direction: Sequence[float]) -> list[float]:
    """Paramètres (mm le long de ``direction``) des intersections d'une droite avec les faces."""
    from OCP.BRepIntCurveSurface import BRepIntCurveSurface_Inter
    from OCP.gp import gp_Lin

    inter = BRepIntCurveSurface_Inter()
    inter.Init(shape, gp_Lin(pnt(origin), gdir(direction)), 1e-6)
    out = []
    while inter.More():
        out.append(inter.W())
        inter.Next()
    return sorted(out)


def min_distance(a: TopoDS_Shape, b: TopoDS_Shape) -> tuple[float, Vec, Vec]:
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape

    d = BRepExtrema_DistShapeShape(a, b)
    if not d.IsDone() or d.NbSolution() == 0:
        raise GeometryError("mesure de distance impossible")
    return d.Value(), xyz(d.PointOnShape1(1)), xyz(d.PointOnShape2(1))


def shape_type_name(shape: TopoDS_Shape) -> str:
    return str(shape.ShapeType()).split(".")[-1].replace("TopAbs_", "").lower()
