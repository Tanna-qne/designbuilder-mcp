"""Inspect public DXF proxy graphics without changing the original DWG."""
from collections import Counter
import re

WALL = re.compile(r'(?:^|[-_ ])WALLS?(?:$|[-_ ])|墙体|牆體', re.I)
OPENING = re.compile(r'WINDOW|DOOR|门窗|門窗', re.I)


class MissingWallGeometry(ValueError):
    """The geometric fallback would lose the dominant wall objects."""


def inspect(doc):
    counts = Counter()
    for entity in doc.modelspace():
        layer = entity.dxf.layer
        role = 'wall' if WALL.search(layer) else 'opening' if OPENING.search(layer) else None
        if entity.dxftype() != 'ACAD_PROXY_ENTITY':
            if role and entity.dxftype() in ('LINE','LWPOLYLINE','POLYLINE','INSERT','ARC'):
                counts['ordinary_'+role] += 1
            continue
        counts['proxies'] += 1
        if not role:
            continue
        # A non-empty proxy header alone does not establish drawable geometry.
        try:
            drawable = any(e.dxftype() in ('LINE','LWPOLYLINE','POLYLINE','ARC','INSERT')
                           for e in entity.virtual_entities())
        except Exception:
            counts['proxy_errors'] += 1
            drawable = False
        counts[('preview_' if drawable else 'missing_')+role] += 1
    critical = sum(counts[k] for k in ('missing_wall','preview_wall'))
    blocked = critical > 0 and (not counts['ordinary_wall'] or
                                critical > counts['ordinary_wall'])
    return dict(counts=dict(counts),blocked=blocked,
                state='requires_export' if blocked else 'partial_proxy' if critical or
                counts['missing_opening'] or counts['preview_opening'] else 'no_wall_proxy_detected')


def guidance(result):
    c = Counter(result['counts'])
    return (f"牆層有 {c['missing_wall']+c['preview_wall']} 個代理物件，"
            f"其中 {c['missing_wall']} 個沒有可讀線條。"
            "請用支援原物件的 CAD 匯出 T3 或普通圖元副本，保留原圖。"
            "只改單位或降低 DWG 版本無法補回缺失的線條。")
