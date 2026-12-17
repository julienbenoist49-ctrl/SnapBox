"""Contrôleur applicatif : relie le document (cœur, sans Qt) aux vues PySide6 par signaux."""
from __future__ import annotations

import time
from pathlib import Path

from PySide6.QtCore import QObject, QTimer, Signal

from ..core import bodies as bd
from ..core import commands as C
from ..core import crashlog
from ..core import geometry as geo
from ..core import placement
from ..core import transform as tf
from ..core.assembly import Group, Part
from ..core.document import Document
from ..core.library import Library
from ..core.meshing import MeshStore
from ..core.paths import APP_VERSION, get_app_root, get_cache_dir
from ..core.project import SASM_EXT, SASMZ_EXT, load_sasm, open_sasmz, pack_and_go, save_sasm
from ..core.settings import Settings, save_settings
from ..core.worker import Worker


class Controller(QObject):
    documentChanged = Signal(object)      # commande ou None
    documentReset = Signal()
    selectionChanged = Signal(list)
    opSelected = Signal(str, str)         # part_id, op_id
    bodySelected = Signal(str, str)       # part_id, sous-corps d'un composant composé
    libraryChanged = Signal(set)
    shapesChanged = Signal()              # formes de découpe partagées (.sshp)
    settingsChanged = Signal()
    statusMessage = Signal(str, int)
    errorRaised = Signal(str, str)        # titre, message (boîte : fichiers, réseau)
    alertRaised = Signal(str)             # alerte discrète dans la barre d'état
    titleChanged = Signal(str)
    toolRequested = Signal(str)           # "select" | "mate" | "drill" | "measure"
    centerFaceChanged = Signal()          # paroi de référence du centrage choisie ou rendue

    def __init__(self, settings: Settings, library: Library):
        super().__init__()
        self.settings = settings
        self.library = library
        self.document = Document(library, settings, MeshStore(get_cache_dir() / "meshes"))
        self.document.listeners.append(self._on_document_event)
        self.selection: list[str] = []
        self.center_face: tuple | None = None  # (pièce, origine, normale, axe x, bornes uv) ; None = paroi support
        self.worker = Worker()  # processus de calcul des exports, démarré à la première demande
        self._body: tuple[str, str] | None = None
        self.bodySelected.connect(lambda pid, bid: setattr(self, "_body", (pid, bid) if bid else None))
        self.autosave_timer = QTimer(self)
        self.autosave_timer.timeout.connect(self.autosave)
        self.configure_autosave()
        self.last_autosave = 0.0

    # ---------------------------------------------------------------- notifications
    def _on_document_event(self, event: str, payload) -> None:
        if event == "reset":
            self.selection = []
            self.center_face = None
            self.documentReset.emit()
            self.selectionChanged.emit([])
        else:
            self.selection = [s for s in self.selection if s in self.document.assembly.nodes]
            self.documentChanged.emit(payload)
        self.titleChanged.emit(self.window_title())

    def window_title(self) -> str:
        name = self.document.path.name if self.document.path else self.document.assembly.name
        star = " *" if self.document.modified else ""
        return f"{name}{star} — SnapBox {APP_VERSION}"  # plusieurs versions peuvent être ouvertes côte à côte

    def status(self, text: str, ms: int = 4000) -> None:
        self.statusMessage.emit(text, ms)

    def error(self, title: str, message: str) -> None:
        self.errorRaised.emit(title, message)

    def alert(self, text: str) -> None:
        """Message d'alerte non bloquant : l'utilisateur garde la main sur la scène."""
        self.alertRaised.emit(text)

    # ---------------------------------------------------------------- commandes
    def run(self, command: C.Command, quiet: bool = False) -> bool:
        try:
            changed = self.document.execute(command)
        except C.CommandError as exc:
            self.alert(f"{getattr(command, 'label', 'Commande')} : {exc}")
            return False
        except Exception as exc:  # erreurs géométriques imprévues : l'état est restauré par la pile
            label = getattr(command, "label", "Commande")
            crashlog.log_exception(label, exc, notify=False)
            self.alert(f"{label} : {crashlog.summary(exc)} — modification annulée, détails dans crash.log")
            return False
        if changed and not quiet:
            self.status(command.label)
        return changed

    def replace_last(self, previous: C.Command, command: C.Command) -> bool:
        """Rejoue la dernière commande avec d'autres options : une seule étape reste dans l'historique."""
        if self.document.stack.last_command is not previous:
            self.alert("L'alignement n'est plus la dernière action : refaites les deux clics pour le modifier")
            return False
        self.document.undo()
        if self.run(command):
            return True
        self.document.redo()
        self.document.stack.last_command = previous
        return False

    @crashlog.guarded("Annuler")
    def undo(self) -> None:
        label = self.document.stack.undo_label
        if self.document.undo():
            self.status(f"Annulé : {label}")

    @crashlog.guarded("Rétablir")
    def redo(self) -> None:
        label = self.document.stack.redo_label
        if self.document.redo():
            self.status(f"Rétabli : {label}")

    # ---------------------------------------------------------------- sélection
    def select(self, ids: list[str], add: bool = False, again: bool = False) -> None:
        """``again`` : signale la sélection même inchangée (retour d'un usinage ou d'un sous-corps à sa pièce)."""
        asm = self.document.assembly
        ids = [i for i in ids if i in asm.nodes]
        if add:
            current = list(self.selection)
            for i in ids:
                if i in current:
                    current.remove(i)
                else:
                    current.append(i)
            ids = current
        if ids == self.selection and not again:
            return
        self.selection = ids
        self._body = None  # la vue ou l'arbre la redonnent juste après s'il y a lieu
        self.selectionChanged.emit(list(ids))

    def selected_parts(self) -> list[Part]:
        out: list[Part] = []
        seen = set()
        for nid in self.selection:
            if nid not in self.document.assembly.nodes:
                continue
            for p in self.document.assembly.parts_under(nid):
                if p.id not in seen:
                    seen.add(p.id)
                    out.append(p)
        return out

    def current_body(self) -> tuple[str, str] | None:
        """Sous-pièce désignée dans la vue ou l'arborescence : ``(pièce, sous-corps)``."""
        if self._body is None or self.selection != [self._body[0]] or self._body[0] not in self.document.assembly.nodes:
            return None
        known = self.document.provider.bodies(self.document.assembly.part(self._body[0]))
        return self._body if bd.leaves(known, self._body[1]) else None

    def primary(self) -> str | None:
        return self.selection[0] if self.selection else None

    # ---------------------------------------------------------------- centrage
    def set_center_face(self, face: tuple) -> None:
        """« Autre paroi… » : face plane (repère de sa pièce) sur laquelle centrer, jusqu'à « Paroi support »."""
        self.center_face = tuple(face)
        name = self.document.assembly.node(face[0]).name if face[0] in self.document.assembly.nodes else "?"
        self.status(f"Paroi de référence du centrage : face de « {name} » (Centrer X / Y / Z)", 6000)
        self.centerFaceChanged.emit()

    def clear_center_face(self) -> None:
        self.center_face = None
        self.status("Centrage : retour à la paroi support", 4000)
        self.centerFaceChanged.emit()

    def centering_face(self, node_id: str) -> tuple[tuple | None, bool]:
        """Face sur laquelle centrer ce nœud : la paroi choisie (``True``), sinon sa paroi support ou celle de son
        sous-assemblage (``False``) ; ``None`` si aucune."""
        f = self.center_face
        if f is not None and f[0] in self.document.assembly.nodes and f[0] != node_id:
            return f, True
        if node_id not in self.document.assembly.nodes:
            return None, False
        return placement.support_face(self.document, node_id), False

    def center_on(self, ids: list[str], axes: str, face: tuple | None = None) -> bool:
        """Centre sur la face choisie (``face``) ou, à défaut, sur la paroi support ; ``axes`` : « u », « v » ou « uv »."""
        asm = self.document.assembly
        ids = asm.top_level([i for i in ids if i in asm.nodes])
        if not ids:
            return False
        if face is not None:
            return self.run(C.CenterOnFace(ids, axes, face))
        return all([self.run(C.CenterOnSupport(i, axes)) for i in ids])

    def center_axis(self, letter: str) -> bool:
        """Centrer X / Y / Z (barre Alignement) : une pièce, même dans un sous-assemblage, se centre sur la paroi de
        référence (choisie, sinon sa paroi support) ; plusieurs pièces alignent leurs centres sur la première, ou se
        centrent toutes sur la paroi choisie."""
        asm = self.document.assembly
        ids = asm.top_level([i for i in self.selection if i in asm.nodes])
        if not ids:
            self.status("Sélectionnez d'abord la pièce à centrer", 4000)
            return False
        face, custom = self.centering_face(ids[0])
        if len(ids) > 1 and not custom:
            return self.run(C.Align(ids, letter.lower(), "center"))
        if face is None:
            self.status("Centrer : posez la pièce sur une paroi (Aimant), ou choisissez une paroi de référence "
                        "(inspecteur ▸ Centrage ▸ Autre paroi…)", 6000)
            return False
        axis = placement.face_axis_for(asm, face, letter)
        if axis is None:
            self.status(f"La paroi de référence ne porte pas l'axe {letter.upper()} (elle lui est perpendiculaire) : "
                        "choisissez une autre paroi", 6000)
            return False
        return self.center_on(ids, axis, face if custom else None)

    def pick_target(self, part_id: str) -> str:
        """Clic dans la vue : sélectionne le groupe rigide racine (sauf si déjà dans le groupe)."""
        asm = self.document.assembly
        root = asm.rigid_root(part_id)
        if root != part_id and (root in self.selection or part_id in self.selection):
            # deuxième clic : descend dans le groupe
            return part_id
        return root

    # ---------------------------------------------------------------- insertion
    def drop_position(self) -> tf.Mat:
        """Position d'insertion par défaut : à droite de la scène existante."""
        b = self.document.scene_bounds()
        if b is None:
            return tf.identity()
        return tf.translation(b[3] + 20.0, (b[1] + b[4]) / 2.0, b[2])

    def insert_library(self, uid: str, world: tf.Mat | None = None) -> str | None:
        cmd = C.InsertLibraryComponent(uid, world or self.drop_position())
        if self.run(cmd):
            self.select([cmd.created_id])
            return cmd.created_id
        return None

    def insert_generated(self, generator: str, params: dict, world: tf.Mat | None = None, name: str | None = None) -> str | None:
        cmd = C.InsertGenerated(generator, params, world or self.drop_position(), name=name)
        if self.run(cmd):
            self.select([cmd.created_id])
            return cmd.created_id
        return None

    def import_cad_file(self, path: Path) -> str | None:
        from ..core.step_io import import_cad

        try:
            res = import_cad(path)
        except Exception as exc:
            self.error("Import CAO", f"{path.name} : {exc}")
            return None
        import hashlib

        try:
            data = geo.shape_to_bytes(res.shape)
        except Exception as exc:
            crashlog.log_exception("Import CAO", exc, notify=False)
            self.error("Import CAO", f"{path.name} : géométrie illisible ({crashlog.summary(exc)})")
            return None
        key = "imp_" + hashlib.sha1(data).hexdigest()[:16]
        cmd = C.InsertImported(key, data, res.name or path.stem, self.drop_position(), path.name, res.dominant_color,
                               face_colors=res.face_colors, bodies=res.bodies if len(res.bodies) > 1 else [])
        if self.run(cmd):
            self.select([cmd.created_id])
            if res.warnings:
                self.alert(f"{path.name} : " + " ; ".join(res.warnings))
            return cmd.created_id
        return None

    # ---------------------------------------------------------------- bibliothèque
    def refresh_library(self) -> set[str]:
        changed = self.library.refresh()
        self.library.shapes.refresh()
        if changed:
            self.document.provider.invalidate_components(changed)
            self.document.solve()
            self.document.notify("changed", None)
        self.libraryChanged.emit(changed)
        self.shapesChanged.emit()
        n = len(self.library)
        self.status(f"Bibliothèque actualisée : {n} composant(s), {len(changed)} modifié(s)")
        return changed

    def master_updated(self, uids: set[str]) -> None:
        """Modèles maîtres réécrits sans relire tout le dossier (propriétés, métadonnées) : instances et vues à jour."""
        self.document.provider.invalidate_components(set(uids))
        self.document.solve()
        self.document.notify("changed", None)
        self.libraryChanged.emit(set(uids))

    def set_library(self, library: Library) -> None:
        self.library = library
        self.document.library = library
        self.document.provider.library = library
        self.document.provider.invalidate()
        self.document.solve()
        self.document.notify("changed", None)
        self.libraryChanged.emit(set())
        self.shapesChanged.emit()

    # ---------------------------------------------------------------- fichiers
    def new_project(self) -> None:
        self.document.new()
        self.status("Nouveau projet")

    def open_project(self, path: Path) -> bool:
        path = Path(path)
        try:
            if path.suffix.lower() == SASMZ_EXT:
                asm, comp_dir = open_sasmz(path, get_cache_dir() / "packs")
                self.library.add_extra_dir(comp_dir)
                self.library.refresh()
                self.document.set_assembly(asm, None)
            else:
                asm = load_sasm(path)
                self.document.set_assembly(asm, path)
        except Exception as exc:
            self.error("Ouvrir un projet", f"{path.name} : {exc}")
            return False
        missing = [p.name for p in asm.parts() if p.source.kind == "library" and p.source.component_uuid not in self.library]
        if missing:
            self.error("Composants introuvables",
                       "Ces instances référencent des composants absents de la bibliothèque active :\n- " + "\n- ".join(missing[:20]))
        self.settings.add_recent(str(path))
        self._save_settings()
        self.status(f"Projet ouvert : {path.name}")
        self.titleChanged.emit(self.window_title())
        return True

    def save_project(self, path: Path | None = None) -> bool:
        path = Path(path) if path else self.document.path
        if path is None:
            return False
        if path.suffix.lower() != SASM_EXT:
            path = path.with_suffix(SASM_EXT)
        try:
            self.document.assembly.name = path.stem
            save_sasm(self.document.assembly, path, str(self.library.directory))
        except Exception as exc:
            self.error("Enregistrer", str(exc))
            return False
        self.document.path = path
        self.document.modified = False
        self.settings.add_recent(str(path))
        self._save_settings()
        self.status(f"Projet enregistré : {path}")
        self.titleChanged.emit(self.window_title())
        return True

    def pack_and_go(self, path: Path) -> bool:
        try:
            pack_and_go(self.document.assembly, self.library, Path(path))
        except Exception as exc:
            self.error("Pack & Go", str(exc))
            return False
        self.status(f"Archive autonome créée : {path}")
        return True

    def autosave_path(self) -> Path:
        name = self.document.path.stem if self.document.path else "sans_titre"
        return get_app_root() / "autosave" / f"{name}.autosave{SASM_EXT}"

    def autosave(self) -> None:
        if not self.document.modified or not self.document.assembly.nodes:
            return
        try:
            p = self.autosave_path()
            p.parent.mkdir(parents=True, exist_ok=True)
            save_sasm(self.document.assembly, p, str(self.library.directory))
            self.last_autosave = time.time()
            self.status(f"Sauvegarde automatique : {p.name}", 2500)
        except Exception as exc:  # pragma: no cover - disque plein, droits…
            self.status(f"Sauvegarde automatique impossible : {exc}", 6000)

    def configure_autosave(self) -> None:
        minutes = max(0, int(self.settings.fabrication.autosave_minutes))
        self.autosave_timer.stop()
        if minutes:
            self.autosave_timer.start(minutes * 60 * 1000)

    def _save_settings(self) -> None:
        try:
            save_settings(self.settings)
        except OSError:
            pass

    def set_snap_slide(self, on: bool) -> None:
        """Bouton Aimant auto (G, ex-Snap & Slide) : mémorisé dans ``settings.json``."""
        self.settings.assembly.snap_slide = bool(on)
        self._save_settings()
        self.status("Aimant auto actif : glissez une pièce, elle se colle à ses voisines ou se cale sur le rail ; cadenas (L) pour la figer"
                    if on else "Aimant auto coupé : placement libre, Gizmo et aimant 2 clics", 5000)

    def set_live_dims(self, on: bool) -> None:
        """Bouton Cotes (C) : cotes X / Y / Z et écart au voisin pendant le glissement, mémorisé."""
        self.settings.assembly.live_dims = bool(on)
        self._save_settings()
        self.status("Cotes en direct : distances aux bords et à la voisine la plus proche pendant le glissement" if on
                    else "Cotes en direct masquées (les cotes aux bords d'une pièce sélectionnée restent modifiables)", 5000)

    def rebase_component(self, uid: str, m) -> int:
        """Modèle maître ``uid`` recalé (nouvelle géométrie = ``m`` · ancienne) : ses instances, ce qui est posé dessus et tout
        l'historique Annuler / Rétablir sont réexprimés pour que rien ne bouge. Retourne le nombre d'instances."""
        doc = self.document
        n = C.rebase_instances(doc.assembly, uid, m)
        if n:
            doc.stack.rewrite(lambda a: C.rebase_instances(a, uid, m))
            doc.modified = True
        return n

    def set_gizmo_rotation(self, on: bool) -> None:
        """Gizmo épuré : arcs de rotation affichés sur demande (R ou « Rotation »), mémorisé."""
        self.settings.assembly.gizmo_rotation = bool(on)
        self._save_settings()
        self.status("Gizmo : arcs de rotation affichés (R pour les masquer)" if on else "Gizmo : flèches de translation seules (R : rotation)",
                    4000)

    def quarter_turn(self, degrees: float) -> bool:
        """−90° / +90° autour de la verticale ; une pièce posée reste sur sa paroi, une pièce aimantée tourne sur son aimant."""
        asm = self.document.assembly
        ids = asm.top_level([s for s in self.selection if s in asm.nodes])
        if not ids:
            self.alert("Pivoter : sélectionnez d'abord la pièce ou le groupe")
            return False
        return self.run(C.QuarterTurn(ids, float(degrees)))

    def apply_settings(self, settings: Settings) -> None:
        self.settings = settings
        self.document.settings = settings
        self.document.stack.limit = max(1, int(settings.fabrication.undo_limit))
        self._save_settings()
        self.configure_autosave()
        self.settingsChanged.emit()

    # ---------------------------------------------------------------- actions métier
    def delete_selection(self) -> None:
        if self.selection:
            self.run(C.DeleteNodes(list(self.selection)))
            self.select([])

    def duplicate(self, offset=None) -> None:
        if not self.selection:
            return
        if offset is None:
            b = geo.bounds_union(filter(None, (self.document.provider.node_world_bounds(self.document.assembly, i) for i in self.selection)))
            offset = ((b[3] - b[0]) + 10.0, 0.0, 0.0) if b else (10.0, 0.0, 0.0)
        cmd = C.Duplicate(list(self.selection), tuple(offset))
        if self.run(cmd):
            self.select(cmd.created)

    def group(self) -> None:
        if not self.selection:
            return
        cmd = C.GroupNodes(list(self.selection))
        if self.run(cmd):
            self.select([cmd.group_id])

    def ungroup(self) -> None:
        asm = self.document.assembly
        groups = [i for i in self.selection if isinstance(asm.nodes.get(i), Group)]
        if not groups:
            self.status("Sélectionnez un sous-assemblage à dissocier")
            return
        children = []
        for g in groups:
            children += list(asm.node(g).children)
            self.run(C.Ungroup(g))
        self.select(children)

    def detach(self) -> None:
        asm = self.document.assembly
        ids = [i for i in self.selection if i in asm.nodes and asm.node(i).constraint is not None]
        if not ids:
            self.status("Aucune contrainte à libérer sur la sélection")
            return
        self.run(C.Detach(ids))

    def drill_footprint(self) -> None:
        parts = [p for p in self.selected_parts() if self.document.provider.info(p).cutout is not None]
        if not parts:
            self.error("Percer l'empreinte", "Sélectionnez un composant aimanté sur une paroi et possédant un contour d'empreinte.")
            return
        for p in parts:
            self.run(C.DrillFootprint(p.id, clearance=self.settings.fabrication.cutout_clearance))

    def drill_fastener(self, mode: str = "clearance", counterbore: bool = False) -> None:
        parts = [p for p in self.selected_parts() if self.document.provider.info(p).is_fastener]
        if not parts:
            self.error("Perçage visserie", "Sélectionnez une vis aimantée sur la pièce à percer.")
            return
        for p in parts:
            self.run(C.DrillFastenerHoles(p.id, mode, self.settings.fabrication.hole_fit, counterbore))
