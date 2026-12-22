# SnapBox

**Assemblage 3D léger de boîtiers, façades, platines et composants**, pour Windows 10/11, en version portable (aucune installation, aucun droit administrateur).

SnapBox n'est pas un modeleur généraliste. Il couvre trois métiers :

1. **Bibliothèque de composants intelligents** (`.scmp`), partageable en réseau. On y importe des STEP fournisseurs, normalisés en millimètres, avec couleurs, points d'aimantation, empreinte de découpe et zone Keep-Out.
2. **Assemblage ultra-fluide** : Aimant auto (glissement guidé sur paroi, rail DIN ou baie 19", collage bord à bord et alignement sur les voisines), cadenas *Figer*, aimants en 2 clics, cotes aux bords persistantes et modifiables à tout moment, alignement, miroir, réseau, démontage et vue éclatée.
3. **Usinage ciblé et exports** : perçages, découpe d'empreintes et contrôle de collisions. Exports STEP AP214 hiérarchisé, SVG à l'échelle 1:1 (Visio), DXF R2000, 3MF, STL, GLB, PNG, nomenclature CSV et Pack & Go `.sasmz`.

## Installation (version portable)

1. Télécharger l'archive `SnapBox-<version>-win64-portable.zip` depuis la page [Releases](../../releases).
2. Décompresser l'archive où vous voulez (bureau, clé USB, partage réseau).
3. Lancer `SnapBox-<version>\SnapBox.exe`. Un écran de chargement montre la version et les étapes du démarrage (moteur 3D, associations de fichiers, bibliothèque, interface). Le numéro de version est aussi dans le titre de la fenêtre et dans *Aide ▸ À propos*.

**Double-clic sur les fichiers** : au démarrage, SnapBox associe `.sasm`, `.sasmz` et `.scmp` à son propre `SnapBox.exe`, pour l'utilisateur courant seulement (`HKCU\Software\Classes`, sans droits administrateur), avec leur icône. L'association n'est refaite que si elle manque, si l'ancien programme a disparu ou s'il s'agit d'une version plus ancienne : deux versions portables côte à côte ne se la disputent pas. *Paramètres ▸ Bibliothèque & réseau* propose le bouton *Associer les fichiers à SnapBox* et la case *Vérifier automatiquement au démarrage*. Un `.scmp` ouvert depuis l'Explorateur est proposé à la copie dans la bibliothèque, puis ouvert dans l'éditeur.

Les fichiers de l'application restent dans son dossier :

- `settings.json` : paramètres ;
- `lib\` : bibliothèque locale par défaut (un fichier `.scmp` par composant). La fenêtre *Bibliothèque* affiche son chemin et l'ouvre avec *Ouvrir le dossier* ;
- `assets\` : palettes MatLib et normes de visserie ;
- `crash.log` : diagnostic, créé seulement en cas d'erreur. Une erreur imprévue est aussi signalée dans la barre d'état, sans fermer l'application.

**Conseil** : une nouvelle version téléchargée arrive avec une bibliothèque vide. Placez la vôtre une fois pour toutes dans un dossier fixe, hors du dossier de SnapBox (par exemple `D:\SnapBox_Lib`), et indiquez-le dans *Paramètres ▸ Bibliothèque & réseau* de chaque version.

**Premier lancement plus long** : Windows lit et fait analyser par l'antivirus environ 500 Mo de fichiers. L'écran de chargement continue de s'animer pendant ce temps ; les lancements suivants sont bien plus rapides.

Au premier lancement, quatre composants d'exemple sont disponibles dans `lib\` : connecteur RJ45 panneau, entretoise M3x10, carte contrôleur 60x40 et voyant LED.

## Prise en main rapide

1. **Support** : le bouton *Platine* crée une façade, par exemple 160 × 100 × 3 mm en aluminium.
2. **Composant** : ouvrir la **Bibliothèque** (`F3`), puis double-cliquer un composant ou le glisser sur une face, un rail DIN ou dans une baie. Il s'y pose directement, contre ses voisins.
   **Aimant auto** (ex-*Snap & Slide* ; bouton de la barre *Assemblage*, touche `G`, actif par défaut) : faites glisser une pièce avec la souris, sans outil. Deux temps, simples :
   - **Aide automatique à l'approche, sans rien bloquer** : contre une autre pièce, elle se colle bord à bord et ses arêtes s'alignent sur celles de la voisine, la zone de contact s'éclaire en **vert clair** ; près d'un rail DIN, elle s'y cale et coulisse librement le long du rail, des **flèches vertes** montrent dans quel sens elle peut encore glisser. Continuez de tirer : elle se décroche et redevient libre.
   - **Figer en un clic** : quand elle est bien placée, cliquez le **cadenas** *Figer* (`L`), juste à côté de l'Aimant auto (aussi dans le menu clic droit, le menu flottant `S` et l'inspecteur). Une pièce figée ne peut plus être déplacée, pivotée ni sortir de son rail par erreur ; elle suit seulement son support si celui-ci bouge. Un cadenas apparaît dans l'arborescence et l'état est enregistré dans le projet. Un clic sur le cadenas (*Déverrouiller*) la libère.

   Chaque composant a des **modes de pose cumulables**, cochés dans l'onglet *Aimantation* de son éditeur :
   - *Plaquage sur face (2D)* : la pièce glisse sur sa face sans la quitter ni la traverser.
   - *Aimantation trous / perçages* : les trous de la pièce se centrent sur ceux de la face dès qu'ils passent à moins de 4 mm (cercle vert). Une vis, une entretoise ou un bouton (trous seulement) saute de trou en trou, du diamètre qui lui convient.
   - *Aimantation arêtes & bords* : les bords de la pièce affleurent aussi ceux de la face (arête verte). L'alignement sur les arêtes des voisines, lui, est toujours actif.
   - *Glissement rail DIN 35 mm (1D)* : le module se clipse sur l'axe du rail, par son encoche quand elle a été détectée, et ne glisse que le long du rail.
   - *Glissière baie 19" (U)* : l'équipement reste centré, monte ou descend par crans de 1U (44,45 mm) et glisse en profondeur dans une vue de côté.
   - Priorité : **trou > arête > face**. `Alt` maintenue pendant le glissement (ou *Arêtes d'abord* dans *Paramètres ▸ Assemblage*) donne la priorité aux arêtes, avec une portée de 12 mm.
   - À moins de 4 mm d'une voisine, la pièce se colle bord contre bord (face de contact en vert clair). Passé le milieu de la voisine, elle passe de l'autre côté. Tirée à plus de 15 mm hors de son rail, de sa face ou de sa baie, elle se décroche et redevient libre.
   - Le jeu entre modules juxtaposés (0 mm par défaut) et les crans de 1U se règlent dans *Paramètres ▸ Assemblage*. Bouton coupé : placement libre, Gizmo et aimant 2 clics comme avant.
   - Un composant créé avant la version 0.5 garde son ancien comportement (une paroi aimante aussi ses trous) : ouvrez-le dans l'éditeur et cliquez *Détecter points et modes de pose* (onglet *Aimantation*) pour reconnaître son encoche DIN ou ses trous.
3. **Aimant 2 clics** (`M`) :
   1. cliquer un connecteur de la pièce mobile (point d'ancrage, centre de trou, milieu d'arête…) ;
   2. cliquer un connecteur de la pièce cible.

   La mini-barre propose *Inverser*, *Pivoter 90°* (`R`) et *Décalage*.
4. **Cotes aux bords** : quand une pièce est posée sur une paroi, ses distances aux bords s'affichent en permanence.
   - Cliquer une cote pour saisir une nouvelle valeur, puis `Entrée` (ou *Recoter aux bords* dans le menu flottant `S`).
   - Clic droit sur une cote pour changer le bord de référence ou mesurer au centre ou au bord extérieur.
   - Le bouton **Cotes** (`C`) affiche en plus, **pendant** un glissement Aimant auto ou un dépôt depuis la bibliothèque, les cotes X / Y aux bords de la face support, le décollement Z et l'écart à la voisine la plus proche (lignes cyan).
   - **Élément d'un sous-assemblage** : c'est le groupe qui est posé sur la paroi, mais chaque élément (sélectionné par un deuxième clic) a aussi ses cotes aux bords de cette paroi, comme une pièce principale. Les modifier déplace l'élément dans son groupe, sans bouger le groupe ni les autres éléments ; son bord de référence et son mode (centre / bord extérieur) sont enregistrés dans le projet.

   Les mêmes champs sont dans l'inspecteur, à droite.
   **Centrage** (bloc de l'inspecteur, et boutons *Centrer X*, *Centrer Y*, *Centrer Z* de la barre *Alignement*) : un axe à la fois ou les deux, sur la paroi support (la sienne ou celle de son sous-assemblage). *Autre paroi…* puis un clic sur une face plane de la vue choisit une autre paroi de référence (`Échap` ou clic droit : annuler) ; *Paroi support* y revient. Les boutons portent les axes de la paroi (X et Y pour un fond, X et Z pour une façade) ; une pièce ne quitte jamais sa propre paroi, et un axe qui l'y obligerait est refusé avec un message.
5. **Déplacer et aligner** :
   - *Déplacer* (`T`) affiche un **Gizmo épuré** : les trois flèches de translation X / Y / Z seulement, et les champs ΔX / ΔY / ΔZ. *Rotation (R)* dans la mini-barre (ou la touche `R`) ajoute les arcs de rotation et la saisie d'un angle ; *−90°* / *+90°* pivotent la sélection d'un quart de tour autour de la verticale (une pièce posée reste sur sa paroi). Les poignées planaires XY / XZ / YZ s'activent dans *Paramètres ▸ Assemblage*. Un groupe se déplace d'un seul bloc.
   - Tous les outils de placement manuel restent là : *Trou sur trou*, *Bord sur bord*, *Centrer X*, *Centrer Y*, *Centrer Z*, *Répartir*, *Miroir*.
   - *Trou sur trou* (`Maj+H`) : cliquer un trou de la pièce à déplacer, puis le trou cible. Options *Inverser*, *Face contre face* et *Décalage*.
   - *Bord sur bord* (`Maj+B`) : cliquer un bord de la pièce à déplacer, puis le bord de référence, avec un décalage en mm si besoin.
   - Pour quitter un outil : flèche *Retour* de la barre d'outils ou de la mini-barre, `Échap`, ou clic droit bref.
6. **Armoire électrique : goulottes, gabarit et liste de matériel** (v0.8) :
   - *Goulotte…* (barre *Bibliothèque*) génère une goulotte de câblage à peigne, de 25 × 40 à 100 × 100 mm, avec ou sans couvercle. Section, longueur, peigne et couvercle restent modifiables dans l'inspecteur.
   - *Équiper la platine…* (barre *Alignement & Implantation*) : sélectionnez une platine, choisissez le nombre de rangées, la goulotte et la marge. SnapBox pose d'un coup les goulottes en haut, en bas, entre les rangées et sur les côtés, et un rail DIN centré dans chaque bande. Le dialogue dit tout de suite si la platine est trop petite. Tout est coté aux bords, modifiable, et s'annule en un seul `Ctrl+Z`.
   - *Implanter une liste…* : collez la nomenclature depuis Excel (ou importez un CSV) avec la **référence**, la **quantité** et le **repère** (« K1, K2 » : un repère par exemplaire). Chaque référence est cherchée dans la bibliothèque, sans tenir compte des points, tirets, espaces ni majuscules. L'aperçu montre ligne par ligne le composant trouvé et le rail visé. Les modules sont ensuite clipsés dans l'ordre, bord à bord, de gauche à droite, sur les rails sélectionnés (sinon tous, de haut en bas), en passant au rail suivant quand l'un est plein. Un composant n'est posé sur un rail que s'il a le mode de pose *rail DIN*. Les lignes introuvables ou sans place sont signalées, rien n'est posé au hasard.
7. **Usinage** :
   - *Percer l'empreinte* découpe le profil du composant dans sa paroi, avec le jeu réglable.
   - **Perçage à la pose** (v0.8) : dans l'éditeur du composant, onglet *Empreinte*, cochez *Percer automatiquement la paroi à la pose*. Ensuite, chaque fois que ce composant est posé sur une paroi, celle-ci est percée de son empreinte, sans clic de plus. La découpe suit le composant quand il bouge, change de paroi avec lui et disparaît quand il est supprimé. Une découpe supprimée à la main n'est pas refaite pour cette pièce (*Percer l'empreinte* la remet).
   - **Rondelle et écrou derrière la paroi** (v0.9) : quand le fichier STEP d'une douille, d'un voyant ou d'un presse-étoupe contient aussi sa rondelle et son écrou, cochez-les dans la colonne *Derrière* de l'onglet *Sous-pièces* de l'éditeur. Dès que le composant est posé, SnapBox mesure l'épaisseur de la paroi à cet endroit, plaque la rondelle contre la face arrière puis l'écrou contre la rondelle. Tout suit si l'épaisseur change ou si la pièce change de paroi ; une pièce libre les montre là où le fichier les a placés. Le point d'ancrage de plaquage doit être sous la collerette, là où elle touche la paroi.
   - *Usinage* (`P`) puis clic sur une face plane : la vue se place face à la paroi et l'empreinte suit le pointeur avec ses cotes. Formes disponibles : trou, rectangle, oblong, polygone, encoche.
   - Un clic pose l'empreinte, les champs du panneau droit l'ajustent (distances aux bords, point coté, répétition), `Entrée` valide.
   - Cliquer une arête (*Gauche*, *Droite*, *Haut*, *Bas*) pour mesurer depuis elle, et choisir *Centre de la découpe* ou *Bord extérieur de la découpe*.
   - Cliquer une cote dans la vue pour saisir sa valeur. C'est aussi possible plus tard : sélectionner l'usinage dans l'arborescence suffit à réafficher ses cotes.
   - *Formes* ouvre le **créateur d'empreinte** (un cercle tracé montre aussitôt son diamètre et son centre, modifiables sur place) : tracé sur grille millimétrée, import d'un contour DXF ou SVG à l'échelle 1:1, ou forme normalisée : Sub-D (DE-9, DA-15, DB-25, DC-37, DD-50, haute densité HD-15 VGA à HD-78 et connecteurs mixtes 3W3 à 24W7, montage par l'avant ou par l'arrière), RJ45, USB-B, USB-C, embases IEC C14 et C20 à visser, porte-fusible 5 × 20, presse-étoupes PG 7 à PG 21 et M12 à M32, boutons, voyants et arrêts d'urgence Ø 16, 22,5 et 30 (ergot anti-rotation), afficheurs LCD 16 × 2 et 20 × 4, OLED 0,96" et 1,3", XLR, SpeakON, BNC, SMA, trou en D, ventilateurs 40, 60 et 80 mm. Ces cotes sont usuelles : vérifiez-les sur la fiche technique de votre composant avant d'usiner.
   - Le **point d'accroche** (repère doré) est le point de la forme posé sur la paroi : centre, origine du tracé, coin, milieu d'un bord ou sommet choisi.
   - *Enregistrer la forme…* la range dans les **formes partagées** (fichier `.sshp` du dossier `shapes\` de la bibliothèque, donc partagé avec les collègues si la bibliothèque est sur le réseau). Elle se réutilise ensuite en un clic dans le panneau d'usinage ; *Actualiser* montre celles des collègues. Dans l'éditeur de composant, *Formes partagées…* l'associe comme empreinte de découpe.
   - Chaque opération reste éditable dans l'arborescence, sous la pièce.
8. **Contrôle** : *Collisions* (`F7`) surligne les collisions solides en rouge et les intrusions dans les zones Keep-Out en orange.
   **Pied à coulisse** (`Maj+M`) : au survol, une cible jaune s'accroche aux sommets, centres de trous et milieux d'arêtes, sinon l'arête ou la face entière est surlignée. Un clic sur une arête donne aussitôt sa longueur (ou son diamètre) ; un second clic donne la distance (normale entre deux faces parallèles, entraxe entre deux centres, écart entre deux arêtes parallèles). Aucune fenêtre ne s'ouvre au milieu de la vue : **d, ΔX, ΔY et ΔZ** s'affichent en direct dans le bandeau du haut, à côté de *Quitter* et du titre, avec le bouton **Copier les mesures** (une valeur par ligne, « Copié ! » confirme). Dans la vue, l'étiquette donne d, et des lignes de projection discrètes en rouge, vert et bleu (couleurs des axes) décomposent l'écart : chaque valeur ΔX, ΔY, ΔZ est écrite au milieu de son trait, **dans la couleur de ce trait** (rouge X, vert Y, bleu Z), comme dans le bandeau.
9. **Barres d'outils** : les six barres se déplacent, s'ancrent sur les quatre bords ou flottent. Clic droit sur une barre pour en masquer une ou réinitialiser la disposition, qui est mémorisée.
10. **Exports** (`Ctrl+E`) : une seule fenêtre pour les formats 3D, l'image et la nomenclature, sur tout le projet, sur la sélection ou sur des sous-pièces cochées. Les exports longs tournent en arrière-plan, avec une barre de progression et *Annuler* : SnapBox reste utilisable.
11. **Plans SVG, DXF et images PNG** (`Ctrl+Maj+E`) : cocher les pièces ou sous-pièces, choisir l'orientation et les options, puis cliquer **Générer l'aperçu** (`F5`) : le calcul ne part qu'à ce moment-là, en arrière-plan, et non à chaque case cochée. Vérifier l'aperçu et ses dimensions, puis enregistrer à l'échelle 1:1. *Haute précision courbes exactes* n'est utile que pour des ellipses ou des courbes libres, et peut être beaucoup plus lent. L'onglet *Image PNG* produit une image de 1280 × 720 à 3840 × 2160 (ou de taille libre), en vue 3D ombrée ou en dessin technique, sur fond transparent ou blanc. En *Vue caméra actuelle*, l'image reprend tout le champ de la vue, quel que soit son format ; **Cadrer l'ensemble** recentre sur toutes les pièces cochées avec une marge de 8 %.
12. **Sous-pièce d'un composant** : un premier clic sélectionne le composant, un deuxième la sous-pièce sous le pointeur. Clic droit : *Exporter uniquement cette sous-pièce (STEP / SVG / DXF / STL)…*.

### Fenêtre Bibliothèque : vignettes ou liste

- **Catégories et sous-catégories** (v0.9), à gauche : une catégorie (« Connecteur-Test ») montre tout son contenu, une sous-catégorie (« Douille-4mm ») seulement le sien. Clic droit sur un composant ▸ *Ranger dans…* pour l'y mettre ou en créer une, ou champ *Sous-catégorie* de l'éditeur. Facultatif : sans sous-catégorie, rien ne change.
- **Vignettes** (miniatures) ou **Liste** (tableau dense) : bascule en haut de la fenêtre, mémorisée.
- En **Liste** : clic sur un en-tête pour trier (dimensions et nombres dans l'ordre numérique), en-têtes déplaçables et largeurs mémorisées. **Colonnes** (ou clic droit sur l'en-tête) choisit les colonnes : nom, référence, catégorie, sous-catégorie, fabricant, fournisseur, réf. fournisseur, dimensions, modes de pose, description, URL, révision, date, fichier, et chaque propriété personnalisée.
- **Filtres** : la recherche du haut porte sur tout (métadonnées et propriétés) ; un champ au-dessus de chaque colonne la filtre, par texte ou par nombre (`>10`, `<=24`, `=5`).
- **Propriétés personnalisées** (panneau de droite, ou onglet *Infos* de l'éditeur) : *Ajouter* une ligne nom / valeur, par exemple « Tension bobine » = « 24 V DC » sur un relais. Les noms déjà employés sont proposés pendant la frappe, et *De la catégorie* ajoute d'un clic ceux des autres composants de la même catégorie. Enregistrées aussitôt dans le `.scmp` (géométrie et miniature inchangées), elles deviennent des colonnes de la liste et s'affichent dans l'inspecteur des pièces posées.
- Les couleurs d'un composant se règlent uniquement ici, dans l'éditeur du modèle maître : la fenêtre principale n'a plus de sélecteur de couleur (la *Matière* reste dans l'inspecteur, avec *Revenir au modèle maître*).

### Bibliothèque partagée sur le réseau

Dans *Paramètres* (`Ctrl+,`) ▸ *Bibliothèque & réseau* :

- Indiquer un dossier partagé (`\\serveur\CAO\SnapBox_Lib` ou `Z:\…`).
- Les **formes partagées** sont dans le sous-dossier `shapes\` de ce même dossier : un seul chemin pour les deux.
- **Travail à plusieurs, sans réglage** : ouvrir un composant dans l'éditeur le réserve. Un collègue qui veut le modifier au même moment reçoit le message « … est en cours de modification par *nom* (poste *PC*) depuis *heure* » ; il peut le consulter et le poser dans ses projets, pas le modifier ni le supprimer. La réservation se libère quand l'éditeur se ferme, ou d'elle-même au bout de 5 minutes si le poste a planté ou perdu le réseau.
- *Lecture seule* n'est plus nécessaire pour travailler à plusieurs : la garder pour un poste qui ne doit jamais rien modifier.
- Cliquer *Actualiser* (`F5`) dans la bibliothèque pour voir les composants ajoutés par les collègues.

Les écritures sont atomiques (fichier temporaire puis remplacement). Si le partage est indisponible, SnapBox se replie sur `.\lib` et vous prévient.

### Créer un composant depuis un STEP fournisseur

*Bibliothèque ▸ Nouveau depuis STEP…* convertit le modèle en millimètres, qu'il soit en mètres ou en pouces. L'éditeur isolé permet ensuite de :

- **Recaler** l'origine et l'orientation (onglet *Recalage* : réorienter les axes et replacer l'origine X/Y/Z du composant) : base, centre, face d'appui ou rotations de 90°.
- Trier les **sous-pièces** d'un STEP composé : masquer ou supprimer celles qui ne servent pas, les recolorer, cocher celles qui percent la paroi (*Empreinte*) et celles qui se montent derrière elle (*Derrière*).
- **Colorer** les faces avec la palette MatLib, ou une couleur RVB avec opacité. `Ctrl`+clic (ou `Maj`+clic) ajoute ou retire une face ; *Tout sélectionner*, *Même couleur* et *Étendre par continuité* (faces voisines dont le pli ne dépasse pas l'angle choisi : 0° suit congés et perçages) préparent une sélection, colorée ou rendue transparente en une fois.
- Régler l'**aimantation** (onglet *Aimantation*), qui réunit deux notions complémentaires :
  - les **modes de pose** : *comment* la pièce se pose et glisse avec l'Aimant auto (cumulables, voir plus haut) ;
  - les **points d'ancrage** : *où* elle s'accroche, des repères précis (origine, normale, axe) proposés par l'Aimant 2 clics et utilisés par les modes de pose (trou sur trou, encoche sur le rail). Verts pour l'appui et le clip DIN, bleus pour les trous (avec leur diamètre).

  À l'import, **la détection est automatique** : trous de fixation Ø 2 à 9 mm (M2,5 à M8) à leur débouché, plan d'appui vers −Z, encoche de clipsage DIN 35 mm (deux parois en vis-à-vis à 35 mm sous la base) qui coche *rail DIN* et place le point d'ancrage au fond de l'encoche. *Détecter points et modes de pose* la relance après un recalage ; les points trouvés s'ajustent ou se suppriment comme les autres, ceux que vous avez ajoutés restent.
- Définir l'**empreinte** de découpe (automatique, tableau ou créateur de formes), éventuellement percée d'office à la pose (*Percer automatiquement la paroi à la pose*), et la **zone Keep-Out**. Chaque élément de l'empreinte peut porter la **tolérance de perçage** du constructeur (« +0,2/0 », « ±0,1 », « H11 ») : elle est conservée avec le composant et ne change pas la découpe.

Il reste à cliquer *Compiler dans la bibliothèque*. Modifier un modèle maître met à jour toutes ses instances : couleurs, métadonnées, points d'ancrage, Keep-Out.

**Recaler un modèle maître déjà posé** : l'onglet *Recalage* est libre tant que le composant n'est pas utilisé dans le projet ouvert. S'il l'est, un bandeau propose *Déverrouiller le recalage* (aucune instance figée) ou *Recaler, puis mettre à jour les instances après validation* (au moins une instance figée). À la compilation, chaque instance est mise à jour sans bouger d'un micron : sa matrice, son repère d'accroche, ses usinages et ce qui est posé dessus sont réexprimés dans le nouveau repère, et l'historique *Annuler / Rétablir* aussi.

## Raccourcis clavier

| Touche | Action |
|---|---|
| `1` `2` `3` `4` `5` `6` | Vues Face, Arrière, Gauche, Droite, Dessus, Dessous |
| `0` / `F` | Vue isométrique / Centrer la scène |
| `T` | Déplacer / Transformer |
| `G` | Aimant auto (glissement guidé) actif / coupé |
| `L` | Figer / Déverrouiller la sélection (cadenas) |
| `M` | Aimant 2 clics |
| `Maj+H` / `Maj+B` | Aligner trou sur trou / bord sur bord |
| `R` | Gizmo : afficher / masquer la rotation ; pendant l'aimant 2 clics : pivoter de 90° |
| `C` | Cotes en direct pendant le glissement (bouton *Cotes*) |
| `Alt` (en glissant) | Aimant auto : arêtes avant trous |
| `P` | Usinage visuel (trous et découpes) |
| `Maj+M` | Pied à coulisse (d, ΔX, ΔY, ΔZ dans le bandeau, *Copier les mesures*) |
| `X` | Rayons X |
| `E` | Vue éclatée |
| `S` ou `Espace` | Menu flottant sous le curseur |
| `Échap` ou clic droit bref | Quitter l'outil / annuler le glissement |
| `Suppr` | Supprimer la sélection |
| `Ctrl+D` | Dupliquer |
| `Ctrl+G` / `Ctrl+Maj+G` | Grouper en sous-assemblage / Dissocier |
| `Ctrl+Z` / `Ctrl+Y` | Annuler / Rétablir |
| `Ctrl+N` / `Ctrl+O` / `Ctrl+S` | Nouveau / Ouvrir / Enregistrer |
| `Ctrl+I` | Importer une pièce CAO (STEP, IGES, BREP) |
| `Ctrl+E` / `Ctrl+Maj+E` | Exporter / Export 2D (SVG, DXF) |
| `Ctrl+,` | Paramètres généraux |
| `F3` / `F5` | Bibliothèque / Actualiser la bibliothèque |
| `F7` | Contrôle des collisions |

**Gizmo**

- Par défaut, trois flèches seulement : glisser une flèche pour déplacer selon un axe.
- `R` ou *Rotation (R)* ajoute les arcs : glisser un arc pour pivoter. *−90°* / *+90°* : quart de tour autour de la verticale.
- Les carrés de glissement dans un plan s'activent dans *Paramètres ▸ Assemblage*.
- Pendant le glissement, taper une valeur puis `Entrée` pour un déplacement exact.
- `Alt` : déplacement libre ; `Maj` : pas fin.

**Souris** : le profil se choisit dans *Paramètres ▸ Navigation 3D & Affichage*.

| Profil | Orbite | Panoramique |
|---|---|---|
| FreeCAD (par défaut) | glisser bouton droit | glisser bouton milieu |
| SolidWorks | glisser bouton milieu | `Ctrl` + bouton milieu |
| Fusion 360 | `Maj` + bouton milieu | glisser bouton milieu |
| SnapBox Classique | glisser bouton gauche dans le vide, ou bouton droit | glisser bouton milieu |

- Le clic gauche sélectionne, la molette zoome vers le curseur.
- Dans tous les profils, molette enfoncée + clic droit : orbite immédiate.
- Un clic droit bref ouvre le menu ; un glissement droit ne l'ouvre jamais.
- Le ViewCube, en haut à droite, oriente la vue : faces, arêtes et coins cliquables, flèches pour tourner de 90°, maison pour la vue isométrique.

## Formats de fichiers

| Extension | Contenu |
|---|---|
| `.scmp` | Composant compilé : ZIP avec `manifest.json` (`schema_version` 1, dont `mount_rules` : liste cumulable `face`, `holes`, `edges`, `rail`, `rack`, et `mount_behavior` toujours écrit pour les versions 0.4 ; ancres `mount`, `hole` (avec `diameter`), `rail`, `axis`, `custom` ; `properties` : propriétés personnalisées nom → valeur, `subcategory`, `supplier_ref`, `tolerance` d'un élément d'empreinte et `rear` d'une sous-pièce, ignorés par les versions antérieures), géométrie B-Rep immuable, miniature PNG et maillage d'affichage précalculé |
| `.sshp` | Forme de découpe partagée : JSON (`schema_version` 1) avec contour principal, perçages annexes, point d'accroche et métadonnées |
| `.sasm` | Projet : JSON (`schema_version` 1) avec hiérarchie, matrices, relations et cotes aux bords (y compris celles des éléments de sous-assemblage), couleurs, historique d'usinage |
| `.sasmz` | Pack & Go : le `.sasm` et une copie des `.scmp` utilisés, pour partager un projet complet |

## Dépannage de l'affichage 3D

Certains pilotes graphiques anciens plantent à la création du contexte OpenGL. SnapBox s'en aperçoit au lancement suivant et passe seul en mode de compatibilité : d'abord la carte graphique sans anticrénelage MSAA, puis le rendu logiciel Mesa (plus lent, mais fonctionnel partout). Un message l'indique au démarrage.

Le moteur se choisit aussi à la main dans **Paramètres ▸ Navigation 3D ▸ Moteur de rendu**. **Automatique** efface le repli mémorisé pour réessayer la carte graphique, par exemple après une mise à jour du pilote. Pour un lancement ponctuel en rendu logiciel :

```powershell
$env:SNAPBOX_GL = 'software'; .\SnapBox.exe
```

## Développement

Il faut Python 3.11 (les roues `cadquery-ocp` n'existent pas pour les versions plus récentes) et [uv](https://docs.astral.sh/uv/).

```powershell
uv venv .venv --python 3.11
```

```powershell
uv pip install --python .venv\Scripts\python.exe -r requirements-dev.txt
```

```powershell
.venv\Scripts\python.exe -m src.main
```

```powershell
.venv\Scripts\python.exe -m pytest -q
```

```powershell
.venv\Scripts\python.exe build\build_portable.py
```

La dernière commande produit `dist\SnapBox-<version>\SnapBox.exe` et `dist\SnapBox-<version>-win64-portable.zip`, le numéro venant de `APP_VERSION` dans `src\core\paths.py`, puis lance l'auto-test de l'exécutable.

- Chaque version a son propre dossier ; les précédentes restent en place et utilisables. Une version déjà publiée n'est jamais écrasée : augmentez `APP_VERSION` avant de compiler, ou utilisez `--replace` pour refaire la version courante (seul le programme est remplacé).
- La nouvelle version reçoit une copie de la bibliothèque, des réglages et des sauvegardes de la version utilisée en dernier. Les fichiers d'origine ne sont pas modifiés, et l'archive n'en contient aucun.

`python -m src.main --selftest` construit l'interface et assemble une démo. Il usine, contrôle les collisions et produit tous les exports, puis quitte avec le code 0 si tout est correct.

### Organisation

```
src/core/      moteur géométrique (OCP), formats, bibliothèque, assemblage, usinage, exports — sans Qt
src/render/    rendu VTK (scène instanciée, caméra, rendu PNG hors écran)
src/ui/        interface PySide6 (fenêtre principale, viewport, arborescence, inspecteur, dialogues)
assets/        palettes MatLib et tables de normes ISO
tests/         suite pytest (géométrie, formats, booléens, assemblage, exports, rendu, interface, banc de fluidité sur 320 pièces)
build/         spec PyInstaller et script de build portable
```

### Publication

Un tag `v*` déclenche `.github/workflows/release.yml` sur `windows-latest`. Le workflow lance les tests, construit l'exécutable portable avec son auto-test, puis publie `SnapBox-<version>-win64-portable.zip` dans la release GitHub. Le tag doit correspondre à `APP_VERSION` (`v0.3.0` pour `0.3.0`).
