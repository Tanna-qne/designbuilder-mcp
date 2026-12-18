"""Inspect exported spaces and adjacency references (not full XSD validation).

Usage: python check_gbxml.py model.xml
"""
from collections import Counter
from xml.etree import ElementTree as ET
import sys

if len(sys.argv) != 2:
    sys.exit("Usage: python check_gbxml.py model.xml")
try:
    root = ET.parse(sys.argv[1]).getroot()
except (OSError, ET.ParseError) as exc:
    sys.exit(f"Cannot read gbXML {sys.argv[1]}: {exc}")
spaces = root.findall(".//{*}Space")
ids = {s.get("id") for s in spaces}
if not spaces or None in ids or len(ids) != len(spaces):
    sys.exit("Missing or duplicate space IDs")
counts = Counter()
for surface in root.findall(".//{*}Surface"):
    kind = surface.get("surfaceType")
    counts[kind] += 1
    refs = [s.get("spaceIdRef") for s in surface.findall("{*}AdjacentSpaceId")]
    if not set(refs) <= ids or (kind == "InteriorWall" and len(set(refs)) != 2):
        sys.exit(f"Invalid adjacency for {surface.get('id')}: {refs}")
if not counts:
    sys.exit("No surfaces")
print("Spaces", len(spaces))
for name, count in counts.items():
    print(f"  {name}: {count}")
print("Openings", len(root.findall(".//{*}Opening")))
print("Space names:", [s.findtext("{*}Name") for s in spaces[:20]])
