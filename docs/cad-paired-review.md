# Paired drawing review

Put a millimetre drawing such as `school.dwg` and a compatible `school_t3.dwg` or `school_t3.dxf` beside each other. The watcher can process either arrival order. It fingerprints both inputs and reruns the export if the sibling changes. Old reports remain under the history section. The original can retain its own proxy warning even after a successful paired review. The watcher never launches a GUI converter or spends conversion credits.

## Evidence and limits

- The optional reader expects dwgread.exe next to dwg2dxf. It looks up TCH_TEXT classes and original layers dynamically. Only one observed short GBK text variant is understood. Readable strings are preserved. Missing Chinese names require one-to-one insertion points, matching layers and question-mark counts, and at least three matching positions. Matching coordinates do not prove revision identity. Pair the same revision only.
- A stamp can supply the title for an unclaimed rectangular border with a single recognized lower title and at least three distinct room-label points. Repeated stamped floor keys, competing captions and overlapping candidate crops stay on hold. Only the reviewed simplified layer content goes into DXF. The SVG and JSON show the candidate faces separately.
- Keep existing RGP candidates intact. A second pass builds polygons from supported edges and door cuts. A two-leaf cut requires drawn door strokes at both jambs with consistent orientation and lengths spanning the opening. An added face needs a single interior room label, a door edge, a compact outline, no holes and no overlap with retained regions. These checks deliberately leave open foyers and complex geometries for a reviewer.
- A rendered match requires a single label inside a single candidate. Report counts refer only to recognized labels, excluding other spaces such as unnamed stairs. They cannot establish building completeness or energy model readiness.

## Regression observations

On the four-storey paired review, 84 names were restored across the sheet, including 66 in the four selected views. 47 prior named footprints were unchanged. Nine new candidates used paired leaves and nine came from polygonizing already supported strokes. The 65 named polygons were valid and pairwise disjoint within 0.000001 square metres. The lobby remained open to circulation. On seven other input cases including the unconverted version of that same drawing, 15 views from five files yielded 128 supported labels among 162 recognized labels. Two files yielded no view, and one file with views yielded zero supported labels. These previously examined files are a regression set without independent reference polygons.

## References

[Multi-sheet text extraction](https://qikan.cmes.org/gcsjxb/CN/10.3785/j.issn.1006-754X.2021.00.025) informed the separation of title blocks from plan content. [CAD2Graph](https://homepage.cs.uiowa.edu/~badhikari/assets/doc/papers/cad2graphECML2023.pdf) distinguishes walls and door nodes. [Shapely polygonize_full](https://shapely.readthedocs.io/en/stable/reference/shapely.polygonize_full.html) provides face and dangling edge diagnostics. The thresholds, paired-leaf checks and text matching here are local heuristics.
