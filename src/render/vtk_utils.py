"""Conversions rapides MeshData -> vtkPolyData (protocole tampon, sans numpy)."""
from __future__ import annotations

from array import array
from typing import Sequence

import vtkmodules.vtkRenderingOpenGL2  # noqa: F401  (fabriques OpenGL)
import vtkmodules.vtkInteractionStyle  # noqa: F401
import vtkmodules.vtkRenderingFreeType  # noqa: F401  (texte)
from vtkmodules.vtkCommonCore import (
    vtkFloatArray,
    vtkIdTypeArray,
    vtkIntArray,
    vtkPoints,
    vtkUnsignedCharArray,
)
from vtkmodules.vtkCommonDataModel import vtkCellArray, vtkPolyData
from vtkmodules.vtkCommonMath import vtkMatrix4x4

from ..core import transform as tf
from ..core.geometry import MeshData


def float_array(values: Sequence[float], ncomp: int, name: str | None = None) -> vtkFloatArray:
    arr = vtkFloatArray()
    arr.SetNumberOfComponents(ncomp)
    n = len(values) // ncomp
    arr.SetNumberOfTuples(n)
    if n:
        memoryview(arr).cast("B").cast("f")[:] = array("f", values)
    if name:
        arr.SetName(name)
    return arr


def id_array(values: Sequence[int]) -> vtkIdTypeArray:
    arr = vtkIdTypeArray()
    arr.SetNumberOfTuples(len(values))
    if values:
        mv = memoryview(arr).cast("B")
        fmt = memoryview(arr).format
        mv.cast(fmt)[:] = array("q" if memoryview(arr).itemsize == 8 else "l", values)
    return arr


def int_array(values: Sequence[int], name: str) -> vtkIntArray:
    arr = vtkIntArray()
    arr.SetNumberOfTuples(len(values))
    if values:
        mv = memoryview(arr)
        mv.cast("B").cast(mv.format)[:] = array(mv.format, values)
    arr.SetName(name)
    return arr


def rgba_array(colors: Sequence[tuple], name: str = "colors") -> vtkUnsignedCharArray:
    arr = vtkUnsignedCharArray()
    arr.SetNumberOfComponents(4)
    arr.SetNumberOfTuples(len(colors))
    if colors:
        data = bytearray()
        for c in colors:
            data += bytes((
                max(0, min(255, int(round(c[0] * 255)))),
                max(0, min(255, int(round(c[1] * 255)))),
                max(0, min(255, int(round(c[2] * 255)))),
                max(0, min(255, int(round((c[3] if len(c) > 3 else 1.0) * 255)))),
            ))
        memoryview(arr).cast("B")[:] = data
    arr.SetName(name)
    return arr


def cells(n_cells: int, per_cell: int, connectivity: Sequence[int]) -> vtkCellArray:
    ca = vtkCellArray()
    offsets = list(range(0, n_cells * per_cell + 1, per_cell))
    ca.SetData(id_array(offsets), id_array(list(connectivity)))
    return ca


def mesh_polydata(mesh: MeshData) -> vtkPolyData:
    """Surface triangulée : normales par sommet, identifiant de face B-Rep par triangle ('face_id')."""
    pd = vtkPolyData()
    pts = vtkPoints()
    pts.SetData(float_array(mesh.positions, 3))
    pd.SetPoints(pts)
    ntri = len(mesh.indices) // 3
    pd.SetPolys(cells(ntri, 3, mesh.indices))
    if mesh.normals:
        pd.GetPointData().SetNormals(float_array(mesh.normals, 3, "Normals"))
    pd.GetCellData().AddArray(int_array(mesh.tri_faces, "face_id"))
    return pd


def edges_polydata(mesh: MeshData) -> vtkPolyData:
    """Arêtes B-Rep discrétisées (polylignes), identifiant d'arête par cellule ('edge_id')."""
    coords: list[float] = []
    offsets = [0]
    conn: list[int] = []
    ids: list[int] = []
    k = 0
    for poly, eid in zip(mesh.edges, mesh.edge_ids or range(len(mesh.edges))):
        if len(poly) < 2:
            continue
        for p in poly:
            coords.extend(p)
            conn.append(k)
            k += 1
        offsets.append(len(conn))
        ids.append(eid)
    pd = vtkPolyData()
    pts = vtkPoints()
    pts.SetData(float_array(coords, 3))
    pd.SetPoints(pts)
    ca = vtkCellArray()
    ca.SetData(id_array(offsets), id_array(conn))
    pd.SetLines(ca)
    pd.GetCellData().AddArray(int_array(ids, "edge_id"))
    return pd


def face_color_array(mesh: MeshData, body: tuple, face_colors: dict[int, tuple]) -> vtkUnsignedCharArray:
    return rgba_array([face_colors.get(f, body) for f in mesh.tri_faces])


def lines_polydata(segments: Sequence[tuple[Sequence[float], Sequence[float]]]) -> vtkPolyData:
    coords: list[float] = []
    for a, b in segments:
        coords.extend(a)
        coords.extend(b)
    pd = vtkPolyData()
    pts = vtkPoints()
    pts.SetData(float_array(coords, 3))
    pd.SetPoints(pts)
    pd.SetLines(cells(len(segments), 2, list(range(2 * len(segments)))))
    return pd


def to_vtk_matrix(m: tf.Mat, out: vtkMatrix4x4 | None = None) -> vtkMatrix4x4:
    """Matrice SnapBox (16 réels, ligne par ligne) -> vtkMatrix4x4."""
    vm = out or vtkMatrix4x4()
    vm.DeepCopy(tuple(float(v) for v in m))
    return vm


def from_vtk_matrix(vm: vtkMatrix4x4) -> tf.Mat:
    return tuple(vm.GetElement(i, j) for i in range(4) for j in range(4))
