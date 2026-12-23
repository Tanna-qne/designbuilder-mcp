# Mainland CAD local review

The primary target is mainland Chinese project work. Reuse other project examples for shared geometry problems only. No drawing, converted geometry, weights or employer records are included.

## Reproduce on a local drawing

Use the environment described in [the CAD2Graph review](cad2graph-cdt-review.md) with the DWG converter and CAD2Graph dependencies available. Supply a fresh output path and a candidate scale in metres per drawing unit.

```powershell
python pipeline/cad_mainland_review.py source.dwg review.json --root $env:CAD2GRAPH_ROOT --scale 0.001 --mode cluster --limit 3
```

- Caption mode (default) requires a Chinese floor title and an unambiguous nearby area callout. The number is a drawing annotation only.
- Cluster mode takes nearby Chinese room labels as seeds (15 m linking distance, 8 m margin, 160 m maximum extent). Windows can overlap or cut off walls. Their ordering does not identify floors.
- Extract local strokes before expanding the relevant blocks. Explicit DorLib2D / WinLib2D names take precedence over the layer. Try `--no-columns` to exclude column geometry. The layer and block strategy draws on [Sun et al., 2016](https://html.rhhz.net/CHXB/html/2016-6-731.htm).
- Inspect `views[].report.views.edge.trials` for baseline, rgp_auto and cdt_auto. No branch confirms scale or promotes geometry to a building. The separate first-pass draft_review flag highlights small isolated fragments and leaves the original status intact.

## Exploratory run

15 public DWGs, including six files from one school project. The whole-sheet pass yielded 7 partial results, 7 stops and one 3D draft with 7 disconnected fragments totalling 4.78 square metres. No whole building was verified. Inputs include partial drawings and roof plans.

26 selected windows across 9 files (3 caption and 23 cluster windows) contained 326 recognized room label points. With matched edge input, baseline, RGP and CDT produced 23, 181 and 26 single-label faces respectively. RGP improved this count in 23 windows and tied in 3. Counts include repeated plans. Label-driven sampling, an incomplete vocabulary and no independent room truth preclude any accuracy claim.

Nine local FreeCAD previews contained 77 candidate solids in total. Within each preview no pair exceeded the 1 cubic millimetre intersection threshold. Only valid, hole-free, single-label regions from non-overlapping trials were extruded at an assumed 3 m. This check does not establish enclosure, adjacency, alignment, building coverage or thermal suitability.

## Mixed-layer diagnostic

For one dormitory drawing, all three windows contained ten room labels each but no wall segments. The dimension filter rejected a layer containing both wall and dimension terms. Repeating the comparison with `--mixed-wall-layer "0-墙体-新建-尺寸"` recovered 212, 240 and 240 candidate wall segments. RGP then produced ten single-label faces per window, out of 18, 21 and 21 faces. This post-hoc check on one file is separate from the comparison above. Only otherwise ignored straight LINE and non-bulged LWPOLYLINE geometry on the exact specified layer is admitted. Check for spurious partitions before use. Pure dimension layers remain excluded unless explicitly named.
