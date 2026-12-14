"""Non-régression de l'interface : séquences critiques rejouées avec de vrais événements souris et clavier.

Chaque scénario tourne dans un sous-processus : un plantage natif (Qt, VTK, OCC) fait échouer le test au lieu
d'emporter la suite. Le socle est dans ``gui_harness.py``.
"""
from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(os.environ.get("SNAPBOX_SKIP_GUI") == "1", reason="tests d'interface désactivés (SNAPBOX_SKIP_GUI=1)")

PRELUDE = f"""
import sys
sys.path.insert(0, {str(ROOT / 'tests')!r})
from gui_harness import *
g = Gui(); v, ctl, win = g.v, g.ctl, g.win
"""


def run(tmp_path, body: str, timeout: int = 420) -> str:
    env = {**os.environ, "SNAPBOX_APP_ROOT": str(tmp_path), "QT_QPA_PLATFORM": "", "PYTHONIOENCODING": "utf-8"}
    proc = subprocess.run([sys.executable, "-X", "faulthandler", "-c", PRELUDE + textwrap.dedent(body) + "\ng.finish()\n"], cwd=ROOT, env=env,
                          capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
    text = proc.stdout + proc.stderr
    if "SCENARIO_OK" not in text and os.environ.get("SNAPBOX_NO_GL"):
        pytest.skip("contexte OpenGL indisponible sur cette machine")
    if "SCENARIO_OK" not in proc.stdout:
        pytest.fail(f"code {proc.returncode}\n{proc.stdout[-3000:]}\n{proc.stderr[-5000:]}", pytrace=False)
    return proc.stdout


def test_selection_group_move_machining_undo(tmp_path):
    """Sélection → groupe → déplacement au Gizmo → usinage → annulations en rafale, y compris en plein geste."""
    run(tmp_path, """
        a = g.plate(120, 80, 4, (0, 0, 0)); b = g.plate(40, 30, 10, (100, 0, 0)); v.view("top"); v.fit()
        ba, bb = g.bounds(a), g.bounds(b)
        ctl.select([])
        g.click(g.at(((ba[0]+ba[3])/2, (ba[1]+ba[4])/2, ba[5]))); assert ctl.selection == [a]
        g.click(g.at(((bb[0]+bb[3])/2, (bb[1]+bb[4])/2, bb[5])), mods=Qt.ShiftModifier); assert set(ctl.selection) == {a, b}
        ctl.group(); group = ctl.selection[0]; g.pump()
        assert v.scene.selection == {a, b}, "toutes les pièces du groupe sont mises en évidence"
        rel = tf.sub(g.bounds(b)[:3], g.bounds(a)[:3])
        # glisser la flèche X du Gizmo
        c = v.gizmo.center; start = None
        for k in range(20, 130, 3):
            p = g.at(c) + QPoint(k, 0); x, y = v._display(QPointF(p))
            if v.gizmo.hit(v.overlay, x, y) == ("axis", 0): start = p; break
        assert start is not None, "flèche X introuvable"
        x0 = g.bounds(a)[0]
        g.drag(start, start + QPoint(60, 0)); moved = g.bounds(a)[0] - x0
        assert moved > 1, moved
        assert all(abs(p - q) < 1e-6 for p, q in zip(tf.sub(g.bounds(b)[:3], g.bounds(a)[:3]), rel)), "le groupe bouge d'un bloc"
        # annuler en plein glissement : le geste est abandonné, pas de plantage
        start = start + QPoint(60, 0)
        g.drag(g.at(v.gizmo.center) + (QPoint(60, 0)), g.at(v.gizmo.center) + QPoint(90, 0), release=False)
        ctl.undo(); g.pump(); g.mouse("release", QPoint(300, 300))
        # usinage puis annulations, atelier ouvert
        v.set_tool("drill"); ba = g.bounds(a)
        g.click(g.at((ba[0] + 30, ba[1] + 40, ba[5]))); assert v.machining.active
        p = g.at((ba[0] + 35, ba[1] + 40, ba[5])); g.hover(p); g.click(p); g.key(Qt.Key_Return)
        assert len(g.doc.assembly.part(a).ops) == 1
        for _ in range(3): ctl.undo(); g.pump()
        for _ in range(8): ctl.undo(); g.hover(QPoint(400, 350))
        assert not v.machining.active, "la pièce usinée n'existe plus : l'atelier se ferme proprement"
        for _ in range(12): ctl.redo(); g.pump()
        assert len(g.doc.assembly.part(a).ops) == 1
        v.exit_tool()
    """)


def test_deleting_everything_under_active_tools(tmp_path):
    """Supprimer la pièce désignée pendant chaque outil, puis continuer à cliquer et survoler."""
    run(tmp_path, """
        for tool in ("select", "move", "mate", "align_hole", "align_edge", "drill", "measure"):
            a = g.plate(120, 80, 4, (0, 0, 0)); b = g.plate(40, 30, 10, (100, 0, 0)); v.view("iso"); v.fit()
            v.set_tool(tool); bb = g.bounds(a)
            p = g.at((bb[0] + 60, bb[1] + 40, bb[5])); g.hover(p); g.click(p); g.hover(p + QPoint(5, 5))
            ctl.select([a]); ctl.delete_selection(); g.pump()
            g.hover(p); g.click(p); g.click(p + QPoint(3, 0), Qt.LeftButton, Qt.ShiftModifier); g.mouse("dbl", p); g.mouse("release", p)
            ctl.select([b]); g.key(Qt.Key_Delete); g.hover(p); g.click(p); g.key(Qt.Key_Return); g.key(Qt.Key_Escape); g.key(Qt.Key_Escape)
            assert v.tool == "select" and not g.doc.assembly.nodes
            ctl.undo(); ctl.undo(); g.pump(); ctl.select([a, b]); ctl.delete_selection(); g.pump()
    """)


def test_right_click_versus_right_drag_and_profiles(tmp_path):
    """Un clic droit bref ouvre le menu ou quitte l'outil ; un glissement droit oriente la vue, rien d'autre."""
    run(tmp_path, """
        def cam():
            c = v.camera_state(); return c["position"], c["focal"]
        def turned(p, q):  # orbite : la direction change ; panoramique : le point visé change
            return tf.norm(tf.sub(tf.normalize(tf.sub(*p)), tf.normalize(tf.sub(*q)))) > 1e-6, tf.norm(tf.sub(p[1], q[1])) > 1e-6
        a = g.plate(); v.view("iso"); center = g.at(tf.scale(tf.add(g.bounds(a)[:3], g.bounds(a)[3:]), .5)); side = QPoint(60, 400)
        g.click(center, Qt.RightButton); assert len(g.menus) == 1, "clic droit bref : menu"
        s = cam(); g.drag(center, center + QPoint(3, 2), Qt.RightButton, steps=2); assert len(g.menus) == 2 and cam() == s, "≤ 4 px : encore un clic"
        s = cam(); g.drag(center, center + QPoint(80, 30), Qt.RightButton); assert len(g.menus) == 2, "glissement : jamais de menu"
        assert turned(s, cam()) == (True, False)
        for tool in ("move", "mate", "align_hole", "align_edge", "drill", "measure"):
            v.set_tool(tool); s = cam(); g.drag(center, center + QPoint(-40, 10), Qt.RightButton)
            assert v.tool == tool and turned(s, cam())[0], tool
            # aller-retour : revenu au point de départ, cela reste un glissement
            g.mouse("press", center, Qt.RightButton)
            for q in (center + QPoint(30, 0), center): g.mouse("move", q, held=Qt.RightButton)
            g.mouse("release", center, Qt.RightButton); assert v.tool == tool, tool
            g.click(center, Qt.RightButton); assert v.tool == "select", tool
        assert len(g.menus) == 2
        L, M, R, N = Qt.LeftButton, Qt.MiddleButton, Qt.RightButton, Qt.NoModifier
        table = {"freecad": [(R, N, (True, False)), (M, N, (False, True)), (L, N, (False, False))],
                 "solidworks": [(M, N, (True, False)), (M, Qt.ControlModifier, (False, True)), (R, N, (False, False))],
                 "fusion": [(M, N, (False, True)), (M, Qt.ShiftModifier, (True, False)), (R, N, (False, False))],
                 "classic": [(L, N, (True, False)), (R, N, (True, False)), (M, N, (False, True))]}
        for profile, cases in table.items():
            ctl.settings.display.mouse_preset = profile
            for button, mods, expected in cases:
                v.view("iso"); s = cam(); g.drag(side, side + QPoint(50, 20), button, mods)
                assert turned(s, cam()) == expected, (profile, button, mods, turned(s, cam()))
        s = v.camera_state()["scale"]; g.wheel(center); assert v.camera_state()["scale"] < s
    """)


def test_viewcube_clicks(tmp_path):
    """Faces, coins, flèches et maison : un clic oriente la caméra, sans toucher à la sélection."""
    run(tmp_path, """
        a = g.plate(); ctl.select([a]); v.view("iso"); g.pump()
        def click_on(hit):
            x, y = v.cube.display_position(hit); g.click(v._qt_point((x, y)))
        def direction():
            c = v.camera_state(); return tuple(round(t, 3) for t in tf.normalize(tf.sub(c["position"], c["focal"])))
        click_on(("cube", (0, 0, 1))); assert direction() == (0, 0, 1), direction()
        click_on(("control", "down")); assert direction() != (0, 0, 1)
        click_on(("control", "up")); assert direction() == (0, 0, 1)
        click_on(("control", "home")); iso = direction(); assert all(abs(abs(t) - .577) < .002 for t in iso), iso
        click_on(("cube", (1, -1, 0))); assert abs(direction()[2]) < 1e-3 and direction()[0] == -direction()[1]
        v.view("iso"); click_on(("cube", (1, 0, 0))); assert direction() == (1, 0, 0)
        assert ctl.selection == [a]
        g.hover(v._qt_point(v.cube.display_position(("control", "home")))); assert v.cube.hover == ("control", "home")
    """)


def test_machining_workshop(tmp_path):
    """Atelier visuel : aperçu en direct, cotes saisies, point coté, formes, réédition, annulation ; aucun champ tronqué."""
    run(tmp_path, """
        from PySide6.QtWidgets import QAbstractButton, QAbstractSpinBox, QComboBox, QLabel, QWidget
        a = g.plate(120, 80, 4, (0, 0, 0)); v.view("iso"); b = g.bounds(a); m = v.machining
        win.actions["drill"].trigger(); g.pump(); panel = win.inspector.machining
        assert v.tool == "drill" and win.inspector.stack.currentWidget() is panel and not m.active
        g.click(g.at((b[0] + 40, b[1] + 40, b[5]))); assert m.active and not m.ready
        c = v.camera_state(); assert tf.normalize(tf.sub(c["position"], c["focal"]))[2] > 0.999, "caméra face à la paroi"
        g.hover(g.at((b[0] + 20, b[1] + 20, b[5]))); near = m.session.x
        g.hover(g.at((b[0] + 70, b[1] + 20, b[5]))); assert abs(m.session.x - near - 50) < 1.5, "l'empreinte suit le pointeur"
        g.click(g.at((b[0] + 70, b[1] + 20, b[5]))); assert m.ready
        panel.pos["x"].setValue(30.0); panel.pos["y"].setValue(25.0); g.pump()
        assert abs(m.edge_value("left") - 30) < 1e-6 and abs(m.edge_value("right") - 90) < 1e-6 and abs(m.edge_value("top") - 55) < 1e-6
        panel.shape_buttons["rect"].click(); panel._fields["width"].setValue(30); panel._fields["height"].setValue(20); g.pump()
        panel.anchor_buttons[(-1, -1)].click(); g.pump(); assert abs(m.session.x - 15) < 1e-6 and abs(m.session.y - 15) < 1e-6, "coin bas gauche coté"
        panel.apply_button.click(); g.pump(); op = g.doc.assembly.part(a).ops[0]
        vol = g.doc.provider.volume(g.doc.assembly.part(a))[0]; assert abs(vol - (120*80*4 - 30*20*4)) < 1e-3, vol
        # réouverture depuis l'inspecteur ou l'arborescence : toutes les cotes reviennent
        v.exit_tool(); win.edit_op(a, op.id); g.pump(); assert m.session.op_id == op.id and m.session.spec.width == 30
        m.set_tool_values(width=40); m.apply(); g.pump(); assert len(g.doc.assembly.part(a).ops) == 1
        assert abs(g.doc.provider.volume(g.doc.assembly.part(a))[0] - (120*80*4 - 40*20*4)) < 1e-3
        ctl.undo(); g.pump(); assert abs(g.doc.provider.volume(g.doc.assembly.part(a))[0] - vol) < 1e-3
        # panneau à sa largeur minimale : tout est visible en entier, la validation reste hors de la zone défilante
        v.set_tool("drill"); bb = g.bounds(a); g.click(g.at((bb[0] + 100, bb[1] + 60, bb[5])))
        win.resizeDocks([win.insp_dock], [300], Qt.Horizontal); g.pump()
        for shape in panel.shape_buttons:
            m.set_tool_values(shape=shape, counterbore=True, countersink=True, through=False); g.pump()
            for w in panel.findChildren(QWidget):
                if not w.isVisible(): continue
                if isinstance(w, QAbstractSpinBox): need = w.fontMetrics().horizontalAdvance(w.text()) + 24
                elif isinstance(w, QAbstractButton) or (isinstance(w, QLabel) and not w.wordWrap()): need = w.sizeHint().width()
                else: continue
                assert w.width() >= need - 1, (shape, type(w).__name__, w.text(), w.width(), need)
            right = panel.scroll.viewport().width()
            assert panel.scroll.widget().width() <= right, "aucun débordement horizontal"
            for btn in (panel.apply_button, panel.quit_button):
                assert btn.isVisible() and panel.rect().contains(btn.mapTo(panel, btn.rect().bottomRight()))
        g.key(Qt.Key_Escape); assert v.tool == "select" and win.inspector.stack.currentWidget() is not panel
    """)


def test_exit_arrow_and_two_click_alignments(tmp_path):
    """La flèche « Retour » (ruban et mini-barre) quitte chaque outil ; les deux alignements marchent à la souris."""
    run(tmp_path, """
        from src.core.machining import hole_op
        a = g.plate(120, 80, 4, (0, 0, 0)); b = g.plate(50, 40, 6, (110, 25, 30))
        for pid, c, z in ((a, (-30, 10), 4), (b, (5, 5), 6)):
            ctl.run(C.AddOp(pid, hole_op((*c, z), (0, 0, -1), (1, 0, 0), diameter=12)))
        assert not win.actions["exit_tool"].isEnabled()
        for tool in ("move", "mate", "align_hole", "align_edge", "drill", "measure"):
            win.actions[tool].trigger(); g.pump()
            assert v.tool == tool and v.hud.isVisible() and v.hud.back.isVisible() and win.actions["exit_tool"].isEnabled() and win.actions[tool].isChecked()
            v.hud.back.click() if tool in ("move", "drill", "align_hole") else win.actions["exit_tool"].trigger()
            g.pump(); assert v.tool == "select" and not v.hud.isVisible() and not win.actions[tool].isChecked()
        def pt(pid, p): return g.at(tf.apply_point(g.doc.assembly.world(pid), p))
        v.view("top"); v.fit(); ctl.select([]); v.set_tool("align_hole")
        g.hover(pt(b, (5, 11.5, 6))); g.click(pt(b, (5, 11.5, 6))); assert v.align_first is not None
        g.click(pt(a, (-30, 16.5, 4)))
        o = tf.apply_point(g.doc.assembly.world(b), (5, 5, 0)); assert abs(o[0] + 30) < 1e-6 and abs(o[1] - 10) < 1e-6, o
        v.hud.hole_face.setChecked(True); g.pump(); assert abs(g.bounds(b)[2] - 4) < 1e-6, g.bounds(b)
        ctl.undo(); g.pump(); assert abs(g.bounds(b)[2] - 30) < 1e-6, "l'option remplace l'alignement : une seule annulation"
        v.set_tool("align_edge"); v.view("iso"); v.fit(); ba, bb = g.bounds(a), g.bounds(b)
        g.click(g.at(((bb[0] + bb[3]) / 2, bb[1], (bb[2] + bb[5]) / 2))); g.click(g.at(((ba[0] + ba[3]) / 2, ba[1], (ba[2] + ba[5]) / 2)))
        assert abs(g.bounds(b)[1] - ba[1]) < 1e-6, (g.bounds(b), ba)
        v.hud.edge_offset.setValue(3); g.pump(); assert abs(g.bounds(b)[1] - (ba[1] - 3)) < 1e-6
    """)


def test_export_2d_window(tmp_path):
    """Pièces cochées, orientation, aperçu, options et enregistrement ; la fenêtre suit les changements du projet."""
    run(tmp_path, """
        import xml.etree.ElementTree as ET
        from src.core.machining import hole_op
        a = g.plate(120, 80, 4, (0, 0, 0)); b = g.plate(50, 40, 6, (0, 0, 30)); ctl.select([b])
        ctl.run(C.AddOp(a, hole_op((-30, 10, 4), (0, 0, -1), (1, 0, 0), diameter=12)))
        d = win.show_export2d([a], "top"); d.update_preview(); g.pump()
        assert d.checked_ids() == [a] and d._extent[2] - d._extent[0] == 120 and "120.00 × 80.00" in d.size_label.text()
        from src.core.paths import get_app_root
        svg = d.save("svg", get_app_root() / "plan"); assert svg.suffix == ".svg"
        root = ET.parse(svg).getroot(); ns = "{http://www.w3.org/2000/svg}"
        assert {x.get("id") for x in root.iter(ns + "g")} == {"aretes_cachees", "contours", "percages", "axes", "cotes"}
        circles = [c for c in root.iter(ns + "circle")]; assert len(circles) == 1 and float(circles[0].get("r")) == 6.0, "échelle 1:1"
        d.layers.setChecked(False); d.save("svg", svg); assert not list(ET.parse(svg).getroot().iter(ns + "g"))
        assert d.save("dxf", get_app_root() / "plan.dxf").stat().st_size > 0
        for view in d.view_buttons:
            if view != "face": d.set_view(view); d.update_preview(); g.pump(); assert d._drawing is not None, view
        v.last_face = None; d.set_view("face"); d.update_preview(); assert d._drawing is None and not d.svg_button.isEnabled()
        ctl.select([]); v.view("top"); v.fit(); bb = g.bounds(b); g.click(g.at(((bb[0] + bb[3]) / 2, (bb[1] + bb[4]) / 2, bb[5]))); g.pump(200)
        assert v.last_face and d._drawing is not None, "la face cliquée dans la vue 3D est prise aussitôt"
        d.check([]); d.update_preview(); assert d._drawing is None
        d.check(None); assert set(d.checked_ids()) == {a, b}
        ctl.select([a]); ctl.delete_selection(); g.pump(); assert d.checked_ids() == [b]
        ctl.undo(); g.pump(); assert set(d.checked_ids()) == {a, b}
        ctl.document.modified = False; ctl.new_project(); g.pump(); d.update_preview(); assert d._drawing is None; d.close()
    """)


def test_errors_are_reported_discreetly(tmp_path):
    """Une erreur injectée dans un événement souris, une commande ou l'inspecteur : message d'état, l'application continue."""
    run(tmp_path, """
        a = g.plate(); v.view("iso"); p = g.at(g.bounds(a)[3:])
        def boom(*_a, **_k): raise RuntimeError("acteur VTK supprimé")
        original = v.pick; v.pick = boom
        g.click(QPoint(200, 300)); g.hover(QPoint(210, 300)); v.pick = original
        assert any("acteur VTK supprimé" in t for t in g.alerts), g.alerts
        assert "acteur VTK supprimé" in win.statusBar().currentMessage() and win.statusBar().property("alert")
        assert "RuntimeError: acteur VTK supprimé" in g.crash_log()
        g.clear_crash_log(); g.alerts.clear()
        class Bad(C.Command):
            label = "Commande défaillante"
            def apply(self, doc): raise RuntimeError("Standard_ConstructionError")
        n = len(g.doc.assembly.nodes); assert not ctl.run(Bad()); assert g.alerts and len(g.doc.assembly.nodes) == n
        assert "Standard_ConstructionError" in g.crash_log(); g.clear_crash_log(); g.alerts.clear()
        win.actions["fit"].trigger()  # l'application répond toujours
        ctl.select([a]); g.pump(); ctl.status("", 0); g.pump(); assert not win.statusBar().property("alert")
        g.click(g.at(tf.scale(tf.add(g.bounds(a)[:3], g.bounds(a)[3:]), .5))); assert ctl.selection == [a]
    """)


def test_modal_windows_then_continue(tmp_path):
    """Ouvrir et fermer toutes les fenêtres pendant qu'un outil est actif et qu'un bouton de souris est enfoncé."""
    run(tmp_path, """
        from PySide6.QtCore import QTimer
        a = g.plate(); rj = ctl.insert_library(next(e.uuid for e in g.lib.search("RJ45"))); v.view("iso"); v.set_tool("mate")
        center = g.at(tf.scale(tf.add(g.bounds(a)[:3], g.bounds(a)[3:]), .5))
        def close_modal():
            w = g.app.activeModalWidget()
            if w is not None: opened.append(type(w).__name__); w.close() if not hasattr(w, "reject") else w.reject()
        opened = []
        for name in ("settings", "fastener", "plate", "din", "mirror", "pattern", "duplicate_offset", "export"):
            if name not in win.actions: continue
            g.mouse("press", center)  # bouton enfoncé : le relâchement est avalé par la fenêtre modale
            QTimer.singleShot(300, close_modal)
            ctl.select([rj]); win.actions[name].trigger(); g.pump(50)
            g.mouse("move", center + QPoint(40, 0)); assert v.press is None and v.drag is None, name
        assert len(opened) >= 5, opened
        win.show_library(); g.pump(); win.library_window.close(); g.pump()
        win.check_collisions(); g.pump(); win.collisions_dialog.close(); g.pump()
        v.exit_tool(); g.click(center); ctl.undo(); ctl.redo(); g.pump()
    """)


def test_random_events_do_not_crash(tmp_path):
    """Tir aléatoire reproductible : clics, glissements, touches, outils, annulations, suppressions."""
    run(tmp_path, """
        import random
        rnd = random.Random(20261214)
        for k in range(4): g.plate(40 + 20 * k, 30 + 10 * k, 3 + k, (60 * k, 10 * k, 12 * k))
        ctl.insert_library(next(e.uuid for e in g.lib.search("RJ45"))); v.view("iso"); v.fit()
        tools = ("select", "move", "mate", "align_hole", "align_edge", "drill", "measure")
        buttons = (Qt.LeftButton, Qt.LeftButton, Qt.LeftButton, Qt.MiddleButton, Qt.RightButton)
        keys = (Qt.Key_1, Qt.Key_5, Qt.Key_0, Qt.Key_F, Qt.Key_Escape, Qt.Key_Return, Qt.Key_X, Qt.Key_R, Qt.Key_Left, Qt.Key_Up)
        def pos(): return QPoint(rnd.randint(5, v.vtk.width() - 5), rnd.randint(5, v.vtk.height() - 5))
        def on_part():
            ids = [p.id for p in g.doc.assembly.parts()]
            if not ids: return pos()
            b = g.bounds(rnd.choice(ids)); return g.at(tuple(rnd.uniform(b[i], b[i + 3]) for i in range(3)))
        for i in range(260):
            r = rnd.random(); where = on_part() if rnd.random() < .75 else pos()
            if r < .38: g.click(where, rnd.choice(buttons), rnd.choice((Qt.NoModifier, Qt.NoModifier, Qt.ShiftModifier)))
            elif r < .55: g.drag(where, pos(), rnd.choice(buttons), steps=3)
            elif r < .63: g.hover(where)
            elif r < .72: v.set_tool(rnd.choice(tools))
            elif r < .80: g.key(rnd.choice(keys))
            elif r < .86: ctl.undo()
            elif r < .90: ctl.redo()
            elif r < .93: ctl.select([n for n in list(g.doc.assembly.nodes)[:2]]); ctl.group()
            elif r < .95: ctl.ungroup()
            elif r < .97 and len(g.doc.assembly.nodes) > 3: ctl.delete_selection()
            else: g.wheel(where, rnd.choice((120, -120)))
            g.pump()
        v.exit_tool()
    """, 600)
