"""Snap & Slide dans la vue 3D : glissement guidé à la souris, aperçu du dépôt d'un composant de la bibliothèque.

La logique (guides, juxtaposition, crans U) est dans :mod:`src.core.snapslide` ; ce module ne fait que relier la souris,
le lancer de rayon et l'affichage. Une image de glissement ne fait ni maillage ni ``sync`` : la session a lu les boîtes
des voisins une fois pour toutes au début du geste.
"""
from __future__ import annotations

import time

from vtkmodules.vtkRenderingCore import vtkActor, vtkPolyDataMapper

from ..core import commands as C
from ..core import snapslide as ss
from ..core import transform as tf
from ..core.assembly import Part
from ..core.constraints import SupportRelation
from ..render.camera import display_ray, view_segment
from ..render.vtk_utils import lines_polydata, to_vtk_matrix

CONTACT_COLOR = (0.10, 0.78, 0.30)
GHOST_COLOR = (0.95, 0.62, 0.05)
_EMPTY = [((0.0, 0.0, 0.0), (0.0, 0.0, 0.0))]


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
    def behavior(self, node_id: str) -> str:
        node = self.doc.assembly.node(node_id)
        if isinstance(node, Part):
            return self.doc.provider.info(node).mount_behavior
        return "surface_2d" if isinstance(node.constraint, SupportRelation) else "free"

    def candidate(self, hit) -> str | None:
        """Pièce (ou groupe rigide) qu'un glissement depuis ``hit`` déplacerait ; ``None`` si le mode est coupé."""
        if not self.enabled() or hit is None or hit["part_id"] not in self.doc.assembly.nodes:
            return None
        node = self.ctl.pick_target(hit["part_id"])
        return node if self.behavior(node) != "free" else None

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
            elif info.mount_behavior != "rack_slot" and ss.fits_bay(it.bounds, box):
                session.bays.append((it.id, it.world, it.bounds))

    def _mover(self, node) -> ss.Mover:
        prov = self.doc.provider
        behavior = self.behavior(node.id)
        bounds = prov.node_local_bounds(self.doc.assembly, node)
        rel = node.constraint
        expected = {"rail_1d": ss.LABELS["rail"], "rack_slot": ss.LABELS["rack"]}.get(behavior)
        if isinstance(rel, SupportRelation) and (expected is None or rel.label == expected):
            mover = ss.Mover(behavior, (rel.moving_origin, rel.moving_normal, rel.moving_xdir), bounds, rel.angle, rel.flip)
        else:
            anchors = prov.info(node).anchors if isinstance(node, Part) else []
            mover = ss.Mover(behavior, ss.default_frame(behavior, bounds, anchors), bounds)
        return mover  # boîtes englobantes, comme celles des voisins : deux pièces identiques se touchent exactement

    def _current_guide(self, node, mover: ss.Mover) -> tuple[ss.Guide, tuple] | None:
        """Guide de la relation actuelle de la pièce et sa position dessus : le geste repart de là, sans saut."""
        asm, prov = self.doc.assembly, self.doc.provider
        rel = node.constraint
        if not isinstance(rel, SupportRelation) or rel.target not in asm.nodes:
            return None
        if mover.behavior == "rack_slot" and rel.label == ss.LABELS["rack"]:
            guide = ss.rack_guide(rel.target, prov.node_local_bounds(asm, asm.node(rel.target)), rel.plane_normal)
        elif mover.behavior == "rail_1d" and rel.label == ss.LABELS["rail"]:
            guide = ss.Guide("rail", rel.target, rel.plane_origin, rel.plane_normal, rel.plane_u, tuple(rel.bounds))
        elif mover.behavior == "surface_2d":
            guide = ss.Guide("plane", rel.target, rel.plane_origin, rel.plane_normal, rel.plane_u, tuple(rel.bounds))
        else:
            return None
        local = tf.chain(tf.inverse(tf.mul(asm.world(rel.target), guide.frame())), asm.world(node.id), tf.inverse(mover.seat()))
        o = tf.get_translation(local)
        return guide, (o[0], o[1], o[2])

    # ================================================================ glissement d'une pièce posée
    def start(self, node_id: str, pos) -> bool:
        asm = self.doc.assembly
        node = asm.node(node_id)
        moved = C.moved_block(asm, [node_id]) | set(self.doc.dependents_closure([node_id]))
        self.excluded = {p.id for nid in moved for p in asm.parts_under(nid)}
        mover = self._mover(node)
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
        self.contact.GetMapper().SetInputData(lines_polydata(res.contacts or _EMPTY))
        self.contact.SetVisibility(bool(res.contacts))
        self._label(res.text, x, y)
        self.view.request_render(moving=True)

    def _look_for_guide(self, s: ss.SlideSession, ray, x: float, y: float) -> None:
        found = s.probe(ray)
        if found is None and s.mover.behavior == "surface_2d":
            hit = self.view.scene.pick(*view_segment(self.view.renderer, x, y), exclude=self.excluded)
            info = self.view._face_info(hit) if hit is not None and hit["part_id"] in self.doc.assembly.nodes else None
            if info is not None and info.kind == "plane":
                guide = ss.plane_guide(hit["part_id"], hit["face"], info.center, info.normal, info.xdir, info.uv_bounds)
                if guide.key() != s.released:
                    found = (guide, self.doc.assembly.world(hit["part_id"]))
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
        self.contact.SetVisibility(False)
        self.ghost.SetVisibility(False)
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
        label = ss.LABELS[s.guide.kind] if s.guide is not None else "Glisser (libre)"
        self.ctl.run(C.SlidePlace(node_id, s.world, self.relation_dict(s, node_id), label=f"Snap & Slide : {label.lower()}"))

    # ================================================================ glisser-déposer depuis la bibliothèque
    def drag_move(self, uid: str, pos) -> None:
        if not self.enabled():
            return
        if self.uid != uid or self.session is None:
            d = self.doc.library.definition(uid) if self.doc.library is not None else None
            if d is None or not any(d.bbox):
                return
            bounds = tuple(d.bbox)
            mover = ss.Mover(d.mount_behavior, ss.default_frame(d.mount_behavior, bounds, d.anchors), bounds)
            self.excluded = set()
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
        cmd = C.InsertLibraryComponent(uid, s.world, relation=rel.to_dict(), label=f"Insérer : {ss.LABELS[s.guide.kind].lower()}")
        if self.ctl.run(cmd):
            self.ctl.select([cmd.created_id])
        return True
