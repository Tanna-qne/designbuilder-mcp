# Offline CAD sheet review

Run from the repository root with the usual CAD intake environment and a working DWG converter for DWG input. Confirm drawing units before selecting a scale. For a millimetre drawing run

```powershell
python pipeline/cad_drop.py drawing.dwg --sheets --scale 0.001 --out work --no-open
```

Add `--graph-root PATH` for a trusted local CAD2Graph checkout to compare candidate rooms using RGP and the existing spatial review. The scale is metres per drawing unit. Omitting the drawing opens a picker. The command creates a new subdirectory with a local HTML index, `sheets.json`, and one simplified DXF per accepted view. An index with zero exports is a valid diagnostic result. The input stays untouched.

## What the result means

- Inspect model-space proxies on recognized wall and opening layers. Count whether each has drawable preview geometry. A preview is not a decoded native wall. If proxy walls dominate the ordinary wall entities, stop automatic extraction. Check for T3 or ordinary geometry exported by software that understands the original objects. Compare the same drawing and revision before claiming recovery. Manually mapped ordinary intake can override this guard.
- Recognize rectangular borders and Chinese view titles, exclude non-floor and specialist views, and use room labels to estimate coverage. Flag conflicts such as repeated floor names. Unnamed rooms, nested blocks and disconnected wings need inspection.
- Use matching room labels to propose translation relative to the first accepted view. Compare quantized wall endpoints. There is no rotation, physical height or true north inference. Unregistered views retain their original placement scaled to metres.
- Inspect each cropped DXF visually against the full drawing. It contains extracted straight segments and room text. Curves, openings and full exterior boundaries can be missing. A named region requires a separate boundary check. Do not stack or simulate these review files automatically.

## Recheck on seven previously examined mainland files

Five files produced 15 simplified views. One school yielded three views with 8, 6 and 6 single-label room candidates. All 20 matched the prior manually selected regions above 0.99 intersection over union using the same reconstruction algorithm. Zero passed the boundary checks. This compares selection consistency only. A different school retained 418 proxy walls without usable previews and needs a new export. A multi-building file had conflicting floor labels. These are regression observations without independent ground truth.

## Local seed material

Call `cad_sheet_seeds.make(doc, report, output_dir, project_group, source_id)` with the same loaded DXF, parsed sheet report, a local Path and opaque project and drawing IDs. Skip blocked inputs. The returned rows describe title-hidden straight-line previews for view classification. Deduplicate across files by `sha256_pixels`. Isolate whole projects before any train or validation split. Review mixed crops separately. A vote is provisional. Keep drawings, crops, labels and local paths out of source control.

## References

[Multi-sheet CAD text extraction](https://qikan.cmes.org/gcsjxb/CN/10.3785/j.issn.1006-754X.2021.00.025) and [go-cad](https://github.com/unitedrhino/go-cad) informed the frame and title checks. See [ezdxf proxy graphics](https://ezdxf.readthedocs.io/en/stable/dxfentities/acad_proxy_entity.html) and [MLightCAD Tianzheng notes](https://mlightcad.com/cad-viewer/docs/zh/development/supporting-tianzheng-dwg-drawings.html) for the distinction between proxy previews and a compatible export.
