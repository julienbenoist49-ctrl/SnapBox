"""Snap & Slide : glissement guidé sur paroi, rail DIN et baie 19", juxtaposition, crans 1U et décrochage."""
from __future__ import annotations

import time

import pytest

from conftest import find_uid
from src.core import commands as C
from src.core import snapslide as ss
from src.core import transform as tf
from src.core.component import DEFAULT_MOUNT, MOUNT_BEHAVIORS, ComponentDefinition, mount_behavior
from src.core.constraints import SupportRelation
from src.core.fasteners import generate

MODULE = (-9.0, -40.0, 0.0, 9.0, 40.0, 60.0)  # module DIN de 18 mm, dos sur Z = 0
RAIL = ((0.0, 0.0, 7.5), (0.0, 0.0, 1.0), (1.0, 0.0, 0.0), 200.0)
BAY = (-241.3, 0.0, 0.0, 241.3, 600.0, 800.0)  # baie 19" : façade en Y = 0, 800 mm de haut
EQUIPMENT = (-241.3, 0.0, 0.0, 241.3, 400.0, 43.65)  # 1U, façade en Y = 0


def down(x: float, y: float = 0.0):
    """Rayon vertical (vue de dessus)."""
    return (x, y, 500.0), (0.0, 0.0, -1.0)


def front(x: float, z: float):
    """Rayon horizontal vers +Y (vue de face)."""
    return (x, -1000.0, z), (0.0, 1.0, 0.0)


def side(y: float, z: float):
    """Rayon horizontal vers +X (vue de gauche)."""
    return (-1000.0, y, z), (1.0, 0.0, 0.0)


def rail_session(neighbours=(50.0,), gap: float = 0.0):
    mover = ss.Mover("rail_1d", ss.default_frame("rail_1d", MODULE), MODULE)
    items = [ss.Item("rail", tf.identity(), (-100.0, -17.5, 0.0, 100.0, 17.5, 7.5))]
    items += [ss.Item(f"m{i}", tf.translation(x, 0.0, 7.5), MODULE) for i, x in enumerate(neighbours)]
    s = ss.SlideSession(mover, items, tf.translation(-60.0, 0.0, 7.5), gap=gap)
    s.rails.append((ss.rail_guide("rail", items[0].bounds, RAIL), tf.identity()))
    return s


def grab_rail(s, x: float):
    found = s.probe(down(x))
    assert found is not None and found[0].kind == "rail"
    s.attach(found[0], found[1], down(x))
    return s.follow(down(x))


# ---------------------------------------------------------------------- résolution
def test_resolve_1d_contact_side_flip_gap_and_limits():
    assert ss.resolve_1d(10.0, -5.0, 5.0, [], (-100.0, 100.0)) == 10.0
    assert ss.resolve_1d(13.0, -5.0, 5.0, [(20.0, 30.0)]) == pytest.approx(15.0), "collé à moins de 4 mm"
    assert ss.resolve_1d(10.0, -5.0, 5.0, [(20.0, 30.0)]) == pytest.approx(10.0), "à 5 mm : reste libre"
    assert ss.resolve_1d(22.0, -5.0, 5.0, [(20.0, 30.0)]) == pytest.approx(15.0), "chevauchement : côté le plus proche"
    assert ss.resolve_1d(28.0, -5.0, 5.0, [(20.0, 30.0)]) == pytest.approx(35.0), "passé le milieu : de l'autre côté"
    assert ss.resolve_1d(22.0, -5.0, 5.0, [(20.0, 30.0)], gap=1.0) == pytest.approx(14.0), "jeu réglable"
    assert ss.resolve_1d(200.0, -5.0, 5.0, [], (-95.0, 95.0)) == pytest.approx(95.0)
    assert ss.resolve_1d(31.0, -5.0, 5.0, [(20.0, 30.0), (32.0, 40.0)]) == pytest.approx(45.0), "2 mm entre deux voisins : pas de place"
    assert ss.resolve_1d(5.0, -5.0, 5.0, [(-100.0, 100.0)], (0.0, 10.0)) is None


def test_resolve_2d_pushes_out_and_snaps_edges():
    ext, obstacle = (-5.0, 5.0, -5.0, 5.0), [(20.0, 30.0, -5.0, 5.0)]
    assert ss.resolve_2d((22.0, 0.0), ext, obstacle) == pytest.approx((15.0, 0.0))
    assert ss.resolve_2d((12.0, 0.0), ext, obstacle) == pytest.approx((15.0, 0.0)), "bord contre bord"
    assert ss.resolve_2d((12.0, 20.0), ext, obstacle) == pytest.approx((12.0, 20.0)), "pas en face : libre"
    assert ss.resolve_2d((26.0, -8.0), ext, obstacle) == pytest.approx((26.0, -10.0)), "sortie par le bas, plus courte"
    assert ss.resolve_2d((90.0, 0.0), ext, obstacle, (-50.0, 50.0, -20.0, 20.0)) == pytest.approx((50.0, 0.0)), "reste sur la face"


# ---------------------------------------------------------------------- rail DIN
def test_rail_module_clips_slides_and_juxtaposes():
    s = rail_session()
    res = grab_rail(s, -30.0)
    assert res.attached and tf.get_translation(res.world) == pytest.approx((-30.0, 0.0, 7.5)), "clipsé sur la face du rail"
    res = s.follow(down(29.0))
    assert tf.get_translation(res.world)[0] == pytest.approx(32.0) and res.contacts, "collé au voisin (3 mm < 4 mm)"
    assert "contact" in res.text
    res = s.follow(down(35.0))
    assert tf.get_translation(res.world)[0] == pytest.approx(32.0), "jamais d'interpénétration"
    res = s.follow(down(55.0))
    assert tf.get_translation(res.world)[0] == pytest.approx(68.0) and res.contacts, "change de côté du voisin"
    res = s.follow(down(400.0))
    assert tf.get_translation(res.world)[0] == pytest.approx(91.0), "ne quitte pas le rail par le bout"
    res = s.follow(down(80.0, 10.0))
    assert res.attached and tf.get_translation(res.world)[1] == pytest.approx(0.0), "traction de 10 mm : reste clipsé"


def test_rail_pull_detaches_and_reattaches_only_after_leaving():
    s = rail_session()
    grab_rail(s, -30.0)
    res = s.follow(down(-30.0, 20.0))
    assert not res.attached and s.guide is None, "traction perpendiculaire de 20 mm > 15 mm : décroché"
    assert s.probe(down(-30.0, 20.0)) is None, "pas de retour immédiat sur le rail quitté"
    assert s.probe(down(-30.0, 3.0)) is not None, "revenu sur l'axe du rail"
    assert s.probe(down(-30.0, 40.0)) is None
    assert s.probe(down(-30.0, 25.0)) is not None, "le pointeur s'est éloigné : le rail redevient aimanté"


def test_rail_gap_setting_and_relation_round_trip():
    s = rail_session(gap=0.5)
    grab_rail(s, -30.0)
    res = s.follow(down(30.0))
    assert tf.get_translation(res.world)[0] == pytest.approx(31.5) and res.contacts, "jeu de 0,5 mm"
    rel = s.relation()
    assert rel.label == ss.LABELS["rail"] and rel.mode_u == "edge" and rel.ref_u == "max"
    assert rel.du == pytest.approx(100.0 - 31.5 - 9.0), "cote au bout du rail le plus proche"
    back = SupportRelation.from_dict(rel.to_dict())
    assert tf.is_close(back.world(tf.identity(), lambda _r: s.box[:4]), res.world, 1e-6)


def test_generated_rail_carries_its_guide_and_fasteners_are_free():
    rail = generate("din_rail", {"profile": "TH35-7.5", "length": 300})
    assert rail.guide is not None and rail.guide[3] == 300 and rail.mount_behavior == "surface_2d"
    assert ss.is_rail(guide=rail.guide)
    g = ss.rail_guide("r", (-150.0, -17.5, 0.0, 150.0, 17.5, 7.5), rail.guide)
    assert g.origin == pytest.approx((0.0, 0.0, 7.5)) and g.bounds == pytest.approx((-150.0, 150.0, -17.5, 17.5))
    assert generate("plate", {"width": 100, "height": 60, "thickness": 2}).mount_behavior == "surface_2d"
    assert generate("fastener", {"type": "iso4762", "size": "M3", "length": 10}).mount_behavior == "free"
    assert ss.is_rail("Rail DIN 35 mm Phoenix") and ss.is_rail(category="TS35") and not ss.is_rail("Platine 100x60")
    found = ss.rail_guide("lib", (-5.0, -100.0, 0.0, 5.0, 100.0, 35.0))
    assert found.normal == (1.0, 0.0, 0.0) and found.u == (0.0, 0.0, 1.0) or found.u == (0.0, 1.0, 0.0)


# ---------------------------------------------------------------------- baie 19"
def rack_session(u_snap: bool = True):
    mover = ss.Mover("rack_slot", ss.default_frame("rack_slot", EQUIPMENT), EQUIPMENT)
    items = [ss.Item("bay", tf.identity(), BAY),
             ss.Item("post", tf.translation(-245.0, 10.0, 0.0), (0.0, 0.0, 0.0, 3.0, 20.0, 800.0)),  # montant : ignoré
             ss.Item("u1", tf.identity(), EQUIPMENT)]
    s = ss.SlideSession(mover, items, tf.translation(0.0, -300.0, 0.0), u_snap=u_snap)
    assert ss.fits_bay(BAY, s.box)
    s.bays.append(("bay", tf.identity(), BAY))
    found = s.probe(front(0.0, 100.0))
    assert found is not None and found[0].kind == "rack"
    s.attach(found[0], found[1], front(0.0, 100.0))
    return s


def test_rack_equipment_steps_by_1u_and_stacks():
    s = rack_session()
    assert s.guide.normal == (0.0, -1.0, 0.0) and s.guide.depth == pytest.approx(600.0)
    res = s.follow(front(0.0, 100.0))
    assert tf.get_translation(res.world) == pytest.approx((0.0, 0.0, 2 * ss.U_PITCH)), "U3"
    assert "U3" in res.text
    res = s.follow(front(30.0, 60.0))
    assert tf.get_translation(res.world) == pytest.approx((0.0, 0.0, ss.U_PITCH)), "U2, centré en largeur"
    assert res.contacts, "posé sur l'équipement du dessous (0,8 mm)"
    res = s.follow(front(0.0, 30.0))
    assert tf.get_translation(res.world)[2] == pytest.approx(ss.U_PITCH), "U1 occupé : jamais d'interpénétration"
    res = s.follow(front(300.0, 30.0))
    assert not res.attached, "tiré hors de la largeur de la baie : décroché"


def test_rack_depth_from_side_view_and_free_height():
    s = rack_session(u_snap=False)
    s.follow(front(0.0, 100.0))
    s.follow(side(-20.0, 100.0))
    res = s.follow(side(80.0, 100.0))
    assert s.offset == pytest.approx(-100.0) and tf.get_translation(res.world)[1] == pytest.approx(100.0), "glisse en profondeur"
    assert "profondeur" in res.text
    s.follow(side(500.0, 100.0))
    assert s.offset == pytest.approx(-200.0), "reste dans la baie (600 - 400 mm)"
    s.follow(side(-17.0, 100.0))
    assert s.offset == 0.0, "affleure la façade à moins de 4 mm"
    res = s.follow(front(0.0, 47.0))
    assert tf.get_translation(res.world)[2] == pytest.approx(43.65), "sans crans : collé à l'équipement du dessous"


# ---------------------------------------------------------------------- paroi
def test_surface_slide_detach_and_relation():
    b = (-10.0, -5.0, 0.0, 10.0, 5.0, 8.0)
    mover = ss.Mover("surface_2d", ss.default_frame("surface_2d", b), b)
    items = [ss.Item("wall", tf.identity(), (-100.0, -50.0, -3.0, 100.0, 50.0, 0.0)),
             ss.Item("led", tf.translation(30.0, 0.0, 0.0), b)]
    s = ss.SlideSession(mover, items, tf.identity())
    guide = ss.plane_guide("wall", 5, (0.0, 0.0, 0.0), (0.0, 0.0, 1.0), (1.0, 0.0, 0.0), (-100.0, 100.0, -50.0, 50.0))
    s.attach(guide, tf.identity(), down(0.0))
    res = s.follow(down(8.0, 1.0))
    assert tf.get_translation(res.world) == pytest.approx((10.0, 1.0, 0.0)) and res.contacts, "collé au voyant voisin"
    res = s.follow(down(95.0, 0.0))
    assert tf.get_translation(res.world)[0] == pytest.approx(90.0), "ne sort pas de la face"
    rel = s.relation("edge")
    assert rel.ref_u == "max" and rel.du == pytest.approx(0.0), "bord de référence le plus proche"
    res = s.follow(down(130.0, 0.0))
    assert not res.attached and s.guide is None, "tiré à plus de 15 mm hors de la face"


def test_mount_behavior_in_manifest_with_default():
    d = ComponentDefinition(name="Disjoncteur")
    assert d.mount_behavior == DEFAULT_MOUNT == "surface_2d"
    d.mount_behavior = "rail_1d"
    data = d.to_manifest()
    assert data["mount_behavior"] == "rail_1d" and data["schema_version"] == 1
    assert ComponentDefinition.from_manifest(data).mount_behavior == "rail_1d"
    del data["mount_behavior"]
    assert ComponentDefinition.from_manifest(data).mount_behavior == "surface_2d", "ancien composant"
    assert mount_behavior("inconnu") == "surface_2d" and set(MOUNT_BEHAVIORS) == {"surface_2d", "rail_1d", "rack_slot", "free"}


# ---------------------------------------------------------------------- commandes
def test_slide_place_and_insert_on_support_are_one_undo_step(document):
    doc = document
    cmd = C.InsertGenerated("plate", {"width": 200, "height": 100, "thickness": 3})
    doc.execute(cmd)
    plate = cmd.created_id
    top = max((f for f in doc.provider.topology(doc.assembly.part(plate)).face_infos() if f.kind == "plane"),
              key=lambda f: f.normal[2])
    uid = find_uid(doc.provider.library, "voyant")
    d = doc.library.definition(uid)
    mover = ss.Mover(d.mount_behavior, ss.default_frame(d.mount_behavior, tuple(d.bbox), d.anchors), tuple(d.bbox))
    s = ss.SlideSession(mover, [], tf.identity())
    s.attach(ss.plane_guide(plate, top.index, top.center, top.normal, top.xdir, top.uv_bounds), doc.assembly.world(plate),
             ((20.0, 10.0, 500.0), (0.0, 0.0, -1.0)))
    s.follow(((20.0, 10.0, 500.0), (0.0, 0.0, -1.0)))
    ins = C.InsertLibraryComponent(uid, s.world, relation=s.relation().to_dict())
    doc.execute(ins)
    part = doc.assembly.node(ins.created_id)
    assert isinstance(part.constraint, SupportRelation) and part.constraint.target == plate
    assert tf.is_close(doc.relation_world(part), doc.assembly.world(part.id), 1e-6), "position = relation enregistrée"
    world = tf.mul(tf.translation(30.0, 0.0, 0.0), s.world)
    rel = SupportRelation.from_dict(part.constraint.to_dict())
    rel.du += 30.0 if rel.ref_u == "min" else -30.0
    doc.execute(C.SlidePlace(part.id, world, rel.to_dict()))
    assert tf.get_translation(doc.assembly.world(part.id)) == pytest.approx(tf.get_translation(world))
    doc.undo()
    assert tf.is_close(doc.assembly.world(part.id), s.world, 1e-6), "Ctrl+Z : une seule étape"
    doc.undo()
    assert part.id not in doc.assembly.nodes, "insertion et pose : une seule étape"
    with pytest.raises(C.CommandError):
        doc.execute(C.SlidePlace(plate, tf.identity(), {**rel.to_dict(), "target": plate}))


def test_slide_frame_costs_far_less_than_2_ms_with_300_modules():
    xs = [i * 20.0 - 3000.0 for i in range(300)]
    mover = ss.Mover("rail_1d", ss.default_frame("rail_1d", MODULE), MODULE)
    items = [ss.Item(f"m{i}", tf.translation(x, 0.0, 7.5), MODULE) for i, x in enumerate(xs)]
    s = ss.SlideSession(mover, items, tf.identity())
    guide = ss.rail_guide("rail", (0, 0, 0, 0, 0, 0), ((0.0, 0.0, 7.5), (0.0, 0.0, 1.0), (1.0, 0.0, 0.0), 7000.0))
    s.attach(guide, tf.identity(), down(3100.0))
    t0 = time.perf_counter()
    for k in range(400):
        s.follow(down(-3200.0 + k * 16.0, (k % 7) - 3.0))
    per_frame = (time.perf_counter() - t0) * 1000.0 / 400
    assert per_frame < 2.0, f"{per_frame:.3f} ms par image"

    b = (-10.0, -10.0, 0.0, 10.0, 10.0, 5.0)
    mover = ss.Mover("surface_2d", ss.default_frame("surface_2d", b), b)
    items = [ss.Item(f"p{i}", tf.translation((i % 20) * 30.0 - 300.0, (i // 20) * 30.0 - 225.0, 0.0), b) for i in range(300)]
    s = ss.SlideSession(mover, items, tf.identity())
    s.attach(ss.plane_guide("wall", 0, (0, 0, 0), (0, 0, 1), (1, 0, 0), (-400.0, 400.0, -300.0, 300.0)), tf.identity(), down(0.0))
    t0 = time.perf_counter()
    for k in range(400):
        s.follow(down((k * 7.3) % 600 - 300.0, (k * 3.1) % 400 - 200.0))
    per_frame = (time.perf_counter() - t0) * 1000.0 / 400
    assert per_frame < 2.0, f"{per_frame:.3f} ms par image sur une paroi chargée"
