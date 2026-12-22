"""Démarrage de l'application Qt (et auto-test ``--selftest`` utilisé après le build portable)."""
from __future__ import annotations

import argparse
import os
import sys
import time
import traceback
from pathlib import Path

from ..core.paths import APP_NAME, APP_VERSION, get_app_root


def _parse(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog=APP_NAME, add_help=True)
    p.add_argument("project", nargs="?", help="Projet .sasm / .sasmz, composant .scmp ou modèle STEP à ouvrir")
    p.add_argument("--selftest", action="store_true", help="Construit l'interface, assemble une démo, exporte, puis quitte")
    p.add_argument("--selftest-out", default="", help="Dossier de sortie de l'auto-test")
    p.add_argument("--version", action="store_true")
    return p.parse_args(argv)


def run(argv: list[str] | None = None) -> int:
    args = _parse(sys.argv[1:] if argv is None else argv)
    if args.version:
        print(f"{APP_NAME} {APP_VERSION}")
        return 0
    os.environ.setdefault("QT_ENABLE_HIGHDPI_SCALING", "1")
    # le viewport VTK s'attache à une vraie fenêtre Windows : une plateforme Qt sans fenêtre native (héritée d'un
    # outil de build ou de test) le ferait planter de façon native à l'initialisation
    platform = os.environ.get("QT_QPA_PLATFORM", "").split(":")[0].strip().lower()
    if platform in ("offscreen", "minimal"):
        print(f"QT_QPA_PLATFORM={platform} ignoré : SnapBox a besoin d'une fenêtre native", file=sys.stderr)
        os.environ.pop("QT_QPA_PLATFORM")
    # le mode de rendu doit être choisi AVANT tout import de VTK / Qt OpenGL : en mode logiciel, Mesa doit être le
    # premier « opengl32.dll » chargé dans le processus
    from ..core.settings import load_settings, save_settings
    from ..render import gl_support

    settings = load_settings()
    previous_fallback = settings.display.gl_fallback
    gl_support.choose_mode(settings)
    if settings.display.gl_fallback != previous_fallback:
        try:
            save_settings(settings)
        except OSError:
            pass

    from PySide6.QtCore import Qt
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtWidgets import QApplication, QMessageBox

    QGuiApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setApplicationName(APP_NAME)
    app.setApplicationVersion(APP_VERSION)
    app.setOrganizationName(APP_NAME)

    from .icons import app_icon
    from .style import apply_style

    apply_style(app)
    app.setWindowIcon(app_icon())
    splash = None
    if not args.selftest:  # écran de chargement : affiché avant OpenCascade, VTK et la bibliothèque
        try:
            from .splash import Splash

            splash = Splash(APP_VERSION)
            splash.show()
            splash.advance("engine")
        except Exception:
            traceback.print_exc()
            splash = None

    def stage(key: str, fraction: float | None = None) -> None:
        if splash is not None:
            splash.advance(key, fraction)

    from . import startup

    def alive(fn, limit: float):
        """``fn`` dans un fil séparé : l'écran de chargement s'anime, Windows voit une fenêtre qui répond."""
        return startup.run_alive(fn, None if splash is None else lambda: splash.creep(limit))

    alive(lambda: startup.load(startup.ENGINE[:1]), 0.30)  # OpenCascade (OCP)
    stage("engine", 0.30)
    alive(lambda: startup.load(startup.ENGINE[1:]), 0.45)  # VTK
    stage("engine", 0.45)
    alive(lambda: startup.load(startup.SUPPORT), 0.55)
    from ..core.library import Library
    from ..core.samples import ensure_samples
    from .controller import Controller

    stage("engine", 0.50)
    from .main_window import MainWindow

    stage("assoc")
    assoc_message = None
    if not args.selftest:  # l'auto-test du build ne touche jamais au registre
        from ..core.file_assoc import check_at_startup

        assoc_message = check_at_startup(settings, APP_VERSION)
    stage("library")
    library = alive(lambda: Library.from_settings(settings), 0.78)  # dossier réseau lent : la fenêtre répond quand même
    if len(library) == 0 and not library.read_only:
        try:
            ensure_samples(library, progress=lambda f: stage("library", 0.62 + 0.14 * f))
            library.refresh()
        except Exception:
            traceback.print_exc()
    stage("ui")
    controller = Controller(settings, library)
    win = MainWindow(controller)
    if args.selftest:
        return _selftest(app, win, controller, Path(args.selftest_out) if args.selftest_out else get_app_root() / "selftest")
    win.show()
    if splash is not None:
        splash.advance("ready")
        splash.finish(win)
    if assoc_message:
        controller.status(assoc_message, 10000)
    if args.project:
        path = Path(args.project)
        if path.exists():
            win._open_path(path)
        else:
            QMessageBox.warning(win, APP_NAME, f"Fichier introuvable : {path}")
    return app.exec()


def _gl_summary(win) -> str:
    from ..render import gl_support

    caps = win.viewport.renwin.ReportCapabilities() or ""
    info = {}
    for line in caps.splitlines():
        key, _, value = line.partition(":")
        if key.strip() in ("OpenGL vendor string", "OpenGL renderer string", "OpenGL version string"):
            info[key.strip().split()[1]] = value.strip()
    return (f"mode {gl_support.current_mode()} — {info.get('renderer', '?')} ({info.get('vendor', '?')}), "
            f"OpenGL {info.get('version', '?')}")


def _machine(win, plate: str) -> str:
    """Atelier d'usinage : découpe rectangulaire cotée posée sur la plus grande face de la platine, puis perçages répétés."""
    v = win.viewport
    part = v.doc.assembly.part(plate)
    top = max((f for f in v.doc.provider.topology(part).face_infos() if f.kind == "plane"), key=lambda f: (round(f.normal[2], 6), f.area))
    before = len(part.ops)
    v.set_tool("drill")
    if not v.machining.start(plate, top.index):
        raise RuntimeError("face refusée par l'atelier d'usinage")
    v.machining.set_tool_values(shape="rect", width=24.0, height=12.0, corner_radius=2.0)
    v.machining.set_position("x", 110.0)
    v.machining.set_position("y", 70.0)
    v.machining.apply()
    v.machining.set_tool_values(shape="hole", hole_mode="clearance", size="M4")
    v.machining.set_position("x", 90.0)
    v.machining.set_position("y", 20.0)
    v.machining.set_repeat(3, 15.0, "u")
    v.machining.apply()
    v.exit_tool()
    added = len(v.doc.assembly.part(plate).ops) - before
    if added != 4:
        raise RuntimeError(f"{added} usinage(s) enregistré(s) au lieu de 4")
    return f"{added} opérations"


def _shape_creator(win, plate: str, out: Path) -> str:
    """Forme normalisée du créateur posée dans l'atelier, puis recotée depuis l'usinage sélectionné."""
    from ..core.standard_shapes import SHAPES

    v, m = win.viewport, win.viewport.machining
    m.open_creator()
    m.creator.tabs.setCurrentIndex(2)
    for key, shape in SHAPES.items():
        m.creator._pick_standard(key)
        for i in range(-1, len(shape.variants)):
            if i >= 0:
                m.creator.variant.setCurrentIndex(i)
            if not m.creator.use.isEnabled():
                raise RuntimeError(f"{key} {i} : {m.creator.summary.text()}")
    m.creator._pick_standard("de9")
    m.creator.grab().save(str(out / "shape_creator.png"))
    m.creator.tabs.setCurrentIndex(3)  # formes partagées : lecture du dossier de la bibliothèque, sans y écrire
    m.creator.shared.reload()
    m.creator.tabs.setCurrentIndex(2)
    m.creator.use.click()
    part = v.doc.assembly.part(plate)
    top = max((f for f in v.doc.provider.topology(part).face_infos() if f.kind == "plane"), key=lambda f: (round(f.normal[2], 6), f.area))
    if not m.start(plate, top.index):
        raise RuntimeError("face refusée par l'atelier d'usinage")
    m.set_position("x", 120.0)
    m.set_position("y", 45.0)
    m.apply()
    v.exit_tool()
    op = v.doc.assembly.part(plate).ops[-1]
    win.ctl.select([plate])
    win.ctl.opSelected.emit(plate, op.id)
    v.render()
    if m.peeked is None or not m.set_edge_distance("left", 118.0) or abs(m.edge_value("left") - 118.0) > 1e-6:
        raise RuntimeError("cotes de l'usinage sélectionné indisponibles")
    v.grab_image(out / "dimensions.png")
    win.ctl.select([])
    return op.describe()


def _shared_shapes(out: Path) -> str:
    """Forme ``.sshp`` écrite puis relue dans un dossier de travail : jamais dans la bibliothèque livrée avec l'exécutable."""
    from ..core.library import Library
    from ..core.shape_library import SharedShape
    from ..core.standard_shapes import SHAPES

    saved = Library(out).shapes.save(SharedShape.from_contours("Embase C14", SHAPES["iec_c14"].contours(), category="Alimentation"))
    back = Library(out).shapes.get(saved.uuid)
    if back is None or len(back.contours()) != 3:
        raise RuntimeError("forme partagée non relue")
    return f"{len(SHAPES)} formes normalisées, {back.name} relue"


def _snap_slide(win, ctl, uid: str) -> str:
    """Aimant auto : rail DIN généré, deux modules déposés dessus, puis le second glissé contre le premier."""
    from PySide6.QtCore import QPointF

    from ..core import transform as tf
    from ..core.constraints import SupportRelation
    from ..render.camera import world_to_display

    v, doc = win.viewport, ctl.document
    definition = ctl.library.definition(uid)
    old = list(definition.mount_rules)
    definition.mount_rules = ["rail"]  # en mémoire seulement : la bibliothèque n'est pas modifiée
    try:
        rail = ctl.insert_generated("din_rail", {"profile": "TH35-7.5", "length": 200}, tf.translation(0.0, -150.0, 0.0))
        v.view("top")
        v.fit()
        top = doc.provider.node_world_bounds(doc.assembly, rail)[5]

        def point(x: float) -> QPointF:
            return QPointF(v._qt_point(world_to_display(v.renderer, (x, -150.0, top))[:2]))

        ids = []
        for x in (-60.0, 20.0):
            if not v.slider.drop(uid, point(x)):
                raise RuntimeError("dépôt refusé sur le rail")
            ids.append(ctl.selection[0])
        for pid in ids:
            rel = doc.assembly.node(pid).constraint
            if not isinstance(rel, SupportRelation) or rel.target != rail:
                raise RuntimeError("module non clipsé sur le rail")
        a, b = (doc.provider.node_world_bounds(doc.assembly, pid) for pid in ids)
        v.slider.start(ids[1], point((b[0] + b[3]) / 2.0))
        for x in (0.0, -20.0, (a[0] + a[3]) / 2.0 + 2.0):
            v.slider.update(*v._display(point(x)))
        worst = max(v.slider.frame_ms)
        if not (v.slider.zone.GetVisibility() and v.slider.arrows.GetVisibility()):
            raise RuntimeError("zone de contact verte ou flèches du rail absentes")
        v.slider.finish()
        a, b = (doc.provider.node_world_bounds(doc.assembly, pid) for pid in ids)
        if abs(b[0] - a[3]) > 0.05 or not isinstance(doc.assembly.node(ids[1]).constraint, SupportRelation):
            raise RuntimeError(f"juxtaposition manquée : {a[3]:.2f} / {b[0]:.2f}")
        return f"2 modules juxtaposés sur le rail (zone verte et flèches), {worst:.2f} ms par image au plus"
    finally:
        definition.mount_rules = old


def _composed_step(win, lib, out: Path) -> str:
    """Le STEP exporté, relu comme un modèle fournisseur composé : arborescence, éditeur, empreinte par sous-pièce."""
    from ..core import bodies as bd
    from ..core.component import ComponentDefinition
    from ..core.step_io import import_cad
    from .component_editor import ComponentEditor

    res = import_cad(out / "selftest.step")
    if not bd.is_composed(res.bodies):
        raise RuntimeError("arborescence du STEP perdue")
    d = ComponentDefinition(name=res.name, face_colors=dict(res.face_colors), bodies=list(res.bodies))
    ed = ComponentEditor(lib, res.shape, d, True, win.ctl, win)
    ed.show()
    first = bd.leaves(ed.d.bodies)[0]
    ed.bodies_tab.items[first.id].setSelected(True)
    ed.bodies_tab.toggle_visible()
    ed.grab().save(str(out / "editor_bodies.png"))
    ed.reject()
    return f"{len(bd.leaves(res.bodies))} corps"


def _export2d(win, out: Path) -> str:
    """Plan et images calculés dans le processus séparé : c'est aussi la vérification de ``SnapBox.exe --worker``."""
    d = win.show_export2d(view="top")
    d.update_preview()
    d.wait()
    d.grab().save(str(out / "export2d.png"))
    if d.save("svg", out / "export2d.svg") is None or d.save("dxf", out / "export2d.dxf") is None:
        raise RuntimeError(d.info.text())
    size = d.size_label.text()
    d.tabs.setCurrentIndex(1)
    d.set_view("iso")
    for style in range(d.style_box.count()):
        d.style_box.setCurrentIndex(style)
        d.wait()
        d.save("png", out / f"image_{d.style_box.currentData()}.png")
        d.wait()
    d.grab().save(str(out / "export2d_image.png"))
    d.close()
    return size


def _selftest(app, win, ctl, out: Path) -> int:
    """Scénario complet sans interaction : bibliothèque, visserie, aimants, usinage, exports, rendu."""
    from ..core import commands as C
    from ..core import transform as tf
    from ..core.analysis import find_collisions
    from ..core.exporters import (export_3mf, export_bom_csv, export_dxf, export_glb, export_step_assembly, export_stl,
                                  export_svg, project_document)

    import faulthandler

    from PySide6.QtWidgets import QMessageBox

    out.mkdir(parents=True, exist_ok=True)
    log = out / "selftest.log"
    lines: list[str] = [f"{APP_NAME} {APP_VERSION} — auto-test {time.strftime('%Y-%m-%d %H:%M:%S')}"]
    warnings: list[str] = []
    hang = open(out / "selftest_hang.txt", "w", encoding="utf-8")
    faulthandler.dump_traceback_later(600, exit=True, file=hang)

    # aucune boîte modale ne doit bloquer l'auto-test : on journalise et on répond par défaut
    def _box(default):
        def fn(_parent, title, text, *a, **k):
            warnings.append(f"[{title}] {text}")
            return default
        return staticmethod(fn)

    QMessageBox.warning = _box(QMessageBox.Ok)
    QMessageBox.critical = _box(QMessageBox.Ok)
    QMessageBox.information = _box(QMessageBox.Ok)
    QMessageBox.question = _box(QMessageBox.No)

    def step(name: str, fn):
        t0 = time.perf_counter()
        log.write_text("\n".join(lines + [f"... {name}"]) + "\n", encoding="utf-8")
        res = fn()
        lines.append(f"OK  {name} ({(time.perf_counter() - t0) * 1000:.0f} ms){'' if res is None else ' : ' + str(res)}")
        app.processEvents()
        return res

    code = 0
    ctl.alertRaised.connect(lambda text: warnings.append(f"[alerte] {text}"))
    try:
        win.resize(1280, 800)
        win.show()
        step("fenêtre principale", lambda: app.processEvents())
        step("rendu OpenGL", lambda: _gl_summary(win))
        lib = ctl.library
        step("bibliothèque", lambda: f"{len(lib)} composant(s) dans {lib.directory}")
        plate = step("platine", lambda: ctl.insert_generated("plate", {"width": 160, "height": 100, "thickness": 3,
                                                                          "corner_radius": 4, "material": "Aluminium brut"}))
        doc = ctl.document
        rj = next((e.uuid for e in lib.search("RJ45")), None)
        board = next((e.uuid for e in lib.search("contrôleur")), None)
        if rj:
            rid = step("insertion RJ45", lambda: ctl.insert_library(rj))
            topo = doc.provider.topology(doc.assembly.part(plate))
            top = max((f for f in topo.face_infos() if f.kind == "plane"), key=lambda f: (f.normal[2], f.area))
            info = doc.provider.info(doc.assembly.part(rid))
            a = next(a for a in info.anchors if a.kind == "mount")
            x = top.xdir or tf.any_perpendicular(top.normal)
            step("aimant RJ45 → platine", lambda: ctl.run(C.MateNodes(rid, (a.origin, a.normal, a.xdir), plate,
                                                                      (top.center, top.normal, x),
                                                                      support=(top.center, top.normal, x, top.uv_bounds))))
            step("cote au bord", lambda: ctl.run(C.SetRelation(rid, {"du": 30.0, "dv": 25.0})))
            ctl.select([rid])
            step("perçage empreinte", lambda: ctl.drill_footprint())
        if board:
            step("insertion carte", lambda: ctl.insert_library(board))
        fid = step("vis CHC M3x10", lambda: ctl.insert_generated("fastener", {"type": "iso4762", "size": "M3", "length": 10}))
        step("déplacement", lambda: ctl.run(C.MoveBy([fid], tf.translation(60.0, 0.0, 20.0))))
        step("annuler / rétablir", lambda: (ctl.undo(), ctl.redo()) and None)
        step("collisions", lambda: f"{len(find_collisions(doc))} interférence(s)")
        step("ViewCube", lambda: [win.viewport.apply_cube_hit(h) for h in (("cube", (1, -1, 1)), ("control", "left"), ("control", "home"))] and None)
        step("déplacer / transformer", lambda: (ctl.select([fid]), win.viewport.set_tool("move"), win.viewport.apply_move((5.0, 0.0, 0.0), 2, 90.0)) and None)
        step("usinage visuel", lambda: _machine(win, plate))
        step("créateur de formes", lambda: _shape_creator(win, plate, out))
        step("formes partagées .sshp", lambda: _shared_shapes(out))
        if rj:
            step("Aimant auto rail DIN", lambda: _snap_slide(win, ctl, rj))
        if rj:
            ctl.select([rid])
        win.viewport.refresh(fit=True)
        app.processEvents()
        step("capture viewport", lambda: win.viewport.grab_image(out / "viewport.png"))
        step("capture fenêtre", lambda: win.grab().save(str(out / "window.png")))
        step("export STEP AP214", lambda: export_step_assembly(doc, out / "selftest.step"))
        step("export SVG", lambda: export_svg(project_document(doc, "front"), out / "selftest.svg"))
        step("export DXF", lambda: export_dxf(project_document(doc, "top"), out / "selftest.dxf"))
        step("export 3MF", lambda: export_3mf(doc, out / "selftest.3mf"))
        step("export STL", lambda: export_stl(doc, out / "selftest.stl"))
        step("export GLB", lambda: export_glb(doc, out / "selftest.glb"))
        step("export BOM", lambda: export_bom_csv(doc, out / "selftest.csv"))
        step("enregistrement .sasm", lambda: ctl.save_project(out / "selftest.sasm"))
        step("Pack & Go .sasmz", lambda: ctl.pack_and_go(out / "selftest.sasmz"))
        step("fenêtre Export 2D", lambda: _export2d(win, out))
        lib_win = step("fenêtre bibliothèque", lambda: win.show_library() and None)
        if win.library_window is not None:
            lw = win.library_window
            lw.resize(1100, 700)
            app.processEvents()
            lw.grab().save(str(out / "library.png"))

            def _list_view() -> str:
                mode = ctl.settings.library_view.mode
                lw.set_view_mode("list")
                for _ in range(3):  # la mise en page du panneau de détails se termine en plusieurs passes
                    app.processEvents()
                lw.grab().save(str(out / "library_list.png"))
                rows, cols = lw.proxy.rowCount(), lw.model.columnCount()
                lw.set_view_mode(mode)  # le choix de l'utilisateur n'est pas changé par l'autotest
                if rows != len(ctl.library) or cols < 1:
                    raise RuntimeError(f"liste incomplète : {rows} ligne(s), {cols} colonne(s)")
                return f"{rows} composant(s), {cols} colonnes"

            step("bibliothèque en mode Liste", _list_view)
            lw.close()
        if rj:
            from .component_editor import ComponentEditor

            def _editor():
                ed = ComponentEditor(lib, lib.shape(rj), lib.definition(rj), False, ctl, win)
                ed.show()
                app.processEvents()
                ed.grab().save(str(out / "editor.png"))
                ed.tabs.setCurrentWidget(ed.magnet_tab)  # modes de pose + points d'ancrage sur une page
                for _ in range(3):
                    app.processEvents()
                ed.grab().save(str(out / "editor_magnet.png"))
                tabs = ", ".join(ed.tabs.tabText(i) for i in range(ed.tabs.count()))
                ed.reject()
                return f"onglets : {tabs}"
            step("éditeur de composant", _editor)
        step("STEP composé", lambda: _composed_step(win, lib, out))
        missing = [f.name for f in (out / n for n in ("selftest.step", "selftest.svg", "selftest.dxf", "selftest.3mf", "selftest.stl",
                                                     "selftest.glb", "selftest.csv", "selftest.sasm", "selftest.sasmz", "export2d.svg", "export2d.dxf",
                                                     "image_3d.png", "image_2d.png"))
                   if not f.exists() or f.stat().st_size == 0]
        if missing:
            raise RuntimeError(f"fichiers absents ou vides : {missing}")
        if warnings:
            raise RuntimeError("messages d'erreur affichés :\n" + "\n".join(warnings))
        lines.append("RÉSULTAT : SUCCÈS")
        del lib_win
    except Exception:
        lines.append("ÉCHEC :\n" + traceback.format_exc())
        lines.append("RÉSULTAT : ÉCHEC")
        code = 1
    finally:
        faulthandler.cancel_dump_traceback_later()
        hang.close()
        log.write_text("\n".join(lines) + "\n", encoding="utf-8")
        if sys.stdout is not None:
            try:
                print("\n".join(lines))
            except Exception:
                pass
        ctl.document.modified = False
        win.close()
        app.processEvents()
    return code
