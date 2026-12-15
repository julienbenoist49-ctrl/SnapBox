"""Mode « Usinage / Perçage » du viewport : empreinte en direct sur la face, cotes aux bords, validation.

Les quatre arêtes de référence sont nommées sur la face et se cliquent pour changer l'origine des cotes. Les cotes d'un
usinage enregistré réapparaissent dès qu'il est sélectionné dans l'arborescence (``peek``), et se modifient de même.

La géométrie vient de :mod:`src.core.workshop` ; ce module ne fait que la dessiner et traduire les gestes.
"""
from __future__ import annotations

from PySide6.QtCore import QObject, Signal
from vtkmodules.vtkCommonCore import vtkPoints
from vtkmodules.vtkCommonDataModel import vtkCellArray, vtkPolyData
from vtkmodules.vtkFiltersCore import vtkTriangleFilter
from vtkmodules.vtkRenderingCore import vtkActor, vtkPolyDataMapper, vtkTextActor

from ..core import commands as C
from ..core import crashlog
from ..core import transform as tf
from ..core.workshop import EDGE_NAMES, EDGES, MachiningSession, ToolSpec
from ..render.camera import display_ray, ray_plane, world_per_pixel, world_to_display
from ..render.vtk_utils import lines_polydata, text_hit, to_vtk_matrix

FILL = (0.95, 0.35, 0.10)
OUTLINE = (0.80, 0.12, 0.05)
INVALID = (0.55, 0.55, 0.58)
DIM = (0.10, 0.34, 0.86)
DIM_SECONDARY = (0.42, 0.48, 0.58)
EDGE_IDLE = (0.40, 0.46, 0.55)
EDGE_HOVER = (0.98, 0.55, 0.05)
MAGNET_PX = 7.0
EDGE_PX = 6.0  # distance de clic autour d'une arête
TAG_GAP_PX = 20.0  # étiquette d'arête : à l'extérieur de la face


def _loop(points) -> list[tuple]:
    return [(points[i], points[(i + 1) % len(points)]) for i in range(len(points))]


def _filled(polygons) -> vtkPolyData:
    pts, cells = vtkPoints(), vtkCellArray()
    for poly in polygons:
        cells.InsertNextCell(len(poly))
        for p in poly:
            cells.InsertCellPoint(pts.InsertNextPoint(*p))
    pd = vtkPolyData()
    pd.SetPoints(pts)
    pd.SetPolys(cells)
    tri = vtkTriangleFilter()  # contours concaves (encoches)
    tri.SetInputData(pd)
    tri.Update()
    return tri.GetOutput()


def _dimension(d: dict, frame, tick: float) -> list[tuple]:
    """Ligne de cote et ses deux traits d'arrêt."""
    a, b = d["start"], d["end"]
    side = tf.scale(frame.ydir if d["edge"] in ("left", "right") else frame.xdir, tick)
    return [(a, b)] + [(tf.add(p, side), tf.sub(p, side)) for p in (a, b)]


class MachiningMode(QObject):
    changed = Signal()  # réglage, position ou face : le panneau et la barre se resynchronisent

    def __init__(self, viewport):
        super().__init__(viewport)
        self.vp = viewport
        self.ctl = viewport.ctl
        self.spec = ToolSpec(fit=self.ctl.settings.fabrication.hole_fit)
        self.anchor: tuple[int, int] = (0, 0)
        self.from_border = False
        self.session: MachiningSession | None = None
        self.peeked: MachiningSession | None = None  # usinage enregistré dont on montre les cotes, sans ouvrir l'atelier
        self.hover_edge: str | None = None
        self.creator = None  # créateur de formes, ouvert à la demande
        self.fill = self._actor(FILL, 0.45)
        self.outline = self._actor(OUTLINE, 1.0, 3.0)
        self.body = self._actor(OUTLINE, 0.45, 1.2)
        self.dims = self._actor(DIM, 1.0, 1.8)
        self.edges = self._actor(DIM, 1.0, 4.5)  # arêtes d'où partent les cotes
        self.edges_idle = self._actor(EDGE_IDLE, 0.8, 2.0)
        self.edge_hover = self._actor(EDGE_HOVER, 1.0, 5.0)
        self.anchor_mark = self._actor((0.05, 0.60, 0.25), 1.0, 3.0)
        self.actors = (self.fill, self.body, self.edges_idle, self.edges, self.edge_hover, self.dims, self.outline, self.anchor_mark)
        self.labels = {edge: self._text(15) for edge in EDGES}
        self._label_points: dict[str, tf.Vec] = {}
        self.tags = {edge: self._text(12) for edge in EDGES}
        self._edge_ends: dict[str, tuple[tf.Vec, tf.Vec]] = {}
        for edge, tag in self.tags.items():
            tag.SetInput(f" {EDGE_NAMES[edge]} ")

    def _text(self, size: int) -> vtkTextActor:
        t = vtkTextActor()
        p = t.GetTextProperty()
        p.SetFontSize(size)
        p.SetBold(True)
        p.SetColor(1.0, 1.0, 1.0)
        p.SetBackgroundOpacity(0.94)
        p.SetJustificationToCentered()
        p.SetVerticalJustificationToCentered()
        t.SetVisibility(False)
        self.vp.overlay.AddActor2D(t)
        return t

    def _actor(self, color, opacity: float, width: float = 1.0) -> vtkActor:
        a = vtkActor()
        a.SetMapper(vtkPolyDataMapper())
        p = a.GetProperty()
        p.SetColor(*color)
        p.SetOpacity(opacity)
        p.SetLineWidth(width)
        p.LightingOff()
        a.PickableOff()
        a.SetVisibility(False)
        self.vp.overlay.AddActor(a)
        return a

    # ---------------------------------------------------------------- cycle de vie
    @property
    def active(self) -> bool:
        return self.session is not None

    @property
    def shown(self) -> MachiningSession | None:
        """Session dessinée : celle de l'atelier, sinon l'usinage sélectionné dans l'arborescence."""
        return self.session or self.peeked

    @property
    def measured(self) -> str:
        """Ce que cotent les lignes : ``center``, ``border`` (bord extérieur) ou ``corner`` (point choisi à la main)."""
        s = self.shown
        anchor, border = (s.anchor, s.from_border) if s is not None else (self.anchor, self.from_border)
        return "border" if border else "center" if tuple(anchor) == (0, 0) else "corner"

    @property
    def doc(self):
        return self.ctl.document

    def start(self, part_id: str, face: int) -> bool:
        """Ouvre l'atelier sur une face plane : caméra de face, autres pièces estompées."""
        try:
            s = MachiningSession.on_face(self.doc, part_id, face, self.spec)
        except (ValueError, IndexError, KeyError) as exc:
            self.ctl.alert(f"Usinage : {exc if isinstance(exc, ValueError) else 'face introuvable'}")
            return False
        s.measure_from(True) if self.from_border else s.set_anchor(self.anchor)
        self._open(s)
        return True

    def edit(self, part_id: str, op_id: str) -> bool:
        """Rouvre une opération enregistrée avec tous ses réglages."""
        s = MachiningSession.from_op(self.doc, part_id, op_id)
        if s is None:
            return False
        self.spec, self.anchor, self.from_border = s.spec, s.anchor, s.from_border
        self._open(s)
        return True

    def peek(self, part_id: str, op_id: str) -> None:
        """Affiche les cotes d'un usinage enregistré sans quitter l'outil courant ni bouger la caméra."""
        if self.session is not None:
            return
        self.peeked = MachiningSession.from_op(self.doc, part_id, op_id) if op_id and part_id in self.doc.assembly.nodes else None
        self.vp._highlight_selection()
        self.update()

    def unpeek(self) -> None:
        if self.peeked is not None:
            self.peeked = None
            self.update()

    def _open(self, session: MachiningSession) -> None:
        self.session, self.peeked = session, None
        asm = self.doc.assembly
        self.vp.explode_slider.setValue(0)
        self.vp.scene.set_ghosted([p.id for p in asm.parts() if p.id != session.part_id])
        self.ctl.select([session.part_id])
        self.vp._highlight_selection()
        self.face_view()
        self.update()

    def face_view(self) -> None:
        """Caméra perpendiculaire à la face, cadrée sur la pièce."""
        s = self.session
        if s is None:
            return
        asm = self.doc.assembly
        m = asm.world(s.part_id)
        b = self.doc.provider.world_bounds(asm, asm.part(s.part_id))
        self.vp.view_normal_to(tf.normalize(tf.apply_vector(m, s.frame.normal)), tf.normalize(tf.apply_vector(m, s.frame.xdir)),
                               (b[0], b[3], b[1], b[4], b[2], b[5]))

    def stop(self) -> None:
        if self.session is not None and self.session.op_id is not None:
            self.anchor, self.from_border = (0, 0), False  # les réglages d'une opération rouverte ne s'imposent pas à la suivante
        self.session = self.peeked = None
        self.spec = ToolSpec.from_dict(self.spec.to_dict())
        self.vp.scene.set_ghosted([])
        self.vp._highlight_selection()
        self._hide()
        self.changed.emit()

    def _hide(self) -> None:
        for a in (*self.actors, *self.labels.values(), *self.tags.values()):
            a.SetVisibility(False)
        self._label_points, self._edge_ends, self.hover_edge = {}, {}, None

    def on_document_changed(self) -> None:
        """Annulation, suppression, autre commande : la session continue si sa face existe encore."""
        s = self.session
        if s is None:
            if self.peeked is not None:
                self.peek(self.peeked.part_id, self.peeked.op_id)  # l'opération a pu bouger, ou disparaître
            return
        if not s.resync(self.doc):
            self.stop()
            self.ctl.status("La face en cours d'usinage n'existe plus : cliquez une autre face plane", 6000)
            return
        self.vp.scene.set_ghosted([p.id for p in self.doc.assembly.parts() if p.id != s.part_id])
        self.update()

    # ---------------------------------------------------------------- réglages (barre et panneau)
    def set_tool_values(self, **changes) -> None:
        if self.session is not None:
            self.session.edit(**changes)
        else:
            for k, v in changes.items():
                setattr(self.spec, k, v)
            if {"hole_mode", "size", "fit"} & set(changes):
                self.spec.apply_standard()
        self.update()

    def set_anchor(self, anchor) -> None:
        self.anchor, self.from_border = tuple(anchor), False
        if self.session is not None:
            self.session.choose_anchor(self.anchor)
        self.update()

    def measure_from(self, border: bool) -> None:
        """Bascule les cotes entre le centre de la découpe et son bord extérieur."""
        self.from_border, self.anchor = bool(border), (0, 0)
        s = self.shown
        if s is not None:
            s.measure_from(border)
            self.anchor = s.anchor if s is self.session else self.anchor
        self._commit_peek("Point coté de l'usinage")
        self.update()

    def open_creator(self, tab: int | None = None) -> None:
        """Créateur de formes : la forme validée devient l'outil de découpe courant."""
        from .shape_creator import ShapeCreator

        spec = self.session.spec if self.session is not None else self.spec
        if self.creator is None:
            self.creator = ShapeCreator(lambda: self.ctl.library.shapes, self.vp.window())
            self.creator.shapeReady.connect(self._use_shape)
            self.creator.libraryEdited.connect(self.ctl.shapesChanged)
        self.creator.start(spec.profile, spec.profile_name, "origin" if spec.profile else "center", tab)

    def use_shared(self, uid: str) -> None:
        """Forme partagée choisie en un clic dans le panneau."""
        shape = self.ctl.library.shapes.get(uid)
        if shape is None:
            self.ctl.alert("Cette forme n'existe plus dans le dossier partagé : actualisez la liste")
            return
        self._use_shape(shape.placed(), shape.name)

    @crashlog.guarded("Forme spécifique")
    def _use_shape(self, contours, name: str) -> None:
        if self.vp.tool != "drill":
            self.vp.set_tool("drill")
        self.set_tool_values(shape="profile", profile=[list(c) for c in contours], profile_name=name)

    def set_position(self, axis: str, value: float) -> None:
        if self.session is not None:
            setattr(self.session, axis, float(value))
            self.session.placed = True
            self.update()

    def set_reference(self, axis: str, ref: str) -> None:
        s = self.shown
        if s is not None:
            s.set_reference(axis, ref)
            if s is self.session:
                self.anchor = s.anchor
            self._commit_peek("Arête de référence de l'usinage")
            self.update()

    def choose_edge(self, edge: str) -> None:
        """Clic sur une arête de la face (ou son nom) : les cotes de cet axe partent désormais d'elle."""
        self.set_reference(*EDGES[edge])
        self.ctl.status(f"Cotes mesurées depuis l'arête : {EDGE_NAMES[edge].lower()}", 3000)

    def set_edge_distance(self, edge: str, value: float) -> bool:
        """Impose une cote ; un usinage seulement sélectionné est enregistré aussitôt. Faux si la cote est refusée."""
        s = self.shown
        if s is None:
            return False
        s.set_distance(edge, float(value))
        s.placed = True
        if s is self.session:
            self.anchor = s.anchor
        ok = self._commit_peek("Recoter l'usinage")
        self.update()
        return ok

    def preview_edge_distance(self, edge: str, value: float) -> None:
        """Pendant la frappe dans le champ de cote : l'empreinte suit, rien n'est encore enregistré."""
        if self.shown is not None:
            self.shown.set_distance(edge, float(value))
            self.update()

    def position_state(self):
        s = self.shown
        return (s, s.u, s.v, s.ref_u, s.ref_v, s.anchor) if s is not None else None

    def restore_position(self, state) -> None:
        if state is not None and state[0] is self.shown:
            s, s.u, s.v, s.ref_u, s.ref_v, s.anchor = state
            self.update()

    def _commit_peek(self, label: str) -> bool:
        s = self.peeked
        if s is None or self.session is not None:
            return True
        ok = bool(self.ctl.run(C.UpdateOp(s.part_id, s.op_id, s.changes(), label=label)))
        if self.peeked is s:  # commande refusée ou sans effet : on relit la position enregistrée
            self.peek(s.part_id, s.op_id)
        return ok

    def set_repeat(self, count: int, pitch: float, axis: str) -> None:
        if self.session is not None:
            self.session.count, self.session.pitch, self.session.repeat_axis = int(count), float(pitch), axis
            self.update()

    def center_on_face(self, axis: str | None = None) -> None:
        """Centre la *forme* (et non son point d'ancrage) sur la face."""
        s = self.session
        if s is None:
            return
        (mu, mv), (du, dv) = s.middle(), s.anchor_offset()
        if axis in (None, "u"):
            s.u = mu + du
        if axis in (None, "v"):
            s.v = mv + dv
        s.placed = True
        self.update()

    def errors(self) -> list[str]:
        return (self.session.spec if self.session else self.spec).errors()

    @property
    def ready(self) -> bool:
        return self.session is not None and self.session.placed and not self.errors()

    def apply(self) -> bool:
        s = self.session
        if s is None:
            return False
        if not s.placed:
            self.ctl.alert("Usinage : cliquez d'abord la position sur la face, ou saisissez ses cotes")
            return False
        try:
            if s.op_id is not None:
                ok = self.ctl.run(C.UpdateOp(s.part_id, s.op_id, s.changes(), label="Modifier l'usinage"))
                self.vp.set_tool("select")  # même sans changement : la modification est terminée
                return ok
            ops = s.build_ops()
            ok = self.ctl.run(C.AddOps(s.part_id, ops, label=ops[0].label if len(ops) == 1 else f"{len(ops)} × {s.spec.describe()}"))
        except ValueError as exc:
            self.ctl.alert(str(exc))
            return False
        if ok and self.session is not None:
            self.session.placed = False  # prêt pour l'usinage suivant, mêmes réglages
            self.session.count = 1
            self.ctl.status("Usinage enregistré — placez le suivant, ou quittez l'outil (Échap)", 5000)
            self.update()
        return ok

    # ---------------------------------------------------------------- pointeur
    def local_point(self, x: float, y: float) -> tf.Vec | None:
        """Point de la face sous le pointeur (intersection avec son plan : valable au-dessus d'un trou existant)."""
        s = self.session
        if s is None:
            return None
        m = self.doc.assembly.world(s.part_id)
        o, d = display_ray(self.vp.renderer, x, y)
        p = ray_plane(o, d, tf.apply_point(m, s.frame.origin), tf.normalize(tf.apply_vector(m, s.frame.normal)))
        return tf.apply_point(tf.inverse(m), p) if p is not None else None

    def follow(self, x: float, y: float, free: bool = False) -> bool:
        s = self.session
        p = self.local_point(x, y)
        if s is None or p is None:
            return False
        u, v = s.frame.to_uv(p)
        umin, umax, vmin, vmax = s.frame.bounds
        a0, a1, b0, b1 = s.extents()
        if not (umin - (a1 - a0) <= u <= umax + (a1 - a0) and vmin - (b1 - b0) <= v <= vmax + (b1 - b0)):
            return False  # loin de la pièce : l'empreinte reste où elle est
        wpp = world_per_pixel(self.vp.renderer, p) * self.vp._ratio()
        s.follow(p, 0.0 if free else self.ctl.settings.assembly.translate_step, 0.0 if free else MAGNET_PX * wpp)
        self.update()
        return True

    def footprint_contains(self, x: float, y: float) -> bool:
        s = self.session
        p = self.local_point(x, y)
        if s is None or p is None or not s.placed:
            return False
        u, v = s.frame.to_uv(p)
        cu, cv = s.center()
        a0, a1, b0, b1 = s.extents()
        pad = 4.0 * world_per_pixel(self.vp.renderer, p) * self.vp._ratio()
        return a0 - pad <= u - cu <= a1 + pad and b0 - pad <= v - cv <= b1 + pad

    def same_face(self, part_id: str, info) -> bool:
        s = self.session
        if s is None or part_id != s.part_id or info is None or info.kind != "plane":
            return False
        return tf.dot(info.normal, s.frame.normal) > 0.9999 and abs(tf.dot(tf.sub(info.center, s.frame.origin), s.frame.normal)) < 1e-3

    def _text_at(self, actors: dict, x: float, y: float) -> str | None:
        return next((edge for edge, actor in actors.items() if text_hit(actor, self.vp.overlay, x, y, 4.0)), None)

    def label_at(self, x: float, y: float) -> str | None:
        """Cote sous le pointeur (clic : saisie de sa valeur). Pas avant la pose : l'empreinte suit alors la souris, et ses
        cotes, qui la suivent aussi, arrêteraient le mouvement ou voleraient le clic qui doit la poser."""
        s = self.shown
        return self._text_at(self.labels, x, y) if s is not None and s.placed else None

    def edge_at(self, x: float, y: float) -> str | None:
        """Arête de référence sous le pointeur : son nom, ou la ligne elle-même quand l'empreinte est déjà posée (pendant
        la pose, un clic près d'un bord doit poser l'empreinte, pas changer de référence)."""
        tag = self._text_at(self.tags, x, y)
        s = self.shown
        if tag is not None or s is None or not s.placed:
            return tag
        best = None
        for edge, (a, b) in self._edge_ends.items():
            p, q = world_to_display(self.vp.renderer, a), world_to_display(self.vp.renderer, b)
            dx, dy = q[0] - p[0], q[1] - p[1]
            k = max(0.0, min(1.0, ((x - p[0]) * dx + (y - p[1]) * dy) / max(dx * dx + dy * dy, 1e-9)))
            d = ((p[0] + k * dx - x) ** 2 + (p[1] + k * dy - y) ** 2) ** 0.5
            if d <= EDGE_PX * self.vp._ratio() and (best is None or d < best[0]):
                best = (d, edge)
        return best[1] if best else None

    def set_hover(self, edge: str | None) -> bool:
        if edge == self.hover_edge:
            return False
        self.hover_edge = edge
        self._style_edges()
        return True

    def edge_value(self, edge: str) -> float:
        return next(d["value"] for d in self.shown.dimension_lines() if d["edge"] == edge)

    # ---------------------------------------------------------------- dessin
    @crashlog.guarded("Aperçu de l'usinage")
    def update(self) -> None:
        """Redessine l'empreinte et les cotes, puis prévient la barre et le panneau."""
        s = self.shown
        if s is None:
            self._hide()
            self.changed.emit()
            self.vp.request_render()
            return
        editing = s is self.session
        m = self.doc.assembly.world(s.part_id)
        vm = to_vtk_matrix(m)
        g = s.preview()
        valid = not s.spec.errors()
        self.fill.GetMapper().SetInputData(_filled(g["fills"]))
        self.outline.GetMapper().SetInputData(lines_polydata([seg for o in g["outlines"] for seg in _loop(o)]))
        self.body.GetMapper().SetInputData(lines_polydata([seg for b in g["bottom"] for seg in _loop(b)] + g["sides"]))
        self.fill.GetProperty().SetColor(*(FILL if valid else INVALID))
        self.outline.GetProperty().SetColor(*(OUTLINE if valid else INVALID))
        lines = s.dimension_lines()
        drawn = [d for d in lines if editing or d["primary"]]  # usinage sélectionné : seulement ses cotes X et Y
        self.dims.GetMapper().SetInputData(lines_polydata([seg for d in drawn for seg in _dimension(d, s.frame, self._tick(m, d))]))
        self._edge_ends = {d["edge"]: (tf.apply_point(m, d["edge_a"]), tf.apply_point(m, d["edge_b"])) for d in lines}
        self._edge_lines = {d["edge"]: (d["edge_a"], d["edge_b"]) for d in lines}
        self._references = {d["edge"] for d in lines if d["primary"]}
        self._draw_anchor(g["anchor"], m)
        for a in self.actors:
            a.SetUserMatrix(vm)
            a.SetVisibility(editing or a not in (self.fill, self.body, self.anchor_mark))
        self._style_edges()
        self._label_points = {}
        for t in self.labels.values():
            t.SetVisibility(False)
        for d in drawn:
            t = self.labels[d["edge"]]
            t.SetInput(f" {d['value']:.2f} ")
            t.GetTextProperty().SetBackgroundColor(*(DIM if d["primary"] else DIM_SECONDARY))
            t.SetVisibility(True)
            self._label_points[d["edge"]] = tf.apply_point(m, tuple((a + b) / 2.0 for a, b in zip(d["start"], d["end"])))
        self.update_labels()
        self.changed.emit()
        self.vp.request_render()

    def _tick(self, m: tf.Mat, d: dict) -> float:
        return 5.0 * world_per_pixel(self.vp.renderer, tf.apply_point(m, d["start"])) * self.vp._ratio()

    def _style_edges(self) -> None:
        """Arêtes de référence en bleu épais, les autres en gris : on voit d'où partent les cotes et ce qui se clique."""
        if not self._edge_ends:
            return
        lines, refs, hover = self._edge_lines, self._references, self.hover_edge
        self.edges.GetMapper().SetInputData(lines_polydata([seg for e, seg in lines.items() if e in refs]))
        self.edges_idle.GetMapper().SetInputData(lines_polydata([seg for e, seg in lines.items() if e not in refs]))
        self.edge_hover.GetMapper().SetInputData(lines_polydata([lines[hover]] if hover in lines else [(next(iter(lines.values()))[0],) * 2]))
        self.edge_hover.SetVisibility(hover in lines)
        for edge, tag in self.tags.items():
            tag.GetTextProperty().SetBackgroundColor(*(EDGE_HOVER if edge == hover else DIM if edge in refs else EDGE_IDLE))
            tag.SetVisibility(True)

    def _draw_anchor(self, p: tf.Vec, m: tf.Mat) -> None:
        """Repère du point de référence : losange et croix, de taille constante à l'écran."""
        s = self.shown
        r = 8.0 * world_per_pixel(self.vp.renderer, tf.apply_point(m, p)) * self.vp._ratio()
        x, y = tf.scale(s.frame.xdir, r), tf.scale(s.frame.ydir, r)
        pts = [tf.add(p, x), tf.add(p, y), tf.sub(p, x), tf.sub(p, y)]
        self.anchor_mark.GetMapper().SetInputData(lines_polydata(_loop(pts) + [(pts[0], pts[2]), (pts[1], pts[3])]))

    def update_labels(self) -> None:
        """Replace à l'écran les cotes (au milieu de leur ligne) et le nom des arêtes (juste à l'extérieur de la face)."""
        if self.shown is None:
            return
        ren = self.vp.renderer
        for edge, p in self._label_points.items():
            d = world_to_display(ren, p)
            self.labels[edge].SetPosition(d[0], d[1])
        if not self._edge_ends:
            return
        mids = {e: world_to_display(ren, tuple((u + v) / 2.0 for u, v in zip(a, b))) for e, (a, b) in self._edge_ends.items()}
        cx, cy = (sum(p[i] for p in mids.values()) / 4.0 for i in (0, 1))
        w, h = ren.GetSize()
        gap = TAG_GAP_PX * self.vp._ratio()
        for edge, (x, y, _z) in mids.items():
            dx, dy = x - cx, y - cy
            n = max((dx * dx + dy * dy) ** 0.5, 1e-6)
            reach = gap * (1.0 + abs(dx) / n * 0.9)  # un nom posé à côté d'une arête verticale demande plus de place
            self.tags[edge].SetPosition(min(max(x + dx / n * reach, 36.0), w - 36.0), min(max(y + dy / n * reach, 14.0), h - 14.0))
