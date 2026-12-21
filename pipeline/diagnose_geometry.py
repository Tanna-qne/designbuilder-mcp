"""Short free-floating geometry stress test. No weather year, schedules or sizing."""
from pathlib import Path
import argparse
import csv
import math
import hashlib
import json
import re
import subprocess
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from hb_simulate import Model,SimulationParameter,write_ideal_idf

# Illustrative conditions only. No claim of measured site weather or design loads.
FIXTURE="""ScheduleTypeLimits,Fractional,0,1,Continuous;
Site:GroundTemperature:BuildingSurface,18,18,18,18,18,18,18,18,18,18,18,18;
SimulationControl,No,No,No,Yes,No;
Site:Location,Geometry Check,53.38,-1.47,0,75;
SizingPeriod:DesignDay,TestCold,1,21,WinterDesignDay,-3,0,,,Wetbulb,-3,,,,,100400,4,270,No,No,No,ASHRAEClearSky,,,,,0;
SizingPeriod:DesignDay,TestWarm,7,21,SummerDesignDay,30,10,,,Wetbulb,19,,,,,100400,3,225,No,No,No,ASHRAEClearSky,,,,,1;
Output:Variable,*,Zone Mean Air Temperature,Hourly;
Output:Variable,*,Site Outdoor Air Drybulb Temperature,Hourly;
Output:Diagnostics,DisplayExtraWarnings;
OutputControl:Files,Yes;
"""


def split_roofs(data):
    """Only tessellate exposed horizontal roofs on the temporary solver copy."""
    import copy
    from shapely import constrained_delaunay_triangles
    from shapely.geometry import Polygon
    from shapely.geometry.polygon import orient
    from shapely.ops import unary_union
    count=0
    for r in data["rooms"]:
        result=[]
        for face in r["faces"]:
            if face["face_type"]!="RoofCeiling" or face["boundary_condition"]["type"]!="Outdoors":
                result.append(face)
                continue
            vs=face["geometry"]["boundary"]
            poly=Polygon([v[:2] for v in vs])
            if poly.convex_hull.area-poly.area<1e-6:
                result.append(face)
                continue
            if (face.get("apertures") or face.get("doors") or face["geometry"].get("holes")
                    or len({v[2] for v in vs})!=1):
                raise ValueError("Complex exposed roof requires review")
            triangles=list(constrained_delaunay_triangles(poly).geoms)
            if (abs(sum(t.area for t in triangles)-poly.area)>.00001
                    or unary_union(triangles).symmetric_difference(poly).area>.00001):
                raise ValueError("Roof tessellation changed footprint")
            for i,t in enumerate(triangles):
                fragment=copy.deepcopy(face)
                fragment["identifier"]+=f"_T{i}"
                fragment["geometry"]["boundary"]=[[x,y,vs[0][2]] for x,y in list(orient(t).exterior.coords)[:-1]]
                result.append(fragment)
            count+=1
        r["faces"]=result
    return count


def diagnose(src,dest,engine):
    data=json.loads(src.read_text(encoding="utf8"))
    count=split_roofs(data)
    print("Tessellated exterior roofs",count)
    hb=Model.from_dict(data)
    hb.check_all()
    if any(r.properties.energy.hvac is not None for r in hb.rooms):
        raise ValueError("This diagnostic only accepts unconditioned survey geometry")
    dest.mkdir(parents=True)
    path=dest/"in.idf"
    write_ideal_idf(hb,SimulationParameter(),path)
    text=path.read_text(encoding="utf8")
    text=re.sub(r"(?im)^\s*(?:Version|Site:WaterMainsTemperature|SimulationControl|Site:Location|Output:Diagnostics|RunPeriod|SizingPeriod:DesignDay)\s*,[^;]*;","",text)
    version=subprocess.check_output([str(engine.resolve()),"-v"],text=True)
    v=re.search(r"Version (\d+\.\d+)",version).group(1)
    path.write_text(f"Version,{v};\n"+text+"\n"+FIXTURE,encoding="utf8")
    run=subprocess.run([str(engine.resolve()),"-D","-d",str(dest.resolve()),str(path.resolve())],
                       cwd=dest,capture_output=True,encoding="utf8",errors="replace")
    (dest/"console.txt").write_text(run.stdout+run.stderr,encoding="utf8")
    err=(dest/"eplusout.err").read_text(errors="replace")
    print((dest/"eplusout.end").read_text() if (dest/"eplusout.end").is_file() else run.stderr[-240:])
    print("\n".join(l for l in err.splitlines() if "** Warning" in l or "** Severe" in l)[:700])
    end=dest/"eplusout.end"
    if (run.returncode or not end.is_file() or "EnergyPlus Completed Successfully" not in end.read_text()
            or "** Severe" in err or "not fully enclosed" in err or "degenerate surfaces" in err):
        raise RuntimeError("See "+str(dest/"eplusout.err"))
    with (dest/"eplusout.csv").open(encoding="utf-8-sig") as stream:
        reader=csv.DictReader(stream)
        hourly=list(reader)
    columns={c.split(":")[0].upper():c for c in reader.fieldnames if ":Zone Mean Air Temperature" in c}
    if (set(columns)!={r.identifier.upper() for r in hb.rooms} or len(hourly)!=48
            or any(not math.isfinite(float(row[c])) for row in hourly for c in columns.values())):
        raise ValueError("Incomplete hourly temperatures")
    report=dict(engine=version.strip(),source_sha256=hashlib.sha256(src.read_bytes()).hexdigest(),
                zones=len(columns),hours=len(hourly),exposed_roofs_split=count,
                assumptions="Two illustrative days, no annual weather, free floating, ground 18 C, no HVAC sizing",
                warnings=[l.strip() for l in err.splitlines() if "** Warning" in l],severe=0)
    (dest/"diagnostic.json").write_text(json.dumps(report,indent=2),encoding="utf8")


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    for k in ("hbjson","out","engine"):
        p.add_argument(k,type=Path)
    a=p.parse_args()
    diagnose(a.hbjson,a.out,a.engine)