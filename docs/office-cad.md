# Multi-floor office example

The take-off uses the [dwgLAB office drawing](https://www.dwglab.com/projects/business/offices/traditional-office-space/multiple-floor-building-of-offices/). Keep the source DWG local. The profile is specific to this drawing and requires an unscaled ASCII DXF export. The source header says inches. The stair tread, wall thickness and storey intervals are consistent with metres. The profile uses metres and checks expected coordinates.

1. Run LibreDWG dwg2dxf on BUSNSS-Offcs-Trdtnl_AB.dwg to produce AB.dxf.
2. In the DXF environment run `python dxf_import/dwglab_office.py AB.dxf layout.json`.
3. Review the zone polygons and activities. In the modeler environment run `python cad_zones.py layout.json work/office-model`. The modeler needs Shapely and the same packages as massing.py.
4. Use the dsbXML import workflow on a template copy. Match the zone names from zones.json to db_zones and apply the corresponding uses through db_assign_activity. The XML and HBJSON describe geometry. Saved activity values belong to the native DesignBuilder file. Reopen a copy, check the intended zone names against the read-back and compare each template value including lighting, scheduling and setpoints.

Geometry checks cover plan overlaps, exposed perimeter, area by zone, Honeybee validation, roof area and room count. Expected values for this drawing are 11 levels including a partial rooftop, 170 rooms, 186 windows and 44 exterior stair shade surfaces. The first floor above ground and the upper floors use the same simplified thermal partition logic. The western wing stops below the roof level. Daylight wells, assembly of service rooms, activity choices, glazing ratios and the north direction require review against project data before analysis.
## Native read-back on DesignBuilder 2025.1.1

[Floor-level results](office-readback.csv) pair the CAD-derived outlines with areas returned by the native zone API. The converted source came from DWG SHA-256 `1dd2e121b24883c3af2360375e6aa279ab655e5bdadd5d37eec65a6602360a99`. The import API returned False. SaveAs succeeded and a separate copy of the saved model reopened. All 170 zone names matched. The bridge compared 8,487 requested activity and lighting values on the reopened copy using the server's numeric tolerance and found zero mismatches.

| Check | Result |
| --- | --- |
| Geometry outline area | 2,152.02 m² |
| Sum of returned zone areas | 1,748.37 m² |
| Difference relative to outline | −18.76% |
| Zones with no exterior vertical wall | 11 |
| Zones in the functional core and service group | 106 |

The area difference needs an audit of wall boundaries and thicknesses. The functional core includes rooms next to the light well and facade. The lift uses a plant room template as a placeholder. This checkpoint covers geometry and attribute persistence only. It makes no claim about annual performance or code compliance.
