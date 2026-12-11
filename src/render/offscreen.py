"""Export PNG haute résolution hors écran (Full HD / 4K, fond transparent ou blanc)."""
from __future__ import annotations

from pathlib import Path

from vtkmodules.vtkIOImage import vtkPNGWriter
from vtkmodules.vtkRenderingCore import vtkRenderer, vtkRenderWindow, vtkWindowToImageFilter
from vtkmodules.vtkRenderingOpenGL2 import vtkOpenGLRenderer  # noqa: F401

from . import gl_support
from .camera import STANDARD_VIEWS, set_view
from .scene import SceneView, apply_background

RESOLUTIONS = {"Full HD (1920×1080)": (1920, 1080), "4K (3840×2160)": (3840, 2160), "HD (1280×720)": (1280, 720)}


def _light_kit(renderer) -> None:
    from vtkmodules.vtkRenderingCore import vtkLightKit

    kit = vtkLightKit()
    kit.SetKeyLightIntensity(0.85)
    kit.AddLightsToRenderer(renderer)


def render_png(document, path: Path | str, width: int = 1920, height: int = 1080, transparent: bool = False,
               background: str = "studio_white", view: str = "iso", camera_state: dict | None = None,
               mode: str = "shaded_edges", offsets: dict | None = None, linear: float = 0.05,
               angular: float = 0.3, ids: list[str] | None = None) -> Path:
    path = Path(path)
    ren = vtkRenderer()
    win = vtkRenderWindow()
    win.SetOffScreenRendering(1)
    win.SetAlphaBitPlanes(1)
    win.SetMultiSamples(0 if transparent else gl_support.multisamples(8))
    win.AddRenderer(ren)
    win.SetSize(int(width), int(height))
    if transparent:
        ren.SetUseDepthPeeling(1)
    apply_background(ren, background, transparent)
    _light_kit(ren)
    scene = SceneView(ren)
    scene.linear, scene.angular = linear, angular
    scene.sync(document)
    if ids is not None:
        keep = set()
        for nid in ids:
            keep.update(p.id for p in document.assembly.parts_under(nid))
        for pid, pa in scene.parts.items():
            if pid not in keep:
                pa.surface.SetVisibility(False)
                pa.edges.SetVisibility(False)
    if offsets:
        scene.set_offsets(document, offsets)
    scene.set_mode(mode, document)
    scale = max(1.0, height / 1080.0)
    for pa in scene.parts.values():
        pa.edges.GetProperty().SetLineWidth(1.3 * scale)
    cam = ren.GetActiveCamera()
    if camera_state:
        cam.SetParallelProjection(bool(camera_state.get("parallel", True)))
        cam.SetPosition(*camera_state["position"])
        cam.SetFocalPoint(*camera_state["focal"])
        cam.SetViewUp(*camera_state["up"])
        if camera_state.get("scale"):
            cam.SetParallelScale(camera_state["scale"])
        if camera_state.get("angle"):
            cam.SetViewAngle(camera_state["angle"])
        ren.ResetCameraClippingRange()
    else:
        cam.SetParallelProjection(True)
        direction, up, _label, _key = STANDARD_VIEWS.get(view, STANDARD_VIEWS["iso"])
        bounds = scene.visible_bounds()
        set_view(cam, direction, up, bounds, margin=1.05)
        if bounds:
            # cadrage serré selon le rapport largeur/hauteur
            ren.ResetCamera(bounds)
            cam.SetParallelProjection(True)
            set_view(cam, direction, up, bounds, margin=0.9 if width >= height else 1.1)
        ren.ResetCameraClippingRange()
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
