import re, sys
s = open(sys.argv[1], encoding="utf-8").read()
print("Spaces", len(re.findall(r"<Space\b", s)))
for t in ["ExteriorWall", "InteriorWall", "Roof", "Ceiling", "InteriorFloor", "SlabOnGrade", "UndergroundSlab", "RaisedFloor"]:
    n = s.count(f'surfaceType="{t}"')
    if n:
        print(f"  {t}: {n}")
print("Openings (windows)", len(re.findall(r"<Opening\b", s)))
print("Space names:", re.findall(r"<Space\b[^>]*>\s*<Name>([^<]*)</Name>", s)[:20])
