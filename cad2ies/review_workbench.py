"""Offline 2D click-to-fill review workbench for cad2ies (#22 Milestone 1).

Opens a 100% local (127.0.0.1) interactive 2D SVG plan in the browser:
  - Lists uncovered / multi-box / multi-label room names from *_review_labels.csv
  - Click any review item to pan & zoom directly to its red marker
  - Click inside a missed corridor / room to auto-seal doorways, subtract existing
    rooms & voids, and preview the candidate polygon, area, and temporary seals
  - Draw a quick closing edge if an opening is too wide, then retry
  - Confirm to save a NEW non-destructive _edit_rooms.dxf copy and re-run cad2ies
    (.gem, _rooms.csv, _params.csv/.xlsx, _3d.html, _review_labels.csv)
  - Full Undo support restores previous rooms, review list, and exported files

Uses only Python stdlib + existing cad2ies dependencies (ezdxf, shapely). Zero network access.

Usage:
  python review_workbench.py path/to/3F_edit_rooms.dxf [--height 3.6] [--out out_dir]
"""
from __future__ import annotations

import argparse
import copy
import csv
import http.server
import json
import math
import shutil
import socketserver
import threading
import time
import urllib.parse
import webbrowser
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import ezdxf
from shapely import set_precision
from shapely.geometry import LineString, MultiPolygon, Point, Polygon
from shapely.ops import unary_union

import cad2ies


@dataclass
class WorkbenchRoom:
    name: str
    polygon: Polygon
    room_id: str = ""
    auto_sig: str = ""
    auto_id: str = ""
    status: str = "auto"  # "auto" | "added" | "modified"
    labels: List[str] = field(default_factory=list)


def _coords_2d(ring) -> List[List[float]]:
    return [[round(float(x), 4), round(float(y), 4)] for x, y in list(ring.coords)[:-1]]


class WorkbenchSession:
    """Stateful, non-destructive single-floor click-to-fill review session (testable headlessly)."""

    def __init__(
        self,
        edit_dxf: Path | str,
        out_dir: Optional[Path | str] = None,
        height_m: Optional[float] = None,
        floor_label: str = "",
    ) -> None:
        self.src_dxf = Path(edit_dxf).resolve()
        if not self.src_dxf.exists():
            raise FileNotFoundError(f"Edit DXF not found: {self.src_dxf}")
        self.out_dir = Path(out_dir).resolve() if out_dir else self.src_dxf.parent / f"{self.src_dxf.stem}_workbench"
        self.out_dir.mkdir(parents=True, exist_ok=True)

        doc = ezdxf.readfile(self.src_dxf)
        msp = doc.modelspace()
        meta = doc.ezdxf_metadata()
        self.height_m = float(height_m) if height_m is not None else float(meta.get("CAD2IES_HEIGHT_M") or 3.6)
        self.snap_wall_mm = float(meta.get("CAD2IES_SNAP_WALL_MM") or 0.0)
        self.origin_str = str(meta.get("CAD2IES_ORIGIN_M") or "0.000000,0.000000")
        self.floor_label = floor_label or self._guess_floor_label(self.src_dxf.stem)

        # Keep an immutable clean underlay snapshot in out_dir so we NEVER touch self.src_dxf
        self.base_copy_dxf = self.out_dir / f"_source_readonly_{self.src_dxf.name}"
        if not self.base_copy_dxf.exists():
            shutil.copy2(self.src_dxf, self.base_copy_dxf)

        # Parse geometry in meter coordinates from the edit DXF
        self.walls: List[LineString] = []
        self.openings: List[LineString] = []
        self.opening_symbols: List[Tuple[str, float, float, float, float]] = []
        self.voids: List[Polygon] = []
        self.labels: List[Tuple[str, Point]] = []
        self.rooms: List[WorkbenchRoom] = []

        raw_room_polys: List[Tuple[Polygon, str, str, str]] = []
        for e in msp:
            layer = e.dxf.layer
            u_layer = layer.upper()
            if u_layer == "IES_REVIEW":
                continue
            if u_layer == "01_WALLS":
                self.walls.extend(cad2ies._entity_to_lines(e))
            elif u_layer == "02_OPENINGS":
                if e.dxftype() == "LINE" and e.has_xdata("CAD2IES"):
                    kind = next((v for c, v in e.get_xdata("CAD2IES") if c == 1000), "")
                    if kind in ("WIN", "DOOR"):
                        a, b = e.dxf.start, e.dxf.end
                        self.opening_symbols.append((kind, (a.x + b.x) / 2, (a.y + b.y) / 2, b.x - a.x, b.y - a.y))
                        continue
                self.openings.extend(cad2ies._entity_to_lines(e))
            elif u_layer == "03_ROOM_NAMES" and e.dxftype() in ("TEXT", "MTEXT"):
                raw = e.dxf.text if e.dxftype() == "TEXT" else e.plain_text()
                s = cad2ies._clean_text(raw)
                if cad2ies._is_room_label(s):
                    ins = e.dxf.insert
                    self.labels.append((s, Point(ins.x, ins.y)))
            elif u_layer == "IES_VOID":
                p = cad2ies._entity_to_closed_poly(e)
                if p is not None and p.area > 0.01:
                    self.voids.append(p)
            elif u_layer == "IES_ROOMS":
                p = cad2ies._entity_to_closed_poly(e)
                if p is not None and p.area >= 0.5:
                    auto_sig = auto_id = fallback_name = ""
                    if e.has_xdata("CAD2IES"):
                        for code, val in e.get_xdata("CAD2IES"):
                            if code == 1000 and val.startswith("AUTO:"):
                                auto_sig = val[5:]
                            elif code == 1000 and val.startswith("ID:"):
                                auto_id = val[3:]
                            elif code == 1000 and val.startswith("Room_"):
                                fallback_name = val
                    raw_room_polys.append((p, auto_sig, auto_id, fallback_name))

        # Apply interior voids to parent room polygons
        for hole in self.voids:
            parents = [
                i for i, (p, _, _, _) in enumerate(raw_room_polys)
                if p.area > hole.area and p.contains(hole) and p.boundary.disjoint(hole)
            ]
            if parents:
                i = min(parents, key=lambda j: raw_room_polys[j][0].area)
                p, sig, aid, fb = raw_room_polys[i]
                raw_room_polys[i] = (p.difference(hole), sig, aid, fb)

        raw_room_polys.sort(key=lambda t: (-t[0].centroid.y, t[0].centroid.x))
        for idx, (poly, sig, aid, fb) in enumerate(raw_room_polys, start=1):
            nm, hits = cad2ies._pick_room_name(poly, self.labels, 0.15, fb or f"Room_{idx}")
            self.rooms.append(
                WorkbenchRoom(
                    name=nm,
                    polygon=poly,
                    room_id=aid or f"RM{idx:06d}",
                    auto_sig=sig,
                    auto_id=aid,
                    status="auto" if sig else "modified",
                    labels=hits,
                )
            )

        self.extra_bridges: List[LineString] = []
        self.history: List[Dict[str, Any]] = []
        self.version = 0
        self.last_saved_dxf: Optional[Path] = None
        self.last_export: Dict[str, Any] = {}

        # Geometry cache for sub-second click proposals
        self._base_wall_mass = self._build_base_wall_mass()
        self._mass_cache_key: Optional[Tuple[int, int]] = None
        self._cached_mass: Optional[Any] = None
        self._closed_cache: Dict[int, Any] = {}
        self.review_items: List[dict] = self._compute_review_items()

    @staticmethod
    def _guess_floor_label(stem: str) -> str:
        import re
        m = re.search(r"(\d+F|F\d+|B\d+)", stem, re.I)
        return m.group(1).upper() if m else "F1"

    def _build_base_wall_mass(self):
        parts = [g.buffer(0.025, cap_style=2, join_style=2, quad_segs=1) for g in (self.walls + self.openings) if not g.is_empty]
        return unary_union(parts) if parts else Polygon()

    def _get_barrier_mass(self, extra_bridges: Sequence[LineString]):
        key = (len(self.rooms), len(extra_bridges))
        if self._mass_cache_key == key and self._cached_mass is not None:
            return self._cached_mass
        parts = []
        if not self._base_wall_mass.is_empty:
            parts.append(self._base_wall_mass)
        for b in extra_bridges:
            if not b.is_empty:
                parts.append(b.buffer(0.03, cap_style=2, join_style=2, quad_segs=1))
        for r in self.rooms:
            if not r.polygon.is_empty:
                parts.append(r.polygon.buffer(0.005, join_style=2, quad_segs=1))
        self._cached_mass = unary_union(parts) if parts else Polygon()
        self._mass_cache_key = key
        self._closed_cache.clear()
        return self._cached_mass

    def _invalidate_cache(self) -> None:
        self._mass_cache_key = None
        self._cached_mass = None
        self._closed_cache.clear()

    def _compute_review_items(self) -> List[dict]:
        rps = [
            cad2ies.RoomPoly(
                floor=self.floor_label,
                floor_idx=1,
                z_m=0.0,
                name=r.name,
                labels=list(r.labels),
                polygon_m=r.polygon,
                raw_area_m2=r.polygon.area,
                height_m=self.height_m,
            )
            for r in self.rooms
        ]
        return cad2ies._audit_room_labels(rps, {1: list(self.labels)})

    def _snapshot(self) -> Dict[str, Any]:
        return {
            "rooms": copy.deepcopy(self.rooms),
            "labels": [(t, Point(p.x, p.y)) for t, p in self.labels],
            "extra_bridges": [LineString(list(b.coords)) for b in self.extra_bridges],
            "version": self.version,
        }

    def add_bridge(self, x1: float, y1: float, x2: float, y2: float) -> Dict[str, Any]:
        if math.hypot(x2 - x1, y2 - y1) < 0.05:
            return {"status": "TOO_SHORT", "message": "封口边太短（至少 0.05 m）"}
        self.extra_bridges.append(LineString([(x1, y1), (x2, y2)]))
        self._invalidate_cache()
        return {"status": "OK", "bridge_count": len(self.extra_bridges)}

    def clear_bridges(self) -> Dict[str, Any]:
        self.extra_bridges.clear()
        self._invalidate_cache()
        return {"status": "OK", "bridge_count": 0}

    def propose_room(
        self,
        x_m: float,
        y_m: float,
        close_mm: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Generate a non-destructive candidate room polygon around clicked point (x_m, y_m)."""
        pt = Point(float(x_m), float(y_m))
        existing_polys = [r.polygon for r in self.rooms if isinstance(r.polygon, Polygon) and not r.polygon.is_empty]
        existing_u = unary_union(existing_polys) if existing_polys else Polygon()
        voids_u = unary_union(self.voids) if self.voids else Polygon()

        if not existing_u.is_empty and existing_u.covers(pt):
            hit_room = next((r.name for r in self.rooms if r.polygon.covers(pt)), "")
            return {
                "status": "INSIDE_EXISTING",
                "message": f"点击位置已在已有房间「{hit_room}」内部，请点在红圈附近的空白区域。",
            }

        mass = self._get_barrier_mass(self.extra_bridges)
        if mass.is_empty:
            return {"status": "NO_CANDIDATE", "message": "底图缺少可用墙线，无法自动生成候选框。"}

        radii_mm = [int(close_mm)] if (close_mm is not None and int(close_mm) > 0) else [60, 150, 300, 500, 750, 1000, 1200, 1500]
        bx0, by0, bx1, by1 = mass.bounds
        env_area = max((bx1 - bx0) * (by1 - by0), 1.0)

        for r_mm in radii_mm:
            r_m = r_mm / 1000.0
            if r_mm in self._closed_cache:
                closed = self._closed_cache[r_mm]
            else:
                closed = mass.buffer(r_m, join_style=2, quad_segs=1).buffer(-r_m, join_style=2, quad_segs=1)
                self._closed_cache[r_mm] = closed

            geoms = list(closed.geoms) if isinstance(closed, MultiPolygon) else [closed]
            hit: Optional[Polygon] = None
            for g in geoms:
                if not isinstance(g, Polygon):
                    continue
                for ring in g.interiors:
                    rp = Polygon(ring)
                    if rp.covers(pt):
                        cand = rp.difference(closed)
                        cands = list(cand.geoms) if hasattr(cand, "geoms") else [cand]
                        sub = next((c for c in cands if isinstance(c, Polygon) and c.covers(pt)), None)
                        if sub is not None:
                            hit = sub
                            break
                if hit is not None:
                    break
            if hit is None or hit.area >= env_area * 0.75:
                continue

            # Subtract existing rooms and interior voids cleanly
            clean = hit
            if not existing_u.is_empty:
                clean = clean.difference(existing_u)
            if not voids_u.is_empty:
                clean = clean.difference(voids_u)
            cands = list(clean.geoms) if hasattr(clean, "geoms") else [clean]
            best = next((c for c in cands if isinstance(c, Polygon) and c.covers(pt)), None)
            if best is None or best.area < 0.8:
                continue

            best = set_precision(best.simplify(0.008, preserve_topology=True), 0.005)
            best = cad2ies._to_largest_poly(best)
            if best is None or not best.is_valid or best.area < 0.8 or not best.covers(pt):
                continue

            # Check for any overlap conflict against existing confirmed rooms
            overlaps = []
            for r in self.rooms:
                ov = best.intersection(r.polygon).area
                if ov > 0.01:
                    overlaps.append({"room": r.name, "overlap_m2": round(ov, 3)})

            # Extract temporary doorway sealing patches touching this candidate boundary
            seal_geom = closed.difference(mass)
            seal_parts = list(seal_geom.geoms) if hasattr(seal_geom, "geoms") else [seal_geom]
            temp_seals = [
                _coords_2d(sp.exterior)
                for sp in seal_parts
                if isinstance(sp, Polygon) and sp.area > 0.02 and sp.distance(best.boundary) < 0.08
            ]

            covered_labels = [t for t, lpt in self.labels if best.covers(lpt) or best.distance(lpt) <= 0.08]
            uniq_labels = list(dict.fromkeys(covered_labels))
            suggested_name = uniq_labels[0] if uniq_labels else f"Room_{len(self.rooms) + 1}"
            warnings = []
            if len(uniq_labels) > 1:
                warnings.append(f"候选框内包含多个不同房名（{' / '.join(uniq_labels)}），可补一条封口边切开后再试。")
            if overlaps:
                warnings.append("候选框与已有房间存在轻微重叠，确认前请检查。")

            return {
                "status": "OK",
                "close_mm_used": r_mm,
                "area_m2": round(best.area, 2),
                "polygon": _coords_2d(best.exterior),
                "holes": [_coords_2d(ring) for ring in best.interiors],
                "temp_seals": temp_seals,
                "temp_seal_count": len(temp_seals),
                "suggested_name": suggested_name,
                "covered_labels": uniq_labels,
                "overlaps": overlaps,
                "warnings": warnings,
            }

        return {
            "status": "NO_CANDIDATE",
            "message": "此处门洞开口过宽或边界未闭合，未能自动生成可靠候选框。请点左侧「补封口边」在开口处画一条线后再点击此处。",
        }

    def _save_and_export(self, run_export: bool = True) -> Dict[str, Any]:
        """Write a new non-destructive _edit_rooms.dxf copy and run cad2ies to regenerate GEM/CSV/Excel/3D."""
        self.version += 1
        base_stem = self.src_dxf.stem.removesuffix("_edit_rooms")
        rev_tag = f"v{self.version:02d}"
        dxf_path = self.out_dir / f"{base_stem}_{rev_tag}_edit_rooms.dxf"

        # Rebuild DXF from our immutable base copy so source DXF is never touched
        doc = ezdxf.readfile(self.base_copy_dxf)
        msp = doc.modelspace()
        # Remove old room frames, voids, review markers, and room texts; rewrite from current session state
        to_delete = [
            e for e in list(msp)
            if e.dxf.layer.upper() in ("IES_ROOMS", "IES_VOID", "IES_REVIEW", "03_ROOM_NAMES")
        ]
        for e in to_delete:
            msp.delete_entity(e)

        doc.ezdxf_metadata()["CAD2IES_HEIGHT_M"] = str(self.height_m)
        doc.ezdxf_metadata()["CAD2IES_SNAP_WALL_MM"] = f"{self.snap_wall_mm:g}"
        doc.ezdxf_metadata()["CAD2IES_ORIGIN_M"] = self.origin_str
        if "CAD2IES" not in doc.appids:
            doc.appids.add("CAD2IES")
        if "IES_ROOMS" not in doc.layers:
            doc.layers.add("IES_ROOMS", color=3, lineweight=50)
        if "03_ROOM_NAMES" not in doc.layers:
            doc.layers.add("03_ROOM_NAMES", color=2)

        for text, pt in self.labels:
            t = msp.add_text(text, height=0.25, dxfattribs={"layer": "03_ROOM_NAMES"})
            t.set_placement((pt.x, pt.y))

        for r in self.rooms:
            poly = r.polygon
            frame = msp.add_lwpolyline(list(poly.exterior.coords)[:-1], close=True, dxfattribs={"layer": "IES_ROOMS"})
            xdata = []
            if r.auto_sig and r.status == "auto":
                xdata.append((1000, f"AUTO:{r.auto_sig}"))
            if r.auto_id and r.status == "auto":
                xdata.append((1000, f"ID:{r.auto_id}"))
            if not r.labels and r.name:
                xdata.append((1000, r.name))
            if xdata:
                frame.set_xdata("CAD2IES", xdata)
            for ring in poly.interiors:
                if "IES_VOID" not in doc.layers:
                    doc.layers.add("IES_VOID", color=6)
                msp.add_lwpolyline(list(ring.coords)[:-1], close=True, dxfattribs={"layer": "IES_VOID"})

        # Recompute review items and write toggleable IES_REVIEW layer
        self.review_items = self._compute_review_items()
        if self.review_items:
            if "IES_REVIEW" not in doc.layers:
                doc.layers.add("IES_REVIEW", color=1, lineweight=35)
            tag_map = {"UNCOVERED": "漏框", "MULTI_BOX": "多框", "MULTI_LABEL": "一框多名"}
            for item in self.review_items:
                rx, ry = float(item["x_m"]), float(item["y_m"])
                msp.add_circle((rx, ry), 0.55, dxfattribs={"layer": "IES_REVIEW"})
                msp.add_line((rx - 0.75, ry), (rx + 0.75, ry), dxfattribs={"layer": "IES_REVIEW"})
                msp.add_line((rx, ry - 0.75), (rx, ry + 0.75), dxfattribs={"layer": "IES_REVIEW"})
                lbl = msp.add_text(f"[{tag_map.get(item['status'], '复核')}] {item['label']}", height=0.28, dxfattribs={"layer": "IES_REVIEW"})
                lbl.set_placement((rx + 0.65, ry + 0.2))

        doc.saveas(dxf_path)
        self.last_saved_dxf = dxf_path

        export_info: Dict[str, Any] = {"edit_dxf": str(dxf_path), "version": rev_tag, "exported": False}
        if run_export:
            exp_dir = self.out_dir / f"export_{rev_tag}"
            rc = cad2ies.main([str(dxf_path), "--mode", "rooms", "--out", str(exp_dir)])
            mf_path = exp_dir / "run_manifest.json"
            mf = json.loads(mf_path.read_text(encoding="utf-8")) if mf_path.exists() else {}
            # Re-read actual exported review_labels.csv if present so UI matches real export 1-to-1
            rev_csv = exp_dir / mf["review_labels_csv"] if mf.get("review_labels_csv") else None
            if rev_csv and rev_csv.exists():
                with rev_csv.open(encoding="utf-8-sig", newline="") as f:
                    self.review_items = [
                        {
                            "floor": row["floor"],
                            "status": row["status"],
                            "label": row["label"],
                            "x_m": float(row["x_m"]),
                            "y_m": float(row["y_m"]),
                            "matched_rooms": row.get("matched_rooms", ""),
                            "nearest_room": row.get("nearest_room", ""),
                            "distance_m": row.get("distance_m", ""),
                            "note": row.get("note", ""),
                        }
                        for row in csv.DictReader(f)
                    ]
            elif mf.get("status") == "OK" and mf.get("review_labels_count") == 0:
                self.review_items = []
            export_info.update({
                "exported": rc == 0,
                "exit_code": rc,
                "export_dir": str(exp_dir),
                "status": mf.get("status", "UNKNOWN"),
                "published_files": mf.get("published_files", []),
                "review_labels_count": mf.get("review_labels_count", len(self.review_items)),
            })
        self.last_export = export_info
        return export_info

    def confirm_candidate(
        self,
        polygon_coords: Sequence[Sequence[float]],
        holes: Sequence[Sequence[Sequence[float]]] = (),
        name: str = "",
        run_export: bool = True,
    ) -> Dict[str, Any]:
        """Confirm a candidate room: validate no overlap, push Undo snapshot, save DXF copy & re-export."""
        try:
            poly = Polygon([(float(x), float(y)) for x, y in polygon_coords], [[(float(x), float(y)) for x, y in h] for h in holes])
            if not poly.is_valid:
                poly = poly.buffer(0)
            poly = cad2ies._to_largest_poly(poly)
        except Exception as ex:
            return {"status": "INVALID_POLYGON", "message": f"无效轮廓: {ex}"}
        if poly is None or poly.area < 0.5:
            return {"status": "INVALID_POLYGON", "message": "候选面积过小或几何无效。"}

        for r in self.rooms:
            ov = poly.intersection(r.polygon).area
            if ov > 0.01:
                return {
                    "status": "OVERLAP_CONFLICT",
                    "message": f"与已有房间「{r.name}」重叠 {ov:.2f} m²，拒绝写入。",
                }

        self.history.append(self._snapshot())
        final_name = (name or "").strip() or f"Room_{len(self.rooms) + 1}"
        # Ensure room label exists inside polygon so cad2ies Mode A picks up the chosen name on re-export
        inside_labels = [t for t, lpt in self.labels if poly.covers(lpt) or poly.distance(lpt) <= 0.08]
        if final_name not in inside_labels:
            rp = poly.representative_point()
            self.labels.append((final_name, rp))
            inside_labels.append(final_name)

        self.rooms.append(
            WorkbenchRoom(
                name=final_name,
                polygon=poly,
                room_id="",
                auto_sig="",
                auto_id="",
                status="added",
                labels=list(dict.fromkeys(inside_labels)),
            )
        )
        self._invalidate_cache()
        export_info = self._save_and_export(run_export=run_export)
        return {"status": "OK", "room_name": final_name, "area_m2": round(poly.area, 2), "export": export_info}

    def delete_room(self, index: int, run_export: bool = True) -> Dict[str, Any]:
        if not (0 <= index < len(self.rooms)):
            return {"status": "OUT_OF_RANGE", "message": "房间索引无效。"}
        self.history.append(self._snapshot())
        removed = self.rooms.pop(index)
        self._invalidate_cache()
        export_info = self._save_and_export(run_export=run_export)
        return {"status": "OK", "removed": removed.name, "export": export_info}

    def undo(self, run_export: bool = True) -> Dict[str, Any]:
        if not self.history:
            return {"status": "EMPTY", "message": "没有可撤销的操作。"}
        snap = self.history.pop()
        self.rooms = snap["rooms"]
        self.labels = snap["labels"]
        self.extra_bridges = snap["extra_bridges"]
        self._invalidate_cache()
        export_info = self._save_and_export(run_export=run_export)
        return {"status": "OK", "restored_rooms": len(self.rooms), "export": export_info}

    def get_state(self) -> Dict[str, Any]:
        all_pts: List[Tuple[float, float]] = []
        for ls in self.walls:
            all_pts.extend(ls.coords)
        for r in self.rooms:
            all_pts.extend(r.polygon.exterior.coords)
        if all_pts:
            xs, ys = zip(*all_pts)
            bounds = [round(min(xs), 2), round(min(ys), 2), round(max(xs), 2), round(max(ys), 2)]
        else:
            bounds = [0.0, 0.0, 20.0, 20.0]

        return {
            "source_name": self.src_dxf.name,
            "floor": self.floor_label,
            "height_m": self.height_m,
            "bounds": bounds,
            "version": self.version,
            "can_undo": len(self.history) > 0,
            "history_depth": len(self.history),
            "walls": [_coords_2d(ls) + [[round(ls.coords[-1][0], 4), round(ls.coords[-1][1], 4)]] for ls in self.walls if len(ls.coords) >= 2],
            "openings": [_coords_2d(ls) + [[round(ls.coords[-1][0], 4), round(ls.coords[-1][1], 4)]] for ls in self.openings if len(ls.coords) >= 2],
            "voids": [_coords_2d(v.exterior) for v in self.voids],
            "labels": [{"text": t, "x": round(p.x, 3), "y": round(p.y, 3)} for t, p in self.labels],
            "extra_bridges": [[[round(b.coords[0][0], 3), round(b.coords[0][1], 3)], [round(b.coords[-1][0], 3), round(b.coords[-1][1], 3)]] for b in self.extra_bridges],
            "rooms": [
                {
                    "index": i,
                    "room_id": r.room_id,
                    "name": r.name,
                    "area_m2": round(r.polygon.area, 2),
                    "status": r.status,
                    "cx": round(r.polygon.representative_point().x, 3),
                    "cy": round(r.polygon.representative_point().y, 3),
                    "coords": _coords_2d(r.polygon.exterior),
                    "holes": [_coords_2d(ring) for ring in r.polygon.interiors],
                }
                for i, r in enumerate(self.rooms)
            ],
            "review_items": self.review_items,
            "total_area_m2": round(sum(r.polygon.area for r in self.rooms), 1),
            "last_export": self.last_export,
        }


HTML_PAGE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>cad2ies 离线复核补框工作台</title>
<style>
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body { font-family: "Microsoft YaHei", system-ui, sans-serif; background: #141923; color: #e6edf5; display: flex; height: 100vh; overflow: hidden; }
  #sidebar { width: 340px; background: #1c2432; border-right: 1px solid #2b3648; display: flex; flex-direction: column; }
  #header { padding: 12px 14px; border-bottom: 1px solid #2b3648; }
  #header h1 { font-size: 15px; font-weight: 600; margin-bottom: 4px; }
  #stats { font-size: 12px; color: #9fb0c8; line-height: 1.5; }
  .panel { padding: 10px 14px; border-bottom: 1px solid #2b3648; font-size: 12px; }
  .panel-title { font-weight: 600; color: #cbd6e6; margin-bottom: 6px; display: flex; justify-content: space-between; align-items: center; }
  .btn-row { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 6px; }
  button { background: #293548; color: #e6edf5; border: 1px solid #3c4d66; border-radius: 4px; padding: 5px 9px; font-size: 12px; cursor: pointer; }
  button:hover { background: #364761; }
  button.active { background: #2b7de9; border-color: #4d97f5; color: #fff; }
  button.primary { background: #1f8a52; border-color: #2fb36d; color: #fff; font-weight: 600; }
  button.primary:hover { background: #25a362; }
  button.danger { background: #8c2d2d; border-color: #b84242; color: #fff; }
  button:disabled { opacity: 0.45; cursor: not-allowed; }
  select, input[type=text] { background: #141923; color: #e6edf5; border: 1px solid #3c4d66; border-radius: 4px; padding: 5px 8px; font-size: 12px; width: 100%; }
  #candidate-box { display: none; background: #16263a; border: 1px solid #3b82f6; border-radius: 6px; padding: 10px; margin-top: 6px; }
  #candidate-box .warn { color: #fbbf24; margin-top: 4px; line-height: 1.4; }
  .scroll-list { flex: 1; overflow-y: auto; padding: 6px 10px; }
  .list-item { padding: 6px 8px; border-radius: 4px; cursor: pointer; font-size: 12px; display: flex; justify-content: space-between; align-items: center; gap: 6px; margin-bottom: 3px; }
  .list-item:hover { background: #263144; }
  .badge { font-size: 10px; padding: 1px 6px; border-radius: 3px; white-space: nowrap; }
  .badge.red { background: #6b2424; color: #ffb3b3; }
  .badge.green { background: #224a35; color: #9be8a8; }
  .badge.cyan { background: #17495e; color: #8ae4ff; }
  #canvas-wrap { flex: 1; position: relative; background: #0f141d; }
  svg { width: 100%; height: 100%; display: block; cursor: crosshair; user-select: none; }
  #hud { position: absolute; left: 14px; top: 14px; background: rgba(20,25,35,0.9); border: 1px solid #2b3648; border-radius: 6px; padding: 8px 12px; font-size: 12px; max-width: 440px; line-height: 1.5; pointer-events: none; }
  #legend { position: absolute; right: 14px; bottom: 14px; background: rgba(20,25,35,0.88); border: 1px solid #2b3648; border-radius: 6px; padding: 7px 10px; font-size: 11px; display: flex; gap: 10px; flex-wrap: wrap; }
  .lg { display: inline-flex; align-items: center; gap: 4px; }
  .sw { width: 10px; height: 10px; border-radius: 2px; display: inline-block; }
  .tab-row { display: flex; border-bottom: 1px solid #2b3648; }
  .tab { flex: 1; text-align: center; padding: 7px; font-size: 12px; cursor: pointer; background: #19202d; color: #9fb0c8; border: none; border-radius: 0; }
  .tab.active { background: #263349; color: #fff; font-weight: 600; border-bottom: 2px solid #4d97f5; }
</style>
</head>
<body>
<div id="sidebar">
  <div id="header">
    <h1>cad2ies 离线复核补框工作台</h1>
    <div id="stats">正在加载底图...</div>
  </div>
  <div class="panel">
    <div class="panel-title">操作模式</div>
    <div class="btn-row">
      <button id="btn-pick" class="active" onclick="setTool('pick')">点选补框</button>
      <button id="btn-bridge" onclick="setTool('bridge')">补封口边 (2点)</button>
      <button onclick="resetView()">重置视图</button>
    </div>
    <div class="btn-row">
      <button id="btn-undo" onclick="doUndo()" disabled>撤销上一步</button>
      <button id="btn-clear-b" onclick="clearBridges()">清封口边</button>
    </div>
    <div style="margin-top:6px;">
      <label style="font-size:11px;color:#9fb0c8;">门洞封口半径：</label>
      <select id="sel-close" style="margin-top:3px;">
        <option value="0">自动渐进尝试（推荐）</option>
        <option value="300">紧贴墙线 (300 mm)</option>
        <option value="600">普通门洞 (600 mm)</option>
        <option value="1000">宽门洞 / 走廊 (1000 mm)</option>
        <option value="1400">大开口 (1400 mm)</option>
      </select>
    </div>
    <div id="candidate-box">
      <div style="font-weight:600;color:#93c5fd;margin-bottom:5px;">候选房框预览</div>
      <div id="cand-info" style="font-size:12px;line-height:1.5;margin-bottom:6px;"></div>
      <input type="text" id="cand-name" placeholder="输入房间名称" style="margin-bottom:6px;">
      <div class="btn-row" style="margin-bottom:0;">
        <button class="primary" onclick="confirmCandidate()">确认补框并重导</button>
        <button onclick="cancelCandidate()">取消</button>
      </div>
    </div>
  </div>
  <div class="tab-row">
    <button id="tab-rev" class="tab active" onclick="showTab('rev')">待复核 (<span id="cnt-rev">0</span>)</button>
    <button id="tab-rm" class="tab" onclick="showTab('rm')">已有房间 (<span id="cnt-rm">0</span>)</button>
  </div>
  <div id="list-rev" class="scroll-list"></div>
  <div id="list-rm" class="scroll-list" style="display:none;"></div>
</div>

<div id="canvas-wrap">
  <svg id="svg" xmlns="http://www.w3.org/2000/svg"></svg>
  <div id="hud">提示：点击左侧红圈定位；在空白走道/房间内部点一下自动生成候选框。滚轮缩放，右键或按住空格拖拽平移。</div>
  <div id="legend">
    <span class="lg"><span class="sw" style="background:#34d399;"></span>已有自动框</span>
    <span class="lg"><span class="sw" style="background:#22d3ee;"></span>本次补框</span>
    <span class="lg"><span class="sw" style="background:#3b82f6;"></span>候选预览</span>
    <span class="lg"><span class="sw" style="background:#fb923c;"></span>临时封门洞</span>
    <span class="lg"><span class="sw" style="background:#f87171;"></span>待复核红圈</span>
  </div>
</div>

<script>
let STATE = null;
let TOOL = 'pick';
let CANDIDATE = null;
let BRIDGE_P1 = null;
let VB = {x: 0, y: 0, w: 40, h: 30};
let DRAG = null;

const svg = document.getElementById('svg');

async function api(path, body=null) {
  const opt = body ? {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)} : {};
  const r = await fetch(path, opt);
  return await r.json();
}

function setHud(msg) { document.getElementById('hud').textContent = msg; }

function setTool(t) {
  TOOL = t;
  BRIDGE_P1 = null;
  document.getElementById('btn-pick').classList.toggle('active', t === 'pick');
  document.getElementById('btn-bridge').classList.toggle('active', t === 'bridge');
  setHud(t === 'pick' ? '点选补框模式：在漏框区域内部点击一下即可自动生成候选轮廓。' : '补封口边模式：在开口两端依次点击两点，画一条临时封口线。');
  render();
}

function showTab(which) {
  document.getElementById('tab-rev').classList.toggle('active', which === 'rev');
  document.getElementById('tab-rm').classList.toggle('active', which === 'rm');
  document.getElementById('list-rev').style.display = which === 'rev' ? 'block' : 'none';
  document.getElementById('list-rm').style.display = which === 'rm' ? 'block' : 'none';
}

function resetView() {
  if (!STATE) return;
  const [x0, y0, x1, y1] = STATE.bounds;
  const pad = Math.max(x1 - x0, y1 - y0) * 0.08 + 1;
  VB = {x: x0 - pad, y: -(y1 + pad), w: (x1 - x0) + 2*pad, h: (y1 - y0) + 2*pad};
  applyViewBox();
}

function zoomTo(wx, wy, span=14) {
  const rect = svg.getBoundingClientRect();
  const aspect = rect.width / Math.max(rect.height, 1);
  const h = span, w = span * aspect;
  VB = {x: wx - w/2, y: -wy - h/2, w, h};
  applyViewBox();
}

function applyViewBox() {
  svg.setAttribute('viewBox', `${VB.x} ${VB.y} ${VB.w} ${VB.h}`);
}

function clientToWorld(cx, cy) {
  const rect = svg.getBoundingClientRect();
  const sx = (cx - rect.left) / Math.max(rect.width, 1);
  const sy = (cy - rect.top) / Math.max(rect.height, 1);
  return [VB.x + sx * VB.w, -(VB.y + sy * VB.h)];
}

function polyPath(ext, holes=[]) {
  const ringStr = pts => 'M ' + pts.map(p => `${p[0]} ${-p[1]}`).join(' L ') + ' Z';
  let d = ringStr(ext);
  for (const h of holes) d += ' ' + ringStr(h);
  return d;
}

function render() {
  if (!STATE) return;
  const s = STATE;
  document.getElementById('stats').innerHTML =
    `${s.source_name} | 楼层 ${s.floor} | 层高 ${s.height_m}m<br>` +
    `房间 ${s.rooms.length} 间 · 总面积 ${s.total_area_m2} m² · 待复核 <b>${s.review_items.length}</b> 处` +
    (s.last_export && s.last_export.exported ? `<br><span style="color:#86efac;">已导出 ${s.last_export.version} (GEM/CSV/Excel/3D 已同步)</span>` : '');
  document.getElementById('btn-undo').disabled = !s.can_undo;
  document.getElementById('cnt-rev').textContent = s.review_items.length;
  document.getElementById('cnt-rm').textContent = s.rooms.length;

  // Render review list
  const lr = document.getElementById('list-rev');
  if (!s.review_items.length) {
    lr.innerHTML = '<div style="padding:12px;color:#86efac;font-size:12px;">全部房名已覆盖，0 处待复核！</div>';
  } else {
    lr.innerHTML = s.review_items.map((it, i) =>
      `<div class="list-item" onclick="focusReview(${i})">` +
      `<span><b>${it.label}</b> <span style="color:#9fb0c8;">(${it.floor})</span></span>` +
      `<span class="badge red">${it.status==='UNCOVERED'?'漏框':it.status}</span></div>`
    ).join('');
  }

  // Render room list
  const lm = document.getElementById('list-rm');
  lm.innerHTML = s.rooms.map(r =>
    `<div class="list-item" onclick="zoomTo(${r.cx},${r.cy},12)">` +
    `<span>${r.name} <span style="color:#9fb0c8;">${r.area_m2}m²</span></span>` +
    `<span><span class="badge ${r.status==='added'?'cyan':'green'}">${r.status==='added'?'新补':'已有'}</span> ` +
    `<button style="padding:1px 5px;font-size:10px;" onclick="event.stopPropagation();delRoom(${r.index},'${r.name.replace(/'/g,'')}')">删</button></span></div>`
  ).join('');

  // Render SVG layers
  let out = [];
  // Walls & openings
  for (const w of s.walls) {
    out.push(`<polyline points="${w.map(p=>`${p[0]},${-p[1]}`).join(' ')}" fill="none" stroke="#64748b" stroke-width="0.06"/>`);
  }
  for (const op of s.openings) {
    out.push(`<polyline points="${op.map(p=>`${p[0]},${-p[1]}`).join(' ')}" fill="none" stroke="#38bdf8" stroke-width="0.05" stroke-opacity="0.7"/>`);
  }
  // Existing rooms
  for (const r of s.rooms) {
    const fill = r.status === 'added' ? 'rgba(34,211,238,0.28)' : 'rgba(52,211,153,0.22)';
    const stroke = r.status === 'added' ? '#22d3ee' : '#34d399';
    out.push(`<path d="${polyPath(r.coords, r.holes)}" fill="${fill}" fill-rule="evenodd" stroke="${stroke}" stroke-width="0.09"/>`);
  }
  // User bridges
  for (const b of s.extra_bridges) {
    out.push(`<line x1="${b[0][0]}" y1="${-b[0][1]}" x2="${b[1][0]}" y2="${-b[1][1]}" stroke="#facc15" stroke-width="0.14" stroke-dasharray="0.3 0.15"/>`);
  }
  if (BRIDGE_P1) {
    out.push(`<circle cx="${BRIDGE_P1[0]}" cy="${-BRIDGE_P1[1]}" r="0.2" fill="#facc15"/>`);
  }
  // Candidate preview
  if (CANDIDATE) {
    out.push(`<path d="${polyPath(CANDIDATE.polygon, CANDIDATE.holes)}" fill="rgba(59,130,246,0.35)" fill-rule="evenodd" stroke="#60a5fa" stroke-width="0.14"/>`);
    for (const seal of (CANDIDATE.temp_seals || [])) {
      out.push(`<path d="${polyPath(seal)}" fill="rgba(251,146,60,0.45)" stroke="#fb923c" stroke-width="0.08" stroke-dasharray="0.2 0.1"/>`);
    }
  }
  // Labels
  for (const lb of s.labels) {
    out.push(`<text x="${lb.x}" y="${-lb.y}" fill="#fde047" font-size="0.42" text-anchor="middle" pointer-events="none">${lb.text}</text>`);
  }
  // Review markers
  for (const it of s.review_items) {
    out.push(`<circle cx="${it.x_m}" cy="${-it.y_m}" r="0.6" fill="none" stroke="#f87171" stroke-width="0.12"/>`);
    out.push(`<line x1="${it.x_m-0.8}" y1="${-it.y_m}" x2="${it.x_m+0.8}" y2="${-it.y_m}" stroke="#f87171" stroke-width="0.08"/>`);
    out.push(`<line x1="${it.x_m}" y1="${-it.y_m-0.8}" x2="${it.x_m}" y2="${-it.y_m+0.8}" stroke="#f87171" stroke-width="0.08"/>`);
  }
  svg.innerHTML = out.join('');
}

function focusReview(idx) {
  const it = STATE.review_items[idx];
  if (!it) return;
  zoomTo(it.x_m, it.y_m, 16);
  setHud(`已定位到 [${it.floor}] 「${it.label}」(${it.status}) — 点一下红圈附近空白区域即可生成候选框。`);
}

function showCandidateUI() {
  const box = document.getElementById('candidate-box');
  if (!CANDIDATE) { box.style.display = 'none'; return; }
  box.style.display = 'block';
  document.getElementById('cand-name').value = CANDIDATE.suggested_name || '';
  let info = `面积: <b>${CANDIDATE.area_m2} m²</b> | 封口半径: ${CANDIDATE.close_mm_used} mm | 临时封门洞: ${CANDIDATE.temp_seal_count} 处`;
  if (CANDIDATE.warnings && CANDIDATE.warnings.length) {
    info += `<div class="warn">⚠ ${CANDIDATE.warnings.join(' ')}</div>`;
  }
  document.getElementById('cand-info').innerHTML = info;
}

function cancelCandidate() {
  CANDIDATE = null;
  showCandidateUI();
  setHud('已取消候选框，未修改任何房间。');
  render();
}

async function confirmCandidate() {
  if (!CANDIDATE) return;
  const name = document.getElementById('cand-name').value.trim();
  setHud('正在保存新版本编辑图并重新导出 GEM / CSV / Excel...');
  const res = await api('/api/confirm', {polygon: CANDIDATE.polygon, holes: CANDIDATE.holes, name});
  if (res.status !== 'OK') {
    setHud('保存失败：' + (res.message || res.status));
    return;
  }
  CANDIDATE = null;
  showCandidateUI();
  await reloadState(false);
  setHud(`已补框「${res.room_name}」(${res.area_m2} m²) 并重新导出，待复核清单已按实测结果刷新！`);
}

async function doUndo() {
  setHud('正在撤销上一步并恢复导出成果...');
  const res = await api('/api/undo', {});
  CANDIDATE = null;
  showCandidateUI();
  await reloadState(false);
  setHud(res.status === 'OK' ? `已撤销，恢复至 ${res.restored_rooms} 间房并重算复核清单。` : (res.message || '无法撤销'));
}

async function delRoom(idx, nm) {
  if (!confirm(`确定删除房间「${nm}」吗？（可随时点撤销恢复）`)) return;
  await api('/api/delete', {index: idx});
  await reloadState(false);
  setHud(`已删除「${nm}」并重导。`);
}

async function clearBridges() {
  await api('/api/clear_bridges', {});
  BRIDGE_P1 = null;
  await reloadState(false);
  setHud('已清除所有临时封口边。');
}

async function reloadState(doReset=true) {
  STATE = await api('/api/state');
  if (doReset) resetView();
  render();
}

svg.addEventListener('wheel', e => {
  e.preventDefault();
  const [wx, wy] = clientToWorld(e.clientX, e.clientY);
  const f = e.deltaY > 0 ? 1.18 : 1 / 1.18;
  const rx = (wx - VB.x) / VB.w;
  const ry = (-wy - VB.y) / VB.h;
  VB.w *= f; VB.h *= f;
  VB.x = wx - rx * VB.w;
  VB.y = -wy - ry * VB.h;
  applyViewBox();
});

svg.addEventListener('contextmenu', e => e.preventDefault());
svg.addEventListener('mousedown', e => {
  if (e.button === 2 || e.button === 1 || e.shiftKey) {
    DRAG = {cx: e.clientX, cy: e.clientY, vx: VB.x, vy: VB.y};
  }
});
window.addEventListener('mousemove', e => {
  if (!DRAG) return;
  const rect = svg.getBoundingClientRect();
  VB.x = DRAG.vx - (e.clientX - DRAG.cx) / Math.max(rect.width, 1) * VB.w;
  VB.y = DRAG.vy - (e.clientY - DRAG.cy) / Math.max(rect.height, 1) * VB.h;
  applyViewBox();
});
window.addEventListener('mouseup', () => { DRAG = null; });

svg.addEventListener('click', async e => {
  if (e.button !== 0 || e.shiftKey) return;
  const [wx, wy] = clientToWorld(e.clientX, e.clientY);
  if (TOOL === 'bridge') {
    if (!BRIDGE_P1) {
      BRIDGE_P1 = [wx, wy];
      setHud('已点选封口边起点，请点选终点...');
      render();
    } else {
      await api('/api/bridge', {x1: BRIDGE_P1[0], y1: BRIDGE_P1[1], x2: wx, y2: wy});
      BRIDGE_P1 = null;
      await reloadState(false);
      setTool('pick');
      setHud('封口边已添加！现在点一下封闭区域内部生成候选框。');
    }
    return;
  }
  const closeVal = parseInt(document.getElementById('sel-close').value, 10) || null;
  setHud('正在沿墙线封门洞并计算候选轮廓...');
  const res = await api('/api/propose', {x: wx, y: wy, close_mm: closeVal});
  if (res.status === 'OK') {
    CANDIDATE = res;
    showCandidateUI();
    setHud(`已生成候选框「${res.suggested_name}」(${res.area_m2} m²)。核对左侧预览后点「确认补框并重导」或「取消」。`);
  } else {
    CANDIDATE = null;
    showCandidateUI();
    setHud(res.message || '未能生成候选框');
  }
  render();
});

reloadState(true);
</script>
</body>
</html>
"""


def create_server(session: WorkbenchSession, port: int = 0) -> socketserver.TCPServer:
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def _send_json(self, obj: Any, status: int = 200) -> None:
            data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:
            path = urllib.parse.urlparse(self.path).path
            if path in ("/", "/index.html"):
                data = HTML_PAGE.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            elif path == "/api/state":
                self._send_json(session.get_state())
            else:
                self.send_error(404)

        def do_POST(self) -> None:
            path = urllib.parse.urlparse(self.path).path
            length = int(self.headers.get("Content-Length", "0") or "0")
            body = json.loads(self.rfile.read(length).decode("utf-8") or "{}") if length else {}
            if path == "/api/propose":
                res = session.propose_room(body["x"], body["y"], close_mm=body.get("close_mm"))
            elif path == "/api/confirm":
                res = session.confirm_candidate(body["polygon"], holes=body.get("holes", ()), name=body.get("name", ""))
            elif path == "/api/undo":
                res = session.undo()
            elif path == "/api/delete":
                res = session.delete_room(int(body["index"]))
            elif path == "/api/bridge":
                res = session.add_bridge(float(body["x1"]), float(body["y1"]), float(body["x2"]), float(body["y2"]))
            elif path == "/api/clear_bridges":
                res = session.clear_bridges()
            else:
                self.send_error(404)
                return
            self._send_json(res)

    socketserver.TCPServer.allow_reuse_address = True
    return socketserver.TCPServer(("127.0.0.1", port), Handler)


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="cad2ies offline 2D click-to-fill review workbench")
    ap.add_argument("edit_dxf", help="cad2ies 生成的 *_edit_rooms.dxf")
    ap.add_argument("--height", type=float, default=None, help="层高 (m)，默认沿用 DXF 内保存的层高")
    ap.add_argument("--out", default="", help="工作台输出目录（默认在 DXF 旁新建 *_workbench）")
    ap.add_argument("--port", type=int, default=0, help="本地端口（默认随机可用端口）")
    ap.add_argument("--no-browser", action="store_true", help="只启动服务不自动弹浏览器")
    a = ap.parse_args(argv)

    session = WorkbenchSession(a.edit_dxf, out_dir=a.out or None, height_m=a.height)
    srv = create_server(session, port=a.port)
    actual_port = srv.server_address[1]
    url = f"http://127.0.0.1:{actual_port}/"
    print(f"[复核补框工作台] 仅本机离线运行: {url}")
    print(f"  源图只读保留: {session.src_dxf}")
    print(f"  输出目录: {session.out_dir} | 已有 {len(session.rooms)} 间 | 待复核 {len(session.review_items)} 处")
    print("  按 Ctrl+C 结束服务。")
    if not a.no_browser:
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n[复核补框工作台] 已安全退出。")
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    try:
        import error_log
        raise SystemExit(error_log.run_with_logging("review_workbench", main))
    except ImportError:
        raise SystemExit(main())
