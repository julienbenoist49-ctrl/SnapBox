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


def test_caliper_points_edges_and_faces(tmp_path):
    """Mesurer : accroche jaune d'un coin, longueur d'une arête dès le premier clic, distance, ΔX/ΔY/ΔZ et étiquette 3D au second ;
    la pièce A supprimée entre les deux clics ne fait rien tomber."""
    run(tmp_path, """
        a = g.plate(120, 80, 4, (0, 0, 0)); c = g.plate(30, 30, 4, (160, 0, 0)); v.view("top"); v.fit(); ctl.select([])
        lines = []; v.measureDone.connect(lambda l: lines.append(l))
        v.set_tool("measure"); b = g.bounds(a)
        # 1 mm à l'intérieur : sur un petit écran un pixel vaut 0,7 mm, plus près l'arrondi tomberait hors de la pièce
        corner = g.at((b[0] + 1.0, b[1] + 1.0, b[5])); g.hover(corner)
        assert v.marker.GetVisibility() and v.tool_label.text().startswith("Sommet"), v.tool_label.text()
        g.click(corner); assert v.measure_first is not None and v.measure_first.kind == "point"
        g.click(g.at((b[3] - 1.0, b[4] - 1.0, b[5]))); g.pump()
        text = v.measure_text.GetInput()
        assert v.measure_first is None and v.measure_text.GetVisibility() and "d = " in text, text
        assert abs(float(text.split("=")[1].split("mm")[0]) - (120 ** 2 + 80 ** 2) ** 0.5) < 0.01, text
        assert any("ΔX = 120.000" in s for s in lines[-1]), lines[-1]
        assert not hasattr(win, "measure_dialog"), "plus de fenêtre au milieu de la vue : tout est dans le bandeau"
        hud = v.hud; assert hud.isVisible() and hud.pages["measure"].isVisible() and hud.title.text() == "Pied à coulisse"
        assert hud.measure_plain.startswith("d = 144.22   ΔX = 120.00   ΔY = 80.00   ΔZ = 0.00"), hud.measure_plain
        from src.ui.gizmo import AXIS_COLORS
        from src.ui.tool_hud import AXIS_HEX
        shown = hud.measure_values.text()
        assert f"color:{AXIS_HEX['ΔX']}'>ΔX = 120.00" in shown and f"color:{AXIS_HEX['ΔY']}'>ΔY = 80.00" in shown, shown
        assert len(text.strip().splitlines()) == 1, "ΔX / ΔY / ΔZ ne sont plus sous d : ils sont sur leurs projections"
        assert v.measure_axes[0].GetVisibility() and v.measure_axes[1].GetVisibility() and not v.measure_axes[2].GetVisibility()
        for k, want in ((0, "ΔX 120.00"), (1, "ΔY 80.00")):
            t = v.measure_deltas[k]
            assert t.GetVisibility() and t.GetInput().strip() == want, t.GetInput()
            assert tuple(round(c, 3) for c in t.GetTextProperty().GetColor()) == tuple(round(c, 3) for c in AXIS_COLORS[k]), "couleur du trait"
            assert tuple(round(c, 3) for c in v.measure_axes[k].GetProperty().GetColor()) == tuple(round(c, 3) for c in AXIS_COLORS[k])
        assert not v.measure_deltas[2].GetVisibility(), "ΔZ nul : ni projection ni étiquette"
        assert hud.measure_copy.isEnabled() and hud.measure_copy.text() == "Copier les mesures"
        hud.measure_copy.click(); g.pump()
        assert QApplication.clipboard().text().splitlines()[0] == "d = 144.222 mm" and hud.measure_copy.text() == "Copié !"
        g.pump(1700); assert hud.measure_copy.text() == "Copier les mesures"
        g.click(g.at((b[0] + 30, b[1] + 0.15, b[5]))); g.pump()
        assert v.measure_first.kind == "edge" and v.measure_text.GetInput().strip() == "L = 120.00 mm", v.measure_text.GetInput()
        assert hud.measure_plain.startswith("L = 120.00") and not any(a.GetVisibility() for a in v.measure_axes)
        assert not any(t.GetVisibility() for t in v.measure_deltas), "arête parallèle à X : une seule grandeur"
        ctl.select([a]); ctl.delete_selection(); g.pump(); cb = g.bounds(c)
        g.click(g.at(((cb[0] + cb[3]) / 2, (cb[1] + cb[4]) / 2, cb[5]))); g.pump(); g.hover(QPoint(300, 300))
        g.click(g.at(((cb[0] + cb[3]) / 2, (cb[1] + cb[4]) / 2, cb[5]))); g.pump()
        v.exit_tool(); assert not v.measure_text.GetVisibility() and not any(a.GetVisibility() for a in v.measure_axes + v.measure_deltas)
    """)


def test_master_rebase_tab_unlocks_and_keeps_instances_in_place(tmp_path):
    """Onglet Recalage : libre pour un composant absent du projet ; posé, il se déverrouille (aucune instance figée) ou se
    recale avec mise à jour à la validation (instance figée) ; après compilation, aucune instance n'a bougé, Annuler compris."""
    run(tmp_path, """
        from PySide6.QtCore import QTimer
        from src.ui.component_editor import ComponentEditor
        uid = g.lib.search("RJ45")[0].uuid
        free_uid = g.lib.search("voyant")[0].uuid
        ed = ComponentEditor(g.lib, g.lib.shape(free_uid), g.lib.definition(free_uid), False, ctl, win); ed.show(); g.pump(30)
        assert ed.tabs.isTabEnabled(1) and ed.tabs.tabToolTip(1) == "Réorienter les axes et replacer l'origine X/Y/Z du composant"
        assert ed.rebase_banner.isHidden() and ed.align_content.isEnabled(), "absent du projet : recalage libre"
        ed.reject(); g.pump()
        plate = g.plate(160, 100, 3, (0, 0, 0))
        topo = g.doc.provider.topology(g.doc.assembly.part(plate))
        top = max((f for f in topo.face_infos() if f.kind == "plane"), key=lambda f: (round(f.normal[2], 6), f.area))
        seated = ctl.insert_library(uid, tf.translation(0, 0, 30)); g.pump()
        anchor = next(a for a in g.doc.provider.info(g.doc.assembly.part(seated)).anchors if a.kind == "mount")
        x = top.xdir or tf.any_perpendicular(top.normal)
        ctl.run(C.MateNodes(seated, (anchor.origin, anchor.normal, anchor.xdir), plate, (top.center, top.normal, x),
                            support=(top.center, top.normal, x, top.uv_bounds)))
        ctl.run(C.SetRelation(seated, {"du": 30.0, "dv": 25.0}))
        free = ctl.insert_library(uid, tf.chain(tf.translation(150, 40, 0), tf.rot_z(30.0))); g.pump()
        before = {n: g.bounds(n) for n in (seated, free)}
        lw = win.show_library(); g.pump()
        seen = {}
        def drive(steps):
            ed = QApplication.activeModalWidget()
            try:
                assert isinstance(ed, ComponentEditor), ed
                seen["tab"] = ed.tabs.isTabEnabled(1)
                seen["banner"] = not ed.rebase_banner.isHidden()
                seen["locked"] = not ed.align_content.isEnabled()
                seen["button"] = ed.rebase_button.text()
                seen["text"] = ed.rebase_text.text()
                ed.rebase_button.click()
                seen["unlocked"] = ed.align_content.isEnabled() and ed.rebase_button.isHidden()
                steps(ed)
                ed.compile()
            except Exception as exc:
                seen["error"] = repr(exc); ed.reject()
        QTimer.singleShot(150, lambda: drive(lambda ed: (ed._rotate(0, 90), ed._origin_center())))
        lw.open_editor_for(uid); g.pump(50)
        assert "error" not in seen, seen
        assert seen["tab"] and seen["banner"] and seen["locked"] and seen["unlocked"], seen
        assert seen["button"] == "Déverrouiller le recalage" and "posé 2 fois" in seen["text"], seen
        for n in (seated, free):
            assert all(abs(p - q) < 1e-6 for p, q in zip(g.bounds(n), before[n])), (n, g.bounds(n), before[n])
        assert g.doc.assembly.node(seated).constraint.target == plate
        # annuler / rétablir : les états de l'historique connaissent le recalage, rien ne saute
        ctl.undo(); g.pump(); assert all(abs(p - q) < 1e-6 for p, q in zip(g.bounds(seated), before[seated]))
        assert free not in g.doc.assembly.nodes
        ctl.redo(); g.pump(); assert all(abs(p - q) < 1e-6 for p, q in zip(g.bounds(free), before[free]))
        # instance figée : recalage proposé avec mise à jour à la validation ; elle ne bouge pas
        ctl.select([free]); win.actions["lock"].trigger(); g.pump(); assert g.doc.assembly.node(free).locked
        seen.clear()
        QTimer.singleShot(150, lambda: drive(lambda ed: ed._rotate(2, -90)))
        lw.open_editor_for(uid); g.pump(50)
        assert "error" not in seen, seen
        assert seen["button"] == "Recaler, puis mettre à jour les instances après validation" and "1 instance(s) figée(s)" in seen["text"], seen
        for n in (seated, free):
            assert all(abs(p - q) < 1e-6 for p, q in zip(g.bounds(n), before[n])), n
        assert g.doc.assembly.node(free).locked
        lw.close(); g.pump()
        assert not g.crash_log()
    """)


def test_clean_gizmo_rotation_toggle_and_quarter_turns(tmp_path):
    """Gizmo épuré : flèches seules ; R ou « Rotation (R) » ajoute les arcs (mémorisé) ; −90° / +90° pivotent d'un clic ;
    les poignées planaires reviennent par les Paramètres."""
    run(tmp_path, """
        a = g.plate(120, 80, 4, (0, 0, 0)); v.view("iso"); v.fit(); ctl.select([a]); v.set_tool("move"); g.pump()
        vis = lambda kind: [act.GetVisibility() for (k, _i), act in v.gizmo.actors.items() if k == kind]
        assert all(vis("axis")) and not any(vis("ring")) and not any(vis("plane")), "par défaut : flèches X / Y / Z seules"
        hud = v.hud; assert hud.pages["move"].isVisible() and not hud.rot_toggle.isChecked() and not hud.rot_box.isVisible()
        # aucun arc ne prend la souris tant qu'il est masqué
        c = v.gizmo.center; s = v.gizmo.size; r = v.gizmo.ring_points_local(2, 0.72)[5]
        from src.render.camera import world_to_display
        d = world_to_display(v.overlay, tf.add(c, tf.scale(r, s)))
        assert v.gizmo.hit(v.overlay, d[0], d[1]) != ("ring", 2)
        g.key(Qt.Key_R, "r"); g.pump()
        assert all(vis("ring")) and ctl.settings.assembly.gizmo_rotation and hud.rot_toggle.isChecked() and hud.rot_box.isVisible()
        assert v.gizmo.hit(v.overlay, d[0], d[1]) == ("ring", 2), "arc Z affiché : il se saisit"
        hud.rot_toggle.click(); g.pump()
        assert not any(vis("ring")) and not ctl.settings.assembly.gizmo_rotation
        # quart de tour : les dimensions au sol s'échangent, la pièce reste sur place
        b0 = g.bounds(a); hud.turn_plus.click(); g.pump(); b1 = g.bounds(a)
        assert abs((b1[3] - b1[0]) - (b0[4] - b0[1])) < 1e-6 and abs((b1[4] - b1[1]) - (b0[3] - b0[0])) < 1e-6
        assert g.doc.stack.undo_label == "Pivoter de +90°"
        hud.turn_minus.click(); g.pump(); assert all(abs(x - y) < 1e-6 for x, y in zip(g.bounds(a), b0))
        win.actions["rot_plus"].trigger(); g.pump(); assert g.doc.stack.undo_label == "Pivoter de +90°"
        ctl.select([]); g.pump(); n = len(g.alerts); hud.turn_plus.click(); g.pump(); assert len(g.alerts) == n + 1, "rien de sélectionné"
        # poignées planaires : option des Paramètres
        st = ctl.settings; st.assembly.gizmo_planes = True; ctl.apply_settings(st); ctl.select([a]); g.pump()
        assert all(vis("plane")) and not any(vis("ring"))
        # angle saisi : visible seulement avec la rotation, axe choisi par bouton
        hud.rot_toggle.click(); g.pump(); hud.move_axis.button(2).click(); hud.move_angle.setValue(90.0)
        b0 = g.bounds(a); hud.move_apply.click(); g.pump(); b1 = g.bounds(a)
        assert abs((b1[3] - b1[0]) - (b0[4] - b0[1])) < 1e-6, "rotation de 90° autour de Z saisie dans la mini-barre"
        assert not g.crash_log()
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
        d = win.show_export2d([a], "top")
        def up(): d.update_preview(); d.wait(); g.pump()
        up()
        assert d.checked_ids() == [a] and d._extent[2] - d._extent[0] == 120 and "120.00 × 80.00" in d.size_label.text()
        from src.core.paths import get_app_root
        svg = d.save("svg", get_app_root() / "plan"); assert svg.suffix == ".svg"
        root = ET.parse(svg).getroot(); ns = "{http://www.w3.org/2000/svg}"
        assert {x.get("id") for x in root.iter(ns + "g")} == {"aretes_cachees", "contours", "percages", "axes", "cotes"}
        circles = [c for c in root.iter(ns + "circle")]; assert len(circles) == 1 and float(circles[0].get("r")) == 6.0, "échelle 1:1"
        d.layers.setChecked(False); d.save("svg", svg); assert not list(ET.parse(svg).getroot().iter(ns + "g"))
        assert d.save("dxf", get_app_root() / "plan.dxf").stat().st_size > 0
        for view in d.view_buttons:
            if view != "face": d.set_view(view); up(); assert d._drawing is not None, view
        v.last_face = None; d.set_view("face"); up(); assert d._drawing is None and not d.svg_button.isEnabled()
        ctl.select([]); v.view("top"); v.fit(); bb = g.bounds(b); g.click(g.at(((bb[0] + bb[3]) / 2, (bb[1] + bb[4]) / 2, bb[5]))); g.pump(); d.wait()
        assert v.last_face and d._dirty and d._job is None and "Générer" in d.info.text(), "face cliquée : aperçu périmé, rien n'est calculé"
        assert d.svg_button.isEnabled(), "l'enregistrement recalcule avec les réglages actuels"
        up(); assert d._drawing is not None and not d._dirty
        # cocher plusieurs options ne lance aucun calcul ; « Générer l'aperçu » en lance un seul
        d.set_view("top"); d.hidden.setChecked(True); d.axes.setChecked(False); d.dims.setChecked(False); g.pump()
        assert d._job is None and d._dirty and not d._timer.isActive()
        up(); assert d._drawing is not None and not d._dirty and d.generate_button.objectName() == ""
        d.check([]); up(); assert d._drawing is None
        d.check(None); assert set(d.checked_ids()) == {a, b}
        ctl.select([a]); ctl.delete_selection(); g.pump(); assert d.checked_ids() == [b]
        ctl.undo(); g.pump(); assert set(d.checked_ids()) == {a, b}
        ctl.document.modified = False; ctl.new_project(); g.pump(); up(); assert d._drawing is None; d.close()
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


def test_wheel_button_pans_then_orbits_with_the_right_button(tmp_path):
    """Molette enfoncée : panoramique dès le premier pixel ; clic droit ajouté : orbite aussitôt. Ni sélection 3D, ni menu."""
    run(tmp_path, """
        a = g.plate(120, 80, 4, (0, 0, 0)); v.view("iso"); v.fit()
        L, M, R = Qt.LeftButton, Qt.MiddleButton, Qt.RightButton
        cam = v.renderer.GetActiveCamera(); picks = []; original = v.pick
        v.pick = lambda *args, **k: picks.append(1) or original(*args, **k)
        state = lambda: (cam.GetFocalPoint(), cam.GetDirectionOfProjection())
        far = lambda p, q: max(abs(i - j) for i, j in zip(p, q)) > 1e-6
        c = QPoint(500, 400); picks.clear()
        f0, d0 = state(); g.mouse("press", c, M); g.mouse("move", c + QPoint(1, 0), held=M)
        f1, d1 = state(); assert far(f0, f1) and not far(d0, d1), "panoramique au premier pixel"
        g.mouse("press", c + QPoint(1, 0), R, held=M | R); g.mouse("move", c + QPoint(2, 1), held=M | R)
        f2, d2 = state(); assert far(d1, d2), "orbite dès que le clic droit s'ajoute"
        g.mouse("release", c + QPoint(2, 1), R, held=M); g.mouse("move", c + QPoint(9, 1), held=M)
        f3, d3 = state(); assert not far(d2, d3) and far(f2, f3), "retour au panoramique"
        g.mouse("release", c + QPoint(9, 1), M)
        # ordre inverse : droit d'abord, puis la molette, sans bouger : jamais de menu
        g.mouse("press", c, R); g.mouse("press", c, M, held=M | R); g.mouse("move", c + QPoint(1, 1), held=M | R)
        assert far(state()[1], d3)
        g.mouse("release", c, R, held=M); g.mouse("release", c, M)
        assert not g.menus and not picks, (g.menus, picks)
        g.click(g.at((-500, 0, 0)) if False else QPoint(40, 600), R); assert len(g.menus) == 1, "le clic droit bref garde son menu"
        # une petite pièce cadrée, puis une très grande : la caméra ne doit pas rester dans la matière
        big = g.plate(900, 700, 300, (-400, -300, -100)); v.render()
        near, far_plane = cam.GetClippingRange(); d = cam.GetDirectionOfProjection(); b = g.bounds(big)
        depths = [tf.dot(tf.sub((x, y, z), cam.GetPosition()), d) for x in (b[0], b[3]) for y in (b[1], b[4]) for z in (b[2], b[5])]
        assert 0 < near <= min(depths) + 1e-6 and max(depths) <= far_plane + 1e-6
    """)


def test_toolbars_move_hide_and_come_back(tmp_path):
    run(tmp_path, """
        from PySide6.QtWidgets import QToolBar
        from src.ui.main_window import TOOLBARS
        bars = win.toolbars; assert [k for k, _t, _a in TOOLBARS] == list(bars) and len(bars) == 6
        assert all(b.isMovable() and b.isFloatable() and b.allowedAreas() == Qt.AllToolBarAreas for b in bars.values())
        def check():
            for key, _t, names in TOOLBARS:
                for n in names:
                    w = bars[key].widgetForAction(win.actions[n]) if n else None
                    assert n is None or (w is not None and w.isVisible() and w.popupMode() != w.ToolButtonPopupMode.InstantPopup), (key, n)
        check()
        win.resize(1100, 700); g.pump(50); assert win.width() <= 1100, win.width(); check()  # écran de 1024 px (CI) : Windows bride la largeur
        assert bars["align"].toolButtonStyle() == Qt.ToolButtonIconOnly, "petite fenêtre : toutes les icônes restent visibles"
        win.resize(1280, 800); g.pump(50)
        # une barre ancrée à gauche, une flottante, une masquée : tout revient au lancement suivant
        win.addToolBar(Qt.LeftToolBarArea, bars["align"]); bars["display"].hide(); win.labels_action.setChecked(False); g.pump(50)
        win._save_state(); assert ctl.settings.window_state["state"]
        again = MainWindow(Controller(Settings.load() if hasattr(Settings, "load") else ctl.settings, g.lib)); again.show(); g.pump(50)
        assert again.toolBarArea(again.toolbars["align"]) == Qt.LeftToolBarArea
        assert not again.toolbars["display"].isVisible() and not again.labels_action.isChecked()
        again.reset_layout(); g.pump(50)
        assert again.toolBarArea(again.toolbars["align"]) == Qt.TopToolBarArea and again.toolbars["display"].isVisible()
        assert len(again.createPopupMenu().actions()) >= 9
        again.ctl.document.modified = False; again.close(); g.pump()
        # une disposition abîmée ou d'une autre version ne gêne pas le démarrage
        ctl.settings.window_state = {"state": "00ff", "geometry": "zz"}
        broken = MainWindow(Controller(ctl.settings, g.lib)); broken.show(); g.pump(50)
        assert all(b.isVisible() for b in broken.toolbars.values())
        broken.ctl.document.modified = False; broken.close(); g.pump(); g.clear_crash_log()
        # alignement direct : un clic, sans menu
        a, b = g.plate(40, 30, 4, (0, 0, 0)), g.plate(20, 20, 4, (100, 50, 0)); ctl.select([a]); ctl.select([b], add=True)
        win.actions["center_x"].trigger(); g.pump(); ba, bb = g.bounds(a), g.bounds(b)
        assert abs((ba[0] + ba[3]) - (bb[0] + bb[3])) < 1e-6 and abs((ba[1] + ba[4]) - (bb[1] + bb[4])) > 1
        win.actions["center_y"].trigger(); g.pump(); ba, bb = g.bounds(a), g.bounds(b); assert abs((ba[1] + ba[4]) - (bb[1] + bb[4])) < 1e-6
    """)


def test_selected_machining_keeps_live_dimensions(tmp_path):
    """Usinage choisi dans l'arborescence : cotes X et Y dans la vue, saisie sous le curseur, arête de référence cliquable."""
    run(tmp_path, """
        m = v.machining
        a = g.plate(120, 80, 4, (0, 0, 0)); v.view("top"); v.fit(); b = g.bounds(a)
        v.set_tool("drill"); g.click(g.at((b[0] + 30, b[1] + 40, b[5]))); m.set_tool_values(shape="rect", width=20.0, height=10.0, corner_radius=0.0)
        m.set_position("x", 40.0); m.set_position("y", 30.0); m.apply(); v.exit_tool(); g.pump()
        op = g.doc.assembly.part(a).ops[0]
        win.tree.tree.setCurrentItem(win.tree._sub[("op", a, op.id)]); g.pump()
        assert m.peeked is not None and not v.scene.selection, "cotes affichées, pièce dans sa couleur"
        start = {e: m.edge_value(e) for e in ("left", "bottom")}
        def center(actor):
            (x, y), r = actor.GetPosition(), v._ratio()  # texte centré sur sa position
            return QPoint(int(x / r), int(v.vtk.height() - 1 - y / r))
        def typed(text, key=Qt.Key_Return):
            assert v.dim_edit.isVisible(); v.dim_edit.setText(text); v.dim_edit.textEdited.emit(text); g.pump()
            QApplication.sendEvent(v.dim_edit, QKeyEvent(QEvent.KeyPress, key, Qt.NoModifier)); g.pump()
        # Échap : la position d'avant revient
        g.click(center(m.labels["left"])); v.dim_edit.setText("55"); v.dim_edit.textEdited.emit("55"); g.pump()
        assert abs(m.edge_value("left") - 55) < 1e-6, "l'empreinte suit la frappe"
        typed("60", Qt.Key_Escape); assert abs(m.edge_value("left") - start["left"]) < 1e-6 and not v.dim_edit.isVisible()
        g.click(center(m.labels["left"])); typed("22,5")
        assert abs(m.edge_value("left") - 22.5) < 1e-6 and abs(m.edge_value("bottom") - start["bottom"]) < 1e-6
        assert len(g.doc.assembly.part(a).ops) == 1, "la même opération est recotée"
        ctl.undo(); g.pump(); assert abs(m.edge_value("left") - start["left"]) < 1e-6; ctl.redo(); g.pump()
        # clic sur le nom d'une arête : elle devient l'origine
        g.click(center(m.tags["right"])); assert m.shown.ref_u == "max"
        right = m.edge_value("right"); assert abs(right - (120 - 22.5)) < 1e-6, right
        m.measure_from(True); g.pump(); assert abs(m.edge_value("right") - (right - 10)) < 1e-6, "bord extérieur : moins la demi-largeur"
        g.click(center(m.labels["right"])); typed("pas un nombre"); assert abs(m.edge_value("right") - (right - 10)) < 1e-6
        g.click(center(m.labels["right"])); typed("5"); assert abs(m.edge_value("right") - 5) < 1e-6
        g.click(g.at((b[0] + 8, b[4] - 8, b[5]))); assert m.peeked is None and v.scene.selection == {a}, "un clic sur la pièce revient à elle"
        assert [i.text(0)[:7] for i in win.tree.tree.selectedItems()] == ["Platine"], (win.tree.tree.selectedItems(), win.tree._items)
        win.tree.tree.setCurrentItem(win.tree._sub[("op", a, op.id)]); g.pump(); ctl.run(C.RemoveOp(a, op.id)); g.pump(); assert m.peeked is None
        # même saisie au clic pour les cotes d'un composant posé sur la paroi
        rid = ctl.insert_library(next(e.uuid for e in g.lib.search("RJ45"))); part = g.doc.assembly.part
        top = max((f for f in g.doc.provider.topology(part(a)).face_infos() if f.kind == "plane"), key=lambda f: (round(f.normal[2], 6), f.area))
        anchor = next(i for i in g.doc.provider.info(part(rid)).anchors if i.kind == "mount")
        ctl.run(C.MateNodes(rid, (anchor.origin, anchor.normal, anchor.xdir), a, (top.center, top.normal, top.xdir), support=(top.center, top.normal, top.xdir, top.uv_bounds)))
        ctl.select([rid]); v.view("top"); v.fit(); g.pump(); item = next(i for i in v.dim_items if i.get("axis") == "u")
        g.click(center(item["actor"])); typed("31"); assert abs(part(rid).constraint.du - 31) < 1e-6, part(rid).constraint
    """)


def test_subassembly_element_dims_and_centering_on_another_wall(tmp_path):
    """Un élément d'un sous-assemblage posé a ses cotes aux bords (vue et inspecteur), modifiables au clic ; Centrer X / Y / Z
    sur sa paroi ou sur une autre paroi choisie d'un clic ; plus de sélecteur de couleur dans la fenêtre principale."""
    run(tmp_path, """
        from PySide6.QtWidgets import QLabel, QPushButton, QToolBar, QWidget
        from src.core import geometry as geo
        a = g.plate(160, 100, 3, (0, 0, 0)); other = g.plate(60, 40, 3, (150, 0, 0)); v.view("top"); v.fit()
        part = g.doc.assembly.part
        top = max((f for f in g.doc.provider.topology(part(a)).face_infos() if f.kind == "plane"), key=lambda f: (round(f.normal[2], 6), f.area))
        ids = []
        for k in range(2):
            rid = ctl.insert_library(next(e.uuid for e in g.lib.search("RJ45")))
            anchor = next(i for i in g.doc.provider.info(part(rid)).anchors if i.kind == "mount")
            ctl.run(C.MateNodes(rid, (anchor.origin, anchor.normal, anchor.xdir), a, (top.center, top.normal, top.xdir), support=(top.center, top.normal, top.xdir, top.uv_bounds)))
            ctl.run(C.SetRelation(rid, {"du": 30 + 60 * k, "dv": 50}))
            ids.append(rid)
        ctl.select(ids); ctl.group(); grp = ctl.selection[0]; ctl.select([]); v.fit(); g.pump()
        rj, rj2 = ids; mid = lambda n: geo.bounds_center(g.bounds(n))
        b = g.bounds(rj)
        p = next(q for q in (g.at((b[0] + fx * (b[3] - b[0]), b[1] + fy * (b[4] - b[1]), b[5])) for fx in (0.5, 0.2, 0.8) for fy in (0.5, 0.2, 0.8))
                 if (v.pick(QPointF(q)) or {}).get("part_id") == rj)  # l'ouverture du jack laisse voir la platine
        g.click(p); assert ctl.selection == [grp], ctl.selection
        g.click(p); assert ctl.selection == [rj], "deuxième clic : l'élément du sous-assemblage"
        assert g.doc.assembly.node(rj).constraint is None, "la pose est portée par le groupe"
        assert len(v.dim_items) == 2 and all(i["virtual"] for i in v.dim_items), v.dim_items
        item = next(i for i in v.dim_items if i["axis"] == "u")
        assert abs(item["value"] - (mid(rj)[0] + 80)) < 1e-6, item["value"]
        def center(actor):
            (x, y), r = actor.GetPosition(), v._ratio()
            return QPoint(int(x / r), int(v.vtk.height() - 1 - y / r))
        g.click(center(item["actor"])); assert v.dim_edit.isVisible()
        v.dim_edit.setText("40"); QApplication.sendEvent(v.dim_edit, QKeyEvent(QEvent.KeyPress, Qt.Key_Return, Qt.NoModifier)); g.pump()
        assert abs(mid(rj)[0] - (-40)) < 1e-6, mid(rj)
        assert abs(next(i for i in v.dim_items if i["axis"] == "u")["value"] - 40) < 1e-6, "la cote suit"
        # menu de la cote (clic droit) : bord de référence gardé sur l'élément
        menu = v.build_dim_menu(next(i for i in v.dim_items if i["axis"] == "u"))
        next(x for x in menu.actions() if x.text() == "Bord droit").trigger(); g.pump()
        assert g.doc.assembly.node(rj).dim_refs == {"ref_u": "max"} and abs(mid(rj)[0] - (-40)) < 1e-6
        assert abs(next(i for i in v.dim_items if i["axis"] == "u")["value"] - 120) < 1e-6
        # inspecteur : mêmes cotes, bloc Centrage sur la paroi du groupe
        insp = win.inspector; g.pump(50)
        def shown(kind, name):  # page affichée de l'inspecteur (les pages précédentes peuvent rester en mémoire)
            found = [w for w in insp.findChildren(kind, name) if w.isVisible()]
            assert found, name
            return found[0]
        box = shown(QWidget, "centeringBox")
        cx = next(w for w in box.findChildren(QPushButton) if w.objectName() == "center_u"); assert cx.text() == "Centrer X", cx.text()
        cx.click(); g.pump(50); assert abs(mid(rj)[0]) < 1e-6, "centré en X sur la paroi support du groupe"
        win.actions["center_y"].trigger(); g.pump(50); assert abs(mid(rj)[1]) < 1e-6, "Centrer Y de la barre, sur un élément de groupe"
        win.actions["center_z"].trigger(); g.pump(); assert "perpendiculaire" in win.statusBar().currentMessage(), win.statusBar().currentMessage()
        # autre paroi : un clic sur la face de la petite platine
        shown(QPushButton, "pickCenterFace").click(); g.pump()
        assert v._face_pick and v.hud.title.text() == "Paroi de référence"
        g.key(Qt.Key_Escape); assert not v._face_pick and ctl.center_face is None, "Échap annule le choix"
        shown(QPushButton, "pickCenterFace").click(); g.pump()
        ob = g.bounds(other); g.click(g.at((ob[3] - 6, ob[4] - 6, ob[5])))
        assert not v._face_pick and ctl.center_face is not None and ctl.center_face[0] == other, ctl.center_face
        assert ctl.selection == [rj], "le clic de choix ne change pas la sélection"
        g.pump(50); assert "face choisie" in shown(QWidget, "centeringBox").findChildren(QLabel)[0].text()
        win.actions["center_x"].trigger(); g.pump()
        assert abs(mid(rj)[0] - (ob[0] + ob[3]) / 2) < 1e-6 and abs(mid(rj)[2] - (b[2] + b[5]) / 2) < 1e-6, "sur l'autre paroi, sans quitter la sienne"
        ctl.undo(); g.pump(); assert abs(mid(rj)[0]) < 1e-6
        g.pump(50); shown(QPushButton, "supportCenterFace").click(); g.pump(); assert ctl.center_face is None
        # le groupe entier garde ses cotes et son centrage habituels
        ctl.select([grp]); g.pump(); assert len(v.dim_items) == 2 and not any(i["virtual"] for i in v.dim_items)
        # point 5 : plus de sélecteur de couleur dans la fenêtre principale (il reste dans la bibliothèque)
        assert "color" not in win.actions
        assert not any("Couleur" in a.text() for bar in win.findChildren(QToolBar) for a in bar.actions())
        ctl.select([rj2]); g.pump(50)
        texts = [w.text() for w in insp.findChildren(QPushButton) if w.isVisible()]
        assert "Personnaliser les couleurs" not in texts and "Couleur…" not in texts and "Revenir au modèle maître" in texts, texts
    """)


def test_library_list_view_columns_filters_and_custom_properties(tmp_path):
    """Bibliothèque : bascule Vignettes / Liste mémorisée, propriété personnalisée ajoutée dans le panneau (enregistrée
    aussitôt), devenue colonne, filtrée par comparaison, triée ; double-clic sur une ligne = insertion."""
    run(tmp_path, """
        from PySide6.QtWidgets import QLabel
        from src.core.settings import load_settings
        from src.ui.component_editor import ComponentEditor
        win.actions["library"].trigger(); g.pump(); lw = win.library_window
        assert lw.isVisible() and not lw.list_mode and not lw.columns_button.isVisible()
        n = len(g.lib)
        lw.mode_buttons["list"].click(); g.pump()
        assert lw.list_mode and lw.columns_button.isVisible() and lw.proxy.rowCount() == n
        assert load_settings().library_view.mode == "list", "mode mémorisé dans settings.json"
        titles = [lw.model.horizontalHeaderItem(i).text() for i in range(lw.model.columnCount())]
        assert titles == ["Nom", "Référence", "Catégorie", "Sous-catégorie", "Fabricant", "Fournisseur", "Réf. fournisseur", "Dimensions (mm)"], titles
        uid = next(e.uuid for e in g.lib.search("RJ45")); lw._select_uid(uid); g.pump()
        assert lw.current_uid() == uid and lw.props_box.isEnabled()
        # propriété personnalisée : nom, puis valeur ; enregistrée aussitôt (miniature gardée)
        thumb = g.lib.thumbnail(uid)
        lw.props.add_row(); t = lw.props.table; r = t.rowCount() - 1
        t.item(r, 0).setText("Tension"); g.pump(); t.item(r, 1).setText("24 V"); g.pump(20)
        assert g.lib.definition(uid).properties == {"Tension": "24 V"}, g.lib.definition(uid).properties
        assert g.lib.thumbnail(uid) == thumb and lw.current_uid() == uid
        # elle devient une colonne : menu Colonnes
        menu = lw.columns_menu(); act = next(a for a in menu.actions() if a.text() == "Tension")
        assert not act.isChecked(); act.setChecked(True); g.pump(20)
        titles = [lw.model.horizontalHeaderItem(i).text() for i in range(lw.model.columnCount())]
        assert titles[-1] == "Tension" and "prop:Tension" in load_settings().library_view.columns, titles
        # filtre par colonne : comparaison numérique, puis texte
        ed = lw.filter_bar.editors["prop:Tension"]
        lw.table.scrollTo(lw.proxy.index(0, len(titles) - 1)); g.pump()
        assert ed.isVisible(), "le filtre suit sa colonne quand la liste défile"
        h = lw.table.horizontalHeader(); col = len(titles) - 1
        assert abs(ed.x() - (h.sectionViewportPosition(col) + lw.table.frameWidth())) <= 1, (ed.x(), h.sectionViewportPosition(col))
        ed.setText(">20"); g.pump(); assert lw.proxy.rowCount() == 1 and lw.current_uid() == uid
        ed.setText(">30"); g.pump(); assert lw.proxy.rowCount() == 0 and lw.footer.text().startswith("0 affiché"), lw.footer.text()
        ed.clear(); lw.filter_bar.editors["name"].setText("rj"); g.pump(); assert lw.proxy.rowCount() == 1
        lw.filter_bar.clear(); g.pump(); assert lw.proxy.rowCount() == n
        # tri : dimensions décroissantes, la plus grosse pièce d'abord
        dims = titles.index("Dimensions (mm)"); lw.table.sortByColumn(dims, Qt.DescendingOrder); g.pump()
        biggest = max(g.lib.entries(), key=lambda e: (e.definition.bbox[3] - e.definition.bbox[0]) * (e.definition.bbox[4] - e.definition.bbox[1]) * (e.definition.bbox[5] - e.definition.bbox[2]))
        assert lw.proxy.index(0, 0).data(Qt.UserRole + 1) == biggest.uuid
        # recherche globale : lit aussi les propriétés
        lw.search.setText("24 v"); g.pump(); assert lw.proxy.rowCount() == 1; lw.search.clear(); g.pump()
        # vignettes : la sélection suit
        lw._select_uid(uid); lw.mode_buttons["grid"].click(); g.pump(); assert not lw.list_mode and lw.current_uid() == uid
        lw.mode_buttons["list"].click(); g.pump(); assert lw.current_uid() == uid
        # double-clic sur une ligne : insertion dans l'assemblage, l'inspecteur montre la propriété
        before = len(list(g.doc.assembly.parts()))
        idx = next(lw.proxy.index(r, 1) for r in range(lw.proxy.rowCount()) if lw.proxy.index(r, 0).data(Qt.UserRole + 1) == uid)
        lw.table.doubleClicked.emit(idx); g.pump(50)
        assert len(list(g.doc.assembly.parts())) == before + 1
        assert any(w.text() == "24 V" and w.isVisible() for w in win.inspector.findChildren(QLabel)), "propriété dans l'inspecteur"
        # l'éditeur de composant reprend et enregistre les propriétés
        ed = ComponentEditor(g.lib, g.lib.shape(uid), g.lib.definition(uid), False, ctl, lw)
        assert ed.f_props.properties() == {"Tension": "24 V"} and ed._collect().properties == {"Tension": "24 V"}
        ed.close(); ed.deleteLater(); lw.close(); g.pump()
    """)


def test_magnet_tab_groups_mount_modes_and_anchor_points(tmp_path):
    """Éditeur : modes de pose et points d'ancrage réunis dans l'onglet Aimantation (plus d'onglet Ancres, plus de cases
    dans Infos), détection d'un clic ; la bibliothèque emploie les mêmes termes."""
    run(tmp_path, """
        from PySide6.QtWidgets import QFormLayout, QPushButton
        from src.ui.component_editor import ComponentEditor
        uid = next(e.uuid for e in g.lib.search("RJ45"))
        ed = ComponentEditor(g.lib, g.lib.shape(uid), g.lib.definition(uid), False, ctl, win); ed.show(); g.pump(50)
        names = [ed.tabs.tabText(i) for i in range(ed.tabs.count())]
        assert "Aimantation" in names and "Ancres" not in names and len(names) == 7, names
        page = ed.tabs.widget(names.index("Aimantation"))
        assert all(page.isAncestorOf(cb) for cb in ed.f_rules.values()) and page.isAncestorOf(ed.anchor_list)
        assert not ed.tabs.widget(0).isAncestorOf(ed.f_rules["face"]), "plus de modes de pose dans Infos"
        det = page.findChild(QPushButton, "detectMounting"); assert det.text() == "Détecter points et modes de pose"
        ed.tabs.setCurrentWidget(page); g.pump(); det.click(); g.pump()
        assert ed.detect_label.text().startswith("Détecté :"), ed.detect_label.text()
        ed.close(); ed.deleteLater(); g.pump()
        # bibliothèque : mêmes termes dans le panneau de détails
        win.actions["library"].trigger(); g.pump(); lw = win.library_window
        lw._select_uid(uid); g.pump()
        rows = [lw.details.itemAt(i, QFormLayout.LabelRole).widget().text() for i in range(lw.details.rowCount())]
        assert "Modes de pose" in rows and "Points d'ancrage" in rows and "Ancres" not in rows and "Accroches" not in rows, rows
        lw.close(); g.pump()
    """)


def test_supplier_assembly_unfolds_in_the_tree(tmp_path):
    run(tmp_path, """
        from step_factory import write_nested_step
        from src.core import bodies as bd
        a = ctl.import_cad_file(write_nested_step(r"%s")); g.pump()
        folder = lambda: next(it for it in (win.tree._items[a].child(i) for i in range(win.tree._items[a].childCount())) if it.data(0, Qt.UserRole + 1) == "bodies" or "Sous" in it.text(0))
        assert "(3)" in folder().text(0) and folder().childCount() == 0, "contenu créé à l'ouverture seulement"
        folder().setExpanded(True); g.pump()
        part = g.doc.assembly.part(a); bodies = g.doc.provider.bodies(part); board = next(b for b in bodies if b.name == "Carte")
        item = win.tree._sub[("body", a, board.id)]; assert item.childCount() == 2
        win.tree.tree.setCurrentItem(item); g.pump(); assert v.scene.focus and v.scene.focus[0] == a and ctl.selection == [a]
        full = g.doc.provider.visible_mesh(part).n_triangles
        item.setCheckState(0, Qt.Unchecked); g.pump(50)
        assert g.doc.provider.visible_mesh(g.doc.assembly.part(a)).n_triangles < full and "2 masqu" in folder().text(0)
        ctl.undo(); g.pump(50); assert g.doc.provider.visible_mesh(g.doc.assembly.part(a)).n_triangles == full
        ctl.run(C.SetBlock([a], True)); g.pump(50); assert not any("Sous" in win.tree._items[a].child(i).text(0) for i in range(win.tree._items[a].childCount()))
        ctl.run(C.SetBlock([a], False)); g.pump(50); assert folder()
        win.tree.tree.setCurrentItem(win.tree._sub[("body", a, board.id)]); g.pump(); ctl.select([a]); ctl.delete_selection(); g.pump(50)
        for _ in range(3): ctl.undo(); g.pump(); ctl.redo(); g.pump()
    """ % str(tmp_path / "coffret.step").replace("\\", "/"))


def test_shape_creator_draws_imports_and_machines(tmp_path):
    run(tmp_path, """
        from src.core import profile2d as p2
        import os
        m = v.machining; a = g.plate(160, 90, 3, (0, 0, 0)); v.view("top"); v.fit(); b = g.bounds(a)
        m.open_creator(); c = m.creator; cv = c.canvas; g.pump(50); assert c.isVisible() and not c.use.isEnabled()
        def ev(kind, x, y, button=Qt.LeftButton, mods=Qt.NoModifier):
            p = cv.to_px(x, y); held = button if kind != "release" else Qt.NoButton
            QApplication.sendEvent(cv, QMouseEvent(KINDS[kind], p, cv.mapToGlobal(p), Qt.NoButton if kind == "move" else button, held, mods)); g.pump()
        def click(x, y): ev("press", x, y); ev("release", x, y)
        def key(k, mods=Qt.NoModifier): QApplication.sendEvent(cv, QKeyEvent(QEvent.KeyPress, k, mods)); g.pump()
        c._choose_tool("line")
        for x, y in ((0, 0), (12.2, 0.1), (12, 8), (0, 8)): click(x, y)
        assert c.use.isEnabled(), "un tracé ouvert se referme tout seul"
        click(0, 0); s = cv.sketch; assert len(s.contours) == 1 and abs(p2.area(s.contours[0]) - 96) < 1e-6, s.contours
        c.corner.setValue(2.0); c._choose_tool("fillet"); click(12, 8); c._choose_tool("chamfer"); click(0, 8)
        import math
        assert abs(p2.area(s.contours[0]) - (96 - (4 - math.pi) - 2)) < 1e-6
        c.corner.setValue(50.0); click(0, 0); assert "grand" in c.summary.text() and len(s.contours[0]) == 6
        c._choose_tool("edit"); ev("press", 0, 0); ev("move", -3, 0); ev("release", -3, 0); assert s.contours[0][0][:2] == (-3.0, 0.0)
        key(Qt.Key_Z, Qt.ControlModifier); assert s.contours[0][0][:2] == (0.0, 0.0)
        c.table.item(1, 0).setText("14"); g.pump(); assert s.contours[0][1][0] == 14.0
        c.table.item(1, 0).setText("abc"); g.pump(); assert s.contours[0][1][0] == 14.0
        key(Qt.Key_Delete); c._choose_tool("arc"); click(30, 0); click(40, 0); click(35, -5); key(Qt.Key_Escape)
        # import d'un contour
        svg = os.path.join(os.environ["SNAPBOX_APP_ROOT"], "forme.svg")
        open(svg, "w").write('<svg xmlns="http://www.w3.org/2000/svg" width="40mm" height="20mm" viewBox="0 0 40 20"><path d="M0 0H30V10H0Z"/><circle cx="15" cy="5" r="2"/></svg>')
        c.tabs.setCurrentIndex(1); assert c.load_file(svg); g.pump()
        assert c.found.count() == 2 and len(s.contours) == 1 and p2.bounds(s.contours)[1] - p2.bounds(s.contours)[0] == 30.0
        c.factor.setValue(2.0); g.pump(); assert abs(abs(p2.area(s.contours[0])) - 1200) < 1e-6
        open(svg, "w").write("<svg"); assert not c.load_file(svg) and "forme.svg" in c.summary.text()
        # forme normalisée, puis pose dans l'atelier
        c.tabs.setCurrentIndex(2)
        from src.core.standard_shapes import SHAPES
        for k in SHAPES: c._pick_standard(k); assert c.use.isEnabled(), k
        c._pick_standard("fan40"); g.pump(); assert len(s.contours) == 5
        c.use.click(); g.pump(); assert not c.isVisible() and v.tool == "drill"
        g.click(g.at((b[0] + 60, b[1] + 45, b[5]))); g.pump(); assert m.active and m.session.spec.shape == "profile"
        before = g.doc.provider.volume(g.doc.assembly.part(a))[0]; m.set_position("x", 60.0); m.apply(); g.pump()
        part = g.doc.assembly.part(a); assert len(part.ops) == 1 and not g.doc.provider.machining_errors(part)
        assert g.doc.provider.volume(part)[0] < before - 3000
        v.exit_tool(); win.edit_op(a, part.ops[0].id); g.pump(); assert m.session.spec.shape == "profile" and len(m.session.spec.profile) == 5
        m.open_creator(); g.pump(); assert len(cv.sketch.contours) == 5; c.close(); v.exit_tool()
    """)


def test_component_editor_sub_parts(tmp_path):
    """STEP composé dans l'éditeur : corps choisi dans l'aperçu, masqué, supprimé, rétabli, recoloré, empreinte, compilation."""
    run(tmp_path, """
        from step_factory import write_nested_step
        from src.core import bodies as bd, geometry as geo, profile2d as p2
        from src.core.component import ComponentDefinition
        from src.core.step_io import import_cad
        from src.ui.component_editor import ComponentEditor
        res = import_cad(write_nested_step(r"%s"))
        d = ComponentDefinition(name=res.name, face_colors=dict(res.face_colors), bodies=list(res.bodies))
        ed = ComponentEditor(g.lib, res.shape, d, True, ctl, win); ed.show(); g.pump(50); tab = ed.bodies_tab
        assert ed.tabs.currentWidget() is tab and ed.width() >= min(1200, ed.screen().availableSize().width() - 40)
        def mouse(kind, pos, button=Qt.LeftButton, held=None, mods=Qt.NoModifier):
            held = (button if kind == "press" else Qt.NoButton) if held is None else held
            QApplication.sendEvent(ed.vtk, QMouseEvent(KINDS[kind], QPointF(pos), ed.vtk.mapToGlobal(QPointF(pos)), Qt.NoButton if kind == "move" else button, held, mods)); g.pump()
        ed._view("top"); g.pump()
        x, y = world_to_display(ed.renderer, (35, 25, 2))[:2]; r = ed._ratio(); at = QPoint(int(x / r), int(ed.vtk.height() - 1 - y / r))
        mouse("press", at); mouse("release", at)
        cover = next(b for b in ed.d.bodies if b.is_leaf and b.name.startswith("Capot")); board = next(b for b in ed.d.bodies if b.name == "Carte")
        assert tab.selected() == [cover.id] and ed.selected_faces == set(cover.faces), tab.selected()
        # mêmes gestes que la vue principale
        cam = ed.renderer.GetActiveCamera(); f0, d0 = cam.GetFocalPoint(), cam.GetDirectionOfProjection(); M, R = Qt.MiddleButton, Qt.RightButton
        mouse("press", at, M); mouse("move", at + QPoint(1, 0), held=M); assert cam.GetFocalPoint() != f0 and cam.GetDirectionOfProjection() == d0
        mouse("press", at, R, held=M | R); mouse("move", at + QPoint(3, 3), held=M | R); assert cam.GetDirectionOfProjection() != d0
        mouse("release", at, R, held=M); mouse("release", at, M); assert tab.selected() == [cover.id]
        tab.paint((0.0, 1.0, 0.0, 1.0)); assert all(ed.d.face_colors[f] == (0.0, 1.0, 0.0, 1.0) for f in cover.faces)
        triangles = ed.polydata.GetNumberOfCells()
        tab.items[board.id].setCheckState(0, Qt.Unchecked); g.pump(); assert ed.polydata.GetNumberOfCells() < triangles and not any(b.visible for b in bd.leaves(ed.d.bodies, board.id))
        tab.items[board.id].setCheckState(0, Qt.Checked); g.pump(); assert ed.polydata.GetNumberOfCells() == triangles
        # suppression, recalage, rétablissement : couleurs et positions suivent
        ed._origin_base(); g.pump(); tab.select_face(cover.faces[0]); tab.delete(); g.pump()
        assert len(bd.leaves(ed.d.bodies)) == 2 and len(ed.topo.faces) == 6 and all(c[2] > 0.5 for c in ed.d.face_colors.values()), ed.d.face_colors
        tab.restore(); g.pump(); assert len(ed.topo.faces) == 12 and ed.d.face_colors[cover.faces[0]] == (0.0, 1.0, 0.0, 1.0)
        assert abs(geo.bounds(ed.shape, False)[2]) < 1e-3, "le recalage est conservé"
        # empreinte : seules les broches percent, l'appui étant sous elles
        ed.d.anchors = []; ed._origin_base(); from src.core.component import Anchor
        ed.d.anchors = [Anchor("Appui", (0, 0, 20.0), (0, 0, 1.0), (1, 0, 0), "mount")]
        tab.items[board.id].setCheckState(2, Qt.Checked); g.pump(); ed._auto_cutout(); g.pump()
        cut = ed._cutout_from_table(); assert [(f.shape, round(f.diameter, 3)) for f in cut.features] == [("circle", 3.0)] * 2, cut.features
        # créateur de formes : contour libre conservé par le tableau
        ed.open_creator(); g.pump(); assert len(ed.creator.canvas.sketch.contours) == 2
        ed.creator._replace([p2.polygon([(0, 0), (20, 0), (10, 15)])]); ed.creator.set_anchor("origin"); ed.creator.use.click(); g.pump()
        (f,) = ed._cutout_from_table().features; assert f.shape == "path" and [p[:2] for p in f.points] == [(0, 0), (20, 0), (10, -15)], f.points
        ed.f_name.setText("Coffret"); ed.compile(); g.pump()
        back = Library(g.lib.directory); back.refresh(); saved = back.definition(ed.d.uuid)
        assert saved.cutout.features[0].shape == "path" and len(saved.bodies) == len(ed.d.bodies) and sum(b.cutout for b in saved.bodies) == 2
        # modèle maître existant : géométrie immuable, mais corps masquables
        again = ComponentEditor(g.lib, g.lib.shape(ed.d.uuid), g.lib.definition(ed.d.uuid), False, ctl, win); again.show(); g.pump()
        again.bodies_tab.items[cover.id].setSelected(True); g.pump(); assert not again.bodies_tab.buttons["delete"].isEnabled() and again.bodies_tab.buttons["hide"].isEnabled()
        again.reject(); g.pump()
    """ % str(tmp_path / "coffret.step").replace("\\", "/"))


def test_sub_part_is_clicked_then_exported_alone(tmp_path):
    """Composant composé : clic = la pièce, deuxième clic = la sous-pièce, puis export de cette seule sous-pièce."""
    run(tmp_path, """
        import os
        from pathlib import Path
        from PySide6.QtGui import QImage
        from PySide6.QtWidgets import QMenu
        from step_factory import import_into, write_nested_step
        from src.core import bodies as bd, geometry as geo
        from src.core.exporters.drawing import Circle2D
        from src.core.paths import get_app_root
        from src.core.step_io import import_cad
        from src.core.worker import partial_path
        from src.ui.export_dialog import ExportDialog
        out = get_app_root()
        d = import_into(g.lib, write_nested_step(r"%s")); ctl.insert_library(d.uuid); other = g.plate(60, 60, 3, (200, 0, 0)); g.pump()
        pid = next(p.id for p in g.doc.assembly.parts() if p.id != other); part = g.doc.assembly.part(pid)
        leaves = bd.leaves(g.doc.provider.bodies(part)); cover = next(b for b in leaves if b.name.startswith("Capot")); pins = [b.id for b in leaves if b is not cover]
        v.view("top"); v.fit(); g.pump(); ctl.select([])
        b = g.bounds(pid); spot = g.at((b[0] + 3, b[1] + 27, b[2] + 2))  # loin du Gizmo, qui occupe le centre de la pièce sélectionnée
        g.click(spot); assert ctl.selection == [pid] and ctl.current_body() is None, "premier clic : la pièce entière"
        g.click(spot); assert ctl.current_body() == (pid, cover.id), ctl.current_body()
        g.click(spot); assert ctl.selection == [pid] and ctl.current_body() is None, "troisième clic : retour à la pièce"
        # menu de l'arborescence
        menu = QMenu(); win.build_body_menu(menu, pid, cover.id) if hasattr(win, "build_body_menu") else win.tree.build_body_menu(menu, pid, cover.id)
        assert any("Exporter uniquement cette sous-pièce" in a.text() for a in menu.actions()), [a.text() for a in menu.actions()]
        # plan 2D des deux broches seulement
        w = win.show_export2d(keep={pid: pins}, view="top"); w.update_preview(); w.wait(); g.pump()
        assert w.parts.keep() == {pid: sorted(pins)}, w.parts.keep()
        assert [round(e.r, 3) for e in w._drawing.entities if isinstance(e, Circle2D)] == [1.5, 1.5] and abs(w._extent[2] - w._extent[0] - 13.0) < 0.1
        # la case d'une sous-pièce est une vraie case de l'arbre
        row = next(i for i in w.parts._items("body") if i.text(0).startswith("Capot")); row.setCheckState(0, Qt.Checked); g.pump(); w.update_preview(); w.wait()
        assert w.parts.keep() == {pid: None} and abs(w._extent[2] - w._extent[0] - 40.0) < 0.1
        row.setCheckState(0, Qt.Unchecked); g.pump()
        # images : dessin 2D et vue 3D, fond transparent ou blanc, taille exacte
        w.tabs.setCurrentIndex(1); sizes = [w.resolution.itemText(i) for i in range(w.resolution.count())]
        assert [t.split(" (")[0] for t in sizes[:4]] == ["1280 × 720", "1920 × 1080", "2560 × 1440", "3840 × 2160"] and len(sizes) == 5
        w.resolution.setCurrentIndex(2)
        for style, name in ((0, "vue"), (1, "dessin")):
            for clear in (0, 1):
                w.style_box.setCurrentIndex(style); w.background.setCurrentIndex(clear); w.update_preview(); w.wait(); g.pump()
                path = out / f"{name}{clear}.png"; w.save("png", path); w.wait(); g.pump(); img = QImage(str(path))
                assert (img.width(), img.height()) == (2560, 1440), (name, clear, img.size())
                assert img.pixelColor(3, 3).alpha() == (0 if clear == 0 else 255) and not partial_path(path).exists(), (name, clear, img.pixelColor(3, 3).getRgb())
                drawn = sum(img.pixelColor(x, y).alpha() > 0 and img.pixelColor(x, y).lightness() < 240 for x in range(0, 2560, 8) for y in range(0, 1440, 8))
                assert drawn > 50, (name, clear, drawn)
        w.resolution.setCurrentIndex(4); w.width_px.setValue(300); w.height_px.setValue(200); w.save("png", out / "petit.png"); w.wait(); g.pump()
        assert QImage(str(out / "petit.png")).width() == 300
        # courbes exactes : même plan ; annuler ne fige rien
        w.tabs.setCurrentIndex(0); w.exact.setChecked(True); w.update_preview(); w.cancel(); w.wait(); g.pump(); w.exact.setChecked(False); w.update_preview(); w.wait()
        assert w._drawing is not None; w.close()
        # fenêtre d'export complète : STEP d'une seule sous-pièce, en arrière-plan
        e = ExportDialog(ctl, v, win, "step", keep={pid: [cover.id]}); e.show(); g.pump()
        e.export(path=out / "capot.step")
        for _ in range(3000):
            g.pump(10)
            if e._job is None: break
        back = import_cad(out / "capot.step"); assert abs(geo.volume_and_centroid(back.shape)[0] - 2400.0) < 1.0, "le capot, et lui seul"
        e.reject(); g.pump()
    """ % str(tmp_path / "coffret.step").replace("\\", "/"))


def test_shared_shapes_from_creator_to_workshop_and_component(tmp_path):
    """Forme enregistrée en ``.sshp``, reprise en un clic dans l'atelier, associée à un composant, partagée avec un collègue."""
    run(tmp_path, """
        from src.core import profile2d as p2
        from src.core.library import Library
        from src.core.shape_library import ShapeLibrary, SharedShape
        from src.ui.component_editor import ComponentEditor
        from src.ui.shape_creator import TAB_SHARED, TAB_STANDARD
        m = v.machining; a = g.plate(160, 90, 3, (0, 0, 0)); v.view("top"); v.fit(); lib = ctl.library.shapes
        m.open_creator(); c = m.creator; g.pump(50); assert not c.share.isEnabled() and lib.shapes() == []
        c.tabs.setCurrentIndex(TAB_STANDARD); c.shape_filter.setText("pg 11"); g.pump(); tree = c.shapes
        assert [tree.topLevelItem(i).text(0) for i in range(tree.topLevelItemCount()) if not tree.topLevelItem(i).isHidden()] == ["Presse-étoupes"]
        c.shape_filter.clear(); c._pick_standard("button_22"); c.set_anchor("bottom_left"); g.pump()
        assert c.store(SharedShape.from_contours("Bouton Ø22", c.contours(), c._anchor_point(), category="Boutons")) and c.shared.list.count() == 1
        c._pick_standard("iec_c14"); assert c.store(SharedShape.from_contours("Embase C14", c.contours())) and c.shared.list.count() == 2
        assert {p.suffix for p in lib.directory.iterdir()} == {".sshp"}
        c.tabs.setCurrentIndex(TAB_SHARED); assert c.load_shared(lib.named("bouton ø22").uuid) and c.anchor.currentData() == "bottom_left"
        # sommet choisi comme point d'accroche
        c.canvas.selected = None; c.anchor.setCurrentIndex(c.anchor.findData("point")); c._on_anchor(); assert c.anchor.currentData() == "center" and "sommet" in c.summary.text()
        c.canvas.selected = (0, 1); c.anchor.setCurrentIndex(c.anchor.findData("point")); c._on_anchor(); assert c._anchor_point() == tuple(c.canvas.sketch.vertices(0)[1][:2])
        c.set_anchor("bottom_left"); c.use.click(); g.pump()
        x0, _x1, y0, _y1 = p2.bounds(m.spec.profile); assert abs(x0) < 1e-6 and abs(y0) < 1e-6, "point d'accroche à l'origine"
        # atelier : un clic dans la liste du panneau change d'outil, puis pose
        b = g.bounds(a); g.click(g.at((b[0] + 60, b[1] + 45, b[5]))); g.pump(50); panel = win.inspector.machining; assert panel.shared.list.count() == 2
        row = next(panel.shared.list.item(i) for i in range(2) if panel.shared.list.item(i).text() == "Embase C14"); panel.shared.list.itemClicked.emit(row); g.pump()
        assert m.session.spec.profile_name == "Embase C14" and len(m.session.spec.profile) == 3
        m.set_position("x", 60.0); m.set_position("y", 45.0); m.apply(); g.pump(); part = g.doc.assembly.part(a)
        assert len(part.ops) == 1 and len(part.ops[0].features) == 3 and not g.doc.provider.machining_errors(part)
        # un collègue ajoute une forme ; un fichier illisible n'empêche pas de la voir
        ShapeLibrary(Library(lib.directory.parent)).save(SharedShape.from_contours("Trou collègue", [p2.circle(0, 0, 9)]))
        (lib.directory / "abime.sshp").write_text("{", encoding="utf-8")
        panel.shared.refresh_button.click(); g.pump(); assert panel.shared.list.count() == 3 and "abime.sshp" in panel.shared.message.text()
        (lib.directory / "abime.sshp").unlink(); v.exit_tool()
        # forme supprimée entre-temps : message discret, rien ne casse ; les pièces déjà usinées ne changent pas
        uid = lib.named("Embase C14").uuid; lib.delete(uid); m.use_shared(uid); assert any("n'existe plus" in t for t in g.alerts) and len(part.ops[0].features) == 3
        # association à un composant .scmp
        entry = g.lib.search("Voyant")[0]; ed = ComponentEditor(g.lib, g.lib.shape(entry.uuid), g.lib.definition(entry.uuid), False, ctl, win); ed.show(); g.pump()
        ed.open_creator(shared=True); g.pump(); k = ed.creator; assert k.tabs.currentIndex() == TAB_SHARED and k.shared.list.count() == 2
        assert k.load_shared(lib.named("Bouton Ø22").uuid); k.use.click(); g.pump(); ed.compile(); g.pump()
        (f,) = Library_(g.lib.directory).definition(entry.uuid).cutout.features; assert f.shape == "path" and len(f.points) == 4
        # bibliothèque en lecture seule : on lit, on n'enregistre pas
        m.open_creator(); c._pick_standard("sma"); ctl.library.read_only = True; c._refresh(); assert not c.share.isEnabled() and c.use.isEnabled()
        ctl.library.read_only = False; c.close(); v.exit_tool()
    """.replace("Library_(", "(lambda p: (lambda l: (l.refresh(), l)[1])(Library(p)))("))


def test_editor_multi_face_selection(tmp_path):
    """Éditeur de composants : Ctrl+clic ajoute ou retire une face, couleur et opacité appliquées en une fois, tout sélectionner,
    extension par continuité."""
    run(tmp_path, """
        from src.ui.component_editor import ComponentEditor
        entry = g.lib.search("Entretoise")[0]
        ed = ComponentEditor(g.lib, g.lib.shape(entry.uuid), g.lib.definition(entry.uuid), False, ctl, win); ed.show(); g.pump(50)
        pts = {}
        for x in range(10, ed.vtk.width() - 10, 6):
            for y in range(10, ed.vtk.height() - 10, 6):
                h = ed.pick(QPointF(x, y))
                if h is not None and h[0] not in pts: pts[h[0]] = QPoint(x, y)
        assert len(pts) >= 2, pts
        (f1, p1), (f2, p2) = list(pts.items())[:2]
        def click(p, mods=Qt.NoModifier):
            for kind, held in ((QEvent.MouseButtonPress, Qt.LeftButton), (QEvent.MouseButtonRelease, Qt.NoButton)):
                QApplication.sendEvent(ed.vtk, QMouseEvent(kind, QPointF(p), ed.vtk.mapToGlobal(QPointF(p)), Qt.LeftButton, held, mods))
            g.pump()
        click(p1); assert ed.selected_faces == {f1}
        click(p2, Qt.ControlModifier); assert ed.selected_faces == {f1, f2}, "Ctrl+clic ajoute"
        click(p1, Qt.ControlModifier); assert ed.selected_faces == {f2}, "Ctrl+clic retire"
        click(p1, Qt.ShiftModifier); assert ed.selected_faces == {f1, f2}, "Maj+clic aussi"
        ed._apply_color((0.9, 0.1, 0.1, 1.0)); assert ed.d.face_colors[f1] == ed.d.face_colors[f2] == (0.9, 0.1, 0.1, 1.0) and not ed.selected_faces
        click(p1); click(p2, Qt.ControlModifier); ed.opacity.setValue(40); ed._apply_opacity()
        assert ed.d.face_colors[f1] == ed.d.face_colors[f2] == (0.9, 0.1, 0.1, 0.4), ed.d.face_colors[f1]
        ed._select_all_faces(); assert len(ed.selected_faces) == len(ed.topo.faces)
        ed.selected_faces = {f1}; ed.smooth_angle.setValue(90); ed._select_smooth(); assert len(ed.selected_faces) > 1
        ed.selected_faces = set(); ed._select_smooth(); assert "Cliquez d'abord" in ed.color_info.text()
        ed.close()
    """)


def test_splash_settings_and_opening_a_component_file(tmp_path):
    """Écran de chargement (étapes, fermeture sur la fenêtre), case et bouton d'association (désactivé hors SnapBox.exe), double-clic
    sur un .scmp hors de la bibliothèque : copié sur accord puis ouvert dans l'éditeur."""
    run(tmp_path, """
        import shutil
        from src.core.paths import APP_VERSION
        from src.ui.splash import STEPS, Splash
        from src.ui.settings_dialog import SettingsDialog
        s = Splash(APP_VERSION); s.show()
        for key in ("engine", "assoc", "library", "ui", "ready"): s.advance(key)
        assert s.history[-1] == "ready" and s.fraction == 1.0 and s.step == STEPS["ready"][1]
        assert not s.grab().isNull(); s.finish(win); g.pump(); assert not s.isVisible()
        d = SettingsDialog(ctl.settings, win); assert not d.assoc_button.isEnabled() and "SnapBox.exe" in d.assoc_state.text()
        d.assoc_check.setChecked(False); d._accept(); assert d.settings.check_file_associations is False; d.close()
        from src.ui import library_window as lw
        opened = []; lw.ComponentEditor.exec = lambda self: opened.append(self.d.uuid) or 0  # éditeur modal : ouverture constatée
        src = g.lib.search("Voyant")[0]; outside = Path(str(get_app_root())) / "ailleurs"; outside.mkdir()
        copy = outside / "Voyant_recu.scmp"; shutil.copy2(src.path, copy); g.lib.delete(src.uuid); ctl.refresh_library()
        assert win.open_component_file(copy, ask=lambda text: False) is None and ctl.library.get(src.uuid) is None and not opened
        uid = win.open_component_file(copy, ask=lambda text: "bibliothèque" in text); g.pump()
        assert uid == src.uuid and ctl.library.get(uid) is not None and (ctl.library.directory / "Voyant_recu.scmp").exists()
        assert opened == [uid], opened
        win._open_path(copy); g.pump(); assert opened == [uid, uid], "déjà dans la bibliothèque : ouvert directement"
    """.replace("get_app_root()", "__import__('src.core.paths', fromlist=['x']).get_app_root()").replace("Path(", "__import__('pathlib').Path("))


def test_snap_and_slide_on_a_din_rail(tmp_path):
    """Snap & Slide : modules déposés sur un rail DIN, glissés à la souris, juxtaposés, décrochés ; G coupe le mode."""
    run(tmp_path, """
        from PySide6.QtCore import QMimeData
        from PySide6.QtGui import QDragEnterEvent, QDragMoveEvent, QDropEvent
        from PySide6.QtTest import QTest
        from src.core.constraints import SupportRelation
        assert win.actions["snap_slide"].isChecked() and ctl.settings.assembly.snap_slide
        rail = ctl.insert_generated("din_rail", {"profile": "TH35-7.5", "length": 300}); g.pump()
        uid = g.lib.search("voyant")[0].uuid; g.lib.definition(uid).mount_behavior = "rail_1d"
        v.view("top"); v.fit(); g.pump(); top = g.bounds(rail)[5]
        md = QMimeData(); md.setData("application/x-snapbox-component", uid.encode())
        def dnd(world):
            p = g.at(world)
            QApplication.sendEvent(v.vtk, QDragEnterEvent(p, Qt.CopyAction, md, Qt.LeftButton, Qt.NoModifier))
            QApplication.sendEvent(v.vtk, QDragMoveEvent(p, Qt.CopyAction, md, Qt.LeftButton, Qt.NoModifier)); g.pump()
            assert v.slider.ghost.GetVisibility(), "aperçu posé sur le rail"
            QApplication.sendEvent(v.vtk, QDropEvent(QPointF(p), Qt.CopyAction, md, Qt.LeftButton, Qt.NoModifier)); g.pump()
            assert not v.slider.ghost.GetVisibility()
            return ctl.selection[0]
        n0 = len(g.doc.stack._undo); a = dnd((-80, 4, top)); assert len(g.doc.stack._undo) == n0 + 1, "dépôt et pose : une étape"
        b = dnd((60, -5, top))
        for pid in (a, b):
            rel = g.doc.assembly.node(pid).constraint
            assert isinstance(rel, SupportRelation) and rel.target == rail and rel.label == "Clipsé sur rail DIN"
            assert abs(tf.get_translation(g.doc.assembly.world(pid))[1]) < 1e-6, "centré sur l'axe du rail"
        def centre(pid):
            w = g.bounds(pid); return ((w[0] + w[3]) / 2, (w[1] + w[4]) / 2, w[5])
        def x_of(pid):
            w = g.bounds(pid); return w[0], w[3]
        # vers le voisin : bord contre bord, sans interpénétration
        cb = centre(b); g.drag(g.at(centre(a)), g.at((cb[0] - 4, cb[1], cb[2])), steps=12)
        (a0, a1), (b0, b1) = x_of(a), x_of(b); assert abs(a1 - b0) < 0.05, ("juxtaposé", a1, b0)
        assert isinstance(g.doc.assembly.node(a).constraint, SupportRelation)
        # au-delà du milieu du voisin : de l'autre côté
        cb = centre(b); g.drag(g.at(centre(a)), g.at((cb[0] + 4, cb[1], cb[2])), steps=12)
        (a0, a1), (b0, b1) = x_of(a), x_of(b); assert abs(a0 - b1) < 0.05, ("change de côté", a0, b1)
        # Échap pendant le geste : retour au point de départ
        before = g.doc.assembly.world(a); ca = centre(a)
        g.drag(g.at(ca), g.at((ca[0] + 40, ca[1], ca[2])), release=False); assert v.slider.active
        g.key(Qt.Key_Escape); g.mouse("release", g.at(ca)); assert not v.slider.active
        assert tf.is_close(g.doc.assembly.world(a), before, 1e-9)
        # annuler en plein geste : abandonné proprement
        g.drag(g.at(ca), g.at((ca[0] + 30, ca[1], ca[2])), release=False); ctl.undo(); g.pump(); g.mouse("release", g.at(ca))
        assert not v.slider.active and not v.slider.contact.GetVisibility(); ctl.redo(); g.pump()
        # traction perpendiculaire > 15 mm : décroché, la pièce redevient libre
        ca = centre(a); g.drag(g.at(ca), g.at((ca[0], ca[1] + 45, ca[2])), steps=12)
        assert g.doc.assembly.node(a).constraint is None and tf.get_translation(g.doc.assembly.world(a))[1] > 20
        ctl.undo(); g.pump(); assert isinstance(g.doc.assembly.node(a).constraint, SupportRelation)
        # sur paroi : deux embases RJ45 sur une platine, glissement 2D sans recouvrement ni sortie de la face
        wall = g.plate(200, 120, 3, (0, 160, 0)); v.fit(); g.pump(); wb = g.bounds(wall)
        rj_uid = g.lib.search("RJ45")[0].uuid
        r1 = v.slider.drop(rj_uid, QPointF(g.at((-40, 160, wb[5])))) and ctl.selection[0]
        r2 = v.slider.drop(rj_uid, QPointF(g.at((40, 160, wb[5])))) and ctl.selection[0]
        for pid in (r1, r2):
            rel = g.doc.assembly.node(pid).constraint
            assert isinstance(rel, SupportRelation) and rel.target == wall and rel.label == "Posé sur face"
        def on(pid):  # point du dessus qui touche vraiment la pièce (l'embase est creuse en son centre)
            w = g.bounds(pid)
            for fx, fy in ((0.5, 0.5), (0.1, 0.5), (0.9, 0.5), (0.5, 0.1), (0.5, 0.9), (0.1, 0.1)):
                p = (w[0] + fx * (w[3] - w[0]), w[1] + fy * (w[4] - w[1]), w[5])
                hit = v.pick(QPointF(g.at(p)))
                if hit is not None and hit["part_id"] == pid:
                    return p
            raise AssertionError("pièce introuvable sous le pointeur")
        p1 = on(r1); c2 = centre(r2); g.drag(g.at(p1), g.at((c2[0] - 3 + p1[0] - centre(r1)[0], c2[1] + 2, c2[2])), steps=12)
        p, q = g.bounds(r1), g.bounds(r2)
        gaps = [max(q[0] - p[3], p[0] - q[3]), max(q[1] - p[4], p[1] - q[4])]
        assert max(gaps) > -1e-3 and abs(max(gaps)) < 0.05, ("bord contre bord sur la paroi", gaps)
        assert p[0] >= wb[0] - 1e-6 and p[3] <= wb[3] + 1e-6 and p[1] >= wb[1] - 1e-6 and p[4] <= wb[4] + 1e-6, "reste sur la face"
        assert g.doc.assembly.node(r1).constraint.target == wall
        # touche G : mode coupé, un glissement sur la pièce ne la déplace plus
        QTest.keyClick(win, Qt.Key_G); g.pump()
        assert not win.actions["snap_slide"].isChecked() and not ctl.settings.assembly.snap_slide
        before = g.doc.assembly.world(a); ca = centre(a); g.drag(g.at(ca), g.at((ca[0] - 50, ca[1], ca[2])))
        assert tf.is_close(g.doc.assembly.world(a), before, 1e-9)
        win.actions["snap_slide"].trigger(); g.pump(); assert ctl.settings.assembly.snap_slide
        # un rail glisse lui-même sur sa platine, ses modules le suivent
        plate = g.plate(400, 120, 3, (0, 0, -20)); g.pump()
        assert v.slider.behavior(rail) == "surface_2d" and v.slider.behavior(plate) == "surface_2d"
    """)


def test_detected_din_clip_screw_in_hole_and_live_dims(tmp_path):
    """Import : l'encoche DIN détectée coche « rail » et pose le module au fond de l'encoche ; cotes en direct pendant le dépôt,
    coupées par le bouton Cotes ; une vis glissée saute dans le trou le plus proche ; sous-option « arêtes d'abord »."""
    run(tmp_path, """
        from PySide6.QtWidgets import QToolButton
        from src.core import geometry as geo
        from src.core.component import ComponentDefinition
        from src.core.constraints import SupportRelation
        from src.core.mount_detect import detect
        from src.ui.component_editor import ComponentEditor
        body = geo.safe_cut(geo.box(18.0, 80.0, 60.0, (-9.0, -40.0, 0.0)), [geo.box(20.0, 35.4, 5.0, (-10.0, -19.7, -1.0))])
        ed = ComponentEditor(g.lib, body, ComponentDefinition(name="Module DIN essai"), True, ctl, win); ed.show(); g.pump(50)
        assert [k for k, cb in ed.f_rules.items() if cb.isChecked()] == ["rail"] and "DIN" in ed.detect_label.text()
        assert ed.f_rules["edges"].text() == "Aimantation arêtes && bords", "le & ne doit pas devenir un raccourci souligné"
        assert any(a.kind == "rail" for a in ed.d.anchors) and ed.overlay.GetVisibility()
        ed.f_rules["edges"].setChecked(True); ed.f_rules["edges"].setChecked(False)
        ed.compile(); g.pump(); ctl.refresh_library()
        uid = ed.d.uuid; d = g.lib.definition(uid)
        assert d.mount_rules == ["rail"] and d.mount_behavior == "rail_1d"
        rail = ctl.insert_generated("din_rail", {"profile": "TH35-7.5", "length": 300}); g.pump()
        v.view("top"); v.fit(); g.pump(); top = g.bounds(rail)[5]
        v.slider.drag_move(uid, QPointF(g.at((-50, 3, top)))); g.pump()
        assert v.slider.ghost.GetVisibility() and "Cotes :" in v.drag_text.GetInput() and v.slider.dims.GetVisibility()
        v.slider.drag_leave()
        m = v.slider.drop(uid, QPointF(g.at((-50, 3, top)))) and ctl.selection[0]
        rel = g.doc.assembly.node(m).constraint
        assert isinstance(rel, SupportRelation) and rel.label == "Clipsé sur rail DIN"
        t = tf.get_translation(g.doc.assembly.world(m))
        assert abs(t[1] - 2.0) < 1e-6 and abs(t[2] - (top - 4.0)) < 1e-6, ("fond de l'encoche sur le rail", t)
        win.actions["dims"].trigger(); g.pump(); assert not ctl.settings.assembly.live_dims
        v.slider.drag_move(uid, QPointF(g.at((60, 0, top)))); g.pump()
        assert v.slider.ghost.GetVisibility() and "Cotes" not in v.drag_text.GetInput() and not v.slider.dims.GetVisibility()
        v.slider.drag_leave(); win.actions["dims"].trigger(); assert ctl.settings.assembly.live_dims
        btn = win.toolbars["assembly"].widgetForAction(win.actions["snap_slide"])  # Aimant auto : un clic, aucun sous-menu
        assert isinstance(btn, QToolButton) and btn.menu() is None and btn.popupMode() != QToolButton.MenuButtonPopup
        assert win.actions["snap_slide"].text() == "Aimant auto" and not hasattr(win, "edges_first_action")
        # vis M3 glissée près d'un trou du bloc : centrée dedans, sous la tête sur la face
        shape = geo.safe_cut(geo.box(100.0, 60.0, 20.0, (-50.0, -30.0, 0.0)), [geo.cylinder(1.7, 30.0, (x, 15.0, -5.0)) for x in (-30.0, 30.0)])
        det = detect(shape); assert det.rules == ["face", "holes", "edges"]
        blk = ComponentDefinition(name="Bloc percé", anchors=det.anchors, mount_rules=det.rules)
        g.lib.save(blk, shape); ctl.refresh_library()
        b = ctl.insert_library(blk.uuid, tf.translation(0, 200, 0)); g.pump()
        screw = ctl.insert_generated("fastener", {"type": "iso4762", "size": "M3", "length": 10}, tf.translation(0, 170, 60)); g.pump()
        assert v.slider.rules(screw) == {"holes"}
        v.view("top"); v.fit(); g.pump()
        sb = g.bounds(screw)
        g.drag(g.at(((sb[0] + sb[3]) / 2 + 1.5, (sb[1] + sb[4]) / 2, sb[5])), g.at((-28.0, 213.5, 20.0)), steps=14)
        rel = g.doc.assembly.node(screw).constraint
        assert isinstance(rel, SupportRelation) and rel.label == "Dans un trou" and rel.target == b, rel
        t = tf.get_translation(g.doc.assembly.world(screw))
        assert abs(t[0] + 30.0) < 1e-6 and abs(t[1] - 215.0) < 1e-6 and abs(t[2] - 20.0) < 1e-6, t
        assert not g.crash_log()
    """)


def test_lock_button_freezes_parts_against_every_gesture(tmp_path):
    """Cadenas Figer / Déverrouiller (L) : une pièce figée ne glisse plus, n'a plus de Gizmo, refuse flèches, ±90° et
    déplacement saisi ; l'arborescence et l'inspecteur le montrent ; un clic la libère."""
    run(tmp_path, """
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QPushButton
        from src.core.constraints import SupportRelation
        lock = win.actions["lock"]
        assert not lock.isEnabled(), "rien de sélectionné : cadenas grisé"
        bar = win.toolbars["assembly"]
        acts = [a for a in bar.actions() if not a.isSeparator()]
        assert acts.index(win.actions["lock"]) == acts.index(win.actions["snap_slide"]) + 1, "cadenas à côté de l'Aimant auto"
        rail = ctl.insert_generated("din_rail", {"profile": "TH35-7.5", "length": 300}); g.pump()
        uid = g.lib.search("voyant")[0].uuid; g.lib.definition(uid).mount_behavior = "rail_1d"
        v.view("top"); v.fit(); g.pump(); top = g.bounds(rail)[5]
        m = v.slider.drop(uid, QPointF(g.at((-40, 0, top)))) and ctl.selection[0]
        assert isinstance(g.doc.assembly.node(m).constraint, SupportRelation)
        v.set_tool("move"); g.pump()
        assert lock.isEnabled() and not lock.isChecked() and v.gizmo.visible
        QTest.keyClick(win, Qt.Key_L); g.pump()
        assert g.doc.assembly.node(m).locked and lock.isChecked() and lock.text() == "Déverrouiller"
        assert g.doc.stack.undo_label == "Figer"
        assert not v.gizmo.visible and not any(a.GetVisibility() for a in v.gizmo.actors.values()), "pièce figée : pas de Gizmo"
        item = win.tree._items[m]
        assert "Figée" in item.toolTip(1)
        win.inspector.refresh(); g.pump()
        btn = win.inspector.findChild(QPushButton, "lockButton"); assert btn is not None and btn.text() == "Déverrouiller"
        before = g.doc.assembly.world(m); w = g.bounds(m); c = ((w[0] + w[3]) / 2, (w[1] + w[4]) / 2, w[5])
        n_alerts = len(g.alerts)
        g.drag(g.at(c), g.at((c[0] + 60, c[1], c[2])), steps=10)  # glisser le long du rail
        assert tf.is_close(g.doc.assembly.world(m), before, 1e-9) and not v.slider.active
        assert len(g.alerts) > n_alerts and "figée" in g.alerts[-1]
        g.drag(g.at(c), g.at((c[0], c[1] + 50, c[2])), steps=10)  # tirer hors du rail
        assert isinstance(g.doc.assembly.node(m).constraint, SupportRelation) and g.doc.assembly.node(m).constraint.target == rail
        g.key(Qt.Key_Right); win.actions["rot_plus"].trigger(); g.pump()
        v.apply_move((5.0, 0.0, 0.0), 2, 0.0); g.pump()
        assert tf.is_close(g.doc.assembly.world(m), before, 1e-9) and g.doc.stack.undo_label == "Figer"
        # le rail bouge : le module figé le suit
        ctl.select([rail]); g.pump(); assert not lock.isChecked()
        ctl.run(C.MoveBy([rail], tf.translation(0, 30, 0))); g.pump()
        assert abs(tf.get_translation(g.doc.assembly.world(m))[1] - tf.get_translation(before)[1] - 30) < 1e-6
        # projet enregistré puis rouvert : toujours figée
        path = str(Path(r"%TMP%") / "fige.sasm"); ctl.save_project(Path(path)); ctl.open_project(Path(path)); g.pump()
        assert g.doc.assembly.node(m).locked and "Figée" in win.tree._items[m].toolTip(1)
        # un clic sur le cadenas la libère
        ctl.select([m]); g.pump(); assert lock.isChecked()
        lock.trigger(); g.pump()
        assert not g.doc.assembly.node(m).locked and not lock.isChecked() and lock.text() == "Figer"
        w = g.bounds(m); c = ((w[0] + w[3]) / 2, (w[1] + w[4]) / 2, w[5]); x0 = c[0]
        g.drag(g.at(c), g.at((c[0] + 40, c[1], c[2])), steps=10)
        assert g.bounds(m)[0] > w[0] + 20, "libre : elle coulisse de nouveau sur le rail"
        win.actions["rot_minus"].trigger(); g.pump(); assert g.doc.stack.undo_label == "Pivoter de -90°"
        assert not g.crash_log()
    """.replace("%TMP%", str(tmp_path).replace("\\", "/")))


def test_library_edit_lock_between_colleagues(tmp_path):
    """Composant ouvert dans l'éditeur sur un autre poste : message clair, pas d'éditeur, propriétés en consultation ;
    sur ce poste, l'éditeur pose le verrou et le retire en se fermant."""
    run(tmp_path, """
        import json
        from PySide6.QtCore import QTimer
        from src.ui.component_editor import ComponentEditor
        uid = g.lib.search("RJ45")[0].uuid
        lw = win.show_library(); g.pump()
        lock = g.lib.locks.directory / f"{uid}.lock"; lock.parent.mkdir(parents=True, exist_ok=True)
        lock.write_text(json.dumps({"user": "martin", "computer": "PC-ATELIER", "pid": 4242, "since": "2026-12-22T14:32:00"}), encoding="utf-8")
        opened = []
        QTimer.singleShot(150, lambda: (opened.append(QApplication.activeModalWidget()), isinstance(QApplication.activeModalWidget(), ComponentEditor) and QApplication.activeModalWidget().reject()))
        lw.open_editor_for(uid); g.pump(300)
        assert not any(isinstance(w, ComponentEditor) for w in opened), "pas d'éditeur sur un composant pris"
        assert g.boxes and "en cours de modification par martin (poste PC-ATELIER) depuis 14:32" in g.boxes[-1][1], g.boxes
        g.boxes.clear()
        lw._select_uid(uid); g.pump(30)
        assert "En cours de modification par martin" in lw.props_hint.text(), lw.props_hint.text()
        # le collègue a fini : le composant s'ouvre, le verrou est posé pendant l'édition et retiré après
        lock.unlink(); seen = {}
        def drive():
            ed = QApplication.activeModalWidget()
            seen["editor"] = isinstance(ed, ComponentEditor); seen["locked"] = lock.exists()
            ed.reject()
        QTimer.singleShot(150, drive)
        lw.open_editor_for(uid); g.pump(50)
        assert seen == {"editor": True, "locked": True}, seen
        assert not lock.exists() and not g.lib.locks.held
        assert "Enregistrées aussitôt" in lw.props_hint.text()
        lw.close(); g.pump()
        assert not g.crash_log()
    """)


def test_auto_drill_checkbox_in_editor_and_placement(tmp_path):
    """v0.8 : « Percer automatiquement la paroi à la pose » cochée dans l'éditeur (vraie bibliothèque) ; le composant posé
    perce sa platine, la découpe suit la cote, disparaît avec la pièce et revient avec Annuler."""
    run(tmp_path, """
        from PySide6.QtCore import QTimer
        from src.ui.component_editor import ComponentEditor
        uid = g.lib.search("RJ45")[0].uuid
        lw = win.show_library(); g.pump()
        seen = {}
        def drive():
            ed = QApplication.activeModalWidget()
            try:
                assert isinstance(ed, ComponentEditor), ed
                seen["before"] = (ed.c_enable.isChecked(), ed.c_auto.isChecked())
                ed.c_auto.click(); g.pump()
                seen["after"] = (ed.c_enable.isChecked(), ed.c_auto.isChecked())
                ed.compile()
            except Exception as exc:
                seen["error"] = repr(exc); ed.reject()
        QTimer.singleShot(150, drive)
        lw.open_editor_for(uid); g.pump(50)
        assert "error" not in seen, seen
        assert seen["before"] == (True, False) and seen["after"] == (True, True), seen
        assert g.lib.definition(uid).cutout.auto
        lw.close(); g.pump()
        plate = g.plate(160, 100, 3, (0, 0, 0))
        topo = g.doc.provider.topology(g.doc.assembly.part(plate))
        top = max((f for f in topo.face_infos() if f.kind == "plane"), key=lambda f: (round(f.normal[2], 6), f.area))
        rj = ctl.insert_library(uid, tf.translation(0, 0, 30)); g.pump()
        ops = lambda: g.doc.assembly.part(plate).ops
        assert not ops(), "posé en l'air : rien n'est percé"
        anchor = next(a for a in g.doc.provider.info(g.doc.assembly.part(rj)).anchors if a.kind == "mount")
        x = top.xdir or tf.any_perpendicular(top.normal)
        ctl.run(C.MateNodes(rj, (anchor.origin, anchor.normal, anchor.xdir), plate, (top.center, top.normal, x),
                            support=(top.center, top.normal, x, top.uv_bounds))); g.pump()
        assert len(ops()) == 1 and ops()[0].auto and ops()[0].linked_instance == rj, ops()
        o0 = ops()[0].origin
        ctl.run(C.SetRelation(rj, {"du": 30.0, "dv": 25.0})); g.pump()
        assert len(ops()) == 1 and ops()[0].origin != o0, "la découpe suit le composant"
        ctl.select([rj]); ctl.delete_selection(); g.pump(); assert not ops(), "supprimé : la paroi est rebouchée"
        ctl.undo(); g.pump(); assert len(ops()) == 1 and ops()[0].linked_instance == rj
        assert not g.crash_log()
    """)


def test_wire_duct_equip_panel_and_implant_list(tmp_path):
    """v0.8 : goulotte (dialogue et inspecteur), « Équiper la platine » (refus si trop petite, une annulation) et
    « Implanter une liste » sur le rail sélectionné (aperçu ligne par ligne, repères, ligne introuvable signalée)."""
    run(tmp_path, """
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QComboBox, QDialogButtonBox
        from src.ui.dialogs import PartsDialog
        from src.ui.layout_dialogs import EquipPanelDialog, ImplantListDialog
        pd = PartsDialog(ctl.settings, win, 3); pd.show(); g.pump()
        gen, p = pd.value(); assert gen == "wire_duct" and (p["width"], p["height"]) == (40.0, 60.0), p
        pd._update_preview(); assert "Goulotte 40x60" in pd.desc.text(), pd.desc.text(); pd.reject(); g.pump()
        duct = ctl.insert_generated("wire_duct", {"width": 40.0, "height": 60.0, "length": 300.0}); g.pump()
        ctl.select([duct]); g.pump(30)
        combo = next(c for c in win.inspector.findChildren(QComboBox) if c.isVisible() and c.findText("60 × 80 mm") >= 0)
        assert combo.currentText() == "40 × 60 mm", combo.currentText()
        combo.setCurrentIndex(combo.findText("60 × 80 mm")); g.pump(30)
        assert g.doc.assembly.part(duct).source.params["width"] == 60.0 and g.doc.assembly.part(duct).source.params["height"] == 80.0
        ctl.undo(); g.pump(); ctl.undo(); g.pump(); assert duct not in g.doc.assembly.nodes
        # gabarit : rien de sélectionné -> message, pas de dialogue
        plate = g.plate(600, 800, 3, (0, 0, 0)); v.view("top"); v.fit()
        ctl.select([]); win.actions["panel_layout"].trigger(); g.pump()
        assert g.alerts and "sélectionnez" in g.alerts[-1], g.alerts
        ctl.select([plate]); g.pump()
        seen = {}
        def drive_equip():
            dlg = QApplication.activeModalWidget()
            try:
                assert isinstance(dlg, EquipPanelDialog), dlg
                ok = dlg.buttons.button(QDialogButtonBox.Ok)
                dlg.rows.setValue(12); g.pump()
                seen["refused"] = (ok.isEnabled(), dlg.summary.text())
                dlg.rows.setValue(3); g.pump()
                seen["summary"] = dlg.summary.text()
                ok.click()
            except Exception as exc:
                seen["error"] = repr(exc); dlg.reject()
        QTimer.singleShot(150, drive_equip)
        win.actions["panel_layout"].trigger(); g.pump(50)
        assert "error" not in seen, seen
        assert not seen["refused"][0] and "hauteur" in seen["refused"][1], seen
        assert "3 rail(s) de 500 mm" in seen["summary"] and "6 goulotte(s)" in seen["summary"], seen
        asm = g.doc.assembly
        made = list(ctl.selection)
        assert len(made) == 9 and all(asm.node(n).constraint.target == plate for n in made)
        rails = [n for n in made if asm.node(n).source.generator == "din_rail"]
        assert g.doc.stack.undo_label == "Équiper la platine"
        ctl.undo(); g.pump(); assert not any(n in asm.nodes for n in made), "une seule annulation"
        ctl.redo(); g.pump(); assert all(n in asm.nodes for n in made)
        # module DIN d'essai, puis liste implantée sur le rail du haut sélectionné
        uid = g.lib.search("contrôleur")[0].uuid
        d = g.lib.definition(uid).copy(); d.mount_rules = ["rail"]; d.reference = "MOD-DIN-60"
        g.lib.update_definition(d, keep_thumbnail=True); ctl.master_updated({uid})
        top_rail = max(rails, key=lambda r: g.bounds(r)[4])
        ctl.select([top_rail]); g.pump()
        def drive_list():
            dlg = QApplication.activeModalWidget()
            try:
                assert isinstance(dlg, ImplantListDialog), dlg
                seen["selected"] = dlg.on_selected.isChecked()
                dlg.text.setPlainText("Repère;Réf;Qté\\nA1, A2;mod din 60;2\\nX9;inconnu;1\\n")
                dlg._timer.stop(); dlg._update()
                t = dlg.table
                seen["rows"] = [[t.item(r, c).text() for c in range(t.columnCount())] for r in range(t.rowCount())]
                seen["summary"] = dlg.summary.text()
                dlg.buttons.button(QDialogButtonBox.Ok).click()
            except Exception as exc:
                seen["error"] = repr(exc); dlg.reject()
        QTimer.singleShot(150, drive_list)
        win.actions["bom_layout"].trigger(); g.pump(50)
        assert "error" not in seen, seen
        assert seen["selected"], "le rail sélectionné est proposé d'office"
        (a, x9) = seen["rows"]
        assert a[1:4] == ["A1, A2", "mod din 60", "2"] and a[5] == "rail 1", a
        assert x9[4] == "introuvable" and "introuvable" in x9[5], x9
        assert "2 module(s)" in seen["summary"] and "1 ligne(s) non posée(s)" in seen["summary"], seen["summary"]
        mods = list(ctl.selection)
        assert len(mods) == 2 and [asm.node(m).name.split(" – ")[0] for m in mods] == ["A1", "A2"]
        assert all(asm.node(m).constraint.target == top_rail for m in mods)
        assert "1 ligne(s) non posée(s)" in g.alerts[-1] and "inconnu" in g.alerts[-1], g.alerts[-1]
        ctl.undo(); g.pump(); assert not any(m in asm.nodes for m in mods)
        assert not g.crash_log()
    """)


def test_library_subcategories_supplier_reference_and_tolerance(tmp_path):
    """v0.9 : sous-catégories à gauche de la bibliothèque et « Ranger dans… » ; Réf. fournisseur et tolérance de perçage dans
    l'éditeur ; plus de matériau, de densité ni de masse."""
    run(tmp_path, """
        from PySide6.QtWidgets import QInputDialog, QLabel
        from src.ui.component_editor import ComponentEditor, TOL_COLUMN
        assert "mass" not in win.actions
        lw = win.show_library(); g.pump(); tree = lw.categories
        uid = g.lib.search("RJ45")[0].uuid; cat = g.lib.definition(uid).category; n = len(g.lib)
        top = lambda: next(tree.topLevelItem(i) for i in range(tree.topLevelItemCount()) if tree.topLevelItem(i).text(0) == cat)
        assert top().childCount() == 0 and not tree.rootIsDecorated(), "sans sous-catégorie, la liste reste celle d'avant"
        inside = len(g.lib.search("", cat))
        # clic droit ▸ Ranger dans ▸ Nouvelle sous-catégorie
        QInputDialog.getText = staticmethod(lambda *a, **k: ("Douille-4mm", True))
        lw._select_uid(uid); menu = lw.component_menu(uid)
        move = next(a.menu() for a in menu.actions() if a.menu() is not None)
        next(a for a in move.actions() if a.text().startswith("Nouvelle")).trigger(); g.pump(20)
        assert g.lib.definition(uid).subcategory == "Douille-4mm" and lw.current_uid() == uid
        assert [top().child(i).text(0) for i in range(top().childCount())] == ["Douille-4mm"]
        tree.setCurrentItem(top().child(0)); g.pump(); assert lw.list.count() == 1 and lw.current_uid() == uid
        lw.refresh(); g.pump(); assert lw.current_category() == (cat, "Douille-4mm"), "choix gardé après Actualiser"
        tree.setCurrentItem(top()); g.pump(); assert lw.list.count() == inside, "la catégorie montre tout son contenu"
        tree.setCurrentItem(tree.topLevelItem(0)); g.pump(); assert lw.list.count() == n
        assert any("Douille-4mm" in w.text() for w in lw.findChildren(QLabel)), "détails : catégorie ▸ sous-catégorie"
        # éditeur : champs et tolérance
        ed = ComponentEditor(g.lib, g.lib.shape(uid), g.lib.definition(uid), False, ctl, lw); ed.show(); g.pump()
        assert not hasattr(ed, "f_mat") and not hasattr(ed, "f_density") and ed.f_sub.currentText() == "Douille-4mm"
        ed.f_cat.setCurrentText("Une autre"); g.pump(); assert ed.f_sub.currentText() == "Douille-4mm" and ed.f_sub.count() == 1
        ed.f_cat.setCurrentText(cat); g.pump(); assert "Douille-4mm" in [ed.f_sub.itemText(i) for i in range(ed.f_sub.count())]
        ed.f_sup.setText("Distrib"); ed.f_supref.setText("123-4567")
        it = ed.c_table.item(0, TOL_COLUMN); it.setText("+0.2 / 0"); g.pump(); assert it.text() == "+0,2/0", it.text()
        good = it.foreground().color().name(); it.setText("environ"); g.pump(); assert it.foreground().color().name() == "#c0392b" != good
        it.setText("h11"); g.pump(); it.setText("+0,2/0"); g.pump(); ed.compile(); g.pump(20)
        d = g.lib.definition(uid); assert (d.supplier_ref, d.cutout.features[0].tolerance) == ("123-4567", "+0,2/0"), d
        ed.deleteLater(); lw.refresh(); g.pump(); lw._select_uid(uid); g.pump()
        assert any("+0,2/0" in w.text() for w in lw.findChildren(QLabel)), "tolérance visible sans ouvrir l'éditeur"
        # l'assemblage montre la référence du fournisseur, et plus de masse
        lw.close(); part = ctl.insert_library(uid, tf.translation(0, 0, 0)); ctl.select([part]); g.pump(30)
        texts = [w.text() for w in win.inspector.findChildren(QLabel) if w.isVisible()]
        assert not any("asse" in t and "g" in t.split() for t in texts), texts
        assert "Masse" not in texts
    """)


def test_circle_diameter_is_edited_directly(tmp_path):
    """v0.9 : un cercle tracé dans le créateur d'empreinte montre aussitôt son diamètre et son centre, modifiables sans
    « Utiliser cette forme » ; la saisie s'annule en une fois et un rectangle garde sa liste de sommets."""
    run(tmp_path, """
        from src.core import profile2d as p2
        from PySide6.QtTest import QTest
        m = v.machining; a = g.plate(160, 90, 3, (0, 0, 0)); v.view("top"); v.fit(); b = g.bounds(a)
        m.open_creator(); c = m.creator; cv = c.canvas; g.pump(50)
        def click(x, y):
            for kind in ("press", "release"):
                p = cv.to_px(x, y)
                QApplication.sendEvent(cv, QMouseEvent(KINDS[kind], p, cv.mapToGlobal(p), Qt.LeftButton, Qt.LeftButton if kind == "press" else Qt.NoButton, Qt.NoModifier)); g.pump()
        circle = lambda k=0: tuple(round(x, 3) for x in p2.as_circle(cv.sketch.contours[k]))
        c._choose_tool("circle"); click(10, 5); click(16, 5); assert len(cv.sketch.contours) == 1 and circle() == (10.0, 5.0, 12.0), cv.sketch.contours
        d, x, y = (c.circle_fields[k] for k in "dxy")
        assert d.isVisible() and d.isEnabled() and abs(d.value() - 12.0) < 1e-6 and not c.table.isVisible(), "diamètre proposé dès le tracé"
        steps = len(cv.sketch._undo)
        c.activateWindow(); d.setFocus(); d.selectAll(); QTest.keyClicks(d, "8,2"); g.pump()
        assert circle() == (10.0, 5.0, 8.2) and len(cv.sketch._undo) == steps + 1, (circle(), len(cv.sketch._undo), steps)
        assert d.text().startswith("8,2") or d.text().startswith("8.2"), d.text()
        QTest.keyClick(d, Qt.Key_Return); g.pump(); assert c.isVisible(), "Entrée valide la cote, pas la fenêtre"
        x.setValue(0.0); g.pump(); assert circle() == (0.0, 5.0, 8.2)
        y.setValue(0.0); g.pump(); assert circle() == (0.0, 0.0, 8.2)
        cv.setFocus()
        for want in ((0.0, 5.0, 8.2), (10.0, 5.0, 8.2), (10.0, 5.0, 12.0)):
            QApplication.sendEvent(cv, QKeyEvent(QEvent.KeyPress, Qt.Key_Z, Qt.ControlModifier)); g.pump(); assert circle() == want, (circle(), want)
        assert abs(d.value() - 12.0) < 1e-6
        # deuxième cercle : c'est lui qui est proposé ; le premier reste accessible par la liste
        c._choose_tool("circle"); click(40, 0); click(42, 0); assert abs(d.value() - 4.0) < 1e-6 and c.which.currentData() == 1
        d.setValue(5.0); g.pump(); assert circle(1)[2] == 5.0 and circle(0)[2] == 12.0
        c.which.setCurrentIndex(0); g.pump(); assert abs(d.value() - 12.0) < 1e-6
        # rectangle : sommets comme avant
        c._choose_tool("rect"); click(-30, -20); click(-10, -10); assert c.table.isVisible() and not d.isVisible() and c.table.rowCount() == 4
        # la cote choisie arrive bien dans la découpe
        cv.sketch.contours[:] = [cv.sketch.contours[0]]; c._refresh(); c.which.setCurrentIndex(0); g.pump(); d.setValue(20.0); g.pump()
        c.use.click(); g.pump(); before = g.doc.provider.volume(g.doc.assembly.part(a))[0]
        g.click(g.at((b[0] + 80, b[1] + 45, b[5]))); g.pump(); assert m.active; m.set_position("x", 60.0); m.apply(); g.pump()
        import math
        ops = g.doc.assembly.part(a).ops; removed = before - g.doc.provider.volume(g.doc.assembly.part(a))[0]
        assert abs(removed - math.pi * 100 * 3) < 1.0, (removed, ops)
        v.exit_tool()
    """)


def test_washer_and_nut_go_behind_the_wall(tmp_path):
    """v0.9 : colonne « Derrière » de l'onglet Sous-pièces ; posée sur une paroi, la douille y plaque sa rondelle et son
    écrou, à l'écran comme dans la géométrie, et ils suivent l'épaisseur, Annuler et la bibliothèque."""
    run(tmp_path, """
        from step_factory import socket_shape
        from PySide6.QtWidgets import QLabel
        from src.core import bodies as bd, geometry as geo
        from src.core.component import Anchor, ComponentDefinition
        from src.ui.bodies_tab import CUTOUT, REAR
        from src.ui.component_editor import ComponentEditor
        shape = socket_shape(); tree = bd.from_shape(shape)
        for b, name in zip(bd.leaves(tree), ("Corps", "Rondelle", "Écrou")): b.name = name
        d = ComponentDefinition(name="Douille 4 mm", category="Connecteur-Test", bodies=tree, anchors=[Anchor("Appui", (0, 0, 0), (0, 0, -1), (1, 0, 0), "mount")])
        ed = ComponentEditor(g.lib, shape, d, True, ctl, win); ed.show(); g.pump(30); tab = ed.bodies_tab
        body, washer, nut = (b.id for b in bd.leaves(ed.d.bodies))
        for i in (washer, nut): tab.items[i].setCheckState(REAR, Qt.Checked); g.pump()
        assert [b.rear for b in bd.leaves(ed.d.bodies)] == [False, True, True] and "2 derrière" in tab.info.text(), tab.info.text()
        tab.items[body].setCheckState(REAR, Qt.Checked); g.pump(20)
        assert not ed.d.bodies[0].rear and tab.items[body].checkState(REAR) == Qt.Unchecked and "devant" in tab.info.text(), "le corps reste devant"
        ed._auto_cutout(); g.pump(); (f,) = ed._cutout_from_table().features
        assert f.shape == "circle" and abs(f.diameter - 8.0) < 0.01, f"empreinte du fût seul, pas de l'écrou : {f}"
        ed.c_auto.setChecked(True); ed.compile(); g.pump(); uid = ed.d.uuid
        # pose sur une paroi de 3 mm
        plate = g.plate(160, 100, 3, (0, 0, 0)); part = ctl.insert_library(uid, tf.translation(0, 0, 60)); g.pump()
        asm = lambda: g.doc.assembly
        top = max((f for f in g.doc.provider.topology(asm().part(plate)).face_infos() if f.kind == "plane"), key=lambda f: (round(f.normal[2], 6), f.area))
        x = top.xdir or tf.any_perpendicular(top.normal)
        def low():  # bas de la pièce affichée, moins le fût : l'écrou, lu dans le maillage à l'écran
            p = asm().part(part); mesh = g.doc.provider.display_mesh(p, 0.1, 0.5); nut_faces = set(g.doc.provider.body_faces(p, nut))
            zs = [mesh.positions[3 * i + 2] for f, s, n in mesh.face_runs() if f in nut_faces for i in mesh.indices[3 * s:3 * (s + n)]]
            return round(min(zs), 2), round(max(zs), 2)
        assert low() == (-17.0, -14.0), low()
        ctl.run(C.MateNodes(part, ((0, 0, 0), (0, 0, -1), (1, 0, 0)), plate, (top.center, top.normal, x), support=(top.center, top.normal, x, top.uv_bounds))); g.pump(30)
        assert low() == (-7.0, -4.0), low()
        assert len(asm().part(plate).ops) == 1
        ctl.select([part]); g.pump(30)
        label = win.inspector.findChild(QLabel, "rearBodies"); assert label is not None and "Rondelle" in label.text() and "contre la face" in label.text(), label
        ctl.run(C.ChangeParams(plate, {"width": 160, "height": 100, "thickness": 6.0})); g.pump(30); assert low() == (-10.0, -7.0), low()
        # l'écrou affiché se clique à sa nouvelle place, vu de derrière
        v.view("bottom"); v.fit(); g.pump(); w = asm().world(part); at = tf.apply_point(w, (5.5, 0, -10.0))
        ctl.select([]); g.pump(); g.click(g.at(at)); assert ctl.selection == [part], ctl.selection
        ctl.undo(); g.pump(); assert low() == (-7.0, -4.0); ctl.undo(); g.pump(); assert low() == (-17.0, -14.0); ctl.redo(); g.pump(); assert low() == (-7.0, -4.0)
        ctl.select([part]); ctl.run(C.Detach([part])); g.pump(30); assert low() == (-17.0, -14.0)
        label = win.inspector.findChild(QLabel, "rearBodies"); assert "posez" in label.text(), label.text()
    """)


def test_startup_stays_responsive_while_loading(tmp_path):
    """v0.9 : vrai démarrage (``app.run``), modules lourds jamais importés avant. La boucle Qt tourne pendant leur chargement
    (sinon Windows affiche « Ne répond pas »), l'écran de chargement s'affiche sans attendre et s'efface sur la fenêtre."""
    script = """
        import sys, time
        from PySide6.QtWidgets import QApplication
        from src.ui import app as A, splash as S, startup
        assert "OCP" not in sys.modules and "vtkmodules" not in sys.modules
        beats, shown, seen = [], [], {}
        creep, show = S.Splash.creep, S.Splash.show
        S.Splash.creep = lambda self, limit: (beats.append((time.perf_counter(), self.isVisible(), self.fraction)), creep(self, limit))[1]
        def timed_show(self):
            t = time.perf_counter(); show(self); shown.append(time.perf_counter() - t); seen["splash"] = self
        S.Splash.show = timed_show
        def fake_exec(self=None):
            wins = [w for w in QApplication.topLevelWidgets() if type(w).__name__ == "MainWindow"]
            seen["main"] = bool(wins) and wins[0].isVisible(); seen["splash_gone"] = not seen["splash"].isVisible()
            wins[0].ctl.document.modified = False; wins[0].close(); return 0
        QApplication.exec = staticmethod(fake_exec)
        assert A.run([]) == 0
        assert shown and shown[0] < 0.5, f"écran de chargement affiché en {shown} s"
        assert len(beats) > 20 and all(b[1] for b in beats), len(beats)
        assert all(a[2] <= b[2] <= 1.0 for a, b in zip(beats, beats[1:])), "la barre ne recule jamais"
        gaps = sorted((b[0] - a[0] for a, b in zip(beats, beats[1:])), reverse=True)
        assert gaps[0] < 4.0, f"boucle Qt bloquée {gaps[:3]} s"
        assert seen["main"] and seen["splash_gone"], seen
        try:
            startup.run_alive(lambda: 1 / 0)
        except ZeroDivisionError:
            print("SCENARIO_OK")
    """
    env = {**os.environ, "SNAPBOX_APP_ROOT": str(tmp_path), "QT_QPA_PLATFORM": "", "PYTHONIOENCODING": "utf-8"}
    proc = subprocess.run([sys.executable, "-X", "faulthandler", "-c", textwrap.dedent(script)], cwd=ROOT, env=env,
                          capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=240)
    if "SCENARIO_OK" not in proc.stdout and os.environ.get("SNAPBOX_NO_GL"):
        pytest.skip("contexte OpenGL indisponible sur cette machine")
    assert "SCENARIO_OK" in proc.stdout, f"code {proc.returncode}\n{proc.stdout[-2000:]}\n{proc.stderr[-4000:]}"
    crash = tmp_path / "crash.log"
    assert not crash.exists() or not crash.read_text(encoding="utf-8").strip()
