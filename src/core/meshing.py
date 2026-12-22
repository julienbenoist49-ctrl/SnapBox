"""Maillage d'affichage : triangulation du B-Rep en tampons compacts, mise à jour partielle après usinage, format binaire.

Le maillage d'un composant est calculé une seule fois, à la compilation, puis relu tel quel (``vertices.bin``,
``normals.bin``… dans le ``.scmp``). Tout est en ``array`` : ces tampons passent à VTK et au disque sans conversion.
"""
from __future__ import annotations

import io
import json
import math
import os
import struct
import sys
import uuid
import zipfile
from array import array
from dataclasses import dataclass, field, replace
from itertools import groupby
from pathlib import Path
from typing import Callable, Iterable, Sequence

from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Surface
from OCP.BRepLib import BRepLib_ToolTriangulatedShape
from OCP.BRepMesh import BRepMesh_IncrementalMesh
from OCP.GCPnts import GCPnts_TangentialDeflection
from OCP.GeomAbs import GeomAbs_Line, GeomAbs_Plane
from OCP.ShapeFix import ShapeFix_Face
from OCP.TopLoc import TopLoc_Location
from OCP.TopoDS import TopoDS_Shape

from . import crashlog
from . import transform as tf
from .occ import indexed_map, is_reversed, iter_shapes, unique_shapes

Vec = tf.Vec

#: réglage de finesse par défaut de la vue 3D ; c'est aussi celui des maillages enregistrés dans les ``.scmp``
DISPLAY_LINEAR = 0.1
DISPLAY_ANGULAR = 0.5
#: à incrémenter si le calcul du maillage change : les caches locaux sont alors refaits
MESH_FORMAT = 1


def adaptive_deflection(diagonal: float, linear: float = DISPLAY_LINEAR) -> float:
    """Flèche de maillage proportionnée à la pièce : ``max(0,08 mm ; 0,2 % de la diagonale)`` au réglage par défaut.

    Un boîtier de 70 cm n'a pas besoin de la finesse d'une vis ; le réglage « finesse » reste un facteur d'échelle.
    """
    k = linear / DISPLAY_LINEAR
    return max(0.08 * k, diagonal * 0.002 * k)


def _floats() -> array:
    return array("f")


def _ints() -> array:
    return array("i")


# ------------------------------------------------------------------ données
@dataclass
class MeshData:
    """Triangles et arêtes d'une pièce. Les triangles d'une même face se suivent ; les sommets ne sont pas partagés entre
    faces (arêtes vives nettes)."""

    positions: array = field(default_factory=_floats)
    normals: array = field(default_factory=_floats)
    indices: array = field(default_factory=_ints)
    tri_faces: array = field(default_factory=_ints)  # face B-Rep de chaque triangle
    edge_points: array = field(default_factory=_floats)
    edge_offsets: array = field(default_factory=lambda: array("i", [0]))  # premier point de chaque arête, puis le total
    edge_ids: array = field(default_factory=_ints)
    edge_faces: array = field(default_factory=_ints)  # deux faces adjacentes par arête (-1 : aucune)
    face_count: int = 0
    missing_faces: list[int] = field(default_factory=list)  # faces sans triangulation possible
    loose_faces: set[int] = field(default_factory=set)  # faces hors de tout solide (surfaces importées)
    _runs: list | None = field(default=None, repr=False, compare=False)

    @property
    def n_points(self) -> int:
        return len(self.positions) // 3

    @property
    def n_triangles(self) -> int:
        return len(self.indices) // 3

    @property
    def n_edges(self) -> int:
        return len(self.edge_ids)

    @property
    def edges(self) -> list[list[Vec]]:
        """Arêtes sous forme de listes de points."""
        p, o = self.edge_points, self.edge_offsets
        return [[(p[3 * i], p[3 * i + 1], p[3 * i + 2]) for i in range(o[k], o[k + 1])] for k in range(self.n_edges)]

    def face_runs(self) -> list[tuple[int, int, int]]:
        """``(face, premier triangle, nombre)`` : les 45 000 triangles d'un boîtier se parcourent en 1 300 tranches."""
        if self._runs is None:
            runs, start = [], 0
            for f, group in groupby(self.tri_faces):
                n = sum(1 for _ in group)
                runs.append((f, start, n))
                start += n
            self._runs = runs
        return self._runs

    def bounds(self) -> tuple[float, float, float, float, float, float]:
        if not self.positions:
            return (0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
        xs, ys, zs = self.positions[0::3], self.positions[1::3], self.positions[2::3]
        return (min(xs), min(ys), min(zs), max(xs), max(ys), max(zs))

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

    def add_edge(self, index: int, points: Sequence[Sequence[float]], faces: tuple[int, int] = (-1, -1)) -> None:
        for p in points:
            self.edge_points.extend(p)
        self.edge_offsets.append(len(self.edge_points) // 3)
        self.edge_ids.append(index)
        self.edge_faces.extend(faces)

    def _copy_edges(self, src: "MeshData", keep: Callable[[int], int | None], face_of: Callable[[int], int]) -> None:
        """Ajoute les arêtes de ``src`` que ``keep`` renumérote (``None`` : écartée)."""
        o, p = src.edge_offsets, src.edge_points
        for k in range(src.n_edges):
            index = keep(k)
            if index is None:
                continue
            self.edge_points.extend(p[3 * o[k]:3 * o[k + 1]])
            self.edge_offsets.append(len(self.edge_points) // 3)
            self.edge_ids.append(index)
            self.edge_faces.extend((face_of(src.edge_faces[2 * k]), face_of(src.edge_faces[2 * k + 1])))

    def shifted(self, moves: dict[int, Vec]) -> "MeshData":
        """Copie dont certaines faces (avec leurs arêtes) sont translatées : aucune retriangulation."""
        positions, edge_points = array(self.positions.typecode, self.positions), array("f", self.edge_points)
        for f, start, n in self.face_runs():
            v = moves.get(f)
            if v is None:
                continue
            for i in set(self.indices[3 * start:3 * (start + n)]):  # sommets propres à la face
                for k in range(3):
                    positions[3 * i + k] += v[k]
        o = self.edge_offsets
        for e in range(self.n_edges):
            v = next((moves[f] for f in self.edge_faces[2 * e:2 * e + 2] if f in moves), None)
            if v is None:
                continue
            for i in range(o[e], o[e + 1]):
                for k in range(3):
                    edge_points[3 * i + k] += v[k]
        return replace(self, positions=positions, edge_points=edge_points, _runs=self._runs)

    def without_faces(self, hidden: Iterable[int]) -> "MeshData":
        """Vue partielle sans les faces ``hidden`` ni les arêtes qui n'appartiennent qu'à elles ; sommets partagés."""
        hidden = set(hidden)
        out = MeshData(self.positions, self.normals, face_count=self.face_count, missing_faces=self.missing_faces,
                       loose_faces=self.loose_faces)
        for f, start, n in self.face_runs():
            if f not in hidden:
                out.indices.extend(self.indices[3 * start:3 * (start + n)])
                out.tri_faces.extend(self.tri_faces[start:start + n])
        ef = self.edge_faces

        def keep(k: int) -> int | None:
            owners = [f for f in (ef[2 * k], ef[2 * k + 1]) if f >= 0]
            return self.edge_ids[k] if not owners or any(f not in hidden for f in owners) else None

        out._copy_edges(self, keep, lambda f: f)
        return out


# ------------------------------------------------------------------ triangulation
def ensure_mesh(shape: TopoDS_Shape, linear: float = 0.1, angular: float = 0.5) -> None:
    BRepMesh_IncrementalMesh(shape, float(linear), False, float(angular), True)


def face_triangulation(face, linear: float, angular: float):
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


def tessellate(shape: TopoDS_Shape, linear: float = 0.1, angular: float = 0.5, with_edges: bool = True) -> MeshData:
    """Triangulation B-Rep -> tampons à plat (sommets non partagés entre faces = arêtes vives).

    Les normales viennent de la surface exacte, pas d'une moyenne des triangles : les faces d'un même cylindre ou d'un
    congé se raccordent sans trait. Les triangles sont ensuite contrôlés solide par solide (voir :func:`_orient_mesh`).
    """
    ensure_mesh(shape, linear, angular)
    mesh = MeshData(positions=array("d"))
    faces = unique_shapes(shape, "face")
    mesh.face_count = len(faces)
    volumes = [0.0] * len(faces)
    pos, nor, idx, tri_faces = mesh.positions, mesh.normals, mesh.indices, mesh.tri_faces
    for fi, face in enumerate(faces):
        tri, loc = face_triangulation(face, linear, angular)
        if tri is None:
            mesh.missing_faces.append(fi)
            continue
        trsf = None if loc.IsIdentity() else loc.Transformation()
        base = len(pos) // 3
        n_nodes = tri.NbNodes()
        node = tri.Node
        if trsf is None:
            nodes = [node(i) for i in range(1, n_nodes + 1)]
        else:
            nodes = [node(i).Transformed(trsf) for i in range(1, n_nodes + 1)]
        pts = [(p.X(), p.Y(), p.Z()) for p in nodes]
        # une position en miroir inverse le sens des triangles, comme une face retournée
        rev = is_reversed(face) != (trsf is not None and trsf.IsNegative())
        triangle, tris, cross, vol = tri.Triangle, [], [], 0.0
        for t in range(1, tri.NbTriangles() + 1):
            a, b, c = triangle(t).Get()
            if rev:
                b, c = c, b
            a, b, c = a - 1, b - 1, c - 1
            tris.append((a, b, c))
            ax, ay, az = pts[a]
            bx, by, bz = pts[b]
            cx, cy, cz = pts[c]
            ux, uy, uz, vx, vy, vz = bx - ax, by - ay, bz - az, cx - ax, cy - ay, cz - az
            n = (uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx)
            cross.append(n)
            vol += ax * n[0] + ay * n[1] + az * n[2]
            idx.extend((base + a, base + b, base + c))
        volumes[fi] = vol
        tri_faces.extend(array("i", [fi]) * len(tris))
        for p in pts:
            pos.extend(p)
        nor.extend(_node_normals(face, tri, trsf, n_nodes, tris, cross))
    _orient_mesh(shape, mesh, volumes)
    orient_loose_faces(mesh)
    if with_edges:
        owners = edge_owners(shape, faces)
        for ei, edge in enumerate(unique_shapes(shape, "edge")):
            if BRep_Tool.Degenerated_s(edge):
                continue
            pts = discretize_edge(edge, linear, angular)
            if len(pts) >= 2:
                mesh.add_edge(ei, pts, owners.get(ei, (-1, -1)))
    return mesh


def edge_owners(shape: TopoDS_Shape, faces: Sequence | None = None) -> dict[int, tuple[int, int]]:
    """Arête -> ses deux premières faces adjacentes (index B-Rep)."""
    emap = indexed_map(shape, "edge")
    out: dict[int, tuple[int, int]] = {}
    for fi, face in enumerate(faces if faces is not None else unique_shapes(shape, "face")):
        for e in iter_shapes(face, "edge"):
            k = emap.FindIndex(e) - 1
            known = out.get(k)
            if known is None:
                out[k] = (fi, -1)
            elif known[1] < 0 and known[0] != fi:
                out[k] = (known[0], fi)
    return out


def _node_normals(face, tri, trsf, n_nodes: int, tris: list, cross: list) -> array:
    """Normale de chaque sommet : constante sur un plan, exacte sur une surface courbe, moyenne des triangles sinon."""
    exact = None
    if BRepAdaptor_Surface(face).GetType() == GeomAbs_Plane:
        n = tf.normalize((sum(c[0] for c in cross), sum(c[1] for c in cross), sum(c[2] for c in cross)))
        return array("f", n) * n_nodes
    try:
        BRepLib_ToolTriangulatedShape.ComputeNormals_s(face, tri)
        if tri.HasNormals():
            normal = tri.Normal
            dirs = [normal(i) for i in range(1, n_nodes + 1)]
            if trsf is not None:
                dirs = [d.Transformed(trsf) for d in dirs]
            exact = [(d.X(), d.Y(), d.Z()) for d in dirs]
    except Exception:
        exact = None
    acc = [[0.0, 0.0, 0.0] for _ in range(n_nodes)]
    for t, (nx, ny, nz) in zip(tris, cross):
        for k in t:
            a = acc[k]
            a[0] += nx
            a[1] += ny
            a[2] += nz
    out = array("f")
    for k, n in enumerate(acc):
        e = exact[k] if exact is not None else None
        if e is None or not (math.isfinite(e[0]) and math.isfinite(e[1]) and math.isfinite(e[2])):
            out.extend(tf.normalize(n))
        elif e[0] * n[0] + e[1] * n[1] + e[2] * n[2] >= 0.0:  # même côté que les triangles, quelle que soit la face
            out.extend(e)
        else:
            out.extend((-e[0], -e[1], -e[2]))
    return out


def _orient_mesh(shape: TopoDS_Shape, mesh: MeshData, volumes: list[float]) -> None:
    """Contrôle d'orientation : le maillage d'un solide fermé doit englober un volume positif, sinon il est retourné.

    Les faces qui n'appartiennent à aucun solide (surfaces importées) n'ont pas de « dedans » : elles sont signalées dans
    ``loose_faces`` et leur cohérence est rétablie par :func:`orient_loose_faces`.
    """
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


def orient_loose_faces(mesh: MeshData) -> int:
    """Rend cohérentes les normales des surfaces importées sans solide (``vtkPolyDataNormals``, sans affichage). Nombre de
    triangles retournés. Un solide fermé a déjà été contrôlé par son volume : il n'est pas concerné."""
    loose = [t for t, f in enumerate(mesh.tri_faces) if f in mesh.loose_faces] if mesh.loose_faces else []
    if not loose:
        return 0
    from vtkmodules.vtkCommonCore import vtkIntArray, vtkPoints
    from vtkmodules.vtkCommonDataModel import vtkCellArray, vtkPolyData
    from vtkmodules.vtkFiltersCore import vtkCleanPolyData, vtkPolyDataNormals

    pd, pts, polys, ids = vtkPolyData(), vtkPoints(), vtkCellArray(), vtkIntArray()
    pts.SetNumberOfPoints(mesh.n_points)
    p = mesh.positions
    for i in range(mesh.n_points):
        pts.SetPoint(i, p[3 * i], p[3 * i + 1], p[3 * i + 2])
    ids.SetName("triangle")
    for t in loose:
        polys.InsertNextCell(3, mesh.indices[3 * t:3 * t + 3].tolist())
        ids.InsertNextValue(t)
    pd.SetPoints(pts)
    pd.SetPolys(polys)
    pd.GetCellData().AddArray(ids)
    merge = vtkCleanPolyData()  # les faces B-Rep ne partagent pas leurs sommets : il faut les souder pour les comparer
    merge.SetInputData(pd)
    merge.ConvertPolysToLinesOff()
    merge.PointMergingOn()
    normals = vtkPolyDataNormals()
    normals.SetInputConnection(merge.GetOutputPort())
    normals.ConsistencyOn()
    normals.AutoOrientNormalsOn()
    normals.SplittingOff()
    normals.NonManifoldTraversalOff()
    normals.ComputePointNormalsOff()
    normals.ComputeCellNormalsOn()
    normals.Update()
    out = normals.GetOutput()
    cell_normals, order = out.GetCellData().GetNormals(), out.GetCellData().GetArray("triangle")
    flipped = []
    for c in range(out.GetNumberOfPolys()):
        t = int(order.GetValue(c))
        a, b, d = (p[3 * i:3 * i + 3] for i in mesh.indices[3 * t:3 * t + 3])
        if tf.dot(tf.cross(tf.sub(b, a), tf.sub(d, a)), cell_normals.GetTuple3(c)) < 0.0:
            flipped.append(t)
    mesh.flip_triangles(flipped)
    return len(flipped)


def discretize_edge(edge, linear: float = 0.1, angular: float = 0.5) -> list[Vec]:
    curve = BRepAdaptor_Curve(edge)

    def at(u: float) -> Vec:
        p = curve.Value(u)
        return (p.X(), p.Y(), p.Z())

    f, l = curve.FirstParameter(), curve.LastParameter()
    if curve.GetType() == GeomAbs_Line:
        return [at(f), at(l)]
    try:
        disc = GCPnts_TangentialDeflection(curve, float(angular), float(linear), 2)
        pts = [disc.Value(i) for i in range(1, disc.NbPoints() + 1)]
        return [(p.X(), p.Y(), p.Z()) for p in pts]
    except Exception:
        return [at(f + (l - f) * i / 24) for i in range(25)]


# ------------------------------------------------------------------ mise à jour après usinage
def patch_mesh(shape: TopoDS_Shape, base_shape: TopoDS_Shape, base: MeshData, kept: dict[int, int], fresh: Sequence[TopoDS_Shape],
               linear: float, angular: float) -> MeshData:
    """Maillage d'une pièce usinée : seuls les solides touchés (``fresh``) sont triangulés, le reste est repris.

    ``kept`` : faces du résultat -> faces de ``base`` inchangées. Percer un boîtier de 1 300 faces ne refait que le capot.
    """
    out = MeshData(array(base.positions.typecode, base.positions), array("f", base.normals), face_count=0)
    fmap, emap = indexed_map(shape, "face"), indexed_map(shape, "edge")
    out.face_count = fmap.Extent()
    to_result = {b: r for r, b in kept.items()}
    for f, start, n in base.face_runs():
        r = to_result.get(f)
        if r is not None:
            out.indices.extend(base.indices[3 * start:3 * (start + n)])
            out.tri_faces.extend(array("i", [r]) * n)
    base_edges = unique_shapes(base_shape, "edge")
    done: set[int] = set()

    def keep(k: int) -> int | None:
        faces = [f for f in (base.edge_faces[2 * k], base.edge_faces[2 * k + 1]) if f >= 0]
        if faces and not any(f in to_result for f in faces):
            return None
        j = emap.FindIndex(base_edges[base.edge_ids[k]]) - 1
        if j < 0 or j in done:
            return None
        done.add(j)
        return j

    out._copy_edges(base, keep, lambda f: to_result.get(f, -1))
    out.missing_faces = [to_result[f] for f in base.missing_faces if f in to_result]
    out.loose_faces = {to_result[f] for f in base.loose_faces if f in to_result}
    for piece in fresh:
        m = tessellate(piece, linear, angular)
        faces = [fmap.FindIndex(f) - 1 for f in unique_shapes(piece, "face")]
        edges = [emap.FindIndex(e) - 1 for e in unique_shapes(piece, "edge")]
        offset = len(out.positions) // 3
        out.positions.extend(array(out.positions.typecode, m.positions))
        out.normals.extend(m.normals)
        out.indices.extend([i + offset for i in m.indices])
        for f, _start, n in m.face_runs():
            out.tri_faces.extend(array("i", [faces[f]]) * n)

        def renumber(k: int, m=m, edges=edges) -> int | None:
            j = edges[m.edge_ids[k]]
            if j < 0 or j in done:
                return None
            done.add(j)
            return j

        out._copy_edges(m, renumber, lambda f, faces=faces: faces[f] if f >= 0 else -1)
        out.missing_faces += [faces[f] for f in m.missing_faces]
        out.loose_faces |= {faces[f] for f in m.loose_faces}
    return out


# ------------------------------------------------------------------ niveaux de détail
def simplified(mesh: MeshData, divisions: int) -> MeshData:
    """Version allégée : sommets regroupés dans une grille de ``divisions`` mailles sur la plus grande dimension.

    Une pièce qui occupe 60 pixels n'a pas besoin de 45 000 triangles. Les faces d'origine (donc les couleurs) sont
    conservées ; sans normales par sommet, l'ombrage suit l'inclinaison des triangles restants.
    """
    from vtkmodules.vtkCommonCore import vtkFloatArray, vtkIntArray, vtkPoints
    from vtkmodules.vtkCommonDataModel import vtkCellArray, vtkPolyData
    from vtkmodules.vtkFiltersCore import vtkQuadricClustering

    pd, pts, coords, polys, conn, ids = vtkPolyData(), vtkPoints(), vtkFloatArray(), vtkCellArray(), vtkIntArray(), vtkIntArray()
    coords.SetNumberOfComponents(3)
    coords.SetNumberOfTuples(mesh.n_points)
    conn.SetNumberOfTuples(3 * mesh.n_triangles)
    ids.SetNumberOfTuples(mesh.n_triangles)
    ids.SetName("face_id")
    if not mesh.n_triangles:
        return MeshData(face_count=mesh.face_count)
    memoryview(coords).cast("B")[:] = memoryview(_raw(mesh.positions, "f"))
    memoryview(conn).cast("B")[:] = memoryview(_raw(mesh.indices, "i"))
    memoryview(ids).cast("B")[:] = memoryview(_raw(mesh.tri_faces, "i"))
    pts.SetData(coords)
    polys.SetData(3, conn)
    pd.SetPoints(pts)
    pd.SetPolys(polys)
    pd.GetCellData().AddArray(ids)
    b = pd.GetBounds()
    size = [b[1] - b[0], b[3] - b[2], b[5] - b[4]]
    step = max(*size, 1e-6) / divisions
    q = vtkQuadricClustering()
    q.SetInputData(pd)
    q.AutoAdjustNumberOfDivisionsOff()
    q.SetNumberOfDivisions(*(max(1, int(math.ceil(s / step))) for s in size))
    q.CopyCellDataOn()
    q.Update()
    res = q.GetOutput()
    out = MeshData(face_count=mesh.face_count)
    if not res.GetNumberOfPolys():
        return out
    out.positions = _floats()
    out.positions.frombytes(bytes(memoryview(res.GetPoints().GetData()).cast("B")))
    cells = res.GetPolys().GetConnectivityArray()
    raw = memoryview(cells)
    out.indices = array("i", raw.cast("B").cast(raw.format))
    out.tri_faces.frombytes(bytes(memoryview(res.GetCellData().GetArray("face_id")).cast("B")))
    cell2, p, o = step * step, mesh.edge_points, mesh.edge_offsets
    for k in range(mesh.n_edges):  # arêtes plus courtes qu'une maille : invisibles ; les autres perdent leurs points serrés
        first, last = o[k], o[k + 1] - 1
        a = p[3 * first:3 * first + 3]
        chosen, far = [a], False
        for i in range(first + 1, last + 1):
            c = p[3 * i:3 * i + 3]
            d = chosen[-1]
            gap = (c[0] - d[0]) ** 2 + (c[1] - d[1]) ** 2 + (c[2] - d[2]) ** 2
            if gap >= cell2 or (i == last and far):
                chosen.append(c)
            far = far or gap >= cell2
        if far:
            out.add_edge(mesh.edge_ids[k], chosen, (mesh.edge_faces[2 * k], mesh.edge_faces[2 * k + 1]))
    return out


# ------------------------------------------------------------------ couleurs par triangle
def rgba_bytes(color: Sequence[float]) -> bytes:
    c = (*color[:3], color[3] if len(color) > 3 else 1.0)
    return bytes(max(0, min(255, int(round(v * 255)))) for v in c)


def cell_colors(mesh: MeshData, body: Sequence[float], face_colors: dict[int, Sequence[float]]) -> bytes:
    """RVBA 8 bits par triangle, tranche de face par tranche de face."""
    cache: dict[tuple, bytes] = {}
    out = bytearray()
    for f, _start, n in mesh.face_runs():
        c = tuple(face_colors.get(f, body))
        b = cache.get(c)
        if b is None:
            b = cache[c] = rgba_bytes(c)
        out += b * n
    return bytes(out)


# ------------------------------------------------------------------ format binaire
META = "mesh.json"
VERTICES, NORMALS, INDICES = "vertices.bin", "normals.bin", "indices.bin"
CELL_COLORS, FACE_IDS, EDGES = "cell_colors.bin", "face_ids.bin", "edges.bin"
_EDGE_HEADER = struct.Struct("<4sii")


def _raw(values: array, code: str) -> bytes:
    a = values if values.typecode == code else array(code, values)
    if sys.byteorder != "little":  # pragma: no cover - toutes les cibles sont petit-boutistes
        a = array(code, a)
        a.byteswap()
    return a.tobytes()


def _array(code: str, data: bytes) -> array:
    a = array(code)
    a.frombytes(data)
    if sys.byteorder != "little":  # pragma: no cover
        a.byteswap()
    return a


def pack_mesh(mesh: MeshData, linear: float, angular: float, colors: bytes | None = None) -> dict[str, bytes]:
    """Membres d'archive d'un maillage : réels 32 bits et entiers 32 bits petit-boutistes, lisibles d'un bloc."""
    meta = {"schema_version": 1, "format": MESH_FORMAT, "linear": linear, "angular": angular, "faces": mesh.face_count,
            "points": mesh.n_points, "triangles": mesh.n_triangles, "edges": mesh.n_edges,
            "missing_faces": list(mesh.missing_faces), "loose_faces": sorted(mesh.loose_faces)}
    members = {
        META: json.dumps(meta).encode("utf-8"),
        VERTICES: _raw(mesh.positions, "f"),
        NORMALS: _raw(mesh.normals, "f"),
        INDICES: _raw(mesh.indices, "i"),
        FACE_IDS: _raw(mesh.tri_faces, "i"),
        EDGES: _EDGE_HEADER.pack(b"SBE1", mesh.n_edges, len(mesh.edge_points) // 3) + _raw(mesh.edge_ids, "i")
        + _raw(mesh.edge_faces, "i") + _raw(mesh.edge_offsets, "i") + _raw(mesh.edge_points, "f"),
    }
    if colors is not None:
        members[CELL_COLORS] = colors
    return members


def unpack_mesh(read: Callable[[str], bytes]) -> tuple[MeshData, dict] | None:
    """Maillage relu par ``read(nom)`` et sa description ; ``None`` s'il est absent, d'un autre format ou incohérent."""
    try:
        meta = json.loads(read(META).decode("utf-8"))
        if meta.get("format") != MESH_FORMAT:
            return None
        raw = read(EDGES)
        magic, n_edges, n_points = _EDGE_HEADER.unpack_from(raw)
        at, parts = _EDGE_HEADER.size, []
        for code, n in (("i", n_edges), ("i", 2 * n_edges), ("i", n_edges + 1), ("f", 3 * n_points)):
            parts.append(_array(code, raw[at:at + 4 * n]))
            at += 4 * n
        mesh = MeshData(_array("f", read(VERTICES)), _array("f", read(NORMALS)), _array("i", read(INDICES)),
                        _array("i", read(FACE_IDS)), parts[3], parts[2], parts[0], parts[1], int(meta["faces"]),
                        list(meta["missing_faces"]), set(meta["loose_faces"]))
        n = mesh.n_points
        ok = magic == b"SBE1" and n == meta["points"] and mesh.n_triangles == meta["triangles"] == len(mesh.tri_faces) \
            and len(mesh.normals) == 3 * n and len(mesh.edge_points) == 3 * n_points \
            and (not mesh.indices or (min(mesh.indices) >= 0 and max(mesh.indices) < n)) \
            and (not mesh.tri_faces or max(mesh.tri_faces) < mesh.face_count)
        return (mesh, meta) if ok else None
    except (KeyError, ValueError, TypeError, struct.error, zipfile.BadZipFile):
        return None


class MeshStore:
    """Maillages déjà calculés, gardés sur le disque local : fichiers STEP importés et composants d'anciennes versions,
    dont le ``.scmp`` ne contient pas encore de maillage. Ce dossier peut être effacé à tout moment."""

    def __init__(self, directory: Path, limit: int = 400 * 1024 * 1024):
        self.directory = Path(directory)
        self.limit = limit

    def _path(self, key: str) -> Path:
        import hashlib

        return self.directory / f"{hashlib.sha1(key.encode('utf-8')).hexdigest()[:24]}.mesh"

    def load(self, key: str) -> MeshData | None:
        path = self._path(key)
        try:
            with zipfile.ZipFile(path) as zf:
                found = unpack_mesh(zf.read)
            if found is not None:
                os.utime(path)
                return found[0]
        except (OSError, zipfile.BadZipFile):
            pass
        return None

    def save(self, key: str, mesh: MeshData, linear: float, angular: float) -> None:
        """Jamais bloquant : un disque plein ou en lecture seule prive seulement du cache."""
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as zf:
                for name, data in pack_mesh(mesh, linear, angular).items():
                    zf.writestr(name, data)
            path = self._path(key)
            tmp = path.with_suffix(f".{uuid.uuid4().hex[:6]}.tmp")
            tmp.write_bytes(buf.getvalue())
            os.replace(tmp, path)
            self._prune()
        except OSError:
            pass

    def _prune(self) -> None:
        files = sorted(((p.stat().st_mtime, p.stat().st_size, p) for p in self.directory.glob("*.mesh")), reverse=True)
        total = 0
        for _time, size, p in files:
            total += size
            if total > self.limit:
                p.unlink(missing_ok=True)
