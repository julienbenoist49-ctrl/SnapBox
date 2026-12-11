"""Couche de compatibilité OCP (OpenCASCADE 7.x / 8.x).

OCCT 8 a renommé les conteneurs (``TopTools_IndexedMapOfShape`` -> ``IndexedMap_TopoDS_Shape...``)
et les fonctions de conversion (``TopoDS.Face_s`` -> ``TopoDS.Face``). Tout le code SnapBox passe
par ce module pour rester indépendant de la version d'OCP installée.
"""
from __future__ import annotations

from typing import Iterator

from OCP.TopAbs import (
    TopAbs_COMPOUND,
    TopAbs_EDGE,
    TopAbs_FACE,
    TopAbs_REVERSED,
    TopAbs_SHELL,
    TopAbs_SOLID,
    TopAbs_VERTEX,
    TopAbs_WIRE,
)
from OCP.TopExp import TopExp, TopExp_Explorer
from OCP.TopoDS import TopoDS, TopoDS_Shape

# ------------------------------------------------------------------ conversions TopoDS
def _caster(name: str):
    fn = getattr(TopoDS, name, None)
    if fn is None:
        fn = getattr(TopoDS, name + "_s")
    return fn


as_face = _caster("Face")
as_edge = _caster("Edge")
as_vertex = _caster("Vertex")
as_wire = _caster("Wire")
as_shell = _caster("Shell")
as_solid = _caster("Solid")
as_compound = _caster("Compound")

# ------------------------------------------------------------------ conteneurs
try:  # OCCT 7.x
    from OCP.TopTools import TopTools_IndexedMapOfShape as IndexedMapOfShape  # type: ignore
except ImportError:  # OCCT 8.x
    from OCP.collections import IndexedMap_TopoDS_Shape_TopTools_ShapeMapHasher as IndexedMapOfShape  # type: ignore

try:
    from OCP.TopTools import TopTools_ListOfShape as ListOfShape  # type: ignore
except ImportError:
    from OCP.collections import List_TopoDS_Shape as ListOfShape  # type: ignore

try:
    from OCP.TDF import TDF_LabelSequence as LabelSequence  # type: ignore
except ImportError:
    from OCP.collections import Sequence_TDF_Label as LabelSequence  # type: ignore


KIND = {
    "face": TopAbs_FACE,
    "edge": TopAbs_EDGE,
    "vertex": TopAbs_VERTEX,
    "wire": TopAbs_WIRE,
    "shell": TopAbs_SHELL,
    "solid": TopAbs_SOLID,
    "compound": TopAbs_COMPOUND,
}
_CAST = {
    TopAbs_FACE: as_face,
    TopAbs_EDGE: as_edge,
    TopAbs_VERTEX: as_vertex,
    TopAbs_WIRE: as_wire,
    TopAbs_SHELL: as_shell,
    TopAbs_SOLID: as_solid,
    TopAbs_COMPOUND: as_compound,
}


def iter_shapes(shape: TopoDS_Shape, kind) -> Iterator:
    """Parcourt les sous-formes (avec doublons possibles) d'un type donné."""
    kind = KIND.get(kind, kind)
    cast = _CAST[kind]
    exp = TopExp_Explorer(shape, kind)
    while exp.More():
        yield cast(exp.Current())
        exp.Next()


def indexed_map(shape: TopoDS_Shape, kind) -> IndexedMapOfShape:
    kind = KIND.get(kind, kind)
    m = IndexedMapOfShape()
    TopExp.MapShapes_s(shape, kind, m)
    return m


def unique_shapes(shape: TopoDS_Shape, kind) -> list:
    """Sous-formes uniques dans un ordre déterministe (indexation stable sur un B-Rep immuable)."""
    kind = KIND.get(kind, kind)
    cast = _CAST[kind]
    m = indexed_map(shape, kind)
    return [cast(m.FindKey(i)) for i in range(1, m.Extent() + 1)]


def is_reversed(shape: TopoDS_Shape) -> bool:
    return shape.Orientation() == TopAbs_REVERSED


def make_list(shapes) -> ListOfShape:
    lst = ListOfShape()
    for s in shapes:
        lst.Append(s)
    return lst
