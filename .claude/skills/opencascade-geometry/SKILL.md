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

   - À l'import, parcours tout l'arbre (`GetComponents_s`, `GetReferredShape_s`) en composant les `TopLoc_Location` de chaque niveau ; la couleur se cherche sur l'instance puis sur la pièce référencée, le nom sur la pièce d'abord (les instances s'appellent souvent « NAUO1 »). Résultat : `SubBody` (`src/core/bodies.py`), faces désignées par leur rang dans le B-Rep.
   - **Accents** : créer les noms avec `TCollection_ExtendedString(nom, True)`, sinon chaque octet UTF-8 devient un caractère (« Ã´ »). À la lecture, `read.step.codepage` vaut `UTF8` ou `CP1252` selon le contenu du fichier, réglé après la création du lecteur.
   - **Piège natif** : `label.FindAttribute(id, attr)` sur une étiquette qui ne porte pas cet attribut provoque une violation d'accès, sans exception Python. Toujours tester `label.IsAttribute(id)` avant.

4. **Résilience Topologique (Anti-TNP) et Opérations Booléennes** :
   - Ne stocke pas d'index entier de `TopoDS_Face` pour référencer un perçage ou une découpe dans un fichier `.sasm` (les index changent après chaque booléen). Enregistre chaque opération par son **repère géométrique local** (origine + normale du plan d'appui + vecteur X local + paramètres dimensionnels) et rejoue séquentiellement les opérations depuis le solide vierge.
   - Encapsule `BRepAlgoAPI_Cut` et `BRepAlgoAPI_Common` dans des fonctions sécurisées vérifiant `IsDone()` et validant le résultat via `BRepCheck_Analyzer`, en extrudant les outils de coupe avec un léger dépassement (`+0.5 mm` de chaque côté) pour éviter les faces coplanaires tangentes.

5. **Génération Paramétrique Légère (Fasteners, Platines, Rails DIN)** :
   - Modélise la visserie (`fasteners_iso.json`), les platines et les rails DIN 35 mm (EN 60715) avec des primitives B-Rep propres sans hélices de filetage 3D lourdes, afin de maintenir la fluidité et des exports légers.

6. **Projections 2D HLR (SVG pour Visio & DXF pour CNC) et Exports Maillés (3MF / STL / GLB)** :
   - Par défaut `HLRBRep_PolyAlgo` + `HLRBRep_PolyHLRToShape` sur la triangulation (flèche 0,05 mm), dans le processus de calcul : son coût croît comme le carré de ce qui est chargé ensemble, d'où le chargement par piles de solides qui ne se recouvrent pas et l'écart des solides entièrement masqués (`occlusion.py`) quand les arêtes cachées sont désactivées. Les segments alignés redeviennent des droites, ceux d'un même cercle des cercles ou des arcs (`linework.py`), un méplat reste un segment.
   - `HLRBRep_Algo` + `HLRBRep_HLRToShape` seulement sur l'option *Haute précision courbes exactes* : identique sur les cercles et droites, beaucoup plus lent sur les modèles fournisseurs. Le découpage en tuiles a été essayé et abandonné (deux à trois fois plus lent que tout charger).
   - Pour **SVG** : génère des primitives natives (`<line>`, `<circle>`, `<path>`), déclare `width="{w}mm" height="{h}mm"` et `viewBox="0 0 {w} {h}"` et sépare les calques `<g id="contours">`, `<g id="percages">`, `<g id="axes">`, `<g id="aretes_cachees">`.
   - Pour **DXF** : génère un fichier DXF R2000 propre en Python pur avec les tables `LAYER` (`CONTOURS`, `PERCAGES`, `AXES`) et les entités `LINE`, `CIRCLE`, `ARC` en millimètres.
   - Pour **3MF / STL / GLB** : utilise `StlAPI_Writer` pour le STL binaire et génère le conteneur `.3mf` (archive ZIP + XML `3dmodel.model` en millimètres avec couleurs) ou `.glb` directement à partir de la triangulation B-Rep.

7. **Maillage d'affichage** :
   - Le maillage de référence (flèche `adaptive_deflection`) est stocké dans le `.scmp` (`meshing.pack_mesh`, réels et entiers 32 bits, couleurs par triangle) : une instance s'ouvre sans `BRepMesh`. Absent ou incohérent, il est recalculé (cache disque `MeshStore` pour les STEP importés).
   - Usinage : `geo.cut_bodies` ne passe au booléen que les solides rencontrés par les outils ; `meshing.patch_mesh` reprend les faces des autres telles quelles. Un coffret de 300 solides percé d'un trou ne remaille qu'un solide.
   - Un STEP d'un seul solide placé (`TopLoc_Location` non identité) donné à `XCAFDoc_ShapeTool.AddShape` perd ses couleurs : l'envelopper dans un composé (`_PartLabels.label_for`).
   - `BRepMesh_IncrementalMesh` puis normales de la surface exacte (pas la moyenne des triangles). Le sens tient compte de l'orientation de la face **et** du déterminant de sa position (miroir) ; contrôle final par le volume signé de chaque solide. Les surfaces sans solide passent par `vtkPolyDataNormals` (`ConsistencyOn`, `AutoOrientNormalsOn`).
   - Un modèle « coupé en diagonale » à l'écran vient le plus souvent de la caméra, pas du maillage : vérifier `frame_depth` avant d'incriminer le fichier.

8. **Contours de découpe** (`src/core/profile2d.py`) :
   - Sommets `(x, y, bombement)`, convention DXF (tangente du quart de l'angle, sens direct positif), toujours fermés. Un cercle complet devient un vrai perçage. Import DXF / SVG en Python pur (`contour_import.py`) : unités lues dans le fichier, tronçons reliés, textes et cotes ignorés.
   - Formes normalisées (`standard_shapes.py`) : cotes usuelles et indicatives, toujours accompagnées d'une note « à vérifier sur la fiche technique ». Trous de passage Pg = filetage + 0,3 mm, métriques selon EN 50262 ; boutons IEC 60947-5-1 décrits par Ø, largeur de l'ergot et cote totale (bas du trou → fond de l'encoche).
   - Formes partagées `.sshp` (`shape_library.py`) : contour principal = plus grande aire, les autres contours sont des perçages annexes ; `placed()` met le point d'accroche à l'origine.
   - Empreinte automatique (`footprint.py`) : coupes à plusieurs profondeurs ; un contour n'est retenu que s'il laisse passer toutes les autres coupes, sinon rectangle d'encombrement.
