"""Rendu PNG hors écran (Full HD / alpha) et auto-test complet de l'interface, isolés dans des sous-processus
(un contexte OpenGL indisponible ne doit pas faire tomber la suite de tests)."""
from __future__ import annotations

import os
import subprocess
import sys
import textwrap
import zlib
from pathlib import Path

import pytest

from src.core.thumbnail import decode_png_size, encode_png

ROOT = Path(__file__).resolve().parents[1]


def _png_info(data: bytes):
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    w, h = int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
    color_type = data[25]
    return w, h, color_type


def _run(code_or_args, env_extra: dict, timeout: int):
    env = dict(os.environ)
    env.update(env_extra)
    args = [sys.executable, "-c", code_or_args] if isinstance(code_or_args, str) else [sys.executable, *code_or_args]
    return subprocess.run(args, cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=timeout)


def _gl_unavailable(proc) -> bool:
    text = (proc.stdout + proc.stderr).lower()
    return any(k in text for k in ("opengl", "glew", "wglcreatecontext", "unable to find a valid opengl", "gl version"))


def test_png_encoder_roundtrip():
    rgba = bytes([255, 0, 0, 255] * 4 * 3)
    data = encode_png(4, 3, rgba)
    assert decode_png_size(data) == (4, 3)
    w, h, ct = _png_info(data)
    assert (w, h, ct) == (4, 3, 6)


@pytest.mark.parametrize("backend", ["natif", "mesa"])
def test_offscreen_png_fullhd_and_alpha(tmp_path, backend):
    """Rendu hors écran Full HD et RGBA ; la variante « mesa » charge le rendu logiciel (chemin de la CI et du repli)."""
    code = textwrap.dedent(f"""
        import sys
        sys.path.insert(0, {str(ROOT)!r})
        if {backend == "mesa"!r}:
            from src.render import gl_support
            gl_support.apply_mode("software")
            assert gl_support.current_mode() == "software", "Mesa (opengl32sw.dll) introuvable"
        from src.core.document import Document
        from src.core.settings import Settings
        from src.core import commands as C
        from src.render.offscreen import render_png
        doc = Document(None, Settings())
        doc.execute(C.InsertGenerated("plate", {{"width": 120, "height": 80, "thickness": 3}}))
        doc.execute(C.InsertGenerated("fastener", {{"type": "iso4762", "size": "M5", "length": 20}}))
        render_png(doc, {str(tmp_path / 'hd.png')!r}, 1920, 1080, transparent=False, background="studio_white")
        render_png(doc, {str(tmp_path / 'alpha.png')!r}, 800, 600, transparent=True, view="front")
        from vtkmodules.vtkRenderingOpenGL2 import vtkWin32OpenGLRenderWindow
        probe = vtkWin32OpenGLRenderWindow(); probe.SetOffScreenRendering(1); probe.SetSize(8, 8); probe.Render()
        print("RENDERER", [l for l in probe.ReportCapabilities().splitlines() if "renderer string" in l])
        print("RENDER_OK")
    """)
    proc = _run(code, {"SNAPBOX_APP_ROOT": str(tmp_path)}, 300)
    if proc.returncode != 0 or "RENDER_OK" not in proc.stdout:
        if _gl_unavailable(proc) or os.environ.get("SNAPBOX_NO_GL"):
            pytest.skip("contexte OpenGL indisponible sur cette machine")
        pytest.fail(f"rendu hors écran en échec :\n{proc.stdout}\n{proc.stderr}")
    if backend == "mesa":
        assert "llvmpipe" in proc.stdout, proc.stdout
    hd = (tmp_path / "hd.png").read_bytes()
    assert _png_info(hd)[:2] == (1920, 1080)
    alpha = (tmp_path / "alpha.png").read_bytes()
    w, h, ct = _png_info(alpha)
    assert (w, h) == (800, 600) and ct == 6, "PNG RGBA avec canal alpha"
    # au moins un pixel transparent (fond) et un pixel opaque (pièces)
    rows = _decode_rgba(alpha, w, h)
    alphas = {rows[y][4 * x + 3] for y in range(0, h, 10) for x in range(0, w, 10)}
    assert 0 in alphas and 255 in alphas


def test_image_of_current_view_is_never_cut(tmp_path):
    """« Vue actuelle » : une image plus étroite que la vue 3D gardait la hauteur de la vue et perdait ses bords (image coupée).
    Tout ce que montrait la vue reste dans l'image ; « Cadrer l'ensemble » recentre sur toutes les pièces avec 8 % de marge."""
    code = textwrap.dedent(f"""
        import sys
        sys.path.insert(0, {str(ROOT)!r})
        from src.core.document import Document
        from src.core.settings import Settings
        from src.core import commands as C
        from src.render.offscreen import render_png
        doc = Document(None, Settings())
        doc.execute(C.InsertGenerated("plate", {{"width": 300, "height": 200, "thickness": 3}}))
        # vue 3D large (1600 x 600 px) en vue de dessus, la platine entière visible
        wide = {{"parallel": True, "position": (0, 0, 800), "focal": (0, 0, 0), "up": (0, 1, 0), "scale": 110.0, "angle": 30.0,
                 "aspect": 1600 / 600}}
        render_png(doc, {str(tmp_path / 'view.png')!r}, 400, 400, transparent=True, camera_state=wide)
        zoomed = dict(wide, scale=40.0, focal=(120, 0, 0), position=(120, 0, 800))
        render_png(doc, {str(tmp_path / 'fit.png')!r}, 400, 400, transparent=True, camera_state=zoomed, fit=True)
        print("RENDER_OK")
    """)
    proc = _run(code, {"SNAPBOX_APP_ROOT": str(tmp_path)}, 300)
    if proc.returncode != 0 or "RENDER_OK" not in proc.stdout:
        if _gl_unavailable(proc) or os.environ.get("SNAPBOX_NO_GL"):
            pytest.skip("contexte OpenGL indisponible sur cette machine")
        pytest.fail(f"rendu hors écran en échec :\n{proc.stdout}\n{proc.stderr}")

    def margins(name):
        rows = _decode_rgba((tmp_path / name).read_bytes(), 400, 400)
        xs = [x for y in range(400) for x in range(400) if rows[y][4 * x + 3] > 10]
        ys = [y for y in range(400) if any(rows[y][4 * x + 3] > 10 for x in range(0, 400, 2))]
        return min(xs), 399 - max(xs), min(ys), 399 - max(ys)

    left, right, bottom, top = margins("view.png")
    assert min(left, right, bottom, top) > 0, ("platine coupée", left, right, bottom, top)
    left, right, bottom, top = margins("fit.png")
    assert min(left, right, bottom, top) > 0 and abs(left - right) <= 2, ("cadrer l'ensemble : centré, rien de coupé", left, right)
    assert 8 <= left <= 30, ("marge d'environ 8 %", left)


def _decode_rgba(data: bytes, w: int, h: int) -> list[bytearray]:
    """Décodage PNG 8 bits RGBA minimal (dé-filtrage None/Sub/Up/Average/Paeth)."""
    raw = zlib.decompress(b"".join(_chunks(data, b"IDAT")))
    bpp, stride = 4, w * 4
    rows: list[bytearray] = []
    prev = bytearray(stride)
    pos = 0
    for _ in range(h):
        ftype = raw[pos]
        line = bytearray(raw[pos + 1:pos + 1 + stride])
        pos += 1 + stride
        for i in range(stride):
            a = line[i - bpp] if i >= bpp else 0
            b = prev[i]
            c = prev[i - bpp] if i >= bpp else 0
            if ftype == 1:
                line[i] = (line[i] + a) & 0xFF
            elif ftype == 2:
                line[i] = (line[i] + b) & 0xFF
            elif ftype == 3:
                line[i] = (line[i] + (a + b) // 2) & 0xFF
            elif ftype == 4:
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                pred = a if pa <= pb and pa <= pc else (b if pb <= pc else c)
                line[i] = (line[i] + pred) & 0xFF
        rows.append(line)
        prev = line
    return rows


def _chunks(data: bytes, kind: bytes):
    pos = 8
    while pos < len(data):
        n = int.from_bytes(data[pos:pos + 4], "big")
        t = data[pos + 4:pos + 8]
        if t == kind:
            yield data[pos + 8:pos + 8 + n]
        pos += 12 + n


@pytest.mark.skipif(os.environ.get("SNAPBOX_SKIP_GUI") == "1", reason="tests d'interface désactivés (SNAPBOX_SKIP_GUI=1)")
@pytest.mark.parametrize("qpa", ["", "offscreen"], ids=["normal", "qpa-offscreen-herite"])
def test_gui_selftest(tmp_path, qpa):
    """Auto-test complet ; la variante « qpa-offscreen-herite » reproduit le plantage natif de VTK quand
    QT_QPA_PLATFORM=offscreen est hérité d'un outil (corrigé : la variable est ignorée au démarrage)."""
    out = tmp_path / "selftest"
    env = {"SNAPBOX_APP_ROOT": str(tmp_path), "QT_QPA_PLATFORM": qpa}
    proc = _run(["-m", "src.main", "--selftest", "--selftest-out", str(out)], env, 600)
    log = (out / "selftest.log").read_text(encoding="utf-8") if (out / "selftest.log").exists() else ""
    if proc.returncode != 0 and not log and (_gl_unavailable(proc) or os.environ.get("SNAPBOX_NO_GL")):
        pytest.skip("interface graphique indisponible (OpenGL)")
    assert proc.returncode == 0, f"auto-test en échec :\n{log}\n{proc.stderr[-3000:]}"
    assert "RÉSULTAT : SUCCÈS" in log
    for name in ("selftest.step", "selftest.svg", "selftest.dxf", "selftest.3mf", "selftest.stl", "selftest.glb",
                 "selftest.csv", "selftest.sasm", "selftest.sasmz", "viewport.png"):
        assert (out / name).stat().st_size > 0, name
    # premier lancement : composants d'exemple générés dans ./lib
    assert len(list((tmp_path / "lib").glob("*.scmp"))) >= 3
    assert (tmp_path / "settings.json").is_file()

DIALOGS_SCRIPT = r"""
import sys, traceback
sys.path.insert(0, ROOT)
from PySide6.QtWidgets import QApplication, QMenu, QMessageBox
app = QApplication([])
errors = []
def box(*a, **k):
    errors.append(("boîte", a[1:3])); return QMessageBox.Ok
QMessageBox.warning = QMessageBox.critical = QMessageBox.information = staticmethod(box)
from src.core.library import Library
from src.core.samples import ensure_samples
from src.core.settings import Settings
from src.ui.controller import Controller
from src.ui.main_window import MainWindow
from src.ui import dialogs as D
from src.ui.export_dialog import ExportDialog, FORMATS, FORMATS_2D
from src.ui.settings_dialog import SettingsDialog
lib = Library.from_settings(Settings()); ensure_samples(lib); lib.refresh()
ctl = Controller(Settings(), lib)
ctl.errorRaised.connect(lambda t, m: errors.append((t, m)))
ctl.alertRaised.connect(lambda t: errors.append(("alerte", t)))
win = MainWindow(ctl); win.show(); app.processEvents()
plate = ctl.insert_generated("plate", {"width": 100, "height": 60, "thickness": 3})
rj = ctl.insert_library(next(e.uuid for e in lib.search("RJ45")))
screw = ctl.insert_generated("fastener", {"type": "iso4762", "size": "M3", "length": 10})
ctl.select([rj]); app.processEvents()
def attempt(name, fn):
    try:
        fn(); app.processEvents()
    except Exception:
        errors.append((name, traceback.format_exc()))
topo = ctl.document.provider.topology(ctl.document.assembly.part(plate))
top = max((f for f in topo.face_infos() if f.kind == "plane"), key=lambda f: f.normal[2])
def drill():
    win.viewport.set_tool("drill"); assert win.viewport.machining.start(plate, top.index); app.processEvents()
    win.viewport.machining.center_on_face(); assert win.viewport.machining.apply(); win.viewport.exit_tool()
    assert len(ctl.document.assembly.part(plate).ops) == 1
def export_all():
    for code, *_ in FORMATS:
        d = ExportDialog(ctl, win.viewport, win, code, None); d.show(); app.processEvents()
        d.update_preview(); app.processEvents()
        if code in FORMATS_2D:  # ces formats ouvrent la fenêtre d'export 2D
            d.export2dRequested.connect(lambda keep, fmt: win.show_export2d(keep=keep, output=fmt)); d.export(); app.processEvents()
            e = win.export2d; assert e.isVisible() and e.image_mode == (code == "png"); e.update_preview(); e.wait()
            assert (e._shot if code == "png" else e._drawing) is not None, (code, e.info.text()); e.close()
        d.close()
attempt("visserie/platines/rails", lambda: [D.PartsDialog(ctl.settings, win, t).close() for t in range(3)])
attempt("perçage", drill)
attempt("miroir", lambda: D.MirrorDialog(ctl, win).close())
attempt("réseau linéaire", lambda: D.PatternDialog(ctl, win).close())
attempt("duplication", lambda: D.DuplicateDialog(win).offset())
attempt("mesure", lambda: D.MeasureDialog(win).show_lines(["a", "b"]))
attempt("collisions", win.check_collisions)
attempt("paramètres", lambda: SettingsDialog(ctl.settings, win).result_settings())
attempt("exports", export_all)
attempt("masse", win.show_mass)
attempt("menu contextuel", lambda: win.build_context_menu(QMenu()))
for sel in ([plate], [rj], [screw], [plate, rj], []):
    attempt(f"inspecteur {len(sel)}", lambda s=sel: (ctl.select(s), win.inspector.refresh()))
attempt("bibliothèque", lambda: win.show_library().close())
ctl.document.modified = False
win.close()
for name, detail in errors:
    print("ERREUR", name, detail)
print("DIALOGS_OK" if not errors else "DIALOGS_FAIL")
"""


@pytest.mark.skipif(os.environ.get("SNAPBOX_SKIP_GUI") == "1", reason="tests d'interface désactivés (SNAPBOX_SKIP_GUI=1)")
def test_every_dialog_opens(tmp_path):
    """Ouvre chaque boîte de dialogue, chaque format d'export (avec aperçu) et chaque page de l'inspecteur."""
    proc = _run(DIALOGS_SCRIPT.replace("sys.path.insert(0, ROOT)", f"sys.path.insert(0, {str(ROOT)!r})"),
                {"SNAPBOX_APP_ROOT": str(tmp_path)}, 600)
    if "DIALOGS_" not in proc.stdout and (_gl_unavailable(proc) or os.environ.get("SNAPBOX_NO_GL")):
        pytest.skip("interface graphique indisponible (OpenGL)")
    assert "DIALOGS_OK" in proc.stdout, f"{proc.stdout[-4000:]}\n{proc.stderr[-3000:]}"
