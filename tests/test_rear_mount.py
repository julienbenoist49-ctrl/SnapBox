"""Montage derrière la paroi (v0.9) : la rondelle et l'écrou livrés avec une douille se plaquent contre la face arrière de la
paroi, quelle que soit son épaisseur, et reviennent à leur place d'origine quand la pièce est libre."""
from __future__ import annotations

import json

import pytest

from src.core import bodies as bd
from src.core import commands as C
from src.core import geometry as geo
from src.core import transform as tf
from src.core.assembly import Assembly
from src.core.component import Anchor, ComponentDefinition, CutoutFeature, CutoutProfile
from src.core.document import Document
from src.core.exporters.subset import restrict
from src.core.rear_mount import Seat, stack

from conftest import top_face
from step_factory import socket_shape
from test_auto_drill import _pose

BODY, WASHER, NUT = "b1", "b2", "b3"


def socket(library, washer_z: float = -10.0, nut_z: float = -14.0, rear=(WASHER, NUT), auto: bool = False, turn=None) -> str:
    shape = socket_shape(washer_z, nut_z)
    mount = Anchor("Appui", (0, 0, 0), (0, 0, -1), (1, 0, 0), "mount")
    cutout = CutoutProfile(features=[CutoutFeature("circle", 0, 0, 8.2)], auto=auto)
    if turn is not None:
        shape, mount = geo.transformed_copy(shape, turn), mount.moved(turn)
    d = ComponentDefinition(name="Douille 4 mm", category="Connecteur-Test", anchors=[mount], cutout=cutout if turn is None else None)
    tree = bd.from_shape(shape)
    for b, name in zip(bd.leaves(tree), ("Corps", "Rondelle", "Écrou")):
        b.name, b.rear = name, b.id in rear
    d.bodies = tree
    library.save(d, shape)
    return d.uuid


def plate(doc, thickness: float, x: float = 0.0) -> str:
    cmd = C.InsertGenerated("plate", {"width": 160, "height": 100, "thickness": thickness}, world=tf.translation(x, 0, 0))
    doc.execute(cmd)
    return cmd.created_id


def insert(doc, uid: str, world=None) -> str:
    cmd = C.InsertLibraryComponent(uid, world=world or tf.translation(0, 0, 60))
    doc.execute(cmd)
    return cmd.created_id


def ids(doc, part_id: str) -> list[str]:
    return [b.id for b in bd.leaves(doc.provider.bodies(doc.assembly.part(part_id)))]


def depths(doc, part_id: str, wall: str) -> list[tuple[float, float]]:
    """(haut, bas) de chaque sous-pièce, en mm sous la face avant de la paroi."""
    asm = doc.assembly
    p = asm.part(part_id)
    top = tf.apply_point(asm.world(wall), top_face(doc, wall).center)[2]
    out = []
    for b in ids(doc, part_id):
        box = geo.bounds(geo.moved(doc.provider.body_shape(p, b), asm.world(p.id)), False)
        out.append((round(top - box[5], 3), round(top - box[2], 3)))
    return out


def test_rear_flag_is_written_only_when_set():
    b = bd.SubBody("s1", "Rondelle", faces=[1])
    assert "rear" not in b.to_dict() and not bd.SubBody.from_dict(b.to_dict()).rear
    b.rear = True
    assert bd.SubBody.from_dict(json.loads(json.dumps(b.to_dict()))).rear


@pytest.mark.parametrize("thickness", [1.5, 3.0, 8.0])
def test_washer_and_nut_sit_behind_the_wall(document, thickness):
    doc = document
    part = insert(doc, socket(doc.provider.library))
    wall = plate(doc, thickness)
    assert doc.assembly.part(part).body_shift == {}, "pièce libre : rien ne bouge"
    _pose(doc, part, wall)
    body, washer, nut = depths(doc, part, wall)
    assert body == pytest.approx((-4.0, 25.0), abs=1e-2), "la douille elle-même ne bouge pas"
    assert washer == pytest.approx((thickness, thickness + 1.0), abs=1e-2)
    assert nut == pytest.approx((thickness + 1.0, thickness + 4.0), abs=1e-2), "l'écrou serre la rondelle, le jeu de l'éclaté disparaît"


def test_thickness_wall_and_release_are_followed(document):
    doc = document
    part = insert(doc, socket(doc.provider.library))
    a, b = plate(doc, 2.0), plate(doc, 5.0, 400.0)
    _pose(doc, part, a)
    assert depths(doc, part, a)[1][0] == pytest.approx(2.0, abs=1e-2)
    doc.execute(C.ChangeParams(a, {"width": 160, "height": 100, "thickness": 6.0}))
    assert depths(doc, part, a)[1][0] == pytest.approx(6.0, abs=1e-2), "paroi épaissie : tout suit"
    _pose(doc, part, b)
    assert depths(doc, part, b)[1][0] == pytest.approx(5.0, abs=1e-2)
    moved = dict(doc.assembly.part(part).body_shift)
    doc.execute(C.Detach([part]))
    assert doc.assembly.part(part).body_shift == {}, "démontée : elle retrouve la position du fichier d'origine"
    doc.undo()
    assert doc.assembly.part(part).body_shift == moved
    doc.redo()
    assert doc.assembly.part(part).body_shift == {}


def test_drilled_wall_still_gives_its_thickness(document):
    """Le perçage de pose est fait au même endroit : l'épaisseur est mesurée sur la paroi brute."""
    doc = document
    part = insert(doc, socket(doc.provider.library, auto=True))
    wall = plate(doc, 3.0)
    _pose(doc, part, wall)
    assert len(doc.assembly.part(wall).ops) == 1
    assert depths(doc, part, wall)[1][0] == pytest.approx(3.0, abs=1e-2)


def test_any_axis_and_a_group(document):
    """Composant modélisé couché, et groupe posé : la direction vient de la paroi, pas du fichier."""
    doc = document
    part = insert(doc, socket(doc.provider.library, turn=tf.chain(tf.translation(12, -7, 3), tf.rot_y(90.0), tf.rot_x(30.0))))
    wall = plate(doc, 4.0)
    _pose(doc, part, wall)
    assert depths(doc, part, wall)[1] == pytest.approx((4.0, 5.0), abs=1e-2)
    other = insert(doc, socket(doc.provider.library), tf.translation(300, 0, 0))
    doc.execute(C.GroupNodes([part, other]))
    assert depths(doc, part, wall)[1] == pytest.approx((4.0, 5.0), abs=1e-2), "la pose est désormais portée par le groupe"


def test_nothing_moves_when_no_body_is_marked_or_part_is_upside_down(document):
    doc = document
    part = insert(doc, socket(doc.provider.library, rear=()))
    wall = plate(doc, 3.0)
    _pose(doc, part, wall)
    assert doc.assembly.part(part).body_shift == {}
    assert "body_shift" not in json.dumps(doc.assembly.to_dict())
    flipped = insert(doc, socket(doc.provider.library))
    _pose(doc, flipped, wall)
    doc.execute(C.SetRelation(flipped, {"flip": True}))
    assert doc.assembly.part(flipped).body_shift == {}, "posé à l'envers : la rondelle est devant, on n'y touche pas"


def test_mesh_bounds_and_topology_agree(document):
    doc = document
    prov = doc.provider
    part = insert(doc, socket(prov.library))
    twin = insert(doc, doc.assembly.part(part).source.component_uuid, tf.translation(300, 0, 0))
    wall = plate(doc, 3.0)
    before = prov.local_bounds(doc.assembly.part(twin))
    _pose(doc, part, wall)
    p, q = doc.assembly.part(part), doc.assembly.part(twin)
    exact = geo.bounds(prov.shape(p), False)
    assert prov.local_bounds(p) == pytest.approx(exact, abs=0.05)
    mesh = prov.display_mesh(p, 0.1, 0.5)
    assert mesh.bounds() == pytest.approx(exact, abs=0.05), "le maillage suit la géométrie sans être recalculé"
    xs = [pt for e in mesh.edges for pt in e]
    assert min(pt[2] for pt in xs) == pytest.approx(exact[2], abs=0.05)
    topo = prov.topology(p)
    for body in bd.leaves(prov.bodies(p)):
        zs = {round(topo.face_info(f).center[2], 3) for f in body.faces}
        box = geo.bounds(prov.body_shape(p, body.id), False)
        assert all(box[2] - 1e-2 <= z <= box[5] + 1e-2 for z in zs), "chaque face garde son numéro"
    assert prov.volume(p)[0] == pytest.approx(prov.volume(q)[0], rel=1e-9)
    assert prov.local_bounds(q) == pytest.approx(before), "la jumelle non posée n'est pas touchée"
    assert p.geom_key() != q.geom_key()


def test_machined_component_keeps_its_rear_bodies(document):
    doc = document
    part = insert(doc, socket(doc.provider.library))
    wall = plate(doc, 3.0)
    _pose(doc, part, wall)
    from src.core.machining import hole_op

    v0 = doc.provider.volume(doc.assembly.part(part))[0]
    doc.execute(C.AddOp(part, hole_op((0, 0, 4.0), (0, 0, -1), diameter=4.0, depth=10.0)))
    assert doc.provider.volume(doc.assembly.part(part))[0] < v0 - 50
    assert depths(doc, part, wall)[1] == pytest.approx((3.0, 4.0), abs=1e-2)
    mesh = doc.provider.display_mesh(doc.assembly.part(part), 0.1, 0.5)
    assert mesh.bounds() == pytest.approx(geo.bounds(doc.provider.shape(doc.assembly.part(part)), False), abs=0.05)


def test_project_and_export_state_carry_the_position(document, tmp_path):
    """Le processus d'export relit le projet sans le résoudre : il doit voir la rondelle au même endroit."""
    doc = document
    part = insert(doc, socket(doc.provider.library))
    wall = plate(doc, 3.0)
    _pose(doc, part, wall)
    want = doc.assembly.part(part).body_shift
    assert set(want) == {WASHER, NUT}
    again = Assembly.from_dict(json.loads(json.dumps(doc.assembly.to_dict())))
    assert again.part(part).geom_key() == doc.assembly.part(part).geom_key()
    other = Document(doc.provider.library, doc.settings)
    other.assembly = other.provider.assembly = again
    assert depths(other, part, wall)[1:] == depths(doc, part, wall)[1:]
    sub = restrict(doc, {part: None})
    assert geo.bounds(sub.provider.shape(sub.assembly.part(part)), False) == pytest.approx(
        geo.bounds(doc.provider.shape(doc.assembly.part(part)), False))


def test_master_edited_afterwards(document):
    """Cocher « Derrière » sur un modèle déjà posé place aussitôt la rondelle de toutes ses instances."""
    doc = document
    lib = doc.provider.library
    uid = socket(lib, rear=())
    part = insert(doc, uid)
    wall = plate(doc, 3.0)
    _pose(doc, part, wall)
    assert doc.assembly.part(part).body_shift == {}
    d = lib.definition(uid).copy()
    for b in bd.leaves(d.bodies):
        b.rear = b.id != BODY
    lib.update_definition(d, keep_thumbnail=True)
    doc.provider.invalidate_components({uid})
    doc.solve()
    assert depths(doc, part, wall)[1] == pytest.approx((3.0, 4.0), abs=1e-2)


def _seat(name, seat, back, half=5.0, x=0.0):
    return Seat(name, seat, back, (), (x - half, x + half, -half, half))


def test_stack_rules():
    wall = lambda s: 3.0  # noqa: E731
    # ordre d'origine respecté, jeux refermés
    assert stack([_seat("nut", 14, 17), _seat("washer", 10, 11)], 0.0, wall) == pytest.approx({"washer": -7.0, "nut": -10.0})
    # emboîtement conservé : l'écrou entre de 0,5 mm dans la rondelle épaulée
    assert stack([_seat("washer", 10, 12), _seat("nut", 11.5, 15)], 0.0, wall) == pytest.approx({"washer": -7.0, "nut": -7.0})
    # deux écrous côte à côte : chacun contre la paroi
    assert stack([_seat("a", 10, 12), _seat("b", 20, 22, x=30.0)], 0.0, wall) == pytest.approx({"a": -7.0, "b": -17.0})
    # paroi introuvable : comme modélisé ; pièce devant la paroi : ignorée
    assert stack([_seat("a", 10, 12)], 0.0, lambda s: None) == {}
    assert stack([_seat("a", -5, -2)], 0.0, wall) == {}
    # modélisées au même endroit (fichier non assemblé) : empilées
    both = [_seat("washer", 10, 11), _seat("nut", 10, 13)]
    assert stack(both, 0.0, wall, lambda a, b: True) == pytest.approx({"washer": -7.0, "nut": -6.0})
