"""Export PNG haute résolution hors écran (jusqu'à la 4K et au-delà, fond transparent ou blanc)."""
from __future__ import annotations

from pathlib import Path

from vtkmodules.vtkIOImage import vtkPNGWriter
from vtkmodules.vtkRenderingCore import vtkRenderer, vtkRenderWindow, vtkWindowToImageFilter
from vtkmodules.vtkRenderingOpenGL2 import vtkOpenGLRenderer  # noqa: F401

from . import gl_support
from ..core import transform as tf
from .camera import STANDARD_VIEWS, fit_bounds, frame_depth, set_view, widen_for_aspect
from .scene import SceneView, apply_background


def _light_kit(renderer) -> None:
    from vtkmodules.vtkRenderingCore import vtkLightKit

    kit = vtkLightKit()
    kit.SetKeyLightIntensity(0.85)
    kit.AddLightsToRenderer(renderer)


def render_png(document, path: Path | str, width: int = 1920, height: int = 1080, transparent: bool = False,
               background: str = "studio_white", view: str = "iso", camera_state: dict | None = None,
               mode: str = "shaded_edges", offsets: dict | None = None, linear: float = 0.05,
               angular: float = 0.3, ids: list[str] | None = None, direction: tf.Vec | None = None, up: tf.Vec | None = None,
               fit: bool = False) -> Path:
    """Vue standard ``view``, ou ``direction`` (vers l'observateur) et ``up`` libres, cadrée au plus juste ; ``camera_state`` reprend
    le point de vue du viewport (tout ce qu'il montrait reste dans l'image, quelles que soient ses proportions), ou seulement son
    orientation avec ``fit`` (« Cadrer l'ensemble » : toutes les pièces, 8 % de marge)."""
    path = Path(path)
    ren = vtkRenderer()
    win = vtkRenderWindow()
    win.SetOffScreenRendering(1)
    win.SetAlphaBitPlanes(1)
    win.AddRenderer(ren)
    win.SetSize(int(width), int(height))
    apply_background(ren, background, transparent)
    _light_kit(ren)
    scene = SceneView(ren, detail=False)
    scene.linear, scene.angular = linear, angular
    scene.sync(document)
    if ids is not None:
        keep = set()
        for nid in ids:
            keep.update(p.id for p in document.assembly.parts_under(nid))
        for pid in [p for p in scene.parts if p not in keep]:
            scene.hide_part(pid)
    if offsets:
        scene.set_offsets(document, offsets)
    scene.set_mode(mode, document)
    # le pelage des transparences et l'anticrénelage s'excluent : on ne renonce au second que pour des pièces translucides
    peel = transparent and not all(pa.plain for pa in scene.parts.values())
    ren.SetUseDepthPeeling(peel)
    win.SetMultiSamples(0 if peel else gl_support.multisamples(8))
    scale = max(1.0, height / 1080.0)
    for pa in scene.parts.values():
        pa.edges.GetProperty().SetLineWidth(1.3 * scale)
    cam = ren.GetActiveCamera()
    aspect = float(width) / float(height)
    if camera_state:
        cam.SetParallelProjection(bool(camera_state.get("parallel", True)))
        cam.SetPosition(*camera_state["position"])
        cam.SetFocalPoint(*camera_state["focal"])
        cam.SetViewUp(*camera_state["up"])
        if camera_state.get("scale"):
            cam.SetParallelScale(camera_state["scale"])
        if camera_state.get("angle"):
            cam.SetViewAngle(camera_state["angle"])
        cam.OrthogonalizeViewUp()
        if fit:
            fit_bounds(cam, scene.visible_bounds(), aspect)
        else:
            widen_for_aspect(cam, camera_state.get("aspect"), aspect)
    else:
        cam.SetParallelProjection(True)
        if direction is None:
            direction, up, _label, _key = STANDARD_VIEWS.get(view, STANDARD_VIEWS["iso"])
        bounds = scene.visible_bounds()
        set_view(cam, direction, up, bounds)
        fit_bounds(cam, bounds, aspect)
    scene.prepare()
    frame_depth(ren)
    win.Render()
    w2i = vtkWindowToImageFilter()
    w2i.SetInput(win)
    w2i.SetInputBufferTypeToRGBA() if transparent else w2i.SetInputBufferTypeToRGB()
    w2i.ReadFrontBufferOff()
    w2i.Update()
    writer = vtkPNGWriter()
    writer.SetFileName(str(path))
    writer.SetInputConnection(w2i.GetOutputPort())
    writer.Write()
    win.Finalize()
    return path
