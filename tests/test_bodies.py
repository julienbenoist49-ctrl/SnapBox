"""STEP composés : arborescence, noms, couleurs, positions, sens des faces, suppression et visibilité des sous-corps."""
import pytest
from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt, gp_Trsf
from OCP.TopLoc import TopLoc_Location
from step_factory import BLUE, RED, write_nested_step

from src.core import bodies as bd
from src.core import commands as C
from src.core import geometry as geo
from src.core import transform as tf
from src.core.component import ComponentDefinition
from src.core.document import Document
from src.core.library import Library
from src.core.step_io import import_cad


@pytest.fixture(scope="module")
def nested_step(tmp_path_factory):
    return write_nested_step(tmp_path_factory.mktemp("step") / "coffret.step")


def test_tree_names_colors_and_nested_locations(nested_step):
    res = import_cad(nested_step)
    leaves = bd.leaves(res.bodies)
    assert len(leaves) == 3 and bd.is_composed(res.bodies)
    names = {b.name for b in res.bodies}
    assert {"Coffret", "Carte", "Capot"} <= names and any(n.startswith("Broche") for n in names)
    board = next(b for b in res.bodies if b.name == "Carte")
    assert len(bd.leaves(res.bodies, board.id)) == 2, "les broches sont sous la carte"
    # les positions des deux niveaux se composent
    boxes = sorted(tuple(round(v, 2) for v in geo.bounds(bd.shape_of(res.shape, res.bodies, [b.id]), False)) for b in bd.leaves(res.bodies, board.id))
    assert boxes == [(3.5, 8.5, 20.0, 6.5, 11.5, 28.0), (13.5, 8.5, 20.0, 16.5, 11.5, 28.0)]
    for b in leaves:
        expected = RED if b.name.startswith("Capot") else BLUE
        for f in b.faces:
            assert res.face_colors[f][:3] == pytest.approx(expected, abs=0.02)
    assert sorted(f for b in leaves for f in b.faces) == list(range(geo.count(res.shape, "face"))), "chaque face appartient à un corps"


def test_accented_names_survive_export_and_import(tmp_path):
    """Noms accentués : intacts dans le fichier écrit, et relus quel que soit le codage du logiciel d'origine."""
    from src.core.exporters.step_export import export_step_assembly

    doc = Document(Library(tmp_path / "lib"))
    name, part_name = "Boîtier contrôleur – Ø8", "Façade percée"
    doc.assembly.name = name
    cmd = C.InsertGenerated("plate", {"width": 40.0, "height": 30.0, "thickness": 2.0})
    doc.execute(cmd)
    doc.assembly.part(cmd.created_id).name = part_name
    path = tmp_path / "accents.step"
    export_step_assembly(doc, path)
    text = path.read_bytes().decode("utf-8")
    assert name in text and part_name in text
    assert name in {b.name for b in import_cad(path).bodies}
    windows = tmp_path / "windows.step"
    windows.write_bytes(path.read_bytes().decode("utf-8").encode("cp1252"))
    assert name in {b.name for b in import_cad(windows).bodies}
    assert name in {b.name for b in import_cad(path).bodies}, "le codage est choisi à chaque lecture"


def _outward(shape) -> bool:
    """Le maillage englobe un volume positif : les triangles regardent dehors."""
    m = geo.tessellate(shape, 0.2, 0.5)
    total = 0.0
    for t in range(m.n_triangles):
        a, b, c = (tuple(m.positions[3 * i:3 * i + 3]) for i in m.indices[3 * t:3 * t + 3])
        total += tf.dot(a, tf.cross(b, c)) / 6.0
    return total == pytest.approx(abs(geo.volume_and_centroid(shape)[0]), rel=0.02)


def test_mirrored_and_reversed_solids_are_displayed_outwards():
    body = geo.safe_cut(geo.box(20.0, 10.0, 5.0), [geo.cylinder(2.0, 9.0, (6.0, 5.0, -1.0))])
    t = gp_Trsf()
    t.SetMirror(gp_Ax2(gp_Pnt(0, 0, 0), gp_Dir(1, 0, 0)))
    assert _outward(body)
    assert _outward(body.Moved(TopLoc_Location(t), False)), "position en miroir"
    assert _outward(body.Reversed()), "solide retourné"


def test_remove_keeps_other_faces_and_drops_empty_groups(nested_step):
    res = import_cad(nested_step)
    board = next(b for b in res.bodies if b.name == "Carte")
    cover = next(b for b in bd.leaves(res.bodies) if b.name.startswith("Capot"))
    shape, bodies, fmap = bd.remove(res.shape, res.bodies, [board.id])
    assert geo.count(shape, "solid") == 1 and "Carte" not in {b.name for b in bodies}
    assert sorted(fmap) == sorted(cover.faces) and sorted(fmap.values()) == list(range(6))
    assert geo.bounds(shape, False) == pytest.approx(geo.bounds(bd.shape_of(res.shape, res.bodies, [cover.id]), False))
    with pytest.raises(geo.GeometryError):
        bd.remove(res.shape, res.bodies, [b.id for b in bd.leaves(res.bodies)])


def test_face_indices_are_packed():
    assert bd.pack_indices([7, 0, 1, 2, 9, 10]) == "0-2,7,9-10"
    assert bd.unpack_indices("0-2,7,9-10") == [0, 1, 2, 7, 9, 10] and bd.unpack_indices("") == []


def test_tree_survives_scmp_and_is_hidden_per_instance(nested_step, tmp_path):
    res = import_cad(nested_step)
    d = ComponentDefinition(name="Coffret", bodies=res.bodies, face_colors=res.face_colors)
    next(b for b in bd.leaves(d.bodies) if b.name.startswith("Capot")).cutout = True
    lib = Library(tmp_path / "lib")
    lib.save(d, res.shape)
    again = Library(tmp_path / "lib")
    again.refresh()
    back = again.definition(d.uuid)
    assert [b.to_dict() for b in back.bodies] == [b.to_dict() for b in d.bodies]

    doc = Document(again)
    ids = []
    for _ in range(2):
        cmd = C.InsertLibraryComponent(d.uuid)
        doc.execute(cmd)
        ids.append(cmd.created_id)
    a, b = (doc.assembly.part(i) for i in ids)
    board = next(x for x in back.bodies if x.name == "Carte")
    full = doc.provider.visible_mesh(a).n_triangles
    doc.execute(C.SetBodiesVisible(a.id, [board.id], False))
    assert doc.provider.visible_mesh(doc.assembly.part(a.id)).n_triangles < full
    assert doc.provider.visible_mesh(doc.assembly.part(b.id)).n_triangles == full, "l'autre instance ne change pas"
    doc.execute(C.SetBlock([a.id], True))
    assert doc.assembly.part(a.id).block
    doc.undo(), doc.undo()
    assert not doc.assembly.part(a.id).block and doc.provider.visible_mesh(doc.assembly.part(a.id)).n_triangles == full


def test_camera_never_enters_the_scene():
    """Boîtier « coupé en diagonale » : en projection parallèle, la caméra d'une petite pièce finissait dans la grande."""
    from vtkmodules.vtkFiltersSources import vtkCubeSource
    from vtkmodules.vtkRenderingCore import vtkActor, vtkPolyDataMapper, vtkRenderer

    from src.render.camera import frame_depth

    ren = vtkRenderer()
    cube = vtkCubeSource()
    cube.SetBounds(-200, 200, -200, 200, -200, 200)
    mapper = vtkPolyDataMapper()
    mapper.SetInputConnection(cube.GetOutputPort())
    actor = vtkActor()
    actor.SetMapper(mapper)
    ren.AddActor(actor)
    cam = ren.GetActiveCamera()
    cam.SetParallelProjection(True)
    cam.SetFocalPoint(0, 0, 0)
    cam.SetPosition(10, 10, 10)
    cam.SetParallelScale(50)
    frame_depth(ren)
    d = cam.GetDirectionOfProjection()
    depths = [tf.dot(tf.sub((x, y, z), cam.GetPosition()), d) for x in (-200, 200) for y in (-200, 200) for z in (-200, 200)]
    near, far = cam.GetClippingRange()
    assert 0 < near <= min(depths) and max(depths) <= far and cam.GetParallelScale() == 50
