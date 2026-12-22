"""Composants de démonstration générés au premier lancement (bibliothèque vide)."""
from __future__ import annotations

from pathlib import Path
from typing import Callable

from OCP.TopoDS import TopoDS_Shape

from . import geometry as geo
from . import transform as tf
from .component import Anchor, ComponentDefinition, CutoutFeature, CutoutProfile, KeepOutZone
from .fasteners import generate
from .library import Library
from .materials import material_or_default
from .occ import indexed_map, iter_shapes

SAMPLE_TAG = "exemple"


def _color_solids(compound: TopoDS_Shape, solids_colors) -> dict[int, tuple]:
    fmap = indexed_map(compound, "face")
    colors = {}
    for solid, rgba in solids_colors:
        for f in iter_shapes(solid, "face"):
            idx = fmap.FindIndex(f)
            if idx > 0:
                colors[idx - 1] = rgba
    return colors


def make_rj45() -> tuple[ComponentDefinition, TopoDS_Shape]:
    flange = geo.box_centered(26.0, 31.0, 2.0, 0.0)
    body = geo.box_centered(22.0, 23.0, 24.0, -24.0)
    shape = geo.safe_fuse([flange, body])
    port = geo.box_centered(11.7, 13.5, 16.5, -14.0)
    latch = geo.box_centered(6.0, 3.0, 9.0, -7.0, (0.0, 7.5))
    holes = [geo.cylinder(1.6, 4.0, (0.0, y, -1.0)) for y in (-13.75, 13.75)]
    shape = geo.safe_cut(shape, [port, latch] + holes)
    black = material_or_default("Plastique noir mat").rgba
    shield = material_or_default("Inox A2").rgba
    gold = material_or_default("Or (contacts)").rgba
    topo = geo.ShapeTopology(shape)
    colors = {}
    for f in topo.face_infos():
        cx, cy, cz = f.center
        if abs(cx) < 5.86 and abs(cy) < 8.6 and cz > -14.1 and cz < 2.0:
            colors[f.index] = gold if cz < -10 else (0.18, 0.18, 0.2, 1.0)
        elif cz >= -0.01:
            colors[f.index] = black
    d = ComponentDefinition(
        name="Connecteur RJ45 panneau",
        reference="SBX-RJ45-P01",
        category="Connectique",
        manufacturer="Générique",
        supplier="Démo SnapBox",
        url="https://fr.wikipedia.org/wiki/RJ45",
        description="Embase RJ45 blindée à visser en façade (2 vis M3).",
        material="Plastique noir mat",
        density=1.6,
        body_color=shield,
        face_colors=colors,
        anchors=[
            Anchor("Appui façade", (0, 0, 0), (0, 0, -1), (1, 0, 0), "mount"),
            Anchor("Axe du port", (0, 0, 2), (0, 0, 1), (1, 0, 0), "axis"),
        ],
        cutout=CutoutProfile(
            (0, 0, 0), (0, 0, -1), (1, 0, 0),
            [
                CutoutFeature("rect", 0.0, 0.0, 22.0, 23.0, corner_radius=0.5),
                CutoutFeature("circle", 0.0, 13.75, diameter=3.2),
                CutoutFeature("circle", 0.0, -13.75, diameter=3.2),
            ],
        ),
        keepout=KeepOutZone((-14.0, -14.0, -70.0), (14.0, 14.0, -24.0), "Rayon de courbure câble"),
        tags=[SAMPLE_TAG, "réseau", "ethernet"],
    )
    return d, shape


def make_standoff() -> tuple[ComponentDefinition, TopoDS_Shape]:
    part = generate("fastener", {"type": "standoff_hex", "size": "M3", "length": 10, "variant": "ff", "material": "Laiton"})
    d = ComponentDefinition(
        name="Entretoise M3x10",
        reference="SBX-ENT-M3x10",
        category="Mécanique",
        manufacturer="Générique",
        supplier="Démo SnapBox",
        description="Entretoise hexagonale femelle-femelle M3, longueur 10 mm, sur plat 5,5.",
        material="Laiton",
        density=material_or_default("Laiton").density,
        body_color=material_or_default("Laiton").rgba,
        anchors=list(part.anchors),
        tags=[SAMPLE_TAG, "entretoise", "M3"],
    )
    return d, part.shape


def make_controller_board() -> tuple[ComponentDefinition, TopoDS_Shape]:
    pcb = geo.box_centered(60.0, 40.0, 1.6, 0.0)
    holes = [geo.cylinder(1.6, 3.6, (x, y, -1.0)) for x in (-26.5, 26.5) for y in (-16.5, 16.5)]
    pcb = geo.safe_cut(pcb, holes)
    mcu = geo.box_centered(12.0, 12.0, 1.4, 1.6, (2.0, -2.0))
    usb = geo.box(7.5, 9.0, 3.2, (-31.0, -4.5, 1.6))
    header = geo.box_centered(25.4, 2.5, 8.5, 1.6, (0.0, 13.0))
    led_r = geo.box_centered(2.0, 1.2, 0.8, 1.6, (19.0, -13.0))
    led_g = geo.box_centered(2.0, 1.2, 0.8, 1.6, (23.0, -13.0))
    cap = geo.cylinder(3.0, 5.5, (18.0, 4.0, 1.6))
    parts = [
        (pcb, material_or_default("PCB vert FR4").rgba),
        (mcu, material_or_default("Composant CMS noir").rgba),
        (usb, material_or_default("Inox A2").rgba),
        (header, material_or_default("Plastique noir mat").rgba),
        (led_r, material_or_default("LED rouge").rgba),
        (led_g, material_or_default("LED verte").rgba),
        (cap, material_or_default("Aluminium brut").rgba),
    ]
    shape = geo.make_compound([p for p, _ in parts])
    colors = _color_solids(shape, parts)
    anchors = [Anchor("Appui (dessous)", (0, 0, 0), (0, 0, -1), (1, 0, 0), "mount")]
    for i, (x, y) in enumerate([(-26.5, -16.5), (26.5, -16.5), (26.5, 16.5), (-26.5, 16.5)], start=1):
        anchors.append(Anchor(f"Trou de fixation {i}", (x, y, 0.0), (0, 0, -1), (1, 0, 0), "axis"))
    d = ComponentDefinition(
        name="Carte contrôleur 60x40 mm",
        reference="SBX-CTRL-6040",
        category="Électronique",
        manufacturer="Démo SnapBox",
        supplier="Démo SnapBox",
        description="Carte microcontrôleur 60x40 mm, 4 trous Ø3,2 à 3,5 mm des bords, USB-C et connecteur 2x10.",
        material="PCB vert FR4",
        density=1.85,
        body_color=material_or_default("PCB vert FR4").rgba,
        face_colors=colors,
        anchors=anchors,
        keepout=KeepOutZone((-52.0, -7.0, 0.0), (-31.0, 7.0, 9.0), "Fiche USB-C"),
        tags=[SAMPLE_TAG, "pcb", "carte"],
    )
    return d, shape


def make_led_indicator() -> tuple[ComponentDefinition, TopoDS_Shape]:
    bezel = geo.cylinder(5.5, 1.5, (0, 0, 0))
    lens = geo.cylinder(4.0, 3.0, (0, 0, 1.5))
    lens = geo.fillet_edges(lens, geo.circular_edges_at_z(lens, 4.5), 2.5)
    body = geo.cylinder(3.9, 14.0, (0, 0, -14.0))
    nut = geo.hex_prism(10.0, 2.0, tf.translation(0, 0, -5.0))
    parts = [
        (bezel, material_or_default("Inox A2").rgba),
        (lens, material_or_default("LED rouge").rgba),
        (body, material_or_default("Plastique noir mat").rgba),
        (nut, material_or_default("Laiton").rgba),
    ]
    shape = geo.make_compound([p for p, _ in parts])
    d = ComponentDefinition(
        name="Voyant LED Ø8 mm rouge",
        reference="SBX-LED8-R",
        category="Signalisation",
        manufacturer="Générique",
        supplier="Démo SnapBox",
        description="Voyant LED à visser, perçage Ø8 mm, écrou de serrage.",
        material="Plastique noir mat",
        density=1.3,
        body_color=material_or_default("Plastique noir mat").rgba,
        face_colors=_color_solids(shape, parts),
        anchors=[Anchor("Appui façade", (0, 0, 0), (0, 0, -1), (1, 0, 0), "mount")],
        cutout=CutoutProfile((0, 0, 0), (0, 0, -1), (1, 0, 0), [CutoutFeature("circle", 0.0, 0.0, diameter=8.0)]),
        tags=[SAMPLE_TAG, "led", "voyant"],
    )
    return d, shape


SAMPLE_BUILDERS = [make_rj45, make_standoff, make_controller_board, make_led_indicator]


def ensure_samples(library: Library, force: bool = False, progress: Callable[[float], None] | None = None) -> list[Path]:
    """Crée les composants d'exemple si la bibliothèque (écrivable) est vide. ``progress`` : fraction faite, après chacun."""
    if library.read_only:
        return []
    if len(library) and not force:
        return []
    created = []
    for builder in SAMPLE_BUILDERS:
        definition, shape = builder()
        created.append(library.save(definition, shape, bump=False))
        if progress is not None:
            progress(len(created) / len(SAMPLE_BUILDERS))
    return created
