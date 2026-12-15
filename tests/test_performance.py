"""Banc de fluidité : 320 composants composés (31 sous-pièces chacun) dans la vraie fenêtre, pilotée à la souris.

Avec une carte graphique, les durées sont des limites (60 images par seconde = 16,7 ms). Avec un rendu OpenGL logiciel
(intégration continue), elles ne disent rien de l'application : seules les règles de structure sont vérifiées.
"""
from __future__ import annotations

import json

from test_ui_stability import run

COUNT = 320


def test_three_hundred_composed_parts_stay_fluid(tmp_path):
    out = run(tmp_path, """
        import json, statistics, time
        from step_factory import import_into, write_rack_step
        from src.core import bodies as bd, meshing
        COUNT = %d
        now = time.perf_counter; rn, sc, asm = v.renwin, v.scene, g.doc.assembly
        d = import_into(g.lib, write_rack_step(r"%s")); assert len(bd.leaves(d.bodies)) == 31
        soft = any(w in rn.ReportCapabilities().lower() for w in ("llvmpipe", "softpipe", "swiftshader", "gdi generic"))
        def wait_gpu(): rn.WaitForCompletion()
        def times(fn, n):
            out = []
            for i in range(n):
                t = now(); fn(i); wait_gpu(); out.append((now() - t) * 1000.0)
            return out
        res = {}
        # 1. ajout : la première instance charge le maillage du .scmp, les suivantes ne font que le placer
        t = now()
        for k in range(COUNT):
            p = C.make_library_part(g.doc, d.uuid); p.local = tf.translation((k %% 20) * 215.0, -(k // 20) * 75.0, 0.0); asm.add(p)
        g.doc.notify("changed", None); g.pump(); wait_gpu(); res["ajout"] = (now() - t) * 1000.0
        ids = [p.id for p in asm.parts()]; assert len(ids) == COUNT
        # 2. structure : une géométrie pour toutes, deux acteurs par instance, jamais un acteur par sous-pièce ou par face
        assert len({id(sc.parts[i].geometry) for i in ids}) == 1 and len(sc.geometries) == 1
        actors = v.renderer.GetActors().GetNumberOfItems(); assert actors <= 2 * COUNT + 10, actors
        assert len({id(sc.parts[i].surface.GetMapper()) for i in ids}) == 1, "un seul mapper partagé"
        # 3. rien de lourd pendant un mouvement
        for _ in range(400):
            if not sc.build_details(): break
        v.view("iso"); v.fit(); g.pump()
        calls = []
        for mod, name in ((meshing, "tessellate"), (meshing, "simplified"), (type(sc), "sync")):
            original = getattr(mod, name)
            setattr(mod, name, (lambda o, n: lambda *a, **k: (calls.append(n), o(*a, **k))[1])(original, name))
        c = QPoint(v.vtk.width() // 2, v.vtk.height() // 2)
        g.mouse("press", c, Qt.RightButton)
        def orbit(i): g.mouse("move", c + QPoint(5 * i + 6, 2 * i), held=Qt.RightButton)
        times(orbit, 12); res["orbite"] = statistics.median(times(lambda i: orbit(i + 12), 40))
        assert v.refining and sc.batches, "pièces identiques dessinées par lots pendant le mouvement"
        g.mouse("release", c, Qt.RightButton)
        assert calls == [], calls
        v.view("iso"); v.fit(); g.pump(300)
        mid = ids[COUNT // 2 + 10]; b = g.bounds(mid); at = g.at(((b[0] + b[3]) / 2, b[1] + 30.0, b[2] + 2.0))
        hit = v.pick(QPointF(at)); assert hit and hit["part_id"] in ids and hit["subpart"] >= 0, hit
        def hover(i): v._hover_pos = QPointF(at + QPoint(i %% 9 - 4, i %% 7 - 3)); v._do_hover(); v.flush_render()
        times(hover, 4); res["survol"] = statistics.median(times(hover, 20)); assert calls == [], calls
        # 4. sélection et déplacement validé
        ctl.select([]); g.pump()
        res["selection"] = statistics.median(times(lambda i: (ctl.select([mid] if i %% 2 == 0 else []), g.pump()), 8))
        ctl.select([mid]); g.pump()
        res["deplacement"] = statistics.median(times(lambda i: (ctl.run(C.MoveBy([mid], tf.translation(1.0))), g.pump()), 6))
        assert "tessellate" not in calls, "un déplacement ne remaille rien"
        # 5. dix demandes d'affilée : une seule image
        g.pump(200); rendered = []; watch = rn.AddObserver("EndEvent", lambda *_a: rendered.append(1))
        for _ in range(10): v.request_render()
        g.pump(120); rn.RemoveObserver(watch); assert len(rendered) == 1, len(rendered)
        # 6. à l'arrêt, toute la finesse revient
        g.mouse("press", c, Qt.RightButton); orbit(3); g.mouse("release", c, Qt.RightButton)
        for _ in range(60):
            g.pump(20)
            if not v.refining: break
        assert not v.refining
        print("MESURES " + json.dumps({"logiciel": soft, "triangles": sc.parts[mid].geometry.mesh.n_triangles * COUNT, **{k: round(x, 1) for k, x in res.items()}}))
    """ % (COUNT, str(tmp_path / "rack.step").replace("\\", "/")))
    line = next(x for x in out.splitlines() if x.startswith("MESURES "))
    res = json.loads(line[8:])
    print(line)
    if res["logiciel"]:
        return
    limits = {"orbite": 16.7, "survol": 16.7, "selection": 150.0, "deplacement": 200.0, "ajout": 3000.0}
    slow = {k: (res[k], top) for k, top in limits.items() if res[k] > top}
    assert not slow, f"trop lent (mesuré, limite en ms) : {slow}"
