# Geometry checks after local room recovery

Run the [mainland review](cad-mainland-first-pass.md) with `--auto-mixed` to examine ambiguous wall/dimension layers. No drawing names are hardcoded. The manual layer option is still available and takes precedence. Check `views[].mixed` for per-layer counts and `views[].spatial` for geometry in the edge trial's rotated metre frame. These are review outputs only. Neither original CAD nor production geometry is modified.

## Checks

1. Restrict rescue to conflicting wall/dimension names and straight strokes. Use dominant wall widths and parallel overlap, then restore supported short returns and corners. Flag dense, regularly spaced strokes separately because stairs can mimic wall pairs.
2. Compare every RGP face against the extended edge network and opening patches. Allow 25 mm alignment error. Hold faces missing more than 0.30 m total backing. A shared unsupported seam is a suspected partition only. Never remove it automatically. Earlier bridge and extension heuristics can still provide false backing.
3. Check door leaf or hinge geometry against a collinear gap, then match inner and outer wall edges. A candidate straight corridor needs at least three named rooms on two opposing sides, a clear strip and continuous sides. Stop at unsupported breaks and crossing walls. No inference about circulation beyond the two open ends. Single-sided, curved and branching corridors are not covered.
4. Polygonize supported edges and retain diagnostics. A candidate loop must cover all recognized room anchors (at least three), be away from the crop edge, and contain detected corridors. Nearby exterior strokes of at least 2 m within 6 m of the shell force review. This can also flag adjacent structures. Classify enclosed loops separately before using any area. No convex hull, scale confirmation, floor assignment, energy zone or whole-building certification.

Method references include [CAD2Graph](https://github.com/WeiyaChen/CAD2Graph), [door and space topology from CAD](https://patents.google.com/patent/CN108536923B/zh) and [Shapely polygonize_full](https://shapely.readthedocs.io/en/stable/reference/shapely.polygonize_full.html). The rules here are local experiments and do not reproduce published performance.

## Replay

Same 26 mainland windows as the first review, replacing the three mixed-layer inputs with automatic extraction. Geometry assumes millimetres. On the three affected windows, default exclusion yielded 0/0/0 single-label regions, explicit full-layer inclusion 10/10/10, paired strokes alone 4/4/4 and connected returns 9/10/10. Of the latter, 7/7/7 survived the backing check.

Across the 26 windows, 108 of 210 single-label regions passed the backing check. Of 308 total faces, 171 were held and 3 shared suspect seams identified. These are counts on overlapping samples, not accuracy. Three similar dormitory windows produced candidate corridor segments with 15, 15 and 16 associated rooms. Two loops included all label anchors. Neither established building completeness.

Separately, among three existing Japanese venue inputs one produced 14 single-label faces, all held, with 8 suspect seams. Two lacked classified wall lines and stopped at input screening. No additional country-specific rules were used.
