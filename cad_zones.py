"""Build validated Honeybee geometry from explicitly zoned, stacked CAD footprints."""
import json
import sys
from pathlib import Path

from dragonfly.building import Building
from dragonfly.model import Model
from dragonfly.windowparameter import SimpleWindowRatio
from ladybug_geometry.geometry3d import Face3D, Point3D
from dragonfly.room2d import Room2D
from dragonfly.story import Story
from honeybee.shade import Shade
from shapely.geometry import Polygon
from shapely.ops import unary_union


def build(plan, output):
    output.mkdir(parents=True, exist_ok=True)
    name = plan["name"]
    draft = plan.get("unfenestrated_draft") is True
    tolerance = .001 if draft else .01
    stories, by_name, footprints = [], {}, []
    for floor in plan["floors"]:
        label, level, h = floor["label"], floor["level"], floor["height"]
        polys, rooms = [], []
        for z in floor["rooms"]:
            key = z["name"]
            poly = Polygon(z["polygon"])
            if key in by_name or not poly.is_valid or poly.area < (.1 if draft else 1):
                raise ValueError(key)
            polys.append(poly)
            face = Face3D([Point3D(x,y,level) for x,y in z["polygon"]])
            room = Room2D(key.replace(" ", "_"), face, h, tolerance=tolerance)
            room.display_name = key
            rooms.append(room)
            by_name[key] = dict(z, block=label, area=round(poly.area,4))
        shape = unary_union(polys)
        if (not draft and shape.geom_type != "Polygon") or abs(shape.area-sum(p.area for p in polys))>1e-5:
            raise ValueError(f"Unconnected or overlapping rooms: {label}")
        footprints.append(shape)
        story = Story(label, rooms, h, level)
        story.display_name = label
        story.solve_room_2d_adjacency(tolerance, intersect=True)
        stories.append(story)
    stories[0].set_ground_contact(True)
    for lower, upper in zip(stories, stories[1:]):
        upper.set_ground_contact(False)
        lower.set_top_exposed_by_story_above(upper)
    stories[-1].set_top_exposed(True)
    for story, outline in zip(stories, footprints):
        exposed = 0
        for room in story.room_2ds:
            z = by_name[room.display_name]
            wp = list(room.window_parameters)
            for i,(seg,bc) in enumerate(zip(room.floor_segments,room.boundary_conditions)):
                if bc.__class__.__name__ != 'Outdoors':
                    continue
                exposed += seg.length
                if draft:
                    continue
                if seg.length < 1.65 or z["use"] in ("機房","廁所","儲藏"):
                    continue
                ratio = {"辦公":.34,"會議":.38,"大廳":.45,"接待":.45,
                         "走廊":.18,"樓梯":.16}[z["use"]]
                wp[i] = SimpleWindowRatio(ratio)
            room.window_parameters = wp
        if abs(outline.length-exposed) > .01:
            raise ValueError(f"Unmatched party walls in {story.identifier} {outline.length} vs {exposed}")
    b = Building(name, stories)
    hb = Model(name,[b],units="Meters",tolerance=tolerance,angle_tolerance=1).to_honeybee(
        "Building",use_multiplier=False,solve_ceiling_adjacencies=True,tolerance=tolerance)[0]
    for r in hb.rooms:
        z = by_name[r.display_name]
        r.story = z["block"]
        if abs(z["area"]-r.floor_area)>.01:
            raise ValueError(r.display_name)
        z['windows'] = len(r.apertures)
    for i,pts in enumerate(plan.get('shades',[])):
        face = Face3D([Point3D(*p) for p in pts])
        hb.add_shade(Shade(f"Escape_{i+1}",face,is_detached=True))
    errors = hb.check_all(raise_exception=False)
    if errors:
        raise ValueError(errors[:2200])
    roof_area = sum(f.area for f in hb.faces if f.type.name=="RoofCeiling"
                    and f.boundary_condition.name=="Outdoors")
    sky_area = unary_union(footprints).area
    print(len(stories),len(hb.rooms),hb.floor_area,len(hb.apertures),len(hb.shades),roof_area,sky_area)
    if len(hb.rooms)!=len(by_name) or abs(roof_area-sky_area)>.05:
        raise ValueError("Check room count or exposed roofs")
    if not plan.get("geometry_only"):
        from massing import model_to_dsbxml_file
        model_to_dsbxml_file(hb,str(output/(name+".xml")))
    (output/"geometry.json").write_text(json.dumps(hb.to_dict()),encoding="utf-8")
    (output/"zones.json").write_text(json.dumps(list(by_name.values()),ensure_ascii=False,indent=1),encoding="utf-8")


if __name__=="__main__":
    build(json.loads(Path(sys.argv[1]).read_text(encoding="utf8")),Path(sys.argv[2]))
