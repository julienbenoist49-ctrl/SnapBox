"""Build portable Windows : un dossier et une archive par version.

    dist/SnapBox-0.3.0/SnapBox.exe
    dist/SnapBox-0.3.0-win64-portable.zip

Étapes : icône et fiche de version -> PyInstaller (--onedir, spec) -> copie de assets/ et lib/ (composants d'exemple
pré-compilés) à côté de l'exe -> auto-test ``SnapBox.exe --selftest`` -> archive ZIP -> reprise des données -> publication.

Le numéro vient de ``APP_VERSION`` (``src/core/paths.py``). Une version publiée n'est jamais réécrite : pour en publier une
autre, augmenter le numéro. Les versions précédentes restent en place et utilisables. La nouvelle reçoit une **copie** de la
bibliothèque, des réglages et des sauvegardes de la version utilisée en dernier ; l'archive, elle, reste vierge.

Options :
  --skip-selftest   ne pas lancer l'auto-test de l'exécutable
  --replace         refaire la version courante : seul son programme est remplacé, jamais les fichiers de l'utilisateur
  --software-gl     auto-test avec le rendu OpenGL logiciel (Mesa de PySide6), pour les machines sans GPU (CI)
"""
from __future__ import annotations

import argparse
import os
import shutil
import struct
import subprocess
import sys
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / "build"
DIST = ROOT / "dist"
STAGE = DIST / ".fabrication"
APP_DIR = STAGE / "SnapBox"  # version en cours de fabrication
USER_DATA = ("lib", "settings.json", "autosave")  # repris d'une version à la suivante
sys.path.insert(0, str(ROOT))


def log(msg: str) -> None:
    print(f"[build] {msg}", flush=True)


def version_dir(dist: Path, version: str) -> Path:
    return dist / f"SnapBox-{version}"


def zip_path(dist: Path, version: str) -> Path:
    return dist / f"SnapBox-{version}-win64-portable.zip"


# ---------------------------------------------------------------------------------------------- ressources
def make_icon(path: Path) -> None:
    """Icône .ico multi-tailles générée à partir du logo SVG de l'application (Qt hors écran)."""
    # plateforme hors écran pour ce seul QGuiApplication : la variable est retirée aussitôt, sinon elle serait héritée
    # par SnapBox.exe lors de l'auto-test (plateforme Qt sans fenêtre native => plantage de VTK à l'initialisation)
    previous = os.environ.get("QT_QPA_PLATFORM")
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QRectF, Qt
    from PySide6.QtGui import QGuiApplication, QImage, QPainter
    from PySide6.QtSvg import QSvgRenderer

    from src.ui.icons import app_icon_svg

    app = QGuiApplication.instance() or QGuiApplication([])
    if previous is None:
        os.environ.pop("QT_QPA_PLATFORM", None)
    else:
        os.environ["QT_QPA_PLATFORM"] = previous
    renderer = QSvgRenderer(QByteArray(app_icon_svg().encode("utf-8")))
    images = []
    for size in (16, 24, 32, 48, 64, 128, 256):
        img = QImage(size, size, QImage.Format_ARGB32)
        img.fill(Qt.transparent)
        p = QPainter(img)
        p.setRenderHint(QPainter.Antialiasing)
        renderer.render(p, QRectF(0, 0, size, size))
        p.end()
        buf = QBuffer()
        buf.open(QIODevice.WriteOnly)
        img.save(buf, "PNG")
        images.append((size, bytes(buf.data())))
    header = struct.pack("<HHH", 0, 1, len(images))
    offset = 6 + 16 * len(images)
    entries, blobs = b"", b""
    for size, png in images:
        entries += struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(png), offset + len(blobs))
        blobs += png
    path.write_bytes(header + entries + blobs)
    del app


def make_version_info(path: Path) -> None:
    from src.core.paths import APP_VERSION

    parts = [int(x) for x in APP_VERSION.split(".")] + [0] * 4
    v = tuple(parts[:4])
    path.write_text(f"""VSVersionInfo(
  ffi=FixedFileInfo(filevers={v}, prodvers={v}, mask=0x3f, flags=0x0, OS=0x40004, fileType=0x1, subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([StringTable('040C04B0', [
      StringStruct('CompanyName', 'SnapBox'),
      StringStruct('FileDescription', 'SnapBox - assemblage 3D de boîtiers et façades'),
      StringStruct('FileVersion', '{APP_VERSION}'),
      StringStruct('InternalName', 'SnapBox'),
      StringStruct('OriginalFilename', 'SnapBox.exe'),
      StringStruct('ProductName', 'SnapBox'),
      StringStruct('ProductVersion', '{APP_VERSION}')])]),
    VarFileInfo([VarStruct('Translation', [1036, 1200])])
  ]
)
""", encoding="utf-8")


def build_sample_library(target: Path) -> int:
    """Composants d'exemple pré-compilés (.scmp) livrés dans ./lib à côté de l'exe."""
    from src.core.library import Library
    from src.core.samples import ensure_samples

    target.mkdir(parents=True, exist_ok=True)
    lib = Library(target)
    lib.refresh()
    ensure_samples(lib)
    lib.refresh()
    return len(lib)


# ---------------------------------------------------------------------------------------------- mise en place
def is_running(app_dir: Path) -> bool:
    """Vrai si le SnapBox de ce dossier est ouvert : Windows refuse l'accès en écriture à un exécutable lancé.

    Ne pas se fier au renommage : un ``.exe`` lancé et un dossier dont des DLL sont chargées se renomment sans erreur.
    """
    exe = app_dir / "SnapBox.exe"
    try:
        with open(exe, "r+b"):
            return False
    except FileNotFoundError:
        return False
    except OSError:
        return True


def _discard(path: Path) -> None:
    """Supprime l'ancienne version ; un reste encore verrouillé sera retiré à la mise en place suivante."""
    if path.is_dir():
        shutil.rmtree(path, ignore_errors=True)
    else:
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            log(f"à supprimer plus tard : {path} ({exc})")


def install(new: Path, target: Path) -> bool:
    """Remplace le programme de ``target`` par celui de ``new`` sans toucher aux fichiers de l'utilisateur.

    Faux, et rien n'a changé, si SnapBox est ouvert ou si un fichier du programme est verrouillé.
    """
    if not target.exists():
        new.rename(target)
        return True
    if is_running(target):
        return False
    swapped: list[tuple[Path, Path]] = []
    try:
        for name in ("_internal", "SnapBox.exe", "LISEZMOI.md"):
            current, old = target / name, target / f"{name}.old"
            _discard(old)
            if current.exists():
                current.rename(old)
                swapped.append((current, old))
            if (new / name).exists():
                (new / name).rename(current)
    except OSError as exc:
        for current, old in reversed(swapped):
            if current.exists():
                current.rename(new / current.name)
            old.rename(current)
        log(f"mise en place impossible ({exc})")
        return False
    shutil.copytree(new / "assets", target / "assets", dirs_exist_ok=True)
    if not (target / "lib").exists():
        (new / "lib").rename(target / "lib")
    for _current, old in swapped:
        _discard(old)
    shutil.rmtree(new)
    return True


def last_used(app_dir: Path) -> float:
    """Date de la dernière écriture dans les données de l'utilisateur ; 0 si ce dossier n'a jamais servi."""
    if not (app_dir / "settings.json").is_file():  # écrit dès la première utilisation, absent d'une version neuve
        return 0.0
    files = [app_dir / "settings.json"]
    for name in ("lib", "autosave"):
        if (app_dir / name).is_dir():
            files += [p for p in (app_dir / name).rglob("*") if p.is_file()]
    return max(p.stat().st_mtime for p in files)


def find_user_data(dist: Path) -> Path | None:
    """Version utilisée en dernier : dossiers numérotés, et anciens ``dist/SnapBox`` et ``dist/nouveau/SnapBox``."""
    folders = [p.parent for pattern in ("SnapBox*/SnapBox.exe", "nouveau/SnapBox/SnapBox.exe") for p in dist.glob(pattern)]
    used = [(last_used(f), f) for f in folders]
    return max((u for u in used if u[0] > 0.0), default=(0.0, None), key=lambda u: u[0])[1]


def carry_user_data(source: Path, new: Path) -> list[str]:
    """Copie les données de l'utilisateur dans la nouvelle version ; ``source`` n'est jamais modifié."""
    done = []
    for name in USER_DATA:
        src, dst = source / name, new / name
        if src.is_dir():
            # la bibliothèque de l'utilisateur remplace les exemples : ceux qu'il a supprimés ne reviennent pas
            shutil.rmtree(dst, ignore_errors=True)
            shutil.copytree(src, dst)
            done.append(name)
        elif src.is_file():
            shutil.copy2(src, dst)
            done.append(name)
    for extra in (source / "assets" / "palettes").glob("*"):  # palettes ajoutées à la main
        if extra.is_file() and not (new / "assets" / "palettes" / extra.name).exists():
            (new / "assets" / "palettes").mkdir(parents=True, exist_ok=True)
            shutil.copy2(extra, new / "assets" / "palettes" / extra.name)
            done.append(f"assets/palettes/{extra.name}")
    return done


def check_version(dist: Path, version: str, replace: bool) -> None:
    """Avant de compiler (plusieurs minutes) : refuse d'écraser une version publiée ou de remplacer un programme ouvert."""
    target = version_dir(dist, version)
    if not replace and (target.exists() or zip_path(dist, version).exists()):
        raise SystemExit(f"la version {version} existe déjà dans {dist} : augmentez APP_VERSION dans src/core/paths.py, "
                         "ou relancez avec --replace pour refaire celle-ci")
    if replace and is_running(target):
        raise SystemExit(f"SnapBox {version} est ouvert : fermez-le avant de le remplacer")


def publish(new: Path, dist: Path, version: str, replace: bool = False) -> Path:
    """Met la version fabriquée dans ``dist/SnapBox-<version>`` et y copie les données de la version utilisée en dernier."""
    target = version_dir(dist, version)
    if target.exists():
        if not replace:
            raise SystemExit(f"{target} existe déjà")
        if not install(new, target):
            raise SystemExit(f"SnapBox {version} est ouvert : la nouvelle fabrication est prête dans {new}")
        log(f"programme de {target} remplacé ; fichiers de l'utilisateur inchangés")
        return target
    source = find_user_data(dist)
    if source is not None:
        log(f"données reprises de {source} : {', '.join(carry_user_data(source, new))}")
    new.rename(target)  # en dernier : le dossier apparaît complet, ou pas du tout
    return target


# ---------------------------------------------------------------------------------------------- étapes
def run_pyinstaller() -> None:
    for d in (APP_DIR, BUILD / "work"):
        if d.exists():
            shutil.rmtree(d)
    cmd = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--log-level", "WARN",
           "--distpath", str(STAGE), "--workpath", str(BUILD / "work"), str(BUILD / "snapbox.spec")]
    log(" ".join(cmd))
    subprocess.run(cmd, cwd=ROOT, check=True)
    if not (APP_DIR / "SnapBox.exe").is_file():
        raise SystemExit("SnapBox.exe absent après PyInstaller")


def copy_resources() -> None:
    shutil.copytree(ROOT / "assets", APP_DIR / "assets", dirs_exist_ok=True)
    n = build_sample_library(APP_DIR / "lib")
    log(f"bibliothèque d'exemple : {n} composant(s) dans {APP_DIR / 'lib'}")
    readme = ROOT / "README.md"
    if readme.exists():
        shutil.copy2(readme, APP_DIR / "LISEZMOI.md")


def _clean_runtime_files() -> None:
    """Retire ce que l'auto-test a écrit dans le dossier portable (le zip doit rester vierge)."""
    for leftover in ("settings.json", "crash.log", "crash_native.log", "gl_init.pending"):
        p = APP_DIR / leftover
        if p.exists():
            if leftover.startswith("crash") and p.stat().st_size:
                log(f"{leftover} :\n{p.read_text(encoding='utf-8', errors='replace')[-4000:]}")
            p.unlink()
    shutil.rmtree(APP_DIR / "autosave", ignore_errors=True)
    shutil.rmtree(APP_DIR / "cache", ignore_errors=True)


def selftest(software_gl: bool) -> None:
    """Lance ``SnapBox.exe --selftest`` dans le vrai dossier portable et vérifie le journal produit."""
    code, text = _selftest_once(software_gl)
    if code != 0 or "RÉSULTAT : SUCCÈS" not in text:
        raise SystemExit(f"auto-test de SnapBox.exe en échec (code {code:#x})")


def _selftest_once(software_gl: bool) -> tuple[int, str]:
    out = BUILD / "work" / "selftest"
    if out.exists():
        shutil.rmtree(out)
    mesa = None
    if software_gl:
        import PySide6

        src = Path(PySide6.__file__).parent / "opengl32sw.dll"
        mesa = APP_DIR / "opengl32.dll"
        shutil.copy2(src, mesa)
        log("auto-test avec OpenGL logiciel (Mesa llvmpipe)")
    # l'exe gelé doit résoudre settings.json, assets/ et lib/ à côté de lui-même : on teste le vrai chemin portable
    # ni racine forcée, ni plateforme Qt héritée : l'exe doit tourner comme lancé depuis l'Explorateur
    env = {k: v for k, v in os.environ.items() if k not in ("SNAPBOX_APP_ROOT", "QT_QPA_PLATFORM", "SNAPBOX_GL")}
    t0 = time.perf_counter()
    try:
        proc = subprocess.run([str(APP_DIR / "SnapBox.exe"), "--selftest", "--selftest-out", str(out)], cwd=STAGE,
                              env=env, timeout=900)
        code = proc.returncode & 0xFFFFFFFF
    finally:
        if mesa is not None and mesa.exists():
            mesa.unlink()
        _clean_runtime_files()
    report = out / "selftest.log"
    text = report.read_text(encoding="utf-8") if report.exists() else "(pas de journal)"
    print(text)
    if code == 0 and "RÉSULTAT : SUCCÈS" in text:
        log(f"auto-test OK en {time.perf_counter() - t0:.1f} s")
    return code, text


def make_zip(app_dir: Path, path: Path) -> None:
    """Archive vierge (faite avant la reprise des données), contenue dans un dossier au nom de la version."""
    folder = path.name.removesuffix("-win64-portable.zip")
    part = path.with_name(path.name + ".tmp")
    with zipfile.ZipFile(part, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for f in sorted(app_dir.rglob("*")):
            if f.is_file():
                z.write(f, Path(folder) / f.relative_to(app_dir))
    os.replace(part, path)
    log(f"archive : {path} ({path.stat().st_size / 1e6:.1f} Mo)")


def main() -> int:
    # console de la CI en cp1252 : le journal d'auto-test (accents, flèches) ne doit pas faire échouer le build
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--skip-selftest", action="store_true")
    ap.add_argument("--software-gl", action="store_true")
    ap.add_argument("--replace", action="store_true")
    args = ap.parse_args()
    from src.core.paths import APP_VERSION

    check_version(DIST, APP_VERSION, args.replace)
    t0 = time.perf_counter()
    BUILD.mkdir(exist_ok=True)
    make_icon(BUILD / "snapbox.ico")
    make_version_info(BUILD / "version_info.txt")
    run_pyinstaller()
    copy_resources()
    if not args.skip_selftest:
        selftest(args.software_gl)
    size = sum(f.stat().st_size for f in APP_DIR.rglob("*") if f.is_file())
    make_zip(APP_DIR, zip_path(DIST, APP_VERSION))
    target = publish(APP_DIR, DIST, APP_VERSION, args.replace)
    shutil.rmtree(STAGE, ignore_errors=True)
    log(f"SnapBox {APP_VERSION} : {target} ({size / 1e6:.0f} Mo) — terminé en {time.perf_counter() - t0:.0f} s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
