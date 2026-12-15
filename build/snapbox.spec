# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller --onedir : SnapBox.exe sans console, toutes les DLL dans _internal/ (dossier final : dist/SnapBox-<version>).

Construit par ``python build/build_portable.py`` (ne pas lancer depuis un autre dossier que la racine du dépôt).
"""
import os
from pathlib import Path

from PyInstaller.utils.hooks import collect_delvewheel_libs_directory, collect_dynamic_libs, collect_submodules

ROOT = Path(SPECPATH).resolve().parent  # noqa: F821 (SPECPATH fourni par PyInstaller)

# --- OpenCASCADE (OCP nu) : module natif unique + DLL réparées par delvewheel (cadquery_ocp.libs)
ocp_datas, ocp_binaries = collect_delvewheel_libs_directory("OCP", libdir_name="cadquery_ocp.libs")
ocp_binaries += collect_dynamic_libs("OCP")

# --- VTK : uniquement les modules réellement utilisés (les DLL dépendantes de vtk.libs suivent automatiquement)
VTK_MODULES = {
    "vtkCommonCore", "vtkCommonDataModel", "vtkCommonMath", "vtkCommonTransforms", "vtkCommonExecutionModel",
    "vtkCommonMisc", "vtkCommonSystem", "vtkFiltersCore", "vtkFiltersSources", "vtkFiltersGeneral",
    "vtkFiltersModeling", "vtkImagingCore", "vtkIOImage", "vtkIOCore", "vtkRenderingCore", "vtkRenderingOpenGL2",
    "vtkRenderingUI", "vtkRenderingFreeType", "vtkRenderingAnnotation", "vtkInteractionStyle",
    "vtkInteractionWidgets", "vtkRenderingContextOpenGL2", "vtkRenderingContext2D",
}
vtk_hidden = [m for m in collect_submodules("vtkmodules", filter=lambda name: (
    name in ("vtkmodules", "vtkmodules.all", "vtkmodules.util", "vtkmodules.qt")
    or name.startswith(("vtkmodules.util.", "vtkmodules.qt."))
    or name.split(".")[1] in VTK_MODULES))]

hiddenimports = vtk_hidden + [
    "PySide6.QtSvg", "PySide6.QtSvgWidgets", "PySide6.QtOpenGL", "PySide6.QtOpenGLWidgets",
    # processus de calcul (SnapBox.exe --worker) : importés à la demande, l'analyse statique ne les voit pas toujours
    "src.core.worker", "src.core.tasks", "multiprocessing.connection",
]

EXCLUDES = [
    "tkinter", "matplotlib", "numpy", "scipy", "pandas", "PIL", "IPython", "jupyter", "notebook", "pytest",
    "ezdxf", "cadquery", "trame", "wslink", "PySide6.QtQml", "PySide6.QtQuick", "PySide6.QtQuickWidgets",
    "PySide6.Qt3DCore", "PySide6.QtWebEngineCore", "PySide6.QtMultimedia", "PySide6.QtNetwork",
    "PySide6.QtDesigner", "PySide6.QtHelp", "PySide6.QtSql", "PySide6.QtTest", "PySide6.QtUiTools",
    "vtkmodules.web", "vtkmodules.numpy_interface", "vtkmodules.gtk", "vtkmodules.tk", "vtkmodules.wx",
]

a = Analysis(  # noqa: F821
    [str(ROOT / "run_snapbox.py")],
    pathex=[str(ROOT)],
    binaries=ocp_binaries,
    datas=ocp_datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=EXCLUDES,
    noarchive=False,
    optimize=1,
)
pyz = PYZ(a.pure)  # noqa: F821

exe = EXE(  # noqa: F821
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="SnapBox",
    icon=str(ROOT / "build" / "snapbox.ico"),
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    version=str(ROOT / "build" / "version_info.txt"),
)
coll = COLLECT(  # noqa: F821
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="SnapBox",
)
