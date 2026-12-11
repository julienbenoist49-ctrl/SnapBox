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


def test_offscreen_png_fullhd_and_alpha(tmp_path):
    code = textwrap.dedent(f"""
        import sys
        sys.path.insert(0, {str(ROOT)!r})
        from src.core.document import Document
        from src.core.settings import Settings
        from src.core import commands as C
        from src.render.offscreen import render_png
        doc = Document(None, Settings())
        doc.execute(C.InsertGenerated("plate", {{"width": 120, "height": 80, "thickness": 3}}))
        doc.execute(C.InsertGenerated("fastener", {{"type": "iso4762", "size": "M5", "length": 20}}))
        render_png(doc, {str(tmp_path / 'hd.png')!r}, 1920, 1080, transparent=False, background="studio_white")
        render_png(doc, {str(tmp_path / 'alpha.png')!r}, 800, 600, transparent=True, view="front")
        print("RENDER_OK")
    """)
    proc = _run(code, {"SNAPBOX_APP_ROOT": str(tmp_path)}, 300)
    if proc.returncode != 0 or "RENDER_OK" not in proc.stdout:
        if _gl_unavailable(proc) or os.environ.get("SNAPBOX_NO_GL"):
            pytest.skip("contexte OpenGL indisponible sur cette machine")
        pytest.fail(f"rendu hors écran en échec :\n{proc.stdout}\n{proc.stderr}")
    hd = (tmp_path / "hd.png").read_bytes()
    assert _png_info(hd)[:2] == (1920, 1080)
    alpha = (tmp_path / "alpha.png").read_bytes()
    w, h, ct = _png_info(alpha)
    assert (w, h) == (800, 600) and ct == 6, "PNG RGBA avec canal alpha"
    # au moins un pixel transparent (fond) et un pixel opaque (pièces)
    rows = _decode_rgba(alpha, w, h)
    alphas = {rows[y][4 * x + 3] for y in range(0, h, 10) for x in range(0, w, 10)}
    assert 0 in alphas and 255 in alphas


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
def test_gui_selftest(tmp_path):
    out = tmp_path / "selftest"
    proc = _run(["-m", "src.main", "--selftest", "--selftest-out", str(out)], {"SNAPBOX_APP_ROOT": str(tmp_path)}, 600)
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
