# Four-storey T3 recovery experiment

This is the frozen baseline from the previous supervised local run. No source drawings, converted geometry, individual room records or trained weights are included.

1. The original school DWG contained 418 wall proxies without drawable previews. A separate T3 export made the geometry readable.
2. The default sheet finder returned no views. It deliberately ignored titles printed on stamps, and many exported text entities contained only question marks.
3. A separate review run used four unique floor titles in rectangular title blocks. It extracted each entire frame separately at 0.001 metres per unit.
4. An experimental reader of one TCH_TEXT layout recovered Chinese labels from the original drawing. It matched exported placeholders at the same insertion point within 0.01 drawing unit and checked character count. Only room terms were selected. It did not change the T3 file.
5. CAD2Graph RGP supplied enclosure candidates. The local support check screened boundaries against strokes and door cuts. Comparing the geometry-only and the labelled run gave the same retained IDs. A retained candidate with a single matching label is still subject to review.

| Floor | Wall strokes | Selected room labels | Raw regions | Retained | Retained with one name |
|---|---:|---:|---:|---:|---:|
| 1 | 490 | 17 | 37 | 12 | 12 |
| 2 | 460 | 18 | 41 | 14 | 14 |
| 3 | 482 | 19 | 43 | 15 | 14 |
| 4 | 374 | 12 | 23 | 7 | 7 |
| Total | 1806 | 66 | 144 | 48 | 47 |

18 labelled regions failed boundary screening, one lobby label fell outside any candidate, and one retained candidate was unnamed. Twenty first-floor strokes are on a layer that needs a design-stage check. This is a known regression drawing. The labels are incomplete, no independent room census was used, and these figures cannot measure unseen-project accuracy or certify 3D zones.
