"""Offline 2D click-to-fill review workbench for cad2ies (#22 M1 + #26/#27/#28).

Opens a 100% local (127.0.0.1) interactive 2D SVG plan in the browser:
  - Lists uncovered / multi-box / multi-label room names from *_review_labels.csv
    AND tracks "boundary verified" separately from "label covered" (#28)
  - Uses SVG getScreenCTM().inverse() for sub-pixel pointer/pan/zoom accuracy (#27)
  - Compares multiple closing radii at the same click point (including 600 mm),
    deduplicates by IoU, highlights shared core vs unique parts & separating seals,
    and lets the user append adjacent segments, remove false seals, or draw a
    2-point closing bridge before confirming (#28)
  - Allocates exclusive non-overwriting revision folders (rev_001, rev_002, ...)
    with SHA-256 immutable source snapshots and staged atomic publish so
    re-opening or concurrent sessions never overwrite prior saved versions (#26)
  - Full Undo support restores previous rooms, boundary verification, review list,
    and exported files

Uses only Python stdlib + existing cad2ies dependencies (ezdxf, shapely). Zero network access.

Usage:
  python review_workbench.py path/to/3F_edit_rooms.dxf [--height 3.6] [--out out_dir]
"""
from __future__ import annotations

import argparse
import copy
import csv
import hashlib
import http.server
import json
import math
import re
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
from shapely.ops import nearest_points, unary_union

import cad2ies

AUTO_RADII_MM: Tuple[int, ...] = (60, 150, 300, 450, 600, 750, 1000, 1200, 1500)


@dataclass
class WorkbenchRoom:
    name: str
    polygon: Polygon
    room_id: str = ""
    auto_sig: str = ""
    auto_id: str = ""
    status: str = "auto"  # "auto" | "added" | "modified"
    labels: List[str] = field(default_factory=list)
    poly_sig: str = ""
    boundary_verified: bool = True
    verified_sig: str = ""
    review_reasons: List[str] = field(default_factory=list)
    exported_area_m2: Optional[float] = None
    exported_adjacent_count: Optional[int] = None
    exported_shared_wall_m2: Optional[float] = None

    def __post_init__(self) -> None:
        if not self.poly_sig and isinstance(self.polygon, Polygon) and not self.polygon.is_empty:
            self.poly_sig = cad2ies._poly_sig(self.polygon)
        if self.boundary_verified and not self.verified_sig and self.poly_sig:
            self.verified_sig = self.poly_sig

    @property
    def is_boundary_verified(self) -> bool:
        return bool(self.boundary_verified and self.verified_sig and self.verified_sig == self.poly_sig)

    @property
    def is_batch_eligible(self) -> bool:
        return bool(self.is_boundary_verified and not self.review_reasons)


def _coords_2d(ring) -> List[List[float]]:
    return [[round(float(x), 4), round(float(y), 4)] for x, y in list(ring.coords)[:-1]]


def _poly_list_rings(geom) -> List[List[List[float]]]:
    if geom is None or geom.is_empty:
        return []
    parts = list(geom.geoms) if hasattr(geom, "geoms") else [geom]
    out: List[List[List[float]]] = []
    for p in parts:
        if isinstance(p, Polygon) and not p.is_empty and p.area > 0.05:
            out.append(_coords_2d(p.exterior))
    return out


def _poly_iou(a: Polygon, b: Polygon) -> float:
    if a.is_empty or b.is_empty:
        return 0.0
    inter = a.intersection(b).area
    if inter <= 0.0:
        return 0.0
    uni = a.area + b.area - inter
    return inter / uni if uni > 0 else 0.0


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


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
        self.src_sha256 = _file_sha256(self.src_dxf)

        # Detect if user opened a previously saved revision inside rev_NNN/ (#26)
        sibling_state_path = self.src_dxf.parent / "workbench_state.json"
        prior_state: Optional[Dict[str, Any]] = None
        if sibling_state_path.exists():
            try:
                prior_state = json.loads(sibling_state_path.read_text(encoding="utf-8"))
            except Exception:
                prior_state = None

        if out_dir:
            self.out_dir = Path(out_dir).resolve()
        elif prior_state is not None and re.fullmatch(r"rev_\d+", self.src_dxf.parent.name):
            # Continue in the same workbench root so rev_001 -> rev_002 without nested folders
            self.out_dir = self.src_dxf.parent.parent.resolve()
        else:
            self.out_dir = self.src_dxf.parent / f"{self.src_dxf.stem}_workbench"
        self.out_dir.mkdir(parents=True, exist_ok=True)

        self.existing_revisions = self._scan_existing_revisions()
        if prior_state is not None:
            self.session_mode = "continue_revision"
            self.parent_revision = str(prior_state.get("revision") or self.src_dxf.parent.name)
        elif self.existing_revisions:
            self.session_mode = "new_branch_from_source"
            self.parent_revision = ""
        else:
            self.session_mode = "fresh_from_source"
            self.parent_revision = ""

        # Immutable per-content-hash source snapshot so source DXF is never touched AND
        # modified source DXF at the same path never reuses stale cached underlay (#26)
        sources_dir = self.out_dir / "_sources"
        sources_dir.mkdir(parents=True, exist_ok=True)
        self.base_copy_dxf = sources_dir / f"{self.src_sha256[:12]}_{self.src_dxf.name}"
        if not self.base_copy_dxf.exists() or _file_sha256(self.base_copy_dxf) != self.src_sha256:
            tmp_src = sources_dir / f".tmp_{self.src_sha256[:12]}_{time.time_ns()}.dxf"
            shutil.copy2(self.src_dxf, tmp_src)
            try:
                tmp_src.replace(self.base_copy_dxf)
            except OSError:
                tmp_src.unlink(missing_ok=True)

        doc = ezdxf.readfile(self.src_dxf)
        msp = doc.modelspace()
        meta = doc.ezdxf_metadata()
        self.height_m = float(height_m) if height_m is not None else float(meta.get("CAD2IES_HEIGHT_M") or 3.6)
        self.snap_wall_mm = float(meta.get("CAD2IES_SNAP_WALL_MM") or 0.0)
        self.origin_str = str(meta.get("CAD2IES_ORIGIN_M") or "0.000000,0.000000")
        self.floor_label = (
            floor_label
            or str(meta.get("CAD2IES_FLOOR_LABEL") or "")
            or (str(prior_state.get("floor") or "") if prior_state else "")
            or self._guess_floor_label(self.src_dxf.stem)
        )
        self.model_floor = "F1"

        # Build prior room verification lookup by poly_sig from sibling workbench_state.json
        prior_by_sig: Dict[str, Dict[str, Any]] = {}
        if prior_state and isinstance(prior_state.get("rooms"), list):
            for pr in prior_state["rooms"]:
                psig = str(pr.get("poly_sig") or "")
                if psig:
                    prior_by_sig[psig] = pr

        # Parse geometry in meter coordinates from the edit DXF
        self.walls: List[LineString] = []
        self.openings: List[LineString] = []
        self.opening_symbols: List[Tuple[str, float, float, float, float]] = []
        self.voids: List[Polygon] = []
        self.labels: List[Tuple[str, Point]] = []
        self.rooms: List[WorkbenchRoom] = []

        raw_room_polys: List[Tuple[Polygon, str, str, str, str, str]] = []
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
                    auto_sig = auto_id = fallback_name = bv_tag = bv_sig = ""
                    if e.has_xdata("CAD2IES"):
                        for code, val in e.get_xdata("CAD2IES"):
                            if code != 1000:
                                continue
                            if val.startswith("AUTO:"):
                                auto_sig = val[5:]
                            elif val.startswith("ID:"):
                                auto_id = val[3:]
                            elif val.startswith("BV:"):
                                bv_tag, bv_sig = "BV", val[3:]
                            elif val.startswith("BU:"):
                                bv_tag, bv_sig = "BU", val[3:]
                            elif val.startswith("Room_"):
                                fallback_name = val
                    raw_room_polys.append((p, auto_sig, auto_id, fallback_name, bv_tag, bv_sig))

        # Apply interior voids to parent room polygons
        for hole in self.voids:
            parents = [
                i for i, (p, _, _, _, _, _) in enumerate(raw_room_polys)
                if p.area > hole.area and p.contains(hole) and p.boundary.disjoint(hole)
            ]
            if parents:
                i = min(parents, key=lambda j: raw_room_polys[j][0].area)
                p, sig, aid, fb, bvt, bvs = raw_room_polys[i]
                raw_room_polys[i] = (p.difference(hole), sig, aid, fb, bvt, bvs)

        raw_room_polys.sort(key=lambda t: (-t[0].centroid.y, t[0].centroid.x))
        for idx, (poly, sig, aid, fb, bvt, bvs) in enumerate(raw_room_polys, start=1):
            nm, hits = cad2ies._pick_room_name(poly, self.labels, 0.15, fb or f"Room_{idx}")
            cur_sig = cad2ies._poly_sig(poly)
            pr = prior_by_sig.get(cur_sig)
            if pr is not None:
                status = str(pr.get("status") or ("auto" if sig else "modified"))
                b_ver = bool(pr.get("boundary_verified", False)) and str(pr.get("verified_sig") or "") == cur_sig
                v_sig = cur_sig if b_ver else ""
                reasons = list(pr.get("review_reasons") or [])
                exp_area = pr.get("exported_area_m2")
                exp_adj = pr.get("exported_adjacent_count")
                exp_sw = pr.get("exported_shared_wall_m2")
            elif bvt == "BV":
                status = "auto" if sig else "added"
                if bvs == cur_sig:
                    b_ver, v_sig, reasons = True, cur_sig, []
                else:
                    b_ver, v_sig, reasons = False, "", ["轮廓已变更，需重新核对边界"]
                exp_area = exp_adj = exp_sw = None
            elif bvt == "BU":
                status = "auto" if sig else "added"
                b_ver, v_sig = False, ""
                reasons = ["轮廓已变更，需重新核对边界"] if (bvs and bvs != cur_sig) else ["边界待人工核对"]
                exp_area = exp_adj = exp_sw = None
            else:
                # Fresh _edit_rooms.dxf: unmodified auto frames keep verified=True; externally edited frames need review
                if sig and cur_sig == sig:
                    status, b_ver, v_sig, reasons = "auto", True, cur_sig, []
                elif sig:
                    status, b_ver, v_sig, reasons = "modified", False, "", ["自动框轮廓已变动，需核对边界"]
                else:
                    status, b_ver, v_sig, reasons = "modified", False, "", ["手工框边界待核对"]
                exp_area = exp_adj = exp_sw = None

            self.rooms.append(
                WorkbenchRoom(
                    name=nm,
                    polygon=poly,
                    room_id=aid or f"RM{idx:06d}",
                    auto_sig=sig if (sig and cur_sig == sig) else "",
                    auto_id=aid if (sig and cur_sig == sig) else "",
                    status=status,
                    labels=hits,
                    poly_sig=cur_sig,
                    boundary_verified=b_ver,
                    verified_sig=v_sig,
                    review_reasons=reasons,
                    exported_area_m2=exp_area,
                    exported_adjacent_count=exp_adj,
                    exported_shared_wall_m2=exp_sw,
                )
            )

        self.extra_bridges: List[LineString] = []
        self.ignored_seals: List[Polygon] = []
        self.history: List[Dict[str, Any]] = []
        self.version = 0
        self.last_revision_tag = ""
        self.last_saved_dxf: Optional[Path] = None
        self.last_export: Dict[str, Any] = {}
        self.exported_total_area_m2: Optional[float] = (
            float(prior_state["exported_total_area_m2"])
            if (prior_state and prior_state.get("exported_total_area_m2") is not None)
            else None
        )

        # Geometry cache for sub-second click proposals
        self._base_wall_mass = self._build_base_wall_mass()
        self._mass_cache_key: Optional[Tuple[int, int]] = None
        self._cached_mass: Optional[Any] = None
        self._closed_cache: Dict[int, Any] = {}
        self.review_items: List[dict] = self._compute_review_items()

    @staticmethod
    def _guess_floor_label(stem: str) -> str:
        m = re.search(r"(\d+F|F\d+|B\d+)", stem, re.I)
        return m.group(1).upper() if m else "F1"

    def _scan_existing_revisions(self) -> List[Dict[str, Any]]:
        revs: List[Dict[str, Any]] = []
        if not self.out_dir.exists():
            return revs
        for p in sorted(self.out_dir.iterdir()):
            if not p.is_dir() or not re.fullmatch(r"rev_\d+", p.name):
                continue
            st_file = p / "workbench_state.json"
            if not st_file.exists():
                continue
            try:
                st = json.loads(st_file.read_text(encoding="utf-8"))
                revs.append({
                    "revision": p.name,
                    "edit_dxf": st.get("edit_dxf", ""),
                    "rooms_count": len(st.get("rooms") or []),
                    "floor": st.get("floor", ""),
                    "saved_at": st.get("saved_at", ""),
                })
            except Exception:
                continue
        return revs

    def _allocate_revision_dir(self) -> Tuple[str, Path]:
        """Atomically reserve an unused rev_NNN directory (safe across restarts & concurrent sessions, #26)."""
        self.out_dir.mkdir(parents=True, exist_ok=True)
        existing_nums = [0]
        for p in self.out_dir.iterdir():
            m = re.fullmatch(r"rev_(\d+)", p.name)
            if m:
                existing_nums.append(int(m.group(1)))
        n = max(existing_nums) + 1
        while True:
            rev_tag = f"rev_{n:03d}"
            rev_dir = self.out_dir / rev_tag
            try:
                rev_dir.mkdir(parents=False, exist_ok=False)
                return rev_tag, rev_dir
            except FileExistsError:
                n += 1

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
        items = cad2ies._audit_room_labels(rps, {1: list(self.labels)})
        for it in items:
            it["model_floor"] = self.model_floor
            it["floor"] = self.floor_label
        return items

    def _compute_boundary_review_items(self) -> List[dict]:
        out: List[dict] = []
        for idx, r in enumerate(self.rooms):
            if r.is_boundary_verified and not r.review_reasons:
                continue
            rp = r.polygon.representative_point()
            reasons = list(r.review_reasons)
            if not r.is_boundary_verified and not reasons:
                reasons = ["边界尚未人工核对（禁止自动跨层同步）"]
            out.append({
                "room_index": idx,
                "room_id": r.room_id,
                "floor": self.floor_label,
                "model_floor": self.model_floor,
                "label": r.name,
                "status": "BOUNDARY_UNVERIFIED",
                "x_m": round(float(rp.x), 3),
                "y_m": round(float(rp.y), 3),
                "area_m2": round(r.polygon.area, 2),
                "exported_area_m2": r.exported_area_m2,
                "exported_adjacent_count": r.exported_adjacent_count,
                "boundary_verified": r.is_boundary_verified,
                "batch_eligible": r.is_batch_eligible,
                "reasons": reasons,
            })
        return out

    def _snapshot(self) -> Dict[str, Any]:
        return {
            "rooms": copy.deepcopy(self.rooms),
            "labels": [(t, Point(p.x, p.y)) for t, p in self.labels],
            "extra_bridges": [LineString(list(b.coords)) for b in self.extra_bridges],
            "ignored_seals": [Polygon(s) for s in self.ignored_seals],
            "exported_total_area_m2": self.exported_total_area_m2,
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

    def ignore_seal(self, seal_coords: Sequence[Sequence[float]]) -> Dict[str, Any]:
        """Mark a temporary closing seal patch to ignore (never erases real walls or rooms, #28)."""
        try:
            sp = Polygon([(float(x), float(y)) for x, y in seal_coords])
            if not sp.is_valid:
                sp = sp.buffer(0)
            sp = cad2ies._to_largest_poly(sp)
        except Exception as ex:
            return {"status": "INVALID", "message": f"无效封口块: {ex}"}
        if sp is None or sp.area < 0.01:
            return {"status": "INVALID", "message": "封口块面积过小。"}
        # Buffer slightly so the temporary closing pinch across this seal is cleanly opened,
        # while real walls / existing rooms are always unioned back in!
        self.ignored_seals.append(sp.buffer(0.08, join_style=2, quad_segs=1))
        self._closed_cache.clear()
        return {"status": "OK", "ignored_seal_count": len(self.ignored_seals)}

    def clear_ignored_seals(self) -> Dict[str, Any]:
        self.ignored_seals.clear()
        self._closed_cache.clear()
        return {"status": "OK", "ignored_seal_count": 0}

    def _inspect_candidate_metrics(self, poly: Polygon) -> Dict[str, Any]:
        """Compute overlaps, covered labels, and touching/nearby room adjacency for a polygon."""
        overlaps = []
        touching_rooms: List[str] = []
        nearby_rooms: List[str] = []
        wall_tol = max(self.snap_wall_mm / 1000.0 + 0.08, 0.35)
        for r in self.rooms:
            ov = poly.intersection(r.polygon).area
            if ov > 0.01:
                overlaps.append({"room": r.name, "overlap_m2": round(ov, 3)})
                continue
            dist = poly.distance(r.polygon)
            if dist <= 0.05:
                touching_rooms.append(r.name)
                nearby_rooms.append(r.name)
            elif dist <= wall_tol:
                nearby_rooms.append(r.name)

        covered_labels = [t for t, lpt in self.labels if poly.covers(lpt) or poly.distance(lpt) <= 0.08]
        uniq_labels = list(dict.fromkeys(covered_labels))
        suggested_name = uniq_labels[0] if uniq_labels else f"Room_{len(self.rooms) + 1}"
        return {
            "overlaps": overlaps,
            "touching_rooms": list(dict.fromkeys(touching_rooms)),
            "nearby_rooms": list(dict.fromkeys(nearby_rooms)),
            "covered_labels": uniq_labels,
            "suggested_name": suggested_name,
        }

    def _extract_candidate_at_radius(
        self,
        pt: Point,
        r_mm: int,
        mass,
        existing_u,
        voids_u,
        env_area: float,
    ) -> Optional[Tuple[Polygon, List[List[List[float]]], Any]]:
        r_m = r_mm / 1000.0
        if r_mm in self._closed_cache:
            closed = self._closed_cache[r_mm]
        else:
            closed = mass.buffer(r_m, join_style=2, quad_segs=1).buffer(-r_m, join_style=2, quad_segs=1)
            if self.ignored_seals:
                # Carve out ONLY temporary closing bridges in ignored_seals; real walls & rooms stay intact!
                ign_u = unary_union(self.ignored_seals)
                closed = closed.difference(ign_u).union(mass)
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
            return None

        clean = hit
        if not existing_u.is_empty:
            clean = clean.difference(existing_u)
        if not voids_u.is_empty:
            clean = clean.difference(voids_u)
        cands = list(clean.geoms) if hasattr(clean, "geoms") else [clean]
        best = next((c for c in cands if isinstance(c, Polygon) and c.covers(pt)), None)
        if best is None or best.area < 0.8:
            return None

        best = set_precision(best.simplify(0.008, preserve_topology=True), 0.005)
        best = cad2ies._to_largest_poly(best)
        if best is None or not best.is_valid or best.area < 0.8 or not best.covers(pt):
            return None

        seal_geom = closed.difference(mass)
        seal_parts = list(seal_geom.geoms) if hasattr(seal_geom, "geoms") else [seal_geom]
        temp_seals = [
            _coords_2d(sp.exterior)
            for sp in seal_parts
            if isinstance(sp, Polygon) and sp.area > 0.02 and sp.distance(best.boundary) < 0.08
        ]
        return best, temp_seals, seal_parts

    def propose_room(
        self,
        x_m: float,
        y_m: float,
        close_mm: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Generate non-destructive candidate room polygon(s) around clicked point (x_m, y_m) (#28).

        In auto mode (close_mm is None), evaluates all standard radii (including 600 mm),
        deduplicates by IoU, highlights shared core / unique parts / separating seals when
        candidates diverge, and exposes risk warnings cleanly.
        """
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

        radii_mm: Sequence[int] = [int(close_mm)] if (close_mm is not None and int(close_mm) > 0) else AUTO_RADII_MM
        bx0, by0, bx1, by1 = mass.bounds
        env_area = max((bx1 - bx0) * (by1 - by0), 1.0)

        raw_hits: List[Tuple[int, Polygon, List[List[List[float]]], Any]] = []
        for r_mm in radii_mm:
            extracted = self._extract_candidate_at_radius(pt, r_mm, mass, existing_u, voids_u, env_area)
            if extracted is None:
                continue
            poly, temp_seals, seal_parts = extracted
            # Deduplicate shapes with IoU >= 0.92 (keep first/smallest radius in each shape cluster)
            if any(_poly_iou(poly, prev_poly) >= 0.92 for _, prev_poly, _, _ in raw_hits):
                continue
            raw_hits.append((r_mm, poly, temp_seals, seal_parts))

        if not raw_hits:
            return {
                "status": "NO_CANDIDATE",
                "message": "此处门洞开口过宽或边界未闭合，未能自动生成可靠候选框。请点左侧「补封口边」在开口处画一条线后再点击此处。",
            }

        # Compute multi-candidate comparison diff (common core, unique parts, separating seals)
        all_polys = [p for _, p, _, _ in raw_hits]
        common_geom = all_polys[0]
        for p in all_polys[1:]:
            common_geom = common_geom.intersection(p)
        common_rings = _poly_list_rings(common_geom) if len(raw_hits) >= 2 else []
        union_all = unary_union(all_polys) if len(raw_hits) >= 2 else all_polys[0]

        areas = [p.area for p in all_polys]
        label_sets: List[Tuple[str, ...]] = []
        candidates: List[Dict[str, Any]] = []
        for idx, (r_mm, poly, temp_seals, seal_parts) in enumerate(raw_hits):
            m = self._inspect_candidate_metrics(poly)
            label_sets.append(tuple(sorted(m["covered_labels"])))
            unique_rings = _poly_list_rings(poly.difference(common_geom)) if len(raw_hits) >= 2 else []
            # Identify separating seals: temp seals of this candidate that sit inside another larger candidate
            sep_seals: List[List[List[float]]] = []
            if len(raw_hits) >= 2:
                extra_elsewhere = union_all.difference(poly)
                if not extra_elsewhere.is_empty:
                    for sp in seal_parts:
                        if (
                            isinstance(sp, Polygon)
                            and sp.area > 0.02
                            and sp.distance(poly.boundary) < 0.08
                            and sp.intersection(union_all).area > 0.02
                        ):
                            sep_seals.append(_coords_2d(sp.exterior))

            warnings: List[str] = []
            if len(m["covered_labels"]) > 1:
                warnings.append(f"候选框内包含多个不同房名（{' / '.join(m['covered_labels'])}），可补封口边切开后重算。")
            if m["overlaps"]:
                warnings.append("候选框与已有房间存在重叠，确认前请修正。")
            if not m["touching_rooms"]:
                if m["nearby_rooms"]:
                    warnings.append(
                        f"轮廓未直接贴合已有房框（隔墙邻近 {len(m['nearby_rooms'])} 间），导出模型可能无共墙，请核对边界。"
                    )
                else:
                    warnings.append("附近无已有相邻房间，请确认边界是否完整。")

            candidates.append({
                "index": idx,
                "close_mm_used": r_mm,
                "area_m2": round(poly.area, 2),
                "polygon": _coords_2d(poly.exterior),
                "holes": [_coords_2d(ring) for ring in poly.interiors],
                "temp_seals": temp_seals,
                "temp_seal_count": len(temp_seals),
                "separating_seals": sep_seals,
                "common_polygons": common_rings,
                "unique_polygons": unique_rings,
                "suggested_name": m["suggested_name"],
                "covered_labels": m["covered_labels"],
                "overlaps": m["overlaps"],
                "touching_rooms": m["touching_rooms"],
                "nearby_rooms": m["nearby_rooms"],
                "adjacent_count": len(m["touching_rooms"]),
                "nearby_count": len(m["nearby_rooms"]),
                "warnings": warnings,
            })

        has_divergence = False
        if len(candidates) >= 2:
            area_ratio = max(areas) / max(min(areas), 0.1)
            diff_labels = len(set(label_sets)) > 1
            if area_ratio >= 1.25 or diff_labels:
                has_divergence = True
                div_msg = (
                    f"同一点存在 {len(candidates)} 个差异明显的候选（{min(areas):.2f} m² ~ {max(areas):.2f} m²）："
                    f"小框可能被误封截断，大框可能误连邻室；请对比差异后追加片段、撤误封线或补封口边。"
                )
                for c in candidates:
                    c["warnings"].insert(0, div_msg)

        # Pick default active candidate: prefer single-label candidate if present; else first
        single_lbl_idxs = [i for i, c in enumerate(candidates) if len(c["covered_labels"]) == 1]
        active_idx = single_lbl_idxs[0] if single_lbl_idxs else 0
        primary = candidates[active_idx]

        return {
            "status": "OK",
            "click": [round(float(x_m), 4), round(float(y_m), 4)],
            "active_index": active_idx,
            "candidate_count": len(candidates),
            "has_divergence": has_divergence,
            "common_polygons": common_rings,
            "candidates": candidates,
            # Top-level fields mirror primary candidate for backward compatibility
            "close_mm_used": primary["close_mm_used"],
            "area_m2": primary["area_m2"],
            "polygon": primary["polygon"],
            "holes": primary["holes"],
            "temp_seals": primary["temp_seals"],
            "temp_seal_count": primary["temp_seal_count"],
            "separating_seals": primary["separating_seals"],
            "unique_polygons": primary["unique_polygons"],
            "suggested_name": primary["suggested_name"],
            "covered_labels": primary["covered_labels"],
            "overlaps": primary["overlaps"],
            "touching_rooms": primary["touching_rooms"],
            "nearby_rooms": primary["nearby_rooms"],
            "warnings": primary["warnings"],
        }

    def append_segment(
        self,
        base_polygon: Sequence[Sequence[float]],
        base_holes: Sequence[Sequence[Sequence[float]]],
        x_m: float,
        y_m: float,
        close_mm: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Union an adjacent clicked segment onto an active preview candidate (#28).

        Strictly validates against real walls, voids, and confirmed rooms so it can never
        blindly jump across a real wall or swallow another room. Preview-only (no disk write).
        """
        try:
            base = Polygon(
                [(float(x), float(y)) for x, y in base_polygon],
                [[(float(x), float(y)) for x, y in h] for h in (base_holes or ())],
            )
            if not base.is_valid:
                base = base.buffer(0)
            base = cad2ies._to_largest_poly(base)
        except Exception as ex:
            return {"status": "INVALID_POLYGON", "message": f"基准候选框无效: {ex}"}
        if base is None or base.area < 0.5:
            return {"status": "INVALID_POLYGON", "message": "基准候选框无效。"}

        pt = Point(float(x_m), float(y_m))
        if base.covers(pt):
            return {"status": "ALREADY_INCLUDED", "message": "点击位置已包含在当前候选框内，请点漏掉的相邻区域。"}

        seg_res = self.propose_room(x_m, y_m, close_mm=close_mm)
        if seg_res.get("status") != "OK":
            return seg_res

        seg = Polygon(
            [(float(x), float(y)) for x, y in seg_res["polygon"]],
            [[(float(x), float(y)) for x, y in h] for h in seg_res.get("holes", ())],
        )
        if not seg.is_valid:
            seg = seg.buffer(0)
        seg = cad2ies._to_largest_poly(seg)
        if seg is None or seg.area < 0.5:
            return {"status": "NO_CANDIDATE", "message": "未找到可追加的有效相邻片段。"}

        existing_polys = [r.polygon for r in self.rooms if isinstance(r.polygon, Polygon) and not r.polygon.is_empty]
        existing_u = unary_union(existing_polys) if existing_polys else Polygon()
        voids_u = unary_union(self.voids) if self.voids else Polygon()

        dist = base.distance(seg)
        if dist > 1.25:
            return {
                "status": "NOT_ADJACENT",
                "message": f"所点片段与当前候选相距 {dist:.2f} m，不相邻，不能直接合并。",
            }

        if dist <= 0.08:
            merged = unary_union([base, seg])
        else:
            # Verify the straight connector between the two segments does NOT cross real walls, rooms, or voids!
            p1, p2 = nearest_points(base, seg)
            connector = LineString([p1, p2])
            if not existing_u.is_empty and connector.crosses(existing_u):
                return {"status": "CROSSES_ROOM", "message": "两片段之间隔着已有房间，禁止跨房合并。"}
            if not voids_u.is_empty and connector.crosses(voids_u):
                return {"status": "CROSSES_VOID", "message": "两片段之间隔着中空/管井，禁止跨越合并。"}
            if not self._base_wall_mass.is_empty and connector.intersects(self._base_wall_mass):
                return {"status": "CROSSES_WALL", "message": "两片段之间存在真实墙线阻隔，不能直接跨墙合并。"}
            bridge_patch = connector.buffer(max(dist * 0.55, 0.35), cap_style=2, join_style=2, quad_segs=1)
            if not self._base_wall_mass.is_empty:
                bridge_patch = bridge_patch.difference(self._base_wall_mass)
            merged = unary_union([base, seg, bridge_patch])

        if not existing_u.is_empty:
            merged = merged.difference(existing_u)
        if not voids_u.is_empty:
            merged = merged.difference(voids_u)
        merged = set_precision(merged.simplify(0.008, preserve_topology=True), 0.005)
        merged_poly = cad2ies._to_largest_poly(merged)
        if merged_poly is None or not merged_poly.is_valid or merged_poly.area <= base.area + 0.1:
            return {"status": "MERGE_FAILED", "message": "合并后未能形成单一有效连通轮廓，请尝试撤掉中间的橙色误封线。"}

        # Final sanity check: merged polygon must not swallow any existing room!
        m = self._inspect_candidate_metrics(merged_poly)
        if m["overlaps"]:
            return {"status": "OVERLAP_CONFLICT", "message": "合并结果与已有房间重叠，已拦截。"}

        warnings = []
        if len(m["covered_labels"]) > 1:
            warnings.append(f"合并后覆盖多个不同房名（{' / '.join(m['covered_labels'])}），请确认是否误连邻室。")
        if not m["touching_rooms"]:
            warnings.append("合并后仍未直接贴合已有房框，导出模型可能无共墙，请核对。")

        cand = {
            "index": 0,
            "close_mm_used": seg_res.get("close_mm_used", 0),
            "area_m2": round(merged_poly.area, 2),
            "polygon": _coords_2d(merged_poly.exterior),
            "holes": [_coords_2d(ring) for ring in merged_poly.interiors],
            "temp_seals": seg_res.get("temp_seals", []),
            "temp_seal_count": len(seg_res.get("temp_seals", [])),
            "separating_seals": [],
            "common_polygons": [],
            "unique_polygons": [],
            "suggested_name": m["suggested_name"],
            "covered_labels": m["covered_labels"],
            "overlaps": m["overlaps"],
            "touching_rooms": m["touching_rooms"],
            "nearby_rooms": m["nearby_rooms"],
            "adjacent_count": len(m["touching_rooms"]),
            "nearby_count": len(m["nearby_rooms"]),
            "warnings": warnings,
        }
        return {
            "status": "OK",
            "added_area_m2": round(merged_poly.area - base.area, 2),
            "active_index": 0,
            "candidate_count": 1,
            "has_divergence": False,
            "common_polygons": [],
            "candidates": [cand],
            **{k: cand[k] for k in (
                "close_mm_used", "area_m2", "polygon", "holes", "temp_seals", "temp_seal_count",
                "separating_seals", "unique_polygons", "suggested_name", "covered_labels",
                "overlaps", "touching_rooms", "nearby_rooms", "warnings",
            )},
        }

    def _sync_export_room_metrics(self, exp_dir: Path) -> None:
        """Read back actual exported *_rooms.csv so UI displays real model area & adjacency (#22/#28)."""
        csvs = sorted(exp_dir.glob("*_rooms.csv"))
        if not csvs:
            return
        try:
            with csvs[0].open(encoding="utf-8-sig", newline="") as f:
                rows = list(csv.DictReader(f))
        except Exception:
            return
        if not rows:
            return
        self.exported_total_area_m2 = round(sum(float(r.get("area_m2") or 0.0) for r in rows), 2)

        # Match exported rows back to self.rooms by room_id or closest centroid in origin-adjusted coords
        ox, oy = 0.0, 0.0
        parts = [p.strip() for p in self.origin_str.split(",")]
        if len(parts) == 2:
            try:
                ox, oy = float(parts[0]), float(parts[1])
            except ValueError:
                ox, oy = 0.0, 0.0

        used_rows: set[int] = set()
        for r in self.rooms:
            best_i = None
            best_d = 1e9
            rc = r.polygon.centroid
            for idx, row in enumerate(rows):
                if idx in used_rows:
                    continue
                if r.room_id and row.get("room_id") == r.room_id:
                    best_i = idx
                    break
                try:
                    rx = float(row["cx_m"]) - ox
                    ry = float(row["cy_m"]) - oy
                except Exception:
                    continue
                d = math.hypot(rx - rc.x, ry - rc.y)
                if d < best_d:
                    best_d = d
                    best_i = idx
            if best_i is not None and (r.room_id == rows[best_i].get("room_id") or best_d < 2.0):
                used_rows.add(best_i)
                row = rows[best_i]
                r.room_id = row.get("room_id") or r.room_id
                r.exported_area_m2 = round(float(row.get("area_m2") or 0.0), 2)
                adj_raw = (row.get("adjacent_room_ids") or "").strip()
                adj_list = [a for a in re.split(r"[;,\s]+", adj_raw) if a]
                r.exported_adjacent_count = len(adj_list)
                r.exported_shared_wall_m2 = round(float(row.get("shared_wall_m2") or 0.0), 2)
                zero_adj_note = "导出模型无相邻共墙房间（可能与邻室隔墙未配对）"
                if r.status == "added" and r.exported_adjacent_count == 0:
                    if zero_adj_note not in r.review_reasons:
                        r.review_reasons.append(zero_adj_note)
                elif zero_adj_note in r.review_reasons and (r.exported_adjacent_count or 0) > 0:
                    r.review_reasons.remove(zero_adj_note)

    def _write_workbench_dxf(self, dxf_path: Path) -> None:
        doc = ezdxf.readfile(self.base_copy_dxf)
        msp = doc.modelspace()
        to_delete = [
            e for e in list(msp)
            if e.dxf.layer.upper() in ("IES_ROOMS", "IES_VOID", "IES_REVIEW", "03_ROOM_NAMES")
        ]
        for e in to_delete:
            msp.delete_entity(e)

        doc.ezdxf_metadata()["CAD2IES_HEIGHT_M"] = str(self.height_m)
        doc.ezdxf_metadata()["CAD2IES_SNAP_WALL_MM"] = f"{self.snap_wall_mm:g}"
        doc.ezdxf_metadata()["CAD2IES_ORIGIN_M"] = self.origin_str
        doc.ezdxf_metadata()["CAD2IES_FLOOR_LABEL"] = self.floor_label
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
            r.poly_sig = cad2ies._poly_sig(poly)
            frame = msp.add_lwpolyline(list(poly.exterior.coords)[:-1], close=True, dxfattribs={"layer": "IES_ROOMS"})
            xdata = []
            if r.auto_sig and r.status == "auto":
                xdata.append((1000, f"AUTO:{r.auto_sig}"))
            if r.auto_id and r.status == "auto":
                xdata.append((1000, f"ID:{r.auto_id}"))
            if not r.labels and r.name:
                xdata.append((1000, r.name))
            xdata.append((1000, f"{'BV' if r.is_boundary_verified else 'BU'}:{r.poly_sig}"))
            if xdata:
                frame.set_xdata("CAD2IES", xdata)
            for ring in poly.interiors:
                if "IES_VOID" not in doc.layers:
                    doc.layers.add("IES_VOID", color=6)
                msp.add_lwpolyline(list(ring.coords)[:-1], close=True, dxfattribs={"layer": "IES_VOID"})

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

    def _save_and_export(self, run_export: bool = True) -> Dict[str, Any]:
        """Write a new exclusive rev_NNN copy via staging and promote only on valid export (#26)."""
        rev_tag, rev_dir = self._allocate_revision_dir()
        base_stem = re.sub(r"_rev_\d+$", "", self.src_dxf.stem.removesuffix("_edit_rooms"))
        dxf_name = f"{base_stem}_{rev_tag}_edit_rooms.dxf"

        staging_dir = rev_dir / "_staging"
        staging_dir.mkdir(parents=True, exist_ok=True)
        staged_dxf = staging_dir / dxf_name
        self._write_workbench_dxf(staged_dxf)

        export_info: Dict[str, Any] = {
            "edit_dxf": "",
            "version": rev_tag,
            "revision_dir": str(rev_dir),
            "exported": False,
        }

        if run_export:
            staged_exp = staging_dir / "export"
            rc = cad2ies.main([str(staged_dxf), "--mode", "rooms", "--out", str(staged_exp)])
            mf_path = staged_exp / "run_manifest.json"
            mf = json.loads(mf_path.read_text(encoding="utf-8")) if mf_path.exists() else {}
            if rc != 0 or mf.get("status") != "OK":
                # Keep previous published version intact; do NOT promote broken staging!
                failed_dir = self.out_dir / f"_failed_{rev_tag}_{time.time_ns()}"
                try:
                    rev_dir.rename(failed_dir)
                except OSError:
                    pass
                return {
                    "exported": False,
                    "failed": True,
                    "version": rev_tag,
                    "exit_code": rc,
                    "status": mf.get("status", "EXPORT_FAILED"),
                    "message": "导出校验未通过，已保留上一个成功版本不变。",
                }

            # Promote staged DXF and export cleanly into rev_NNN/
            final_dxf = rev_dir / dxf_name
            final_exp = rev_dir / "export"
            staged_dxf.replace(final_dxf)
            staged_exp.replace(final_exp)
            shutil.rmtree(staging_dir, ignore_errors=True)

            # Sync real exported model metrics & review_labels.csv
            self._sync_export_room_metrics(final_exp)
            rev_csv = final_exp / mf["review_labels_csv"] if mf.get("review_labels_csv") else None
            if rev_csv and rev_csv.exists():
                with rev_csv.open(encoding="utf-8-sig", newline="") as f:
                    self.review_items = [
                        {
                            "floor": self.floor_label,
                            "model_floor": row["floor"],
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
                "edit_dxf": str(final_dxf),
                "exported": True,
                "exit_code": rc,
                "export_dir": str(final_exp),
                "status": mf.get("status", "OK"),
                "published_files": mf.get("published_files", []),
                "review_labels_count": mf.get("review_labels_count", len(self.review_items)),
            })
        else:
            final_dxf = rev_dir / dxf_name
            staged_dxf.replace(final_dxf)
            shutil.rmtree(staging_dir, ignore_errors=True)
            export_info["edit_dxf"] = str(final_dxf)

        # Persist workbench_state.json for reopen traceability (#26/#28)
        state_record = {
            "revision": rev_tag,
            "saved_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "source_name": self.src_dxf.name,
            "source_sha256": self.src_sha256,
            "floor": self.floor_label,
            "model_floor": self.model_floor,
            "height_m": self.height_m,
            "edit_dxf": str(final_dxf),
            "edit_total_area_m2": round(sum(r.polygon.area for r in self.rooms), 2),
            "exported_total_area_m2": self.exported_total_area_m2,
            "rooms": [
                {
                    "room_id": r.room_id,
                    "name": r.name,
                    "status": r.status,
                    "poly_sig": r.poly_sig,
                    "edit_area_m2": round(r.polygon.area, 2),
                    "exported_area_m2": r.exported_area_m2,
                    "exported_adjacent_count": r.exported_adjacent_count,
                    "exported_shared_wall_m2": r.exported_shared_wall_m2,
                    "boundary_verified": r.is_boundary_verified,
                    "verified_sig": r.verified_sig,
                    "review_reasons": list(r.review_reasons),
                    "batch_eligible": r.is_batch_eligible,
                }
                for r in self.rooms
            ],
        }
        (rev_dir / "workbench_state.json").write_text(
            json.dumps(state_record, ensure_ascii=False, indent=2), encoding="utf-8"
        )

        self.version += 1
        self.last_revision_tag = rev_tag
        self.last_saved_dxf = final_dxf
        self.last_export = export_info
        self.existing_revisions = self._scan_existing_revisions()
        return export_info

    def confirm_candidate(
        self,
        polygon_coords: Sequence[Sequence[float]],
        holes: Sequence[Sequence[Sequence[float]]] = (),
        name: str = "",
        run_export: bool = True,
        boundary_verified: bool = False,
        review_reasons: Sequence[str] = (),
    ) -> Dict[str, Any]:
        """Confirm a candidate room: validate no overlap, push Undo snapshot, save exclusive rev_NNN & re-export."""
        try:
            poly = Polygon(
                [(float(x), float(y)) for x, y in polygon_coords],
                [[(float(x), float(y)) for x, y in h] for h in holes],
            )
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

        snap = self._snapshot()
        self.history.append(snap)
        final_name = (name or "").strip() or f"Room_{len(self.rooms) + 1}"
        inside_labels = [t for t, lpt in self.labels if poly.covers(lpt) or poly.distance(lpt) <= 0.08]
        if final_name not in inside_labels:
            rp = poly.representative_point()
            self.labels.append((final_name, rp))
            inside_labels.append(final_name)

        uniq_labels = list(dict.fromkeys(inside_labels))
        reasons = list(dict.fromkeys(str(x) for x in review_reasons if str(x).strip()))
        if len(uniq_labels) > 1 and not any("多" in x and "房名" in x for x in reasons):
            reasons.append(f"一框覆盖多房名（{' / '.join(uniq_labels)}）")
        if not boundary_verified and not reasons:
            reasons.append("已覆盖房名，但边界尚未勾选「边界已核对」")

        psig = cad2ies._poly_sig(poly)
        new_room = WorkbenchRoom(
            name=final_name,
            polygon=poly,
            room_id="",
            auto_sig="",
            auto_id="",
            status="added",
            labels=uniq_labels,
            poly_sig=psig,
            boundary_verified=bool(boundary_verified),
            verified_sig=psig if boundary_verified else "",
            review_reasons=reasons,
        )
        self.rooms.append(new_room)
        self._invalidate_cache()
        export_info = self._save_and_export(run_export=run_export)
        if export_info.get("failed"):
            # Roll back in-memory mutation if staged export failed (#26)
            self.history.pop()
            self.rooms = snap["rooms"]
            self.labels = snap["labels"]
            self.extra_bridges = snap["extra_bridges"]
            self.ignored_seals = snap["ignored_seals"]
            self.exported_total_area_m2 = snap["exported_total_area_m2"]
            self._invalidate_cache()
            self.review_items = self._compute_review_items()
            return {"status": "EXPORT_FAILED", "message": export_info.get("message", "导出失败"), "export": export_info}

        return {
            "status": "OK",
            "room_name": final_name,
            "area_m2": round(poly.area, 2),
            "boundary_verified": new_room.is_boundary_verified,
            "batch_eligible": new_room.is_batch_eligible,
            "review_reasons": list(new_room.review_reasons),
            "export": export_info,
        }

    def set_boundary_verified(
        self,
        index: int,
        verified: bool = True,
        run_export: bool = False,
    ) -> Dict[str, Any]:
        """Explicitly mark/unmark a room as boundary-verified (persists to rev_NNN & workbench_state.json, #28)."""
        if not (0 <= index < len(self.rooms)):
            return {"status": "OUT_OF_RANGE", "message": "房间索引无效。"}
        snap = self._snapshot()
        self.history.append(snap)
        r = self.rooms[index]
        r.poly_sig = cad2ies._poly_sig(r.polygon)
        if verified:
            r.boundary_verified = True
            r.verified_sig = r.poly_sig
            # Clear soft "unverified" prompts, keeping only genuine multi-label conflict if still present
            r.review_reasons = [
                x for x in r.review_reasons
                if "一框覆盖多房名" in x
            ]
        else:
            r.boundary_verified = False
            r.verified_sig = ""
            if "边界待人工核对" not in r.review_reasons:
                r.review_reasons.append("边界待人工核对")
        export_info = self._save_and_export(run_export=run_export)
        if export_info.get("failed"):
            self.history.pop()
            self.rooms = snap["rooms"]
            self.labels = snap["labels"]
            self.extra_bridges = snap["extra_bridges"]
            self.ignored_seals = snap["ignored_seals"]
            self.exported_total_area_m2 = snap["exported_total_area_m2"]
            self._invalidate_cache()
            return {"status": "EXPORT_FAILED", "message": export_info.get("message", "保存失败"), "export": export_info}
        return {
            "status": "OK",
            "room_name": r.name,
            "boundary_verified": r.is_boundary_verified,
            "batch_eligible": r.is_batch_eligible,
            "export": export_info,
        }

    def delete_room(self, index: int, run_export: bool = True) -> Dict[str, Any]:
        if not (0 <= index < len(self.rooms)):
            return {"status": "OUT_OF_RANGE", "message": "房间索引无效。"}
        snap = self._snapshot()
        self.history.append(snap)
        removed = self.rooms.pop(index)
        self._invalidate_cache()
        export_info = self._save_and_export(run_export=run_export)
        if export_info.get("failed"):
            self.history.pop()
            self.rooms = snap["rooms"]
            self.labels = snap["labels"]
            self.extra_bridges = snap["extra_bridges"]
            self.ignored_seals = snap["ignored_seals"]
            self.exported_total_area_m2 = snap["exported_total_area_m2"]
            self._invalidate_cache()
            self.review_items = self._compute_review_items()
            return {"status": "EXPORT_FAILED", "message": export_info.get("message", "导出失败"), "export": export_info}
        return {"status": "OK", "removed": removed.name, "export": export_info}

    def undo(self, run_export: bool = True) -> Dict[str, Any]:
        if not self.history:
            return {"status": "EMPTY", "message": "没有可撤销的操作。"}
        cur = self._snapshot()
        snap = self.history.pop()
        self.rooms = snap["rooms"]
        self.labels = snap["labels"]
        self.extra_bridges = snap["extra_bridges"]
        self.ignored_seals = snap["ignored_seals"]
        self.exported_total_area_m2 = snap["exported_total_area_m2"]
        self._invalidate_cache()
        export_info = self._save_and_export(run_export=run_export)
        if export_info.get("failed"):
            self.history.append(snap)
            self.rooms = cur["rooms"]
            self.labels = cur["labels"]
            self.extra_bridges = cur["extra_bridges"]
            self.ignored_seals = cur["ignored_seals"]
            self.exported_total_area_m2 = cur["exported_total_area_m2"]
            self._invalidate_cache()
            return {"status": "EXPORT_FAILED", "message": export_info.get("message", "撤销重导失败"), "export": export_info}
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

        edit_total = round(sum(r.polygon.area for r in self.rooms), 2)
        boundary_review_items = self._compute_boundary_review_items()
        return {
            "source_name": self.src_dxf.name,
            "source_sha256": self.src_sha256[:12],
            "session_mode": self.session_mode,
            "parent_revision": self.parent_revision,
            "existing_revisions": self.existing_revisions,
            "floor": self.floor_label,
            "model_floor": self.model_floor,
            "height_m": self.height_m,
            "bounds": bounds,
            "version": self.version,
            "last_revision": self.last_revision_tag,
            "can_undo": len(self.history) > 0,
            "history_depth": len(self.history),
            "walls": [_coords_2d(ls) + [[round(ls.coords[-1][0], 4), round(ls.coords[-1][1], 4)]] for ls in self.walls if len(ls.coords) >= 2],
            "openings": [_coords_2d(ls) + [[round(ls.coords[-1][0], 4), round(ls.coords[-1][1], 4)]] for ls in self.openings if len(ls.coords) >= 2],
            "voids": [_coords_2d(v.exterior) for v in self.voids],
            "labels": [{"text": t, "x": round(p.x, 3), "y": round(p.y, 3)} for t, p in self.labels],
            "extra_bridges": [[[round(b.coords[0][0], 3), round(b.coords[0][1], 3)], [round(b.coords[-1][0], 3), round(b.coords[-1][1], 3)]] for b in self.extra_bridges],
            "ignored_seal_count": len(self.ignored_seals),
            "rooms": [
                {
                    "index": i,
                    "room_id": r.room_id,
                    "name": r.name,
                    "area_m2": round(r.polygon.area, 2),
                    "exported_area_m2": r.exported_area_m2,
                    "exported_adjacent_count": r.exported_adjacent_count,
                    "exported_shared_wall_m2": r.exported_shared_wall_m2,
                    "status": r.status,
                    "boundary_verified": r.is_boundary_verified,
                    "batch_eligible": r.is_batch_eligible,
                    "review_reasons": list(r.review_reasons),
                    "cx": round(r.polygon.representative_point().x, 3),
                    "cy": round(r.polygon.representative_point().y, 3),
                    "coords": _coords_2d(r.polygon.exterior),
                    "holes": [_coords_2d(ring) for ring in r.polygon.interiors],
                }
                for i, r in enumerate(self.rooms)
            ],
            "review_items": self.review_items,
            "boundary_review_items": boundary_review_items,
            "total_area_m2": edit_total,
            "edit_total_area_m2": edit_total,
            "exported_total_area_m2": self.exported_total_area_m2,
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
  #sidebar { width: 370px; background: #1c2432; border-right: 1px solid #2b3648; display: flex; flex-direction: column; }
  #header { padding: 11px 14px; border-bottom: 1px solid #2b3648; }
  #header h1 { font-size: 15px; font-weight: 600; margin-bottom: 4px; }
  #stats { font-size: 11.5px; color: #9fb0c8; line-height: 1.55; }
  .mode-pill { display: inline-block; padding: 1px 6px; border-radius: 3px; font-size: 10.5px; margin-top: 3px; background: #263349; color: #93c5fd; }
  .panel { padding: 10px 14px; border-bottom: 1px solid #2b3648; font-size: 12px; }
  .panel-title { font-weight: 600; color: #cbd6e6; margin-bottom: 6px; display: flex; justify-content: space-between; align-items: center; }
  .btn-row { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 6px; }
  button { background: #293548; color: #e6edf5; border: 1px solid #3c4d66; border-radius: 4px; padding: 5px 8px; font-size: 11.5px; cursor: pointer; }
  button:hover { background: #364761; }
  button.active { background: #2b7de9; border-color: #4d97f5; color: #fff; }
  button.primary { background: #1f8a52; border-color: #2fb36d; color: #fff; font-weight: 600; }
  button.primary:hover { background: #25a362; }
  button.warn-btn { background: #7c4a12; border-color: #d97706; color: #fef3c7; }
  button:disabled { opacity: 0.45; cursor: not-allowed; }
  select, input[type=text] { background: #141923; color: #e6edf5; border: 1px solid #3c4d66; border-radius: 4px; padding: 5px 8px; font-size: 12px; width: 100%; }
  #candidate-box { display: none; background: #16263a; border: 1px solid #3b82f6; border-radius: 6px; padding: 10px; margin-top: 6px; max-height: 360px; overflow-y: auto; }
  #candidate-box .warn { color: #fbbf24; margin-top: 4px; line-height: 1.45; font-size: 11.5px; }
  .cand-tabs { display: flex; flex-wrap: wrap; gap: 4px; margin-bottom: 7px; }
  .cand-pill { font-size: 11px; padding: 3px 7px; border-radius: 4px; background: #1e2d42; border: 1px solid #3b5375; cursor: pointer; }
  .cand-pill.active { background: #2563eb; border-color: #93c5fd; color: #fff; font-weight: 600; }
  .scroll-list { flex: 1; overflow-y: auto; padding: 6px 10px; }
  .list-item { padding: 6px 8px; border-radius: 4px; cursor: pointer; font-size: 12px; display: flex; justify-content: space-between; align-items: center; gap: 6px; margin-bottom: 3px; }
  .list-item:hover { background: #263144; }
  .badge { font-size: 10px; padding: 1px 6px; border-radius: 3px; white-space: nowrap; }
  .badge.red { background: #6b2424; color: #ffb3b3; }
  .badge.amber { background: #6b4514; color: #fde68a; }
  .badge.green { background: #224a35; color: #9be8a8; }
  .badge.cyan { background: #17495e; color: #8ae4ff; }
  #canvas-wrap { flex: 1; position: relative; background: #0f141d; }
  svg { width: 100%; height: 100%; display: block; cursor: crosshair; user-select: none; }
  #hud { position: absolute; left: 14px; top: 14px; background: rgba(20,25,35,0.92); border: 1px solid #2b3648; border-radius: 6px; padding: 8px 12px; font-size: 12px; max-width: 520px; line-height: 1.5; pointer-events: none; }
  #legend { position: absolute; right: 14px; bottom: 14px; background: rgba(20,25,35,0.88); border: 1px solid #2b3648; border-radius: 6px; padding: 7px 10px; font-size: 11px; display: flex; gap: 10px; flex-wrap: wrap; }
  .lg { display: inline-flex; align-items: center; gap: 4px; }
  .sw { width: 10px; height: 10px; border-radius: 2px; display: inline-block; }
  .tab-row { display: flex; border-bottom: 1px solid #2b3648; }
  .tab { flex: 1; text-align: center; padding: 7px 4px; font-size: 11.5px; cursor: pointer; background: #19202d; color: #9fb0c8; border: none; border-radius: 0; }
  .tab.active { background: #263349; color: #fff; font-weight: 600; border-bottom: 2px solid #4d97f5; }
  .verify-row { display: flex; align-items: center; gap: 6px; margin: 6px 0; font-size: 11.5px; color: #dbeafe; cursor: pointer; }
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
      <button onclick="clearBridges()">清封口边</button>
      <button id="btn-clear-seals" onclick="clearIgnoredSeals()" style="display:none;">恢复撤掉的封口</button>
    </div>
    <div style="margin-top:4px;">
      <label style="font-size:11px;color:#9fb0c8;">门洞封口半径：</label>
      <select id="sel-close" style="margin-top:3px;">
        <option value="0">自动多候选对比（推荐，含 600 mm）</option>
        <option value="300">紧贴墙线 (300 mm)</option>
        <option value="600">普通门洞 (600 mm)</option>
        <option value="1000">宽门洞 / 走廊 (1000 mm)</option>
        <option value="1400">大开口 (1400 mm)</option>
      </select>
    </div>
    <div id="candidate-box">
      <div style="font-weight:600;color:#93c5fd;margin-bottom:5px;">候选房框对比与局部修正</div>
      <div id="cand-tabs" class="cand-tabs"></div>
      <div id="cand-info" style="font-size:11.5px;line-height:1.5;margin-bottom:6px;"></div>
      <div class="btn-row">
        <button id="btn-append" onclick="setTool(TOOL==='append'?'pick':'append')">追加相邻片段</button>
        <button id="btn-rmseal" onclick="setTool(TOOL==='rmseal'?'pick':'rmseal')">点橙块撤误封线</button>
      </div>
      <input type="text" id="cand-name" placeholder="输入房间名称" style="margin-bottom:4px;">
      <label class="verify-row">
        <input type="checkbox" id="chk-verified">
        <span>我已核对边界（可参与后续跨层同步）</span>
      </label>
      <div class="btn-row" style="margin-bottom:0;">
        <button class="primary" onclick="confirmCandidate()">确认补框并重导</button>
        <button onclick="cancelCandidate()">取消</button>
      </div>
    </div>
  </div>
  <div class="tab-row">
    <button id="tab-rev" class="tab active" onclick="showTab('rev')">漏框 (<span id="cnt-rev">0</span>)</button>
    <button id="tab-bv" class="tab" onclick="showTab('bv')">待核对边界 (<span id="cnt-bv">0</span>)</button>
    <button id="tab-rm" class="tab" onclick="showTab('rm')">房间 (<span id="cnt-rm">0</span>)</button>
  </div>
  <div id="list-rev" class="scroll-list"></div>
  <div id="list-bv" class="scroll-list" style="display:none;"></div>
  <div id="list-rm" class="scroll-list" style="display:none;"></div>
</div>

<div id="canvas-wrap">
  <svg id="svg" xmlns="http://www.w3.org/2000/svg"></svg>
  <div id="hud">提示：点击左侧红圈定位；在空白走道/房间内部点一下自动对比多档候选框。滚轮缩放，右键或按住 Shift 拖拽平移。</div>
  <div id="legend">
    <span class="lg"><span class="sw" style="background:#34d399;"></span>已核对框</span>
    <span class="lg"><span class="sw" style="background:#f59e0b;"></span>边界待核对</span>
    <span class="lg"><span class="sw" style="background:#3b82f6;"></span>候选共有</span>
    <span class="lg"><span class="sw" style="background:#a855f7;"></span>候选独有差异</span>
    <span class="lg"><span class="sw" style="background:#fb923c;"></span>临时封门洞</span>
    <span class="lg"><span class="sw" style="background:#f87171;"></span>漏框红圈</span>
  </div>
</div>

<script>
let STATE = null;
let TOOL = 'pick'; // 'pick' | 'bridge' | 'append' | 'rmseal'
let PROPOSAL = null; // full response with candidates[]
let ACTIVE_IDX = 0;
let BRIDGE_P1 = null;
let VB = {x: 0, y: 0, w: 40, h: 30};
let DRAG = null;

const svg = document.getElementById('svg');

function activeCand() {
  if (!PROPOSAL || !PROPOSAL.candidates || !PROPOSAL.candidates.length) return null;
  return PROPOSAL.candidates[ACTIVE_IDX] || PROPOSAL.candidates[0];
}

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
  const ba = document.getElementById('btn-append');
  const br = document.getElementById('btn-rmseal');
  if (ba) ba.classList.toggle('active', t === 'append');
  if (br) br.classList.toggle('active', t === 'rmseal');
  const msgs = {
    pick: '点选补框模式：在漏框区域内部点击一下即可自动对比多档候选框。',
    bridge: '补封口边模式：在开口两端依次点击两点，画一条临时封口线（不会改原图）。',
    append: '追加相邻片段模式：点击走道被截断的相邻空段，校验无穿墙后合并到当前候选。',
    rmseal: '撤误封线模式：点击造成截断的橙色临时封口块，撤掉它并自动重算候选。',
  };
  setHud(msgs[t] || '');
  render();
}

function showTab(which) {
  for (const k of ['rev', 'bv', 'rm']) {
    document.getElementById('tab-' + k).classList.toggle('active', which === k);
    document.getElementById('list-' + k).style.display = which === k ? 'block' : 'none';
  }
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

// #27: Exact screen -> CAD world conversion via SVG getScreenCTM().inverse()
function clientToWorld(cx, cy) {
  const ctm = svg.getScreenCTM();
  if (!ctm) {
    const rect = svg.getBoundingClientRect();
    const sx = (cx - rect.left) / Math.max(rect.width, 1);
    const sy = (cy - rect.top) / Math.max(rect.height, 1);
    return [VB.x + sx * VB.w, -(VB.y + sy * VB.h)];
  }
  const pt = new DOMPoint(cx, cy).matrixTransform(ctm.inverse());
  return [pt.x, -pt.y];
}

function polyPath(ext, holes=[]) {
  const ringStr = pts => 'M ' + pts.map(p => `${p[0]} ${-p[1]}`).join(' L ') + ' Z';
  let d = ringStr(ext);
  for (const h of holes) d += ' ' + ringStr(h);
  return d;
}

function pointInRing(x, y, ring) {
  let inside = false;
  for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
    const xi = ring[i][0], yi = ring[i][1], xj = ring[j][0], yj = ring[j][1];
    if (((yi > y) !== (yj > y)) && (x < (xj - xi) * (y - yi) / ((yj - yi) || 1e-12) + xi)) inside = !inside;
  }
  return inside;
}

function render() {
  if (!STATE) return;
  const s = STATE;
  const modeLabel = s.session_mode === 'continue_revision'
    ? `继续编辑 (${s.parent_revision})`
    : (s.session_mode === 'new_branch_from_source' ? `原图新建版本（保留历史 ${s.existing_revisions.length} 版）` : '原图首次新建版本');
  const expAreaStr = s.exported_total_area_m2 != null ? ` · 导出模型 ${s.exported_total_area_m2} m²` : '';
  document.getElementById('stats').innerHTML =
    `${s.source_name} | 楼层 <b>${s.floor}</b> (模型层 ${s.model_floor}) | 层高 ${s.height_m}m<br>` +
    `房间 ${s.rooms.length} 间 · 编辑框 ${s.edit_total_area_m2} m²${expAreaStr}<br>` +
    `漏框 <b>${s.review_items.length}</b> · 边界待核对 <b>${s.boundary_review_items.length}</b>` +
    `<br><span class="mode-pill">${modeLabel}${s.last_revision ? ' → 最新 ' + s.last_revision : ''}</span>`;
  document.getElementById('btn-undo').disabled = !s.can_undo;
  document.getElementById('btn-clear-seals').style.display = s.ignored_seal_count > 0 ? 'inline-block' : 'none';
  document.getElementById('cnt-rev').textContent = s.review_items.length;
  document.getElementById('cnt-bv').textContent = s.boundary_review_items.length;
  document.getElementById('cnt-rm').textContent = s.rooms.length;

  // Uncovered / multi-label room names
  const lr = document.getElementById('list-rev');
  if (!s.review_items.length) {
    lr.innerHTML = '<div style="padding:12px;color:#86efac;font-size:12px;">全部房名已覆盖（0 处漏框）。请切换「待核对边界」确认边界质量。</div>';
  } else {
    lr.innerHTML = s.review_items.map((it, i) =>
      `<div class="list-item" onclick="focusReview(${i})">` +
      `<span><b>${it.label}</b> <span style="color:#9fb0c8;">(${it.floor})</span></span>` +
      `<span class="badge red">${it.status==='UNCOVERED'?'漏框':it.status}</span></div>`
    ).join('');
  }

  // Boundary unverified items (#28)
  const lbv = document.getElementById('list-bv');
  if (!s.boundary_review_items.length) {
    lbv.innerHTML = '<div style="padding:12px;color:#86efac;font-size:12px;">全部房间边界均已核对！</div>';
  } else {
    lbv.innerHTML = s.boundary_review_items.map(it =>
      `<div class="list-item" onclick="zoomTo(${it.x_m},${it.y_m},14)">` +
      `<div><b>${it.label}</b> <span style="color:#9fb0c8;">${it.area_m2}m²</span>` +
      `<div style="font-size:10.5px;color:#fcd34d;">${(it.reasons||[]).join('；')}</div></div>` +
      `<button style="padding:2px 6px;font-size:10.5px;" onclick="event.stopPropagation();verifyRoom(${it.room_index},true)">已核对</button></div>`
    ).join('');
  }

  // Room list
  const lm = document.getElementById('list-rm');
  lm.innerHTML = s.rooms.map(r => {
    const badgeCls = !r.boundary_verified ? 'amber' : (r.status === 'added' ? 'cyan' : 'green');
    const badgeTxt = !r.boundary_verified ? '待核对' : (r.status === 'added' ? '已核对' : '已有');
    const expStr = r.exported_area_m2 != null ? ` / 导${r.exported_area_m2}` : '';
    return `<div class="list-item" onclick="zoomTo(${r.cx},${r.cy},12)">` +
      `<span>${r.name} <span style="color:#9fb0c8;">${r.area_m2}${expStr}m²</span></span>` +
      `<span><span class="badge ${badgeCls}">${badgeTxt}</span> ` +
      `<button style="padding:1px 5px;font-size:10px;" onclick="event.stopPropagation();delRoom(${r.index},'${r.name.replace(/'/g,'')}')">删</button></span></div>`;
  }).join('');

  // Render SVG layers
  let out = [];
  for (const w of s.walls) {
    out.push(`<polyline points="${w.map(p=>`${p[0]},${-p[1]}`).join(' ')}" fill="none" stroke="#64748b" stroke-width="0.06"/>`);
  }
  for (const op of s.openings) {
    out.push(`<polyline points="${op.map(p=>`${p[0]},${-p[1]}`).join(' ')}" fill="none" stroke="#38bdf8" stroke-width="0.05" stroke-opacity="0.7"/>`);
  }
  for (const r of s.rooms) {
    const fill = !r.boundary_verified ? 'rgba(245,158,11,0.25)' : (r.status === 'added' ? 'rgba(34,211,238,0.28)' : 'rgba(52,211,153,0.22)');
    const stroke = !r.boundary_verified ? '#f59e0b' : (r.status === 'added' ? '#22d3ee' : '#34d399');
    out.push(`<path d="${polyPath(r.coords, r.holes)}" fill="${fill}" fill-rule="evenodd" stroke="${stroke}" stroke-width="0.09"/>`);
  }
  for (const b of s.extra_bridges) {
    out.push(`<line x1="${b[0][0]}" y1="${-b[0][1]}" x2="${b[1][0]}" y2="${-b[1][1]}" stroke="#facc15" stroke-width="0.14" stroke-dasharray="0.3 0.15"/>`);
  }
  if (BRIDGE_P1) {
    out.push(`<circle cx="${BRIDGE_P1[0]}" cy="${-BRIDGE_P1[1]}" r="0.2" fill="#facc15"/>`);
  }
  // Candidate preview + multi-candidate diff overlay (#28)
  const cand = activeCand();
  if (cand) {
    if (PROPOSAL.candidates.length > 1) {
      // Draw faint outlines of other candidates so user sees full divergence envelope
      PROPOSAL.candidates.forEach((c, idx) => {
        if (idx !== ACTIVE_IDX) {
          out.push(`<path d="${polyPath(c.polygon, c.holes)}" fill="rgba(168,85,247,0.12)" fill-rule="evenodd" stroke="#c084fc" stroke-width="0.09" stroke-dasharray="0.35 0.2"/>`);
        }
      });
    }
    out.push(`<path d="${polyPath(cand.polygon, cand.holes)}" fill="rgba(59,130,246,0.34)" fill-rule="evenodd" stroke="#60a5fa" stroke-width="0.15"/>`);
    for (const u of (cand.unique_polygons || [])) {
      out.push(`<path d="${polyPath(u)}" fill="rgba(168,85,247,0.28)" stroke="#c084fc" stroke-width="0.09" stroke-dasharray="0.22 0.12"/>`);
    }
    for (const seal of (cand.temp_seals || [])) {
      out.push(`<path d="${polyPath(seal)}" fill="rgba(251,146,60,0.48)" stroke="#fb923c" stroke-width="0.09" stroke-dasharray="0.2 0.1"/>`);
    }
  }
  for (const lb of s.labels) {
    out.push(`<text x="${lb.x}" y="${-lb.y}" fill="#fde047" font-size="0.42" text-anchor="middle" pointer-events="none">${lb.text}</text>`);
  }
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

function selectCandidate(idx) {
  ACTIVE_IDX = idx;
  showCandidateUI();
  render();
}

function showCandidateUI() {
  const box = document.getElementById('candidate-box');
  const cand = activeCand();
  if (!cand) { box.style.display = 'none'; return; }
  box.style.display = 'block';
  const tabs = document.getElementById('cand-tabs');
  if (PROPOSAL.candidates.length > 1) {
    tabs.innerHTML = PROPOSAL.candidates.map((c, i) =>
      `<span class="cand-pill ${i===ACTIVE_IDX?'active':''}" onclick="selectCandidate(${i})">` +
      `${c.close_mm_used}mm · ${c.area_m2}m²${c.covered_labels.length>1?' ⚠多名':''}</span>`
    ).join('');
  } else {
    tabs.innerHTML = '';
  }
  document.getElementById('cand-name').value = cand.suggested_name || '';
  document.getElementById('chk-verified').checked = !(cand.warnings && cand.warnings.length);
  const lbls = cand.covered_labels.length ? cand.covered_labels.join(' / ') : '无';
  let info =
    `面积: <b>${cand.area_m2} m²</b> | 封口半径: ${cand.close_mm_used} mm | 临时封口: ${cand.temp_seal_count} 处<br>` +
    `覆盖房名: ${lbls} | 贴靠邻室: ${cand.adjacent_count} (隔墙邻近 ${cand.nearby_count})`;
  if (cand.warnings && cand.warnings.length) {
    info += `<div class="warn">⚠ ${cand.warnings.join('<br>⚠ ')}</div>`;
  }
  document.getElementById('cand-info').innerHTML = info;
}

function cancelCandidate() {
  PROPOSAL = null;
  ACTIVE_IDX = 0;
  setTool('pick');
  showCandidateUI();
  setHud('已取消候选框，未修改任何房间或磁盘文件。');
  render();
}

async function confirmCandidate() {
  const cand = activeCand();
  if (!cand) return;
  const name = document.getElementById('cand-name').value.trim();
  const boundary_verified = document.getElementById('chk-verified').checked;
  setHud('正在另存新版本（不覆盖旧版）并重新导出 GEM / CSV / Excel...');
  const res = await api('/api/confirm', {
    polygon: cand.polygon,
    holes: cand.holes,
    name,
    boundary_verified,
    review_reasons: boundary_verified ? [] : (cand.warnings || []),
  });
  if (res.status !== 'OK') {
    setHud('保存失败：' + (res.message || res.status));
    return;
  }
  PROPOSAL = null;
  ACTIVE_IDX = 0;
  setTool('pick');
  showCandidateUI();
  await reloadState(false);
  const bvTxt = res.boundary_verified ? '边界已核对' : '已记入「待核对边界」';
  setHud(`已另存 ${res.export.version}：补框「${res.room_name}」(${res.area_m2} m²，${bvTxt}) 并重导完成！`);
}

async function verifyRoom(idx, verified) {
  const res = await api('/api/verify_boundary', {index: idx, verified});
  if (res.status === 'OK') {
    await reloadState(false);
    setHud(`已更新「${res.room_name}」核对状态：${res.boundary_verified ? '边界已核对' : '待核对'}。`);
  }
}

async function doUndo() {
  setHud('正在撤销上一步并另存回滚版本...');
  const res = await api('/api/undo', {});
  PROPOSAL = null;
  ACTIVE_IDX = 0;
  showCandidateUI();
  await reloadState(false);
  setHud(res.status === 'OK' ? `已撤销，恢复至 ${res.restored_rooms} 间房并重算复核清单。` : (res.message || '无法撤销'));
}

async function delRoom(idx, nm) {
  if (!confirm(`确定删除房间「${nm}」吗？（会另存新版本，随时可撤销恢复）`)) return;
  await api('/api/delete', {index: idx});
  await reloadState(false);
  setHud(`已删除「${nm}」并另存新版本重导。`);
}

async function clearBridges() {
  await api('/api/clear_bridges', {});
  BRIDGE_P1 = null;
  await reloadState(false);
  setHud('已清除所有临时封口边。');
}

async function clearIgnoredSeals() {
  await api('/api/clear_ignored_seals', {});
  await reloadState(false);
  setHud('已恢复所有撤掉的临时封口块。');
}

async function reloadState(doReset=true) {
  STATE = await api('/api/state');
  if (doReset) resetView();
  render();
}

// #27: Exact CTM-based wheel zoom keeping pointer world position fixed under any aspect ratio
svg.addEventListener('wheel', e => {
  e.preventDefault();
  const [wx0, wy0] = clientToWorld(e.clientX, e.clientY);
  const f = e.deltaY > 0 ? 1.18 : 1 / 1.18;
  VB.w *= f;
  VB.h *= f;
  applyViewBox();
  const [wx1, wy1] = clientToWorld(e.clientX, e.clientY);
  VB.x += (wx0 - wx1);
  VB.y += (-wy0 - (-wy1));
  applyViewBox();
});

svg.addEventListener('contextmenu', e => e.preventDefault());
svg.addEventListener('mousedown', e => {
  if (e.button === 2 || e.button === 1 || e.shiftKey) {
    const ctm = svg.getScreenCTM();
    const inv = ctm ? ctm.inverse() : null;
    DRAG = {cx: e.clientX, cy: e.clientY, vx: VB.x, vy: VB.y, sx: inv ? inv.a : VB.w / Math.max(svg.clientWidth, 1), sy: inv ? inv.d : VB.h / Math.max(svg.clientHeight, 1)};
  }
});
window.addEventListener('mousemove', e => {
  if (!DRAG) return;
  VB.x = DRAG.vx - (e.clientX - DRAG.cx) * DRAG.sx;
  VB.y = DRAG.vy - (e.clientY - DRAG.cy) * DRAG.sy;
  applyViewBox();
});
window.addEventListener('mouseup', () => { DRAG = null; });
window.addEventListener('resize', () => { applyViewBox(); });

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
      setHud('封口边已添加！现在点一下封闭区域内部重算候选框。');
    }
    return;
  }
  if (TOOL === 'rmseal') {
    const cand = activeCand();
    if (!cand) { setTool('pick'); return; }
    const hit = (cand.temp_seals || []).find(s => pointInRing(wx, wy, s));
    if (!hit) {
      setHud('未点中橙色临时封口块，请放大后点在橙色区域内部。');
      return;
    }
    await api('/api/ignore_seal', {seal: hit});
    await reloadState(false);
    setTool('pick');
    if (PROPOSAL && PROPOSAL.click) {
      const closeVal = parseInt(document.getElementById('sel-close').value, 10) || null;
      const res = await api('/api/propose', {x: PROPOSAL.click[0], y: PROPOSAL.click[1], close_mm: closeVal});
      if (res.status === 'OK') { PROPOSAL = res; ACTIVE_IDX = res.active_index || 0; showCandidateUI(); }
    }
    setHud('已撤掉该误封块并重新计算候选框（真实墙线未改动）。');
    render();
    return;
  }
  if (TOOL === 'append') {
    const cand = activeCand();
    if (!cand) { setTool('pick'); return; }
    const closeVal = parseInt(document.getElementById('sel-close').value, 10) || null;
    setHud('正在校验墙线并尝试追加相邻片段...');
    const res = await api('/api/append_segment', {
      base_polygon: cand.polygon,
      base_holes: cand.holes,
      x: wx,
      y: wy,
      close_mm: closeVal,
    });
    if (res.status === 'OK') {
      PROPOSAL = res;
      ACTIVE_IDX = 0;
      showCandidateUI();
      setHud(`已追加相邻片段（+${res.added_area_m2} m²，现合计 ${res.area_m2} m²）。确认前不会写入磁盘。`);
    } else {
      setHud('未能追加：' + (res.message || res.status));
    }
    render();
    return;
  }
  const closeVal = parseInt(document.getElementById('sel-close').value, 10) || null;
  setHud('正在沿墙线多档封门洞并对比候选轮廓...');
  const res = await api('/api/propose', {x: wx, y: wy, close_mm: closeVal});
  if (res.status === 'OK') {
    PROPOSAL = res;
    ACTIVE_IDX = res.active_index || 0;
    showCandidateUI();
    const multiMsg = res.candidate_count > 1
      ? `发现 ${res.candidate_count} 个差异候选！可在左侧切换对比，并用「追加相邻片段 / 撤误封线 / 补封口边」修正。`
      : `已生成候选框「${res.suggested_name}」(${res.area_m2} m²)。`;
    setHud(multiMsg);
  } else {
    PROPOSAL = null;
    ACTIVE_IDX = 0;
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
            elif path == "/api/append_segment":
                res = session.append_segment(
                    body["base_polygon"],
                    body.get("base_holes", ()),
                    body["x"],
                    body["y"],
                    close_mm=body.get("close_mm"),
                )
            elif path == "/api/ignore_seal":
                res = session.ignore_seal(body["seal"])
            elif path == "/api/clear_ignored_seals":
                res = session.clear_ignored_seals()
            elif path == "/api/confirm":
                res = session.confirm_candidate(
                    body["polygon"],
                    holes=body.get("holes", ()),
                    name=body.get("name", ""),
                    boundary_verified=bool(body.get("boundary_verified", False)),
                    review_reasons=body.get("review_reasons", ()),
                )
            elif path == "/api/verify_boundary":
                res = session.set_boundary_verified(
                    int(body["index"]),
                    verified=bool(body.get("verified", True)),
                    run_export=bool(body.get("run_export", False)),
                )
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
    print(f"  源图只读保留: {session.src_dxf} (模式: {session.session_mode})")
    print(f"  输出目录: {session.out_dir} | 楼层 {session.floor_label} | 已有 {len(session.rooms)} 间 | 漏框 {len(session.review_items)} 处")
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
