"""Outils B-Rep OpenCASCADE (OCP) : primitives, booléens sécurisés, propriétés, topologie, maillage."""
from __future__ import annotations

import math
import os
import tempfile
from dataclasses import dataclass, field
from typing import Callable, Iterable, Sequence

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
from OCP.BRepLib import BRepLib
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
from OCP.ShapeFix import ShapeFix_Shape
from OCP.TopLoc import TopLoc_Location
from OCP.TopoDS import TopoDS_Compound, TopoDS_Iterator, TopoDS_Shape
from OCP.gp import gp_Ax2, gp_Circ, gp_Dir, gp_Pnt, gp_Vec

from . import crashlog
from . import transform as tf
from .meshing import MeshData, discretize_edge, ensure_mesh, face_triangulation, tessellate  # noqa: F401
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


@dataclass
class CutResult:
    """Pièce usinée : faces du résultat -> faces d'origine, et ce qui n'a pas changé (repris par le maillage)."""

    shape: TopoDS_Shape
    face_map: dict[int, int]
    kept: dict[int, int]  # faces des corps intacts
    fresh: list[TopoDS_Shape]  # corps réellement recalculés
    replaced: list[TopoDS_Shape] = field(default_factory=list)  # les mêmes corps avant usinage


def _is_group(shape: TopoDS_Shape) -> bool:
    return shape_type_name(shape) == "compound"


def _bodies_of(shape: TopoDS_Shape) -> list[TopoDS_Shape]:
    """Corps indépendants d'un composant composé (solides, coques, faces isolées), positions comprises."""
    if not _is_group(shape):
        return [shape]
    out, it = [], TopoDS_Iterator(shape, True, True)
    while it.More():
        out += _bodies_of(it.Value())
        it.Next()
    return out


def _rebuilt(shape: TopoDS_Shape, replacements: list) -> TopoDS_Shape:
    """Même arborescence, chaque corps étant remplacé par le suivant de ``replacements`` (``None`` : inchangé)."""
    if not _is_group(shape):
        new = replacements.pop(0)
        return shape if new is None else new
    comp, builder = TopoDS_Compound(), BRep_Builder()
    builder.MakeCompound(comp)
    it = TopoDS_Iterator(shape, True, True)
    while it.More():
        builder.Add(comp, _rebuilt(it.Value(), replacements))
        it.Next()
    return comp


def shift_bodies(shape: TopoDS_Shape, moves: dict[int, Vec]) -> TopoDS_Shape | None:
    """Même composant, certains corps translatés. ``moves`` : face -> translation, corps entiers seulement. L'ordre des faces
    et des arêtes ne change pas ; ``None`` si un corps n'est désigné qu'en partie ou si deux corps deviennent confondus."""
    fmap = indexed_map(shape, "face")
    replacements = []
    for body in _bodies_of(shape):
        found = {moves.get(fmap.FindIndex(f) - 1) for f in iter_shapes(body, "face")}
        if len(found) > 1:
            return None
        move = found.pop() if found else None
        replacements.append(moved(body, tf.translation(*move)) if move is not None else None)
    result = _rebuilt(shape, replacements)
    same = all(count(result, kind) == count(shape, kind) for kind in ("face", "edge"))
    return result if same else None


def cut_bodies(base: TopoDS_Shape, tools: Sequence[TopoDS_Shape]) -> CutResult:
    """Découpe limitée aux corps que les outils rencontrent.

    Un coffret fournisseur compte des dizaines de solides ; un perçage n'en traverse qu'un ou deux. Les autres ne passent
    ni par le booléen, ni par la vérification, ni par le maillage : leurs faces sont reprises telles quelles.
    """
    tools = [t for t in tools if t is not None and not t.IsNull()]
    bodies = _bodies_of(base)
    boxes = [bounds(t, False) for t in tools]
    replacements, fresh, maps = [], [], []
    for body in bodies:
        b = bounds(body, False)
        near = [t for t, box_ in zip(tools, boxes) if bounds_overlap(b, box_, 1e-3)]
        if not near or count(body, "face") == 0:
            replacements.append(None)
            continue
        shape, fmap = cut_with_history(body, near)
        if fmap is None:
            fmap = geometric_face_map(body, shape)
        replacements.append(shape)
        maps.append((body, shape, fmap))
        if count(shape, "face"):
            fresh.append(shape)
    if not maps:
        n = count(base, "face")
        return CutResult(base, {i: i for i in range(n)}, {i: i for i in range(n)}, [])
    intact = [b for b, r in zip(bodies, replacements) if r is None]
    result = _rebuilt(base, replacements)
    bmap, rmap = indexed_map(base, "face"), indexed_map(result, "face")
    kept = {}
    for body in intact:
        for f in iter_shapes(body, "face"):
            r = rmap.FindIndex(f)
            if r > 0:
                kept[r - 1] = bmap.FindIndex(f) - 1
    face_map = dict(kept)
    for body, shape, fmap in maps:
        old, new = unique_shapes(body, "face"), unique_shapes(shape, "face")
        for r, b in fmap.items():
            face_map[rmap.FindIndex(new[r]) - 1] = bmap.FindIndex(old[b]) - 1
    return CutResult(result, face_map, kept, fresh, [body for body, _shape, _fmap in maps])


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


class _LazyInfos(Sequence):
    """Descriptions calculées à la première lecture de chacune : survoler une face n'en analyse pas 1 300 autres."""

    def __init__(self, count_: int, compute: Callable[[int], object]):
        self._items: list = [None] * count_
        self._compute = compute

    def __len__(self) -> int:
        return len(self._items)

    def known(self, i: int):
        """Description déjà calculée, sinon ``None``."""
        return self._items[i]

    def __getitem__(self, i):
        if isinstance(i, slice):
            return [self[k] for k in range(*i.indices(len(self)))]
        item = self._items[i]
        if item is None:
            i %= len(self._items)
            item = self._items[i] = self._compute(i)
        return item


class ShapeTopology:
    """Analyse topologique déterministe d'un solide (faces, arêtes, sommets indexés)."""

    def __init__(self, shape: TopoDS_Shape):
        self.shape = shape
        self.faces = unique_shapes(shape, "face")
        self._edge_map = indexed_map(shape, "edge")
        self.edges = unique_shapes(shape, "edge")
        self.vertices = [xyz(BRep_Tool.Pnt_s(v)) for v in unique_shapes(shape, "vertex")]
        self._face_infos = _LazyInfos(len(self.faces), lambda i: self._face_info(i, self.faces[i]))
        self._edge_infos = _LazyInfos(len(self.edges), lambda i: self._edge_info(i, self.edges[i]))

    # -- arêtes
    def edge_infos(self) -> Sequence[EdgeInfo]:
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
    def face_infos(self) -> Sequence[FaceInfo]:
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
        # le point d'origine du plan peut être loin de la face : marge pour l'écart d'angle admis (0,9999 ≈ 0,8°)
        reach = tol + 0.015 * max(1.0, tf.norm(origin), diagonal(bounds(self.shape, False))) if self.faces else tol
        for i, face in enumerate(self.faces):
            surf = BRepAdaptor_Surface(face)
            if surf.GetType() != GeomAbs_Plane:
                continue
            plane = surf.Plane()
            if abs(tf.dot(xyz(plane.Axis().Direction()), n)) < 0.9999:
                continue
            if self._face_infos.known(i) is None and abs(tf.dot(tf.sub(xyz(plane.Location()), origin), n)) > reach:
                continue  # plan parallèle mais éloigné : inutile de décrire la face
            f = self._face_infos[i]
            if tf.dot(f.normal, n) < 0.9999:
                continue
            if abs(tf.dot(tf.sub(f.center, origin), n)) > tol:
                continue
            if best is None or f.area > best.area:
                best = f
        return best


# ------------------------------------------------------------------ maillage (voir meshing.py)
def unmeshable_faces(shape: TopoDS_Shape) -> list[int]:
    """Faces qu'aucune reprise ne permet de mailler (surface ou contour absents du fichier)."""
    diag = max(bounds_size(bounds(shape, False))) or 1.0
    linear = max(0.1, diag / 400.0)
    ensure_mesh(shape, linear, 0.5)
    return [i for i, f in enumerate(unique_shapes(shape, "face")) if face_triangulation(f, linear, 0.5)[0] is None]


def diagonal(b: Bounds) -> float:
    return math.sqrt(sum(v * v for v in bounds_size(b)))


def orient_solids(shape: TopoDS_Shape) -> int:
    """Remet à l'endroit, sur place, les solides fermés dont la matière est à l'extérieur. Retourne leur nombre."""
    fixed = 0
    for solid in unique_shapes(shape, "solid"):
        props = GProp_GProps()
        BRepGProp.VolumeProperties_s(solid, props)
        if props.Mass() < 0.0 and BRepLib.OrientClosedSolid_s(solid):
            fixed += 1
    return fixed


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
