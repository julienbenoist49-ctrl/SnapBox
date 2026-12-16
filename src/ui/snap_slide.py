"""Aimant auto (ex-Snap & Slide) dans la vue 3D : glissement guidé à la souris, aperçu du dépôt d'un composant.

Retour visuel : zone de contact en vert clair translucide, arête ou trou visé en vert, flèches vertes de coulissement sur
un rail DIN, cotes en direct en cyan.

La logique (guides, juxtaposition, crans U) est dans :mod:`src.core.snapslide` ; ce module ne fait que relier la souris,
le lancer de rayon et l'affichage. Une image de glissement ne fait ni maillage ni ``sync`` : la session a lu les boîtes
des voisins une fois pour toutes au début du geste.
"""
from __future__ import annotations

import time

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication
from vtkmodules.vtkRenderingCore import vtkActor, vtkPolyDataMapper

from ..core import commands as C
from ..core import crashlog
from ..core import snapslide as ss
from ..core.mount_detect import face_holes
from ..core import transform as tf
from ..core.assembly import Part
from ..core.constraints import SupportRelation
from ..render.camera import display_ray, view_segment
from ..render.vtk_utils import lines_polydata, quads_polydata, to_vtk_matrix

CONTACT_COLOR = (0.10, 0.78, 0.30)  # contacts et cible aimantée (arête, cercle du trou)
GHOST_COLOR = (0.95, 0.62, 0.05)
DIM_COLOR = (0.0, 0.72, 0.92)  # cotes en direct (famille cyan : cotes et mesures)
ZONE_COLOR = (0.45, 0.92, 0.50)  # face de contact entre deux volumes : vert clair translucide
ARROW_COLOR = (0.05, 0.66, 0.22)  # rail DIN : sens de coulissement
_EMPTY = [((0.0, 0.0, 0.0), (0.0, 0.0, 0.0))]
_NO_QUAD = [((0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (0.0, 0.0, 0.0))]


def _box_edges(b) -> list:
    x0, y0, z0, x1, y1, z1 = b
    p = [(x, y, z) for z in (z0, z1) for y in (y0, y1) for x in (x0, x1)]
    pairs = [(0, 1), (2, 3), (4, 5), (6, 7), (0, 2), (1, 3), (4, 6), (5, 7), (0, 4), (1, 5), (2, 6), (3, 7)]
    return [(p[a], p[b]) for a, b in pairs]


class SnapSlide:
    def __init__(self, view):
        self.view = view
        self.session: ss.SlideSession | None = None
        self.node_id: str | None = None
        self.uid: str | None = None  # composant de bibliothèque en cours de glisser-déposer
        self.start_world = tf.identity()
        self.followers: dict[str, tf.Mat] = {}
        self.excluded: set[str] = set()
        self.frame_ms: list[float] = []  # durée du calcul de chaque image (banc de fluidité)
        self.contact = self._actor(CONTACT_COLOR, 5.0)
        self.ghost = self._actor(GHOST_COLOR, 2.0)
        self.dims = self._actor(DIM_COLOR, 2.0)
        self.arrows = self._actor(ARROW_COLOR, 4.0)
        self.zone = self._actor(ZONE_COLOR, 1.0)
        self.zone.GetMapper().SetInputData(quads_polydata(_NO_QUAD))
        self.zone.GetProperty().SetOpacity(0.42)
        self._holes: dict[tuple, list] = {}  # trous des faces survolées pendant le geste

    def _actor(self, color, width: float) -> vtkActor:
        a = vtkActor()
        m = vtkPolyDataMapper()
        m.SetInputData(lines_polydata(_EMPTY))
        a.SetMapper(m)
        p = a.GetProperty()
        p.SetColor(*color)
        p.SetLineWidth(width)
        p.LightingOff()
        a.SetVisibility(False)
        self.view.overlay.AddActor(a)
        return a

    @property
    def ctl(self):
        return self.view.ctl

    @property
    def doc(self):
        return self.view.ctl.document

    def enabled(self) -> bool:
        return bool(self.ctl.settings.assembly.snap_slide)

    @property
    def active(self) -> bool:
        return self.session is not None

    # ================================================================ comportement des pièces
    def rules(self, node_id: str) -> frozenset:
        """Règles d'accroche cumulables de la pièce (un groupe posé glisse sur sa face)."""
        node = self.doc.assembly.node(node_id)
        if isinstance(node, Part):
            return frozenset(self.doc.provider.info(node).mount_rules)
        return frozenset({"face"}) if isinstance(node.constraint, SupportRelation) else frozenset()

    def behavior(self, node_id: str) -> str:
        return ss.behavior_for_rules(self.rules(node_id))

    def candidate(self, hit) -> str | None:
        """Pièce (ou groupe rigide) qu'un glissement depuis ``hit`` déplacerait ; ``None`` si le mode est coupé."""
        if not self.enabled() or hit is None or hit["part_id"] not in self.doc.assembly.nodes:
            return None
        node = self.ctl.pick_target(hit["part_id"])
        return node if self.rules(node) else None

    def _face_holes(self, part_id: str, face: int) -> list:
        """Trous débouchant sur une face (repère de la pièce), lus une fois par geste."""
        key = (part_id, face)
        if key not in self._holes:
            try:
                topo = self.doc.provider.topology(self.doc.assembly.part(part_id))
                self._holes[key] = face_holes(topo, face)
            except Exception as exc:
                crashlog.log_exception("Aimant auto : trous de la face", exc, notify=False)
                self._holes[key] = []
        return self._holes[key]

    def _plane_holes(self, part_id: str, origin, normal) -> list:
        """Trous de la face d'une relation enregistrée, retrouvée par sa géométrie."""
        try:
            node = self.doc.assembly.node(part_id)
            if not isinstance(node, Part):
                return []
            fi = self.doc.provider.topology(node).find_coplanar_face(origin, normal)
            return self._face_holes(part_id, fi.index) if fi is not None else []
        except Exception as exc:
            crashlog.log_exception("Aimant auto : trous de la face support", exc, notify=False)
            return []

    def _items(self) -> list[ss.Item]:
        asm, prov = self.doc.assembly, self.doc.provider
        return [ss.Item(n.id, asm.world(n.id), prov.local_bounds(n)) for n in asm.nodes.values()
                if isinstance(n, Part) and n.id not in self.excluded and asm.is_visible(n.id)]

    def _supports(self, session: ss.SlideSession) -> None:
        """Rails DIN et baies de la scène, pour les reconnaître à l'approche sans lancer de rayon."""
        asm, prov = self.doc.assembly, self.doc.provider
        box = session.box
        for it in session.items:
            part = asm.part(it.id)
            info = prov.info(part)
            if ss.is_rail(info.name, info.category, info.reference, info.guide):
                session.rails.append((ss.rail_guide(it.id, it.bounds, info.guide), it.world))
            elif "rack" not in info.mount_rules and ss.fits_bay(it.bounds, box):
                session.bays.append((it.id, it.world, it.bounds))

    @staticmethod
    def _label_fits(label: str, rules: frozenset) -> bool:
        """La relation actuelle correspond à une règle de la pièce : son repère d'accroche est repris."""
        if label == ss.LABELS["rail"]:
            return "rail" in rules
        if label == ss.LABELS["rack"]:
            return "rack" in rules
        return bool(rules & ss.PLANE_RULES)

    def _mover(self, node) -> ss.Mover:
        prov = self.doc.provider
        rules = self.rules(node.id)
        bounds = prov.node_local_bounds(self.doc.assembly, node)
        rel = node.constraint
        info = prov.info(node) if isinstance(node, Part) else None
        anchors = info.anchors if info is not None else []
        pin = info.hole.nominal if info is not None and info.hole is not None else 0.0
        if isinstance(rel, SupportRelation) and self._label_fits(rel.label, rules):
            return ss.make_mover(rules, bounds, anchors, pin, (rel.moving_origin, rel.moving_normal, rel.moving_xdir), rel.angle, rel.flip)
        return ss.make_mover(rules, bounds, anchors, pin)  # boîtes englobantes, comme celles des voisins

    def _current_guide(self, node, mover: ss.Mover) -> tuple[ss.Guide, tuple] | None:
        """Guide de la relation actuelle de la pièce et sa position dessus : le geste repart de là, sans saut."""
        asm, prov = self.doc.assembly, self.doc.provider
        rel = node.constraint
        if not isinstance(rel, SupportRelation) or rel.target not in asm.nodes:
            return None
        rules = mover.rules
        if rel.label == ss.LABELS["rack"]:
            if "rack" not in rules:
                return None
            guide = ss.rack_guide(rel.target, prov.node_local_bounds(asm, asm.node(rel.target)), rel.plane_normal)
        elif rel.label == ss.LABELS["rail"]:
            if "rail" not in rules:
                return None
            guide = ss.Guide("rail", rel.target, rel.plane_origin, rel.plane_normal, rel.plane_u, tuple(rel.bounds))
        elif rules & ss.PLANE_RULES:
            guide = ss.Guide("plane", rel.target, rel.plane_origin, rel.plane_normal, rel.plane_u, tuple(rel.bounds))
            if "holes" in rules or mover.holes_only():
                ss.with_holes(guide, self._plane_holes(rel.target, rel.plane_origin, rel.plane_normal))
        else:
            return None
        seat = mover.for_kind(guide.kind).seat()
        local = tf.chain(tf.inverse(tf.mul(asm.world(rel.target), guide.frame())), asm.world(node.id), tf.inverse(seat))
        o = tf.get_translation(local)
        return guide, (o[0], o[1], o[2])

    # ================================================================ glissement d'une pièce posée
    def start(self, node_id: str, pos) -> bool:
        asm = self.doc.assembly
        node = asm.node(node_id)
        moved = C.moved_block(asm, [node_id]) | set(self.doc.dependents_closure([node_id]))
        self.excluded = {p.id for nid in moved for p in asm.parts_under(nid)}
        mover = self._mover(node)
        self._holes = {}
        self.start_world = asm.world(node_id)
        session = ss.SlideSession(mover, self._items(), self.start_world, self.ctl.settings.assembly.slide_gap,
                                  self.ctl.settings.assembly.rack_u_snap)
        self._supports(session)
        current = self._current_guide(node, mover)
        ray = display_ray(self.view.renderer, *self.view._display(pos))
        if current is not None:
            guide, position = current
            session.attach(guide, asm.world(guide.target), ray, position)
        self.session, self.node_id, self.uid = session, node_id, None
        self.followers = {pid: asm.world(pid) for pid in self.excluded}
        self.frame_ms.clear()
        return True

    def update(self, x: float, y: float) -> None:
        """Une image : nouvelle position de la pièce (ou de l'aperçu) sous le pointeur."""
        t0 = time.perf_counter()
        s = self.session
        s.edge_first = bool(QApplication.keyboardModifiers() & Qt.AltModifier) or bool(self.ctl.settings.assembly.snap_edges_first)
        ray = display_ray(self.view.renderer, x, y)
        if s.guide is None:
            self._look_for_guide(s, ray, x, y)
        res = s.follow(ray)
        self.frame_ms.append((time.perf_counter() - t0) * 1000.0)
        if self.uid is None:
            delta = tf.mul(res.world, tf.inverse(self.start_world))
            for pid, w in self.followers.items():
                self.view.scene.set_part_matrix(pid, tf.mul(delta, w))
        else:
            self.ghost.SetUserMatrix(to_vtk_matrix(res.world))
            self.ghost.SetVisibility(res.attached)
        lines = list(res.contacts) + list(res.targets)
        self.contact.GetMapper().SetInputData(lines_polydata(lines or _EMPTY))
        self.contact.SetVisibility(bool(lines))
        self.zone.GetMapper().SetInputData(quads_polydata(res.zones or _NO_QUAD))
        self.zone.SetVisibility(bool(res.zones))
        self.arrows.GetMapper().SetInputData(lines_polydata(res.arrows or _EMPTY))
        self.arrows.SetVisibility(bool(res.arrows))
        text, dims = res.text, []
        if res.attached and self.ctl.settings.assembly.live_dims:
            more, dims = s.live_dims()
            text = f"{text}\n{more}" if more else text
        self.dims.GetMapper().SetInputData(lines_polydata(dims or _EMPTY))
        self.dims.SetVisibility(bool(dims))
        self._label(text, x, y)
        self.view.request_render(moving=True)

    def _look_for_guide(self, s: ss.SlideSession, ray, x: float, y: float) -> None:
        found = s.probe(ray)
        if found is None and s.mover.rules & ss.PLANE_RULES:
            hit = self.view.scene.pick(*view_segment(self.view.renderer, x, y), exclude=self.excluded)
            info = self.view._face_info(hit) if hit is not None and hit["part_id"] in self.doc.assembly.nodes else None
            if info is not None and info.kind == "plane":
                holes = self._face_holes(hit["part_id"], hit["face"]) if "holes" in s.mover.rules else []
                guide = ss.plane_guide(hit["part_id"], hit["face"], info.center, info.normal, info.xdir, info.uv_bounds, holes)
                tw = self.doc.assembly.world(hit["part_id"])
                if guide.key() != s.released and s.accepts(guide, tw, ray):
                    found = (guide, tw)
            else:
                s.released = None
        if found is None:
            return
        guide, tw = found
        if self.node_id is not None and self.doc.would_cycle(self.node_id, guide.target):
            return
        s.attach(guide, tw, ray)

    def _label(self, text: str, x: float, y: float) -> None:
        dt = self.view.drag_text
        dt.SetInput(f" {text} ")
        left = x > 0.55 * self.view.renwin.GetSize()[0]
        tp = dt.GetTextProperty()
        tp.SetJustificationToRight() if left else tp.SetJustificationToLeft()
        dt.SetPosition(x - 18 if left else x + 18, max(4.0, y - 34))
        dt.SetVisibility(bool(text))

    def _hide(self) -> None:
        self.zone.SetVisibility(False)
        self.arrows.SetVisibility(False)
        self.contact.SetVisibility(False)
        self.ghost.SetVisibility(False)
        self.dims.SetVisibility(False)
        self.view.drag_text.SetVisibility(False)

    def relation_dict(self, s: ss.SlideSession, node_id: str | None) -> dict | None:
        """Relation à enregistrer ; sur le même support qu'avant, les bords de référence choisis sont gardés."""
        rel = s.relation(self.ctl.settings.assembly.edge_dim_mode)
        if rel is None:
            return None
        old = self.doc.assembly.node(node_id).constraint if node_id is not None else None
        if (isinstance(old, SupportRelation) and old.target == rel.target and old.label == rel.label
                and tf.dot(old.plane_normal, rel.plane_normal) > 1.0 - 1e-6
                and abs(tf.dot(tf.sub(old.plane_origin, rel.plane_origin), rel.plane_normal)) < 1e-6):
            kept = SupportRelation.from_dict(old.to_dict())
            kept.offset = rel.offset
            kept.du, kept.dv = kept.dims_from_uv(s.pu + tf.dot(tf.sub(rel.plane_origin, old.plane_origin), old.plane_u),
                                                 s.pv + tf.dot(tf.sub(rel.plane_origin, old.plane_origin), old.plane_v), s.box[:4])
            rel = kept
        return rel.to_dict()

    def abort(self) -> None:
        """Le document a changé sous le geste (annulation, rechargement) : on oublie le geste sans rien enregistrer."""
        self.session, self.node_id, self.uid = None, None, None
        self._hide()

    def finish(self, cancel: bool = False) -> None:
        s, node_id = self.session, self.node_id
        self.session, self.node_id = None, None
        self._hide()
        if s is None or node_id is None:
            return
        if cancel or node_id not in self.doc.assembly.nodes or tf.is_close(s.world, self.start_world, 1e-7):
            self.view.scene.update_matrices(self.doc)
            self.view.request_render()
            return
        label = s.label() if s.guide is not None else "Glisser (libre)"
        if not self.ctl.run(C.SlidePlace(node_id, s.world, self.relation_dict(s, node_id), label=f"Aimant auto : {label.lower()}")):
            self.view.scene.update_matrices(self.doc)  # refusé : l'aperçu revient à la position enregistrée
            self.view.request_render()

    # ================================================================ glisser-déposer depuis la bibliothèque
    def drag_move(self, uid: str, pos) -> None:
        if not self.enabled():
            return
        if self.uid != uid or self.session is None:
            d = self.doc.library.definition(uid) if self.doc.library is not None else None
            if d is None or not any(d.bbox):
                return
            bounds = tuple(d.bbox)
            mover = ss.make_mover(d.mount_rules, bounds, d.anchors)
            self.excluded = set()
            self._holes = {}
            session = ss.SlideSession(mover, self._items(), tf.identity(), self.ctl.settings.assembly.slide_gap,
                                      self.ctl.settings.assembly.rack_u_snap)
            self._supports(session)
            self.session, self.uid, self.node_id = session, uid, None
            self.ghost.GetMapper().SetInputData(lines_polydata(_box_edges(bounds)))
            self.frame_ms.clear()
        self.update(*self.view._display(pos))

    def drag_leave(self) -> None:
        if self.uid is not None:
            self.session, self.uid = None, None
            self._hide()
            self.view.request_render()

    def drop(self, uid: str, pos) -> bool:
        """Dépôt : inséré directement sur son guide (rail, baie, paroi) ; ``False`` sans guide sous le pointeur."""
        if not self.enabled():
            return False
        self.drag_move(uid, pos)
        s = self.session
        self.session, self.uid = None, None
        self._hide()
        if s is None or s.guide is None:
            return False
        rel = s.relation(self.ctl.settings.assembly.edge_dim_mode)
        cmd = C.InsertLibraryComponent(uid, s.world, relation=rel.to_dict(), label=f"Insérer : {s.label().lower()}")
        if self.ctl.run(cmd):
            self.ctl.select([cmd.created_id])
        return True
