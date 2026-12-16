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
from ..core.meshing import MeshData, cell_colors, orient_loose_faces, rgba_bytes  # noqa: F401


def _fill(arr, values, code: str) -> None:
    """Copie d'un seul bloc : un ``array`` du bon type passe tel quel, toute autre suite est convertie."""
    data = values if isinstance(values, array) and values.typecode == code else array(code, values)
    if len(data):
        memoryview(arr).cast("B")[:] = memoryview(data).cast("B")


def float_array(values: Sequence[float], ncomp: int, name: str | None = None) -> vtkFloatArray:
    arr = vtkFloatArray()
    arr.SetNumberOfComponents(ncomp)
    arr.SetNumberOfTuples(len(values) // ncomp)
    _fill(arr, values, "f")
    if name:
        arr.SetName(name)
    return arr


def id_array(values: Sequence[int]) -> vtkIdTypeArray:
    arr = vtkIdTypeArray()
    arr.SetNumberOfTuples(len(values))
    if len(values):
        _fill(arr, values, "q" if memoryview(arr).itemsize == 8 else "l")
    return arr


def int_array(values: Sequence[int], name: str = "") -> vtkIntArray:
    arr = vtkIntArray()
    arr.SetNumberOfTuples(len(values))
    _fill(arr, values, "i")
    if name:
        arr.SetName(name)
    return arr


def color_array(data: bytes, name: str = "colors") -> vtkUnsignedCharArray:
    """Tableau RVBA 8 bits (un quadruplet par triangle) depuis des octets déjà ordonnés."""
    arr = vtkUnsignedCharArray()
    arr.SetNumberOfComponents(4)
    arr.SetNumberOfTuples(len(data) // 4)
    if data:
        memoryview(arr).cast("B")[:] = data
    arr.SetName(name)
    return arr


def rgba_array(colors: Sequence[tuple], name: str = "colors") -> vtkUnsignedCharArray:
    return color_array(b"".join(rgba_bytes(c) for c in colors), name)


def cells(n_cells: int, per_cell: int, connectivity: Sequence[int]) -> vtkCellArray:
    ca = vtkCellArray()
    ca.SetData(int_array(array("i", range(0, n_cells * per_cell + 1, per_cell))), int_array(connectivity))
    return ca


def mesh_polydata(mesh: MeshData) -> vtkPolyData:
    """Surface triangulée : normales par sommet, identifiant de face B-Rep par triangle ('face_id')."""
    pd = vtkPolyData()
    pts = vtkPoints()
    pts.SetData(float_array(mesh.positions, 3))
    pd.SetPoints(pts)
    pd.SetPolys(cells(mesh.n_triangles, 3, mesh.indices))
    if len(mesh.normals):
        pd.GetPointData().SetNormals(float_array(mesh.normals, 3, "Normals"))
    pd.GetCellData().AddArray(int_array(mesh.tri_faces, "face_id"))
    return pd


def edges_polydata(mesh: MeshData) -> vtkPolyData:
    """Toutes les arêtes d'une pièce en un seul objet (polylignes), identifiant d'arête par cellule ('edge_id')."""
    pd = vtkPolyData()
    pts = vtkPoints()
    pts.SetData(float_array(mesh.edge_points, 3))
    pd.SetPoints(pts)
    ca = vtkCellArray()
    ca.SetData(int_array(mesh.edge_offsets), int_array(array("i", range(len(mesh.edge_points) // 3))))
    pd.SetLines(ca)
    pd.GetCellData().AddArray(int_array(mesh.edge_ids, "edge_id"))
    return pd


def face_color_array(mesh: MeshData, body: tuple, face_colors: dict[int, tuple]) -> vtkUnsignedCharArray:
    return color_array(cell_colors(mesh, body, face_colors))


def lines_polydata(segments: Sequence[tuple[Sequence[float], Sequence[float]]]) -> vtkPolyData:
    coords: list[float] = []
    for a, b in segments:
        coords.extend(a)
        coords.extend(b)
    pd = vtkPolyData()
    pts = vtkPoints()
    pts.SetData(float_array(coords, 3))
    pd.SetPoints(pts)
    pd.SetLines(cells(len(segments), 2, array("i", range(2 * len(segments)))))
    return pd


def quads_polydata(quads: Sequence[Sequence[Sequence[float]]]) -> vtkPolyData:
    """Quadrilatères plans (4 sommets chacun) : zones de contact, surfaces translucides de surimpression."""
    coords: list[float] = []
    for q in quads:
        for p in q:
            coords.extend(p)
    pd = vtkPolyData()
    pts = vtkPoints()
    pts.SetData(float_array(coords, 3))
    pd.SetPoints(pts)
    pd.SetPolys(cells(len(quads), 4, array("i", range(4 * len(quads)))))
    return pd


def to_vtk_matrix(m: tf.Mat, out: vtkMatrix4x4 | None = None) -> vtkMatrix4x4:
    """Matrice SnapBox (16 réels, ligne par ligne) -> vtkMatrix4x4."""
    vm = out or vtkMatrix4x4()
    vm.DeepCopy(tuple(float(v) for v in m))
    return vm


def from_vtk_matrix(vm: vtkMatrix4x4) -> tf.Mat:
    return tuple(vm.GetElement(i, j) for i in range(4) for j in range(4))


def text_hit(actor, renderer, x: float, y: float, margin: float = 3.0) -> bool:
    """Vrai si le point écran est sur le texte. ``GetBoundingBox`` donne un rectangle relatif à la position de l'acteur."""
    if not actor.GetVisibility():
        return False
    bb = [0.0, 0.0, 0.0, 0.0]
    actor.GetBoundingBox(renderer, bb)
    px, py = actor.GetPosition()
    return bb[0] - margin <= x - px <= bb[1] + margin and bb[2] - margin <= y - py <= bb[3] + margin
