---
name: opencascade-geometry
description: Règles strictes d'ingénierie CAO B-Rep sous Python avec OpenCASCADE (OCP), import/export STEP XCAF hiérarchisé, résilience topologique, opérations booléennes, visserie/pièces paramétriques, projection HLR (SVG/DXF) et exports maillés (3MF/STL/GLB).
---

# Directives Géométrie CAO (OpenCASCADE / OCP)

1. **Précision B-Rep uniquement et Instanciation** :
   - Travaille exclusivement sur la topologie B-Rep exacte (`TopoDS_Shape`, `TopoDS_Solid`, `TopoDS_Face`, `BRepTools`) pour le stockage en bibliothèque (`.scmp`), les mesures (`BRepExtrema_DistShapeShape`), le calcul de masse/centre de gravité (`BRepGProp.VolumeProperties_s`), les perçages/découpes booléennes et les exports SVG/DXF/STEP.
   - Partage la géométrie B-Rep de base via `TopLoc_Location` entre les instances identiques non usinées afin d'économiser la mémoire.

2. **Normalisation forcée en millimètres à l'import STEP** :
   - Avant toute lecture de fichier `.step` / `.stp`, force explicitement l'unité cible en millimètres via `Interface_Static.SetCVal_s("xstep.cascade.unit", "MM")` et `Interface_Static.SetIVal_s("read.step.product.mode", 1)` afin d'éviter les erreurs d'échelle x1000 ou x25.4 sur les modèles fournisseurs.

3. **Assemblage XCAF et Export STEP AP214 Hiérarchisé** :
   - Lors de l'export du projet complet en `.step`, construis un document `TDocStd_Document` avec `XCAFDoc_ShapeTool` et `XCAFDoc_ColorTool` : crée une hiérarchie fidèle à l'arbre d'assemblage (sous-assemblages et pièces), attribue chaque nom (`TDataStd_Name`), sa transformation (`TopLoc_Location`) et ses couleurs par solide/face avant d'appeler `STEPCAFControl_Writer` (mode `STEPControl_AsIs`).

4. **Résilience Topologique (Anti-TNP) et Opérations Booléennes** :
   - Ne stocke pas d'index entier de `TopoDS_Face` pour référencer un perçage ou une découpe dans un fichier `.sasm` (les index changent après chaque booléen). Enregistre chaque opération par son **repère géométrique local** (origine + normale du plan d'appui + vecteur X local + paramètres dimensionnels) et rejoue séquentiellement les opérations depuis le solide vierge.
   - Encapsule `BRepAlgoAPI_Cut` et `BRepAlgoAPI_Common` dans des fonctions sécurisées vérifiant `IsDone()` et validant le résultat via `BRepCheck_Analyzer`, en extrudant les outils de coupe avec un léger dépassement (`+0.5 mm` de chaque côté) pour éviter les faces coplanaires tangentes.

5. **Génération Paramétrique Légère (Fasteners, Platines, Rails DIN)** :
   - Modélise la visserie (`fasteners_iso.json`), les platines et les rails DIN 35 mm (EN 60715) avec des primitives B-Rep propres sans hélices de filetage 3D lourdes, afin de maintenir la fluidité et des exports légers.

6. **Projections 2D HLR (SVG pour Visio & DXF pour CNC) et Exports Maillés (3MF / STL / GLB)** :
   - Utilise `HLRBRep_Algo` + `HLRBRep_HLRToShape` selon le repère de projection (`HLRAlgo_Projector`).
   - Pour **SVG** : génère des primitives natives (`<line>`, `<circle>`, `<path>`), déclare `width="{w}mm" height="{h}mm"` et `viewBox="0 0 {w} {h}"` et sépare les calques `<g id="contours">`, `<g id="percages">`, `<g id="axes">`, `<g id="aretes_cachees">`.
   - Pour **DXF** : génère un fichier DXF R2000 propre en Python pur avec les tables `LAYER` (`CONTOURS`, `PERCAGES`, `AXES`) et les entités `LINE`, `CIRCLE`, `ARC` en millimètres.
   - Pour **3MF / STL / GLB** : utilise `StlAPI_Writer` pour le STL binaire et génère le conteneur `.3mf` (archive ZIP + XML `3dmodel.model` en millimètres avec couleurs) ou `.glb` directement à partir de la triangulation B-Rep.
