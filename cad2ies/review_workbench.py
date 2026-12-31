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
from shapely.affinity import translate
from shapely.geometry import LineString, MultiPolygon, Point, Polygon
from shapely.ops import nearest_points, unary_union

import cad2ies

AUTO_RADII_MM: Tuple[int, ...] = (60, 150, 300, 450, 600, 750, 1000, 1200, 1500)
MIN_ROOM_AREA_M2: float = 1.0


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
    objective_risks: List[str] = field(default_factory=list)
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
        """Eligible for automatic cross-floor recommendation only when verified AND free of objective risks (#28)."""
        return bool(self.is_boundary_verified and not self.review_reasons and not self.objective_risks)


def _is_objective_risk(text: str) -> bool:
    s = str(text or "")
    return any(k in s for k in ("差异", "分叉", "多房名", "多个不同房名", "无共墙", "无相邻", "重叠"))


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


def _check_dir_writable(path: Path) -> Optional[str]:
    """Probe whether a directory can actually create & remove a file/dir (#30)."""
    probe_dir = path / f".write_probe_{time.time_ns()}"
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe_dir.mkdir(parents=False, exist_ok=False)
        probe_file = probe_dir / "ok"
        probe_file.write_text("ok", encoding="utf-8")
        probe_file.unlink()
        probe_dir.rmdir()
        return None
    except OSError as exc:
        try:
            shutil.rmtree(probe_dir, ignore_errors=True)
        except Exception:
            pass
        return f"{type(exc).__name__}: 目录不可写"


def _load_valid_sidecar_state(dxf_path: Path) -> Tuple[Optional[Dict[str, Any]], str]:
    """Load & validate per-file or sibling workbench_state.json (#31).

    Returns (state_dict_or_None, status_str) where status_str is one of:
      "OK" | "MISSING" | "CORRUPT" | "MISMATCH"
    """
    candidates = [
        dxf_path.with_suffix(".workbench_state.json"),
        dxf_path.parent / "workbench_state.json",
    ]
    found_path = next((p for p in candidates if p.exists()), None)
    if found_path is None:
        return None, "MISSING"
    try:
        data = json.loads(found_path.read_text(encoding="utf-8"))
    except Exception:
        return None, "CORRUPT"
    if not isinstance(data, dict) or not isinstance(data.get("rooms"), list):
        return None, "CORRUPT"
    recorded_dxf = str(data.get("edit_dxf") or "")
    recorded_name = str(data.get("edit_dxf_name") or (Path(recorded_dxf).name if recorded_dxf else ""))
    if recorded_name and recorded_name != dxf_path.name:
        return None, "MISMATCH"
    recorded_sha = str(data.get("edit_dxf_sha256") or "").strip().lower()
    if recorded_sha and recorded_sha != _file_sha256(dxf_path).lower():
        return None, "MISMATCH"
    return data, "OK"


class WorkbenchSession:
    """Stateful, non-destructive single-floor click-to-fill review session (testable headlessly)."""

    def __init__(
        self,
        edit_dxf: Path | str,
        out_dir: Optional[Path | str] = None,
        height_m: Optional[float] = None,
        floor_label: str = "",
        min_area_m2: Optional[float] = None,
    ) -> None:
        self.src_dxf = Path(edit_dxf).resolve()
        if not self.src_dxf.exists():
            raise FileNotFoundError(f"Edit DXF not found: {self.src_dxf}")
        self.src_sha256 = _file_sha256(self.src_dxf)

        # Detect if user opened a previously saved revision inside rev_NNN/ or handoff bundle (#26/#31)
        prior_state, self.sidecar_state_status = _load_valid_sidecar_state(self.src_dxf)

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
        # Inherit min_area_m2 from prior_state or DXF metadata unless caller explicitly specified one (#35)
        if min_area_m2 is not None:
            self.min_area_m2 = max(0.05, float(min_area_m2))
        elif prior_state and prior_state.get("min_area_m2") is not None:
            self.min_area_m2 = max(0.05, float(prior_state["min_area_m2"]))
        elif meta.get("CAD2IES_MIN_AREA_M2"):
            self.min_area_m2 = max(0.05, float(meta["CAD2IES_MIN_AREA_M2"]))
        else:
            self.min_area_m2 = MIN_ROOM_AREA_M2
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

        raw_room_polys: List[Tuple[Polygon, str, str, str, str, str, str, str, List[str]]] = []
        filtered_small_polys: List[Polygon] = []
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
                if p is not None:
                    if p.area < self.min_area_m2:
                        if p.area >= 0.05:
                            filtered_small_polys.append(p)
                        continue
                    auto_sig = man_sig = auto_id = fallback_name = bv_tag = bv_sig = br_sig = ""
                    xdata_risks: List[str] = []
                    if e.has_xdata("CAD2IES"):
                        for code, val in e.get_xdata("CAD2IES"):
                            if code != 1000:
                                continue
                            if val.startswith("AUTO:"):
                                auto_sig = val[5:]
                            elif val.startswith("MAN:"):
                                man_sig = val[4:]
                            elif val.startswith("ID:"):
                                auto_id = val[3:]
                            elif val.startswith("BV:"):
                                bv_tag, bv_sig = "BV", val[3:]
                            elif val.startswith("BU:"):
                                bv_tag, bv_sig = "BU", val[3:]
                            elif val.startswith("BR:"):
                                br_sig = val[3:]
                            elif val.startswith("RK:"):
                                xdata_risks.append(val[3:])
                            elif val.startswith("Room_"):
                                fallback_name = val
                    raw_room_polys.append((p, auto_sig, man_sig, auto_id, fallback_name, bv_tag, bv_sig, br_sig, xdata_risks))

        # Apply interior voids to parent room polygons
        for hole in self.voids:
            parents = [
                i for i, (p, _, _, _, _, _, _, _, _) in enumerate(raw_room_polys)
                if p.area > hole.area and p.contains(hole) and p.boundary.disjoint(hole)
            ]
            if parents:
                i = min(parents, key=lambda j: raw_room_polys[j][0].area)
                p, sig, msig, aid, fb, bvt, bvs, brs, xrk = raw_room_polys[i]
                raw_room_polys[i] = (p.difference(hole), sig, msig, aid, fb, bvt, bvs, brs, xrk)

        raw_room_polys.sort(key=lambda t: (-t[0].centroid.y, t[0].centroid.x))
        self._filtered_small_polys: List[Polygon] = list(filtered_small_polys)
        owner_polys = [t[0] for t in raw_room_polys] + filtered_small_polys
        owned_label_indices = {
            li for li, (_, lpt) in enumerate(self.labels)
            if any(op.covers(lpt) for op in owner_polys)
        }

        claimed_ids: List[str] = []
        retired_seen_ids: List[str] = []
        pending_rooms: List[Tuple[WorkbenchRoom, str]] = []
        sidecar_bv_conflict = False
        for idx, (poly, sig, msig, aid, fb, bvt, bvs, brs, xrk) in enumerate(raw_room_polys, start=1):
            nm, hits = cad2ies._pick_room_name(poly, self.labels, 0.15, fb or f"Room_{idx}", owned_label_indices=owned_label_indices)
            cur_sig = cad2ies._poly_sig(poly)
            pr = prior_by_sig.get(cur_sig)
            is_unmodified_auto = bool(sig and cur_sig == sig)
            is_unmodified_manual = bool(msig and cur_sig == msig)
            sig_matched_id = aid if (aid and (is_unmodified_auto or is_unmodified_manual)) else ""
            if aid and not sig_matched_id:
                retired_seen_ids.append(aid)
            preferred_id = ""
            if pr is not None:
                status = str(pr.get("status") or ("auto" if is_unmodified_auto else ("added" if is_unmodified_manual else "modified")))
                pr_b_ver = bool(pr.get("boundary_verified", False)) and str(pr.get("verified_sig") or "") == cur_sig
                reasons = list(pr.get("review_reasons") or [])
                obj_risks = list(dict.fromkeys(list(pr.get("objective_risks") or []) + list(xrk)))
                # #36: Legacy bundles without SHA-256 digest may still pair a swapped DXF (BU) with an old verified state (BV).
                # On any BV/BU vs sidecar conflict, conservatively stay unverified and warn clearly.
                bv_conflict = (
                    (bvt == "BU" and pr_b_ver)
                    or (bvt == "BV" and bvs == cur_sig and not pr_b_ver)
                )
                if bv_conflict:
                    sidecar_bv_conflict = True
                    b_ver, v_sig = False, ""
                    c_reason = "DXF 与配套状态文件的边界核对标记冲突，已保守重置为待核对"
                    c_risk = "DXF 内 BV/BU 标记与配套 workbench_state.json 冲突（疑似同名同版本文件混用），已保留待核对并禁止自动跨层推荐"
                    if c_reason not in reasons:
                        reasons.append(c_reason)
                    if c_risk not in obj_risks:
                        obj_risks.append(c_risk)
                else:
                    b_ver = pr_b_ver
                    v_sig = cur_sig if b_ver else ""
                exp_area = pr.get("exported_area_m2")
                exp_adj = pr.get("exported_adjacent_count")
                exp_sw = pr.get("exported_shared_wall_m2")
                preferred_id = str(pr.get("room_id") or "") or sig_matched_id
            elif bvt == "BV":
                status = "auto" if is_unmodified_auto else "added"
                obj_risks = list(dict.fromkeys(xrk))
                if bvs == cur_sig:
                    b_ver, v_sig, reasons = True, cur_sig, []
                    if brs == cur_sig and not obj_risks:
                        obj_risks.append("DXF 携带风险标记：该轮廓存在未修正的客观风险")
                    # #31: Standalone/corrupt/mismatched state file for a manual/added frame must NOT auto-select cross-floor targets!
                    if status != "auto" and self.sidecar_state_status != "OK":
                        state_msg = {
                            "MISSING": "缺少复核记录（未附带配套 workbench_state.json），默认不自动跨层推荐",
                            "CORRUPT": "配套复核状态文件已损坏，默认不自动跨层推荐",
                            "MISMATCH": "配套复核状态文件与当前 DXF 错配，默认不自动跨层推荐",
                        }.get(self.sidecar_state_status, "缺少有效复核记录，默认不自动跨层推荐")
                        if state_msg not in obj_risks:
                            obj_risks.append(state_msg)
                else:
                    b_ver, v_sig, reasons = False, "", ["轮廓已变更，需重新核对边界"]
                exp_area = exp_adj = exp_sw = None
                preferred_id = sig_matched_id
            elif bvt == "BU":
                status = "auto" if is_unmodified_auto else "added"
                b_ver, v_sig = False, ""
                reasons = ["轮廓已变更，需重新核对边界"] if (bvs and bvs != cur_sig) else ["边界待人工核对"]
                obj_risks = list(dict.fromkeys(xrk))
                if brs == cur_sig and not obj_risks:
                    obj_risks.append("DXF 携带风险标记：该轮廓存在未修正的客观风险")
                exp_area = exp_adj = exp_sw = None
                preferred_id = sig_matched_id
            else:
                # Fresh _edit_rooms.dxf: unmodified auto frames keep verified=True; externally edited frames need review
                if is_unmodified_auto:
                    status, b_ver, v_sig, reasons = "auto", True, cur_sig, []
                    preferred_id = aid
                elif is_unmodified_manual:
                    status, b_ver, v_sig, reasons = "added", False, "", ["手工框边界待核对"]
                    preferred_id = aid
                elif sig:
                    status, b_ver, v_sig, reasons = "modified", False, "", ["自动框轮廓已变动，需核对边界"]
                else:
                    status, b_ver, v_sig, reasons = "modified", False, "", ["手工框边界待核对"]
                obj_risks = list(dict.fromkeys(xrk))
                exp_area = exp_adj = exp_sw = None

            rm = WorkbenchRoom(
                name=nm,
                polygon=poly,
                room_id="",
                auto_sig=sig if is_unmodified_auto else "",
                auto_id=aid if is_unmodified_auto else "",
                status=status,
                labels=hits,
                poly_sig=cur_sig,
                boundary_verified=b_ver,
                verified_sig=v_sig,
                review_reasons=reasons,
                objective_risks=obj_risks,
                exported_area_m2=exp_area,
                exported_adjacent_count=exp_adj,
                exported_shared_wall_m2=exp_sw,
            )
            pending_rooms.append((rm, preferred_id))
            if preferred_id:
                claimed_ids.append(preferred_id)

        if sidecar_bv_conflict:
            self.sidecar_state_status = "MISMATCH"

        # #32/#37: Preserve every uniquely claimed room_id first, then assign fresh non-colliding RM IDs to any remaining rooms!
        id_counts: Dict[str, int] = {}
        for cid in claimed_ids:
            id_counts[cid] = id_counts.get(cid, 0) + 1
        used_ids: set[str] = set()
        max_rm_num = 0
        for cid in claimed_ids + retired_seen_ids:
            m_rm = re.fullmatch(r"RM(\d+)", cid)
            if m_rm:
                max_rm_num = max(max_rm_num, int(m_rm.group(1)))
        for rm, pref in pending_rooms:
            if pref and id_counts.get(pref, 0) == 1 and pref not in used_ids:
                rm.room_id = pref
                used_ids.add(pref)
        for rm, _ in pending_rooms:
            if not rm.room_id:
                max_rm_num += 1
                while f"RM{max_rm_num:06d}" in used_ids:
                    max_rm_num += 1
                rm.room_id = f"RM{max_rm_num:06d}"
                used_ids.add(rm.room_id)
            self.rooms.append(rm)

        self.extra_bridges: List[LineString] = []
        self.ignored_seals: List[Polygon] = []
        self.history: List[Dict[str, Any]] = []
        self._op_seq = 0
        self.latest_op_id = ""
        self.latest_batch_id = ""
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
            if r.is_boundary_verified and not r.review_reasons and not r.objective_risks:
                continue
            rp = r.polygon.representative_point()
            reasons = list(dict.fromkeys(list(r.review_reasons) + list(r.objective_risks)))
            if not r.is_boundary_verified and not reasons:
                reasons = ["边界尚未人工核对（禁止自动跨层同步）"]
            out.append({
                "room_index": idx,
                "room_id": r.room_id,
                "floor": self.floor_label,
                "model_floor": self.model_floor,
                "label": r.name,
                "status": "BOUNDARY_UNVERIFIED" if not r.is_boundary_verified else "VERIFIED_WITH_RISKS",
                "x_m": round(float(rp.x), 3),
                "y_m": round(float(rp.y), 3),
                "area_m2": round(r.polygon.area, 2),
                "exported_area_m2": r.exported_area_m2,
                "exported_adjacent_count": r.exported_adjacent_count,
                "boundary_verified": r.is_boundary_verified,
                "batch_eligible": r.is_batch_eligible,
                "objective_risks": list(r.objective_risks),
                "reasons": reasons,
            })
        return out

    def _next_op_id(self) -> str:
        self._op_seq += 1
        return f"{self.floor_label}_op_{self._op_seq:06d}"

    def _snapshot(self, op_id: str = "", batch_id: str = "") -> Dict[str, Any]:
        return {
            "op_id": op_id,
            "batch_id": batch_id,
            "prev_op_id": self.latest_op_id,
            "prev_batch_id": self.latest_batch_id,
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
        diag: Optional[Dict[str, Any]] = None,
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

        if closed.covers(pt):
            if diag is not None:
                diag["swallowed"].append((r_mm, closed))
            return None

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
            if diag is not None:
                diag["outside"].append(r_mm)
            return None

        clean = hit
        if not existing_u.is_empty:
            clean = clean.difference(existing_u)
        if not voids_u.is_empty:
            clean = clean.difference(voids_u)
        cands = list(clean.geoms) if hasattr(clean, "geoms") else [clean]
        best = next((c for c in cands if isinstance(c, Polygon) and c.covers(pt)), None)
        if best is None:
            if diag is not None:
                diag["outside"].append(r_mm)
            return None
        if best.area < self.min_area_m2:
            if diag is not None and best.area > 0.02:
                diag["too_small"].append((r_mm, float(best.area), best))
            return None

        best = set_precision(best.simplify(0.008, preserve_topology=True), 0.005)
        best = cad2ies._to_largest_poly(best)
        if best is None or not best.is_valid or not best.covers(pt):
            return None
        if best.area < self.min_area_m2:
            if diag is not None and best.area > 0.02:
                diag["too_small"].append((r_mm, float(best.area), best))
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
        candidates diverge, and diagnoses exact NO_CANDIDATE causes (#22).
        """
        pt = Point(float(x_m), float(y_m))
        existing_polys = [r.polygon for r in self.rooms if isinstance(r.polygon, Polygon) and not r.polygon.is_empty]
        existing_u = unary_union(existing_polys) if existing_polys else Polygon()
        voids_u = unary_union(self.voids) if self.voids else Polygon()

        if not existing_u.is_empty and existing_u.covers(pt):
            hit_room = next((r.name for r in self.rooms if r.polygon.covers(pt)), "")
            return {
                "status": "INSIDE_EXISTING",
                "reason_code": "INSIDE_EXISTING",
                "message": f"点击位置已在已有房间「{hit_room}」内部，请点在红圈附近的空白区域。",
            }

        mass = self._get_barrier_mass(self.extra_bridges)
        if mass.is_empty:
            return {
                "status": "NO_CANDIDATE",
                "reason_code": "NO_WALLS",
                "can_try_bridge": False,
                "diagnostic_highlight": [],
                "message": "底图缺少可用墙线，无法自动生成候选框。",
            }

        # Diagnose clicks landing directly on CAD wall / opening / stair lines (#22)
        if not self._base_wall_mass.is_empty and self._base_wall_mass.covers(pt):
            local_clip = self._base_wall_mass.intersection(pt.buffer(0.8))
            hl = _poly_list_rings(local_clip)
            return {
                "status": "NO_CANDIDATE",
                "reason_code": "ON_WALL_OR_LINE",
                "can_try_bridge": False,
                "diagnostic_highlight": hl,
                "click": [round(float(x_m), 4), round(float(y_m), 4)],
                "message": "点击位置落在底图墙线/门窗线/踏步线上（非室内空白），无需补封口边；请向室内空白处稍微偏移一点再点。",
            }

        radii_mm: Sequence[int] = [int(close_mm)] if (close_mm is not None and int(close_mm) > 0) else AUTO_RADII_MM
        bx0, by0, bx1, by1 = mass.bounds
        env_area = max((bx1 - bx0) * (by1 - by0), 1.0)

        diag: Dict[str, Any] = {"swallowed": [], "too_small": [], "outside": []}
        raw_hits: List[Tuple[int, Polygon, List[List[List[float]]], Any]] = []
        for r_mm in radii_mm:
            extracted = self._extract_candidate_at_radius(pt, r_mm, mass, existing_u, voids_u, env_area, diag=diag)
            if extracted is None:
                continue
            poly, temp_seals, seal_parts = extracted
            # Deduplicate shapes with IoU >= 0.92 (keep first/smallest radius in each shape cluster)
            if any(_poly_iou(poly, prev_poly) >= 0.92 for _, prev_poly, _, _ in raw_hits):
                continue
            raw_hits.append((r_mm, poly, temp_seals, seal_parts))

        if not raw_hits:
            if diag["too_small"]:
                r_small, area_small, poly_small = diag["too_small"][0]
                return {
                    "status": "NO_CANDIDATE",
                    "reason_code": "FILTERED_TOO_SMALL",
                    "small_area_m2": round(area_small, 2),
                    "min_area_m2": self.min_area_m2,
                    "close_mm_hit": r_small,
                    "can_try_bridge": False,
                    "diagnostic_highlight": [_coords_2d(poly_small.exterior)],
                    "click": [round(float(x_m), 4), round(float(y_m), 4)],
                    "message": (
                        f"此处围合出的小格仅 {area_small:.2f} m²（低于当前最小房间阈值 {self.min_area_m2:g} m²，"
                        f"常见于电梯轿厢/管井内部线条分割），不是开口未闭合；请偏移到主空间空白处再点。"
                    ),
                }
            if diag["swallowed"] and not diag["outside"]:
                r_first, closed_first = diag["swallowed"][0]
                seal_hit = closed_first.difference(mass).intersection(pt.buffer(1.5))
                sw_radii = [r for r, _ in diag["swallowed"]]
                return {
                    "status": "NO_CANDIDATE",
                    "reason_code": "SWALLOWED_BY_CLOSING",
                    "swallowed_radii": sw_radii,
                    "can_try_bridge": False,
                    "diagnostic_highlight": _poly_list_rings(seal_hit),
                    "click": [round(float(x_m), 4), round(float(y_m), 4)],
                    "message": (
                        f"此处线条过密或通道过窄，自动封口（{min(sw_radii)}–{max(sw_radii)} mm）均覆盖了点击点"
                        f"（非门洞未闭合）。请偏离密集踏步/线条处点击，或尝试更小封口半径。"
                    ),
                }
            return {
                "status": "NO_CANDIDATE",
                "reason_code": "UNCLOSED_OPENING",
                "can_try_bridge": True,
                "diagnostic_highlight": [],
                "click": [round(float(x_m), 4), round(float(y_m), 4)],
                "message": "此处门洞开口过宽或边界未闭合，未能自动生成可靠候选框。请点左侧「补封口边 (2点)」在开口处画一条线后再点击此处。",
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

    def _sync_export_room_metrics(self, exp_dir: Path) -> Dict[str, Any]:
        """Globally match exported *_rooms.csv 1-to-1 with geometry sanity guards (#22/#28/#32/#33)."""
        csvs = sorted(exp_dir.glob("*_rooms.csv"))
        if not csvs:
            return {"matched_count": 0, "csv_count": 0, "unmatched_rooms": [r.name for r in self.rooms]}
        try:
            with csvs[0].open(encoding="utf-8-sig", newline="") as f:
                rows = list(csv.DictReader(f))
        except Exception:
            return {"matched_count": 0, "csv_count": 0, "unmatched_rooms": [r.name for r in self.rooms]}
        if not rows:
            return {"matched_count": 0, "csv_count": 0, "unmatched_rooms": [r.name for r in self.rooms]}
        self.exported_total_area_m2 = round(sum(float(r.get("area_m2") or 0.0) for r in rows), 2)

        ox, oy = 0.0, 0.0
        parts = [p.strip() for p in self.origin_str.split(",")]
        if len(parts) == 2:
            try:
                ox, oy = float(parts[0]), float(parts[1])
            except ValueError:
                ox, oy = 0.0, 0.0

        # Check ID uniqueness on BOTH sides before allowing ID-guided pass 1 (#32)
        room_id_freq: Dict[str, int] = {}
        for r in self.rooms:
            if r.room_id:
                room_id_freq[r.room_id] = room_id_freq.get(r.room_id, 0) + 1
        row_id_freq: Dict[str, int] = {}
        row_meta: List[Tuple[str, float, float, float]] = []
        for row in rows:
            rid = (row.get("room_id") or "").strip()
            if rid:
                row_id_freq[rid] = row_id_freq.get(rid, 0) + 1
            try:
                rx = float(row["cx_m"]) - ox
                ry = float(row["cy_m"]) - oy
                ra = float(row.get("area_m2") or 0.0)
            except Exception:
                rx, ry, ra = 1e9, 1e9, 0.0
            row_meta.append((rid, rx, ry, ra))

        matched_map: Dict[int, int] = {}
        used_rows: set[int] = set()

        # Pass 1: Unique ID match ONLY when geometry & area also agree (never lets a 79m2 corridor steal a 2m2 bath!)
        row_by_unique_id = {
            rid: idx for idx, (rid, _, _, _) in enumerate(row_meta)
            if rid and row_id_freq.get(rid, 0) == 1
        }
        for r_idx, r in enumerate(self.rooms):
            if not r.room_id or room_id_freq.get(r.room_id, 0) != 1:
                continue
            row_idx = row_by_unique_id.get(r.room_id)
            if row_idx is None or row_idx in used_rows:
                continue
            _, rx, ry, ra = row_meta[row_idx]
            rc = r.polygon.centroid
            d = math.hypot(rx - rc.x, ry - rc.y)
            area_rel = abs(ra - r.polygon.area) / max(r.polygon.area, ra, 1.0)
            if d <= 1.5 and area_rel <= 0.30:
                matched_map[r_idx] = row_idx
                used_rows.add(row_idx)

        # Pass 2: Global 1-to-1 closest geometric match for all remaining rooms & rows
        pair_scores: List[Tuple[float, float, int, int]] = []
        for r_idx, r in enumerate(self.rooms):
            if r_idx in matched_map:
                continue
            rc = r.polygon.centroid
            for row_idx, (_, rx, ry, ra) in enumerate(row_meta):
                if row_idx in used_rows:
                    continue
                d = math.hypot(rx - rc.x, ry - rc.y)
                area_rel = abs(ra - r.polygon.area) / max(r.polygon.area, ra, 1.0)
                if d <= 2.0 and area_rel <= 0.35:
                    pair_scores.append((d, area_rel, r_idx, row_idx))
        pair_scores.sort()
        for _, _, r_idx, row_idx in pair_scores:
            if r_idx in matched_map or row_idx in used_rows:
                continue
            matched_map[r_idx] = row_idx
            used_rows.add(row_idx)

        unmatched_rooms: List[str] = []
        zero_adj_note = "导出模型无相邻共墙房间（可能与邻室隔墙未配对）"
        for r_idx, r in enumerate(self.rooms):
            if r_idx not in matched_map:
                r.exported_area_m2 = None
                r.exported_adjacent_count = None
                r.exported_shared_wall_m2 = None
                unmatched_rooms.append(r.name)
                continue
            row = rows[matched_map[r_idx]]
            r.room_id = (row.get("room_id") or "").strip() or r.room_id
            r.exported_area_m2 = round(float(row.get("area_m2") or 0.0), 2)
            adj_raw = (row.get("adjacent_room_ids") or "").strip()
            adj_list = [a for a in re.split(r"[;,\s]+", adj_raw) if a]
            r.exported_adjacent_count = len(adj_list)
            r.exported_shared_wall_m2 = round(float(row.get("shared_wall_m2") or 0.0), 2)
            if r.status == "added" and r.exported_adjacent_count == 0:
                if zero_adj_note not in r.objective_risks:
                    r.objective_risks.append(zero_adj_note)
            elif zero_adj_note in r.objective_risks and (r.exported_adjacent_count or 0) > 0:
                r.objective_risks.remove(zero_adj_note)

        return {
            "matched_count": len(matched_map),
            "csv_count": len(rows),
            "unmatched_rooms": unmatched_rooms,
        }

    def _write_workbench_dxf(self, dxf_path: Path) -> None:
        doc = ezdxf.readfile(self.base_copy_dxf)
        msp = doc.modelspace()
        to_delete = [
            e for e in list(msp)
            if e.dxf.layer.upper() in ("IES_ROOMS", "IES_VOID", "IES_REVIEW", "IES_FILTERED_SMALL", "03_ROOM_NAMES")
        ]
        for e in to_delete:
            msp.delete_entity(e)

        doc.ezdxf_metadata()["CAD2IES_HEIGHT_M"] = str(self.height_m)
        doc.ezdxf_metadata()["CAD2IES_SNAP_WALL_MM"] = f"{self.snap_wall_mm:g}"
        doc.ezdxf_metadata()["CAD2IES_ORIGIN_M"] = self.origin_str
        doc.ezdxf_metadata()["CAD2IES_FLOOR_LABEL"] = self.floor_label
        doc.ezdxf_metadata()["CAD2IES_MIN_AREA_M2"] = f"{self.min_area_m2:g}"
        if "CAD2IES" not in doc.appids:
            doc.appids.add("CAD2IES")
        if "IES_ROOMS" not in doc.layers:
            doc.layers.add("IES_ROOMS", color=3, lineweight=50)
        if "03_ROOM_NAMES" not in doc.layers:
            doc.layers.add("03_ROOM_NAMES", color=2)

        # #35: Isolate labels owned by filtered small boxes (not inside any active room) so re-export
        #      never bleeds a filtered small room's label onto a neighboring room!
        for text, pt in self.labels:
            in_active = any(r.polygon.covers(pt) for r in self.rooms)
            in_filtered = (not in_active) and any(fp.covers(pt) for fp in getattr(self, "_filtered_small_polys", ()))
            if in_filtered:
                if "IES_FILTERED_SMALL" not in doc.layers:
                    doc.layers.add("IES_FILTERED_SMALL", color=8)
                t = msp.add_text(text, height=0.25, dxfattribs={"layer": "IES_FILTERED_SMALL"})
                t.set_placement((pt.x, pt.y))
                continue
            t = msp.add_text(text, height=0.25, dxfattribs={"layer": "03_ROOM_NAMES"})
            t.set_placement((pt.x, pt.y))

        for r in self.rooms:
            poly = r.polygon
            r.poly_sig = cad2ies._poly_sig(poly)
            frame = msp.add_lwpolyline(list(poly.exterior.coords)[:-1], close=True, dxfattribs={"layer": "IES_ROOMS"})
            xdata = []
            if r.auto_sig and r.status == "auto":
                xdata.append((1000, f"AUTO:{r.auto_sig}"))
                if r.auto_id:
                    xdata.append((1000, f"ID:{r.auto_id}"))
            elif r.room_id:
                # #37: Carry persistent contour signature + RM ID for manual/added rooms without enabling wall-snapping!
                xdata.append((1000, f"MAN:{r.poly_sig}"))
                xdata.append((1000, f"ID:{r.room_id}"))
            if not r.labels and r.name:
                xdata.append((1000, r.name))
            xdata.append((1000, f"{'BV' if r.is_boundary_verified else 'BU'}:{r.poly_sig}"))
            if r.objective_risks:
                xdata.append((1000, f"BR:{r.poly_sig}"))
                for rk in r.objective_risks[:6]:
                    short_rk = str(rk).replace("\n", " ").strip()[:80]
                    if short_rk:
                        xdata.append((1000, f"RK:{short_rk}"))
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
        """Write a new exclusive rev_NNN copy via staging and promote only on valid export (#26/#30)."""
        rev_tag = ""
        rev_dir: Optional[Path] = None
        try:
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
                rc = cad2ies.main([
                    str(staged_dxf), "--mode", "rooms",
                    "--min-area", f"{self.min_area_m2:g}",
                    "--out", str(staged_exp),
                ])
                mf_path = staged_exp / "run_manifest.json"
                mf = json.loads(mf_path.read_text(encoding="utf-8")) if mf_path.exists() else {}
                if rc != 0 or mf.get("status") != "OK":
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

                # Verify EVERY confirmed room appears in exported CSV BEFORE promoting (#32/#33)!
                pre_risks = [list(r.objective_risks) for r in self.rooms]
                pre_ids = [r.room_id for r in self.rooms]
                sync_res = self._sync_export_room_metrics(staged_exp)
                if sync_res["unmatched_rooms"] or sync_res["csv_count"] != len(self.rooms):
                    failed_dir = self.out_dir / f"_failed_{rev_tag}_{time.time_ns()}"
                    try:
                        rev_dir.rename(failed_dir)
                    except OSError:
                        pass
                    miss_str = "、".join(sync_res["unmatched_rooms"][:5]) or f"工作台 {len(self.rooms)} 间 vs CSV {sync_res['csv_count']} 间"
                    return {
                        "exported": False,
                        "failed": True,
                        "version": rev_tag,
                        "status": "EXPORT_ROOM_MISMATCH",
                        "unmatched_rooms": sync_res["unmatched_rooms"],
                        "message": f"导出核验发现房间未进入模型（{miss_str}），已阻止发布并回滚，请检查最小面积阈值或轮廓几何。",
                    }

                # Promote staged DXF and export cleanly into rev_NNN/
                final_dxf = rev_dir / dxf_name
                final_exp = rev_dir / "export"
                staged_dxf.replace(final_dxf)
                staged_exp.replace(final_exp)
                shutil.rmtree(staging_dir, ignore_errors=True)

                if [list(r.objective_risks) for r in self.rooms] != pre_risks or [r.room_id for r in self.rooms] != pre_ids:
                    # Keep DXF XDATA risk markers AND newly assigned manual room IDs synced (#31/#37)!
                    self._write_workbench_dxf(final_dxf)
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

            # Persist workbench_state.json for reopen traceability (#26/#28/#31)
            state_record = {
                "revision": rev_tag,
                "saved_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                "source_name": self.src_dxf.name,
                "source_sha256": self.src_sha256,
                "floor": self.floor_label,
                "model_floor": self.model_floor,
                "height_m": self.height_m,
                "min_area_m2": self.min_area_m2,
                "edit_dxf": str(final_dxf),
                "edit_dxf_name": final_dxf.name,
                "edit_dxf_sha256": _file_sha256(final_dxf),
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
                        "objective_risks": list(r.objective_risks),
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
        except Exception as exc:
            if rev_dir is not None and rev_dir.exists():
                try:
                    failed_dir = self.out_dir / f"_failed_{rev_tag or 'io'}_{time.time_ns()}"
                    rev_dir.rename(failed_dir)
                except OSError:
                    try:
                        shutil.rmtree(rev_dir, ignore_errors=True)
                    except Exception:
                        pass
            return {
                "exported": False,
                "failed": True,
                "version": rev_tag,
                "status": "IO_ERROR",
                "error_type": type(exc).__name__,
                "message": f"写入或发布版本目录失败（{type(exc).__name__}），已保留上一个成功版本不变。",
            }

    def confirm_candidate(
        self,
        polygon_coords: Sequence[Sequence[float]],
        holes: Sequence[Sequence[Sequence[float]]] = (),
        name: str = "",
        run_export: bool = True,
        boundary_verified: bool = False,
        review_reasons: Sequence[str] = (),
        objective_risks: Sequence[str] = (),
        batch_id: str = "",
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
        if poly is None or poly.is_empty:
            return {"status": "INVALID_POLYGON", "message": "候选几何无效。"}
        if poly.area < self.min_area_m2:
            return {
                "status": "TOO_SMALL",
                "area_m2": round(poly.area, 2),
                "min_area_m2": self.min_area_m2,
                "message": f"候选面积 {poly.area:.2f} m² 小于当前最小房间阈值 {self.min_area_m2:g} m²，已拦截（未写入房名，未改动邻室）。",
            }

        for r in self.rooms:
            ov = poly.intersection(r.polygon).area
            if ov > 0.01:
                return {
                    "status": "OVERLAP_CONFLICT",
                    "message": f"与已有房间「{r.name}」重叠 {ov:.2f} m²，拒绝写入。",
                }

        op_id = self._next_op_id()
        snap = self._snapshot(op_id=op_id, batch_id=batch_id)
        self.history.append(snap)
        final_name = (name or "").strip() or f"Room_{len(self.rooms) + 1}"
        inside_labels = [t for t, lpt in self.labels if poly.covers(lpt) or poly.distance(lpt) <= 0.08]
        if final_name not in inside_labels:
            rp = poly.representative_point()
            self.labels.append((final_name, rp))
            inside_labels.append(final_name)

        uniq_labels = list(dict.fromkeys(inside_labels))
        raw_reasons = list(dict.fromkeys(str(x) for x in review_reasons if str(x).strip()))
        obj_risks = list(dict.fromkeys(
            [str(x) for x in objective_risks if str(x).strip()]
            + [x for x in raw_reasons if _is_objective_risk(x)]
        ))
        soft_reasons = [x for x in raw_reasons if not _is_objective_risk(x)]
        if len(uniq_labels) > 1 and not any("多" in x and "房名" in x for x in obj_risks):
            obj_risks.append(f"一框覆盖多房名（{' / '.join(uniq_labels)}）")
        if not boundary_verified and not soft_reasons and not obj_risks:
            soft_reasons.append("已覆盖房名，但边界尚未勾选「边界已核对」")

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
            review_reasons=soft_reasons,
            objective_risks=obj_risks,
        )
        self.rooms.append(new_room)
        self.latest_op_id = op_id
        self.latest_batch_id = batch_id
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
            self.latest_op_id = snap["prev_op_id"]
            self.latest_batch_id = snap["prev_batch_id"]
            self._invalidate_cache()
            self.review_items = self._compute_review_items()
            return {"status": "EXPORT_FAILED", "message": export_info.get("message", "导出失败"), "export": export_info}

        return {
            "status": "OK",
            "op_id": op_id,
            "batch_id": batch_id,
            "room_name": final_name,
            "area_m2": round(poly.area, 2),
            "boundary_verified": new_room.is_boundary_verified,
            "batch_eligible": new_room.is_batch_eligible,
            "review_reasons": list(new_room.review_reasons),
            "objective_risks": list(new_room.objective_risks),
            "export": export_info,
        }

    def set_boundary_verified(
        self,
        index: int,
        verified: bool = True,
        run_export: bool = False,
    ) -> Dict[str, Any]:
        """Explicitly mark/unmark human boundary confirmation while preserving objective_risks (#28)."""
        if not (0 <= index < len(self.rooms)):
            return {"status": "OUT_OF_RANGE", "message": "房间索引无效。"}
        op_id = self._next_op_id()
        snap = self._snapshot(op_id=op_id)
        self.history.append(snap)
        r = self.rooms[index]
        r.poly_sig = cad2ies._poly_sig(r.polygon)
        if verified:
            r.boundary_verified = True
            r.verified_sig = r.poly_sig
            # Clear ONLY soft "unverified" prompts; NEVER wipe objective_risks (divergence, zero adjacency, multi-label)!
            r.review_reasons = []
        else:
            r.boundary_verified = False
            r.verified_sig = ""
            if "边界待人工核对" not in r.review_reasons:
                r.review_reasons.append("边界待人工核对")
        self.latest_op_id = op_id
        self.latest_batch_id = ""
        export_info = self._save_and_export(run_export=run_export)
        if export_info.get("failed"):
            self.history.pop()
            self.rooms = snap["rooms"]
            self.labels = snap["labels"]
            self.extra_bridges = snap["extra_bridges"]
            self.ignored_seals = snap["ignored_seals"]
            self.exported_total_area_m2 = snap["exported_total_area_m2"]
            self.latest_op_id = snap["prev_op_id"]
            self.latest_batch_id = snap["prev_batch_id"]
            self._invalidate_cache()
            return {"status": "EXPORT_FAILED", "message": export_info.get("message", "保存失败"), "export": export_info}
        return {
            "status": "OK",
            "op_id": op_id,
            "room_name": r.name,
            "boundary_verified": r.is_boundary_verified,
            "batch_eligible": r.is_batch_eligible,
            "objective_risks": list(r.objective_risks),
            "export": export_info,
        }

    def delete_room(self, index: int, run_export: bool = True) -> Dict[str, Any]:
        if not (0 <= index < len(self.rooms)):
            return {"status": "OUT_OF_RANGE", "message": "房间索引无效。"}
        op_id = self._next_op_id()
        snap = self._snapshot(op_id=op_id)
        self.history.append(snap)
        removed = self.rooms.pop(index)
        self.latest_op_id = op_id
        self.latest_batch_id = ""
        self._invalidate_cache()
        export_info = self._save_and_export(run_export=run_export)
        if export_info.get("failed"):
            self.history.pop()
            self.rooms = snap["rooms"]
            self.labels = snap["labels"]
            self.extra_bridges = snap["extra_bridges"]
            self.ignored_seals = snap["ignored_seals"]
            self.exported_total_area_m2 = snap["exported_total_area_m2"]
            self.latest_op_id = snap["prev_op_id"]
            self.latest_batch_id = snap["prev_batch_id"]
            self._invalidate_cache()
            self.review_items = self._compute_review_items()
            return {"status": "EXPORT_FAILED", "message": export_info.get("message", "导出失败"), "export": export_info}
        return {"status": "OK", "op_id": op_id, "removed": removed.name, "export": export_info}

    def undo(self, run_export: bool = True) -> Dict[str, Any]:
        if not self.history:
            return {"status": "EMPTY", "message": "没有可撤销的操作。"}
        cur = self._snapshot(op_id=self.latest_op_id, batch_id=self.latest_batch_id)
        snap = self.history.pop()
        self.rooms = snap["rooms"]
        self.labels = snap["labels"]
        self.extra_bridges = snap["extra_bridges"]
        self.ignored_seals = snap["ignored_seals"]
        self.exported_total_area_m2 = snap["exported_total_area_m2"]
        self.latest_op_id = snap.get("prev_op_id", "")
        self.latest_batch_id = snap.get("prev_batch_id", "")
        self._invalidate_cache()
        export_info = self._save_and_export(run_export=run_export)
        if export_info.get("failed"):
            self.history.append(snap)
            self.rooms = cur["rooms"]
            self.labels = cur["labels"]
            self.extra_bridges = cur["extra_bridges"]
            self.ignored_seals = cur["ignored_seals"]
            self.exported_total_area_m2 = cur["exported_total_area_m2"]
            self.latest_op_id = cur["op_id"]
            self.latest_batch_id = cur["batch_id"]
            self._invalidate_cache()
            return {"status": "EXPORT_FAILED", "message": export_info.get("message", "撤销重导失败"), "export": export_info}
        return {
            "status": "OK",
            "undone_op_id": snap.get("op_id", ""),
            "undone_batch_id": snap.get("batch_id", ""),
            "restored_rooms": len(self.rooms),
            "export": export_info,
        }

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
                    "objective_risks": list(r.objective_risks),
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


def _floor_sort_key(label: str) -> Tuple[int, str]:
    m = re.match(r"^B(\d+)$", label, re.I)
    if m:
        return (-int(m.group(1)), label)
    m = re.match(r"^(\d+)F$", label, re.I)
    if m:
        return (int(m.group(1)), label)
    m = re.match(r"^F(\d+)$", label, re.I)
    if m:
        return (int(m.group(1)), label)
    return (9999, label)


def _support_geom(sess: WorkbenchSession, region: Polygon, exclude_index: Optional[int] = None):
    parts = [g.intersection(region).buffer(0.32) for g in (sess.walls + sess.openings) if region.intersects(g)]
    parts += [
        r.polygon.intersection(region).buffer(0.32)
        for i, r in enumerate(sess.rooms)
        if i != exclude_index and region.intersects(r.polygon)
    ]
    return unary_union(parts) if parts else Polygon()


class MultiFloorWorkbench:
    """Multi-floor review workbench with wall-aligned cross-floor batch sync & atomic batch undo (#22 M2)."""

    def __init__(
        self,
        edit_dxfs: Sequence[Path | str],
        out_dir: Optional[Path | str] = None,
        height_m: Optional[float] = None,
        min_area_m2: Optional[float] = None,
    ) -> None:
        paths = [Path(p).resolve() for p in edit_dxfs]
        if not paths:
            raise ValueError("At least one *_edit_rooms.dxf is required.")
        self.out_dir = Path(out_dir).resolve() if out_dir else paths[0].parent / "workbench_multifloor"
        self.out_dir.mkdir(parents=True, exist_ok=True)

        temp_sessions: List[Tuple[str, WorkbenchSession]] = []
        used_labels: Dict[str, int] = {}
        for p in paths:
            lbl = WorkbenchSession._guess_floor_label(p.stem)
            if lbl == "F1" and not re.search(r"(\d+F|F\d+|B\d+)", p.stem, re.I):
                parent_lbl = WorkbenchSession._guess_floor_label(p.parent.name)
                if re.search(r"(\d+F|F\d+|B\d+)", p.parent.name, re.I):
                    lbl = parent_lbl
            if lbl in used_labels:
                used_labels[lbl] += 1
                lbl = f"{lbl}_{used_labels[lbl]}"
            else:
                used_labels[lbl] = 1
            sess = WorkbenchSession(p, out_dir=self.out_dir / lbl, height_m=height_m, floor_label=lbl, min_area_m2=min_area_m2)
            temp_sessions.append((lbl, sess))

        self.min_area_m2 = min(s.min_area_m2 for _, s in temp_sessions)

        temp_sessions.sort(key=lambda kv: _floor_sort_key(kv[0]))
        self.floor_order: List[str] = [k for k, _ in temp_sessions]
        self.sessions: Dict[str, WorkbenchSession] = {k: v for k, v in temp_sessions}
        self.active_floor: str = self.floor_order[0]
        self._wall_profiles: Dict[str, Any] = {
            fl: cad2ies._wall_profile(s.walls) for fl, s in self.sessions.items()
        }
        self._shift_cache: Dict[Tuple[str, str], Optional[Tuple[float, float]]] = {}
        self.batch_history: List[Dict[str, Any]] = []
        self._batch_seq = 0

    @property
    def current(self) -> WorkbenchSession:
        return self.sessions[self.active_floor]

    def switch_floor(self, floor: str) -> Dict[str, Any]:
        if floor not in self.sessions:
            return {"status": "NOT_FOUND", "message": f"未知楼层: {floor}"}
        self.active_floor = floor
        return {"status": "OK", "active_floor": self.active_floor}

    def _get_floor_shift(self, src_floor: str, tgt_floor: str) -> Optional[Tuple[float, float]]:
        """Return (dx, dy) such that translate(src_geom, xoff=-dx, yoff=-dy) aligns into tgt_floor."""
        if src_floor == tgt_floor:
            return (0.0, 0.0)
        key = (src_floor, tgt_floor)
        if key not in self._shift_cache:
            self._shift_cache[key] = cad2ies._register(
                self._wall_profiles[src_floor], self._wall_profiles[tgt_floor]
            )
        return self._shift_cache[key]

    def _build_overlay(
        self,
        tgt_sess: WorkbenchSession,
        proj_poly: Polygon,
        overlap_names: Sequence[str],
    ) -> Dict[str, Any]:
        clip_box = proj_poly.buffer(3.0)
        bx0, by0, bx1, by1 = clip_box.bounds
        walls = []
        for ls in tgt_sess.walls:
            if clip_box.intersects(ls):
                seg = ls.intersection(clip_box)
                parts = list(seg.geoms) if hasattr(seg, "geoms") else [seg]
                for g in parts:
                    if isinstance(g, LineString) and len(g.coords) >= 2:
                        walls.append([[round(float(x), 3), round(float(y), 3)] for x, y in g.coords])
        existing_rooms = []
        conflict_rooms = []
        ov_set = set(overlap_names)
        for r in tgt_sess.rooms:
            if clip_box.intersects(r.polygon):
                item = {"name": r.name, "coords": _coords_2d(r.polygon.exterior)}
                if r.name in ov_set and proj_poly.intersection(r.polygon).area > 0.05:
                    conflict_rooms.append(item)
                else:
                    existing_rooms.append(item)
        return {
            "bounds": [round(bx0, 2), round(by0, 2), round(bx1, 2), round(by1, 2)],
            "walls": walls,
            "existing_rooms": existing_rooms,
            "conflict_rooms": conflict_rooms,
            "projected_polygon": _coords_2d(proj_poly.exterior),
            "projected_holes": [_coords_2d(ring) for ring in proj_poly.interiors],
        }

    def preview_cross_floor_sync(self, src_floor: str, room_index: int) -> Dict[str, Any]:
        """Preview syncing a boundary-verified room from src_floor onto every other floor (#22 M2).

        Strictly enforces:
          - Source room must be boundary_verified & batch_eligible (#28)
          - Floor alignment via shared walls (cad2ies._register)
          - Overlap check against existing / manually modified rooms (never overwrites)
          - New interior wall intrusion check (separates e.g. 2-3F vs 4-6F corridors)
          - Unsupported source-wall-backed boundary run check (separates e.g. 4-6F vs 2-3F corridors)
          - Local wall layout diff & room-label consistency check
        """
        if src_floor not in self.sessions:
            return {"status": "NOT_FOUND", "message": f"未知来源楼层: {src_floor}"}
        src_sess = self.sessions[src_floor]
        if not (0 <= room_index < len(src_sess.rooms)):
            return {"status": "OUT_OF_RANGE", "message": "房间索引无效。"}

        src_room = src_sess.rooms[room_index]
        if not src_room.is_boundary_verified:
            return {
                "status": "NOT_BATCH_ELIGIBLE",
                "message": f"「{src_room.name}」尚未勾选「边界已核对」，禁止跨层批量同步。",
            }
        source_warnings = list(src_room.objective_risks)
        source_has_risks = len(source_warnings) > 0

        poly = src_room.polygon
        reg_src = poly.buffer(0.5)
        sup_src = _support_geom(src_sess, reg_src, exclude_index=room_index)
        backed_src = poly.boundary.intersection(sup_src) if not sup_src.is_empty else poly.boundary
        near_src = poly.buffer(0.35)
        a_edges = unary_union([g.intersection(near_src) for g in (src_sess.walls + src_sess.openings) if near_src.intersects(g)])
        inner_src = poly.buffer(-0.20)
        a_inner = (
            unary_union([g.intersection(inner_src) for g in src_sess.walls if inner_src.intersects(g)])
            if not inner_src.is_empty
            else Polygon()
        )
        src_labels = sorted({t for t, p in src_sess.labels if poly.covers(p) or poly.distance(p) <= 0.15})

        targets: List[Dict[str, Any]] = []
        for tgt_floor in self.floor_order:
            if tgt_floor == src_floor:
                continue
            tgt_sess = self.sessions[tgt_floor]
            shift = self._get_floor_shift(src_floor, tgt_floor)
            if shift is None:
                targets.append({
                    "floor": tgt_floor,
                    "eligible": False,
                    "default_checked": False,
                    "can_force_check": False,
                    "skip_reasons": ["与来源层共同墙线不足，无法可靠对齐"],
                    "skip_reason": "与来源层共同墙线不足，无法可靠对齐",
                    "shift_m": None,
                    "area_m2": round(poly.area, 2),
                    "wall_diff_pct": 100.0,
                    "max_unsup_run_m": 0.0,
                    "new_inner_wall_m": 0.0,
                    "overlap_rooms": [],
                    "target_labels": [],
                    "overlay": None,
                })
                continue

            dx, dy = shift
            tp = translate(poly, xoff=-dx, yoff=-dy)
            skip_reasons: List[str] = []

            # 1. Existing room / manual modification overlap guard
            overlap_rooms = []
            for r in tgt_sess.rooms:
                ov = tp.intersection(r.polygon).area
                if ov > 0.05:
                    overlap_rooms.append({"room": r.name, "overlap_m2": round(ov, 2), "status": r.status})
            if overlap_rooms:
                has_manual = any(o["status"] != "auto" for o in overlap_rooms)
                desc = "、".join(f"{o['room']}({o['overlap_m2']}m²)" for o in overlap_rooms[:3])
                if has_manual:
                    skip_reasons.append(f"目标层该区域已人工修改或已存在房间（{desc}），默认跳过")
                else:
                    skip_reasons.append(f"与目标层已有房间重叠（{desc}），布局不同，默认跳过")

            # 2. New interior wall intrusion check (catches e.g. 3F corridor projected onto 4-6F)
            inner_t = tp.buffer(-0.20)
            b_inner = (
                unary_union([g.intersection(inner_t) for g in tgt_sess.walls if inner_t.intersects(g)])
                if not inner_t.is_empty
                else Polygon()
            )
            if not b_inner.is_empty:
                if not a_inner.is_empty:
                    new_inner = b_inner.difference(translate(a_inner, xoff=-dx, yoff=-dy).buffer(0.10)).length
                else:
                    new_inner = b_inner.length
            else:
                new_inner = 0.0
            if new_inner >= 1.0:
                skip_reasons.append(f"目标层轮廓内部存在新增隔墙（{new_inner:.1f} m），布局不同")

            # 3. Unsupported source-wall-backed boundary run check (catches e.g. 4F corridor projected onto 2-3F)
            reg_t = tp.buffer(0.5)
            sup_tgt = _support_geom(tgt_sess, reg_t)
            backed_t = translate(backed_src, xoff=-dx, yoff=-dy)
            unsup = backed_t.difference(sup_tgt) if not sup_tgt.is_empty else backed_t
            unsup_parts = list(unsup.geoms) if hasattr(unsup, "geoms") else ([unsup] if not unsup.is_empty else [])
            max_unsup_run = max((g.length for g in unsup_parts), default=0.0)
            unsup_tot = float(unsup.length) if not unsup.is_empty else 0.0
            if max_unsup_run >= 0.85 or unsup_tot >= 2.5:
                skip_reasons.append(
                    f"目标层缺少对应边界墙体/邻室支撑（连续缺失 {max_unsup_run:.2f} m，累计 {unsup_tot:.2f} m），边界轮廓不同"
                )

            # 4. Local wall & opening layout diff
            near_t = tp.buffer(0.35)
            b_edges = unary_union([g.intersection(near_t) for g in (tgt_sess.walls + tgt_sess.openings) if near_t.intersects(g)])
            denom = max((a_edges.length if not a_edges.is_empty else 0.0) + (b_edges.length if not b_edges.is_empty else 0.0), 1e-6)
            a_shift = translate(a_edges, xoff=-dx, yoff=-dy) if not a_edges.is_empty else Polygon()
            diff_a = a_shift.difference(b_edges.buffer(0.08)).length if (not a_shift.is_empty and not b_edges.is_empty) else (a_shift.length if not a_shift.is_empty else 0.0)
            diff_b = b_edges.difference(a_shift.buffer(0.08)).length if (not b_edges.is_empty and not a_shift.is_empty) else (b_edges.length if not b_edges.is_empty else 0.0)
            wall_diff_ratio = (diff_a + diff_b) / denom
            if wall_diff_ratio > 0.16:
                skip_reasons.append(f"目标层局部墙线差异过大（{wall_diff_ratio * 100:.1f}%）")

            # 5. Room-label consistency check
            tgt_labels = sorted({t for t, p in tgt_sess.labels if tp.covers(p) or tp.distance(p) <= 0.15})
            foreign_labels = [t for t in tgt_labels if t not in set(src_labels)]
            if foreign_labels:
                skip_reasons.append(f"目标层该区域包含不同房名（{' / '.join(foreign_labels)}）")
            elif src_labels and not tgt_labels:
                skip_reasons.append(f"目标层对应位置缺少房名「{' / '.join(src_labels)}」（可能为单层专用空间）")

            if source_has_risks:
                skip_reasons.insert(
                    0,
                    "来源轮廓仍存在未修正的客观风险（" + "；".join(source_warnings) + "），默认不勾选，请逐层核对叠图后再手动选择",
                )

            eligible = len(skip_reasons) == 0
            overlay = self._build_overlay(tgt_sess, tp, [o["room"] for o in overlap_rooms])
            targets.append({
                "floor": tgt_floor,
                "eligible": eligible,
                "default_checked": eligible,
                "can_force_check": len(overlap_rooms) == 0,
                "skip_reasons": skip_reasons,
                "skip_reason": "；".join(skip_reasons),
                "shift_m": [round(dx, 3), round(dy, 3)],
                "area_m2": round(tp.area, 2),
                "wall_diff_pct": round(wall_diff_ratio * 100.0, 1),
                "max_unsup_run_m": round(max_unsup_run, 2),
                "new_inner_wall_m": round(new_inner, 2),
                "overlap_rooms": overlap_rooms,
                "target_labels": tgt_labels,
                "projected_polygon": _coords_2d(tp.exterior),
                "projected_holes": [_coords_2d(ring) for ring in tp.interiors],
                "overlay": overlay,
            })

        return {
            "status": "OK",
            "source_floor": src_floor,
            "room_index": room_index,
            "room_name": src_room.name,
            "area_m2": round(poly.area, 2),
            "source_has_risks": source_has_risks,
            "source_warnings": source_warnings,
            "eligible_floors": [t["floor"] for t in targets if t["eligible"]],
            "skipped_floors": [t["floor"] for t in targets if not t["eligible"]],
            "targets": targets,
        }

    @staticmethod
    def _capture_floor_recovery(tsess: WorkbenchSession) -> Dict[str, Any]:
        return {
            "state": tsess._snapshot(op_id=tsess.latest_op_id, batch_id=tsess.latest_batch_id),
            "history": copy.deepcopy(tsess.history),
            "op_seq": tsess._op_seq,
            "last_saved_dxf": tsess.last_saved_dxf,
            "last_export": copy.deepcopy(tsess.last_export),
            "last_revision_tag": tsess.last_revision_tag,
            "version": tsess.version,
        }

    @staticmethod
    def _restore_floor_recovery(
        tsess: WorkbenchSession,
        rinfo: Dict[str, Any],
        aborted_rev_dir: Optional[Path] = None,
        tag: str = "aborted_batch",
    ) -> Optional[str]:
        """Restore a floor session to exact pre-batch state and quarantine any aborted revision dir (#30)."""
        err: Optional[str] = None
        st = rinfo["state"]
        tsess.rooms = st["rooms"]
        tsess.labels = st["labels"]
        tsess.extra_bridges = st["extra_bridges"]
        tsess.ignored_seals = st["ignored_seals"]
        tsess.exported_total_area_m2 = st["exported_total_area_m2"]
        tsess.latest_op_id = st["op_id"]
        tsess.latest_batch_id = st["batch_id"]
        tsess.history = rinfo["history"]
        tsess._op_seq = rinfo["op_seq"]
        tsess.last_saved_dxf = rinfo["last_saved_dxf"]
        tsess.last_export = rinfo["last_export"]
        tsess.last_revision_tag = rinfo["last_revision_tag"]
        tsess.version = rinfo["version"]
        if aborted_rev_dir and aborted_rev_dir.exists():
            try:
                aborted_rev_dir.rename(tsess.out_dir / f"_{tag}_{aborted_rev_dir.name}_{time.time_ns()}")
            except OSError as exc:
                err = f"{type(exc).__name__}: 无法清理中止目录 {aborted_rev_dir.name}"
        try:
            tsess.existing_revisions = tsess._scan_existing_revisions()
        except OSError:
            pass
        tsess._invalidate_cache()
        tsess.review_items = tsess._compute_review_items()
        return err

    def export_handoff_bundle(
        self,
        dest_dir: Path | str,
        allow_new_dir: bool = True,
    ) -> Dict[str, Any]:
        """Export each floor's latest DXF + matching *.workbench_state.json + handoff_manifest.json (#31/#34).

        - Guarantees unique per-floor DXF & state filenames BEFORE writing a single byte (no silent overwrite).
        - Never mixes into a non-empty destination directory: allocates a fresh sibling dir (<name>_v02...)
          when allow_new_dir=True, or rejects with DEST_NOT_EMPTY when allow_new_dir=False.
        - Syncs edit_dxf / edit_dxf_name inside each sidecar JSON so reopening validates cleanly.
        """
        requested = Path(dest_dir).resolve()
        created_new_dir = False
        if requested.exists():
            if not requested.is_dir():
                return {"status": "INVALID_DEST", "message": "目标路径不是文件夹。"}
            if any(requested.iterdir()):
                if not allow_new_dir:
                    return {
                        "status": "DEST_NOT_EMPTY",
                        "message": "目标交接目录非空，已拒绝写入以避免混入旧楼层文件；请指定空目录或允许自动新建目录。",
                    }
                # Atomically allocate a fresh sibling directory so existing user files are NEVER modified or mixed!
                n = 2
                while True:
                    cand_dir = requested.parent / f"{requested.name}_v{n:02d}"
                    try:
                        cand_dir.mkdir(parents=False, exist_ok=False)
                        dest = cand_dir
                        created_new_dir = True
                        break
                    except FileExistsError:
                        n += 1
            else:
                dest = requested
        else:
            requested.mkdir(parents=True, exist_ok=True)
            dest = requested

        # Phase 1: Assign guaranteed-unique filenames for every floor BEFORE writing anything (#34)
        plan: List[Tuple[str, WorkbenchSession, Path, Path, Path]] = []
        used_names: set[str] = set()
        for fl in self.floor_order:
            s = self.sessions[fl]
            src_dxf = s.last_saved_dxf if (s.last_saved_dxf and s.last_saved_dxf.exists()) else s.src_dxf
            safe_fl = re.sub(r"[^A-Za-z0-9_\u4e00-\u9fff-]+", "_", fl).strip("_") or "FLOOR"
            cand_name = src_dxf.name
            if not re.match(rf"^{re.escape(safe_fl)}(?:[_\-.]|$)", cand_name, re.I) or cand_name.lower() in used_names:
                cand_name = f"{safe_fl}_{src_dxf.name}"
            if cand_name.lower() in used_names:
                stem = Path(cand_name).stem
                suf = Path(cand_name).suffix or ".dxf"
                k = 2
                while f"{stem}_{k}{suf}".lower() in used_names:
                    k += 1
                cand_name = f"{stem}_{k}{suf}"
            used_names.add(cand_name.lower())
            dst_dxf = dest / cand_name
            dst_state = dst_dxf.with_suffix(".workbench_state.json")
            plan.append((fl, s, src_dxf, dst_dxf, dst_state))

        if len({p[3].name.lower() for p in plan}) != len(self.floor_order):
            return {"status": "NAME_COLLISION", "message": "无法为所有楼层分配唯一交接文件名，已拒绝写入。"}

        # Phase 2: Write each floor's DXF, updated sidecar JSON, and handoff_manifest.json
        bundled: List[Dict[str, str]] = []
        manifest_floors: List[Dict[str, str]] = []
        for fl, s, src_dxf, dst_dxf, dst_state in plan:
            shutil.copy2(src_dxf, dst_dxf)
            src_state = src_dxf.parent / "workbench_state.json"
            if not src_state.exists():
                src_state = src_dxf.with_suffix(".workbench_state.json")
            rec: Optional[Dict[str, Any]] = None
            if src_state.exists():
                try:
                    loaded = json.loads(src_state.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict) and isinstance(loaded.get("rooms"), list):
                        rec = loaded
                except Exception:
                    rec = None
            if rec is None:
                rec = {
                    "revision": s.last_revision_tag or "source",
                    "saved_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                    "source_name": s.src_dxf.name,
                    "source_sha256": s.src_sha256,
                    "floor": s.floor_label,
                    "model_floor": s.model_floor,
                    "height_m": s.height_m,
                    "edit_total_area_m2": round(sum(r.polygon.area for r in s.rooms), 2),
                    "exported_total_area_m2": s.exported_total_area_m2,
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
                            "objective_risks": list(r.objective_risks),
                            "batch_eligible": r.is_batch_eligible,
                        }
                        for r in s.rooms
                    ],
                }
            # Always sync sidecar edit_dxf / edit_dxf_name / edit_dxf_sha256 / min_area_m2 (#34/#35/#36)
            dxf_sha = _file_sha256(dst_dxf)
            rec["floor"] = fl
            rec["min_area_m2"] = s.min_area_m2
            rec["edit_dxf"] = str(dst_dxf)
            rec["edit_dxf_name"] = dst_dxf.name
            rec["edit_dxf_sha256"] = dxf_sha
            dst_state.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
            state_sha = _file_sha256(dst_state)
            bundled.append({"floor": fl, "dxf": str(dst_dxf), "state": str(dst_state)})
            manifest_floors.append({
                "floor": fl,
                "dxf_name": dst_dxf.name,
                "dxf_sha256": dxf_sha,
                "state_name": dst_state.name,
                "state_sha256": state_sha,
                "revision": str(rec.get("revision") or ""),
                "min_area_m2": s.min_area_m2,
            })

        manifest_path = dest / "handoff_manifest.json"
        manifest_path.write_text(
            json.dumps(
                {
                    "schema": "cad2ies_handoff_v1",
                    "saved_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                    "floor_count": len(manifest_floors),
                    "min_area_m2": self.min_area_m2,
                    "floors": manifest_floors,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        return {
            "status": "OK",
            "dest_dir": str(dest),
            "created_new_dir": created_new_dir,
            "floor_count": len(bundled),
            "manifest": str(manifest_path),
            "files": bundled,
        }

    def apply_cross_floor_sync(
        self,
        src_floor: str,
        room_index: int,
        selected_floors: Sequence[str],
        run_export: bool = True,
    ) -> Dict[str, Any]:
        """Apply a verified room contour to user-selected floors atomically (exception-safe all-or-nothing, #22/#30)."""
        prev = self.preview_cross_floor_sync(src_floor, room_index)
        if prev.get("status") != "OK":
            return prev

        selected_set = list(dict.fromkeys(str(f) for f in selected_floors if str(f) != src_floor))
        if not selected_set:
            return {"status": "NO_SELECTION", "message": "未勾选任何目标楼层，未做修改。"}

        tgt_map = {t["floor"]: t for t in prev["targets"]}
        for fl in selected_set:
            if fl not in tgt_map:
                return {"status": "NOT_FOUND", "message": f"无效目标楼层: {fl}"}
            if tgt_map[fl]["overlap_rooms"]:
                return {
                    "status": "OVERLAP_CONFLICT",
                    "message": f"目标楼层 {fl} 存在已有房间重叠，拒绝跨层写入。",
                }
            if tgt_map[fl]["shift_m"] is None:
                return {
                    "status": "ALIGNMENT_FAILED",
                    "message": f"目标楼层 {fl} 无法对齐，拒绝跨层写入。",
                }

        # Pre-flight writability probe on ALL target floors BEFORE mutating any floor (#30)
        for fl in selected_set:
            werr = _check_dir_writable(self.sessions[fl].out_dir)
            if werr:
                return {
                    "status": "BATCH_FAILED",
                    "failed_floor": fl,
                    "manual_check_floors": [],
                    "message": f"楼层 {fl} 输出目录不可写（{werr}），已取消整批同步，所有楼层未做改动。",
                }

        recovery = {fl: self._capture_floor_recovery(self.sessions[fl]) for fl in selected_set}
        self._batch_seq += 1
        batch_id = f"batch_{self._batch_seq:03d}"
        applied: List[Dict[str, Any]] = []
        done_floors: List[Tuple[str, Optional[Path]]] = []
        floor_ops: Dict[str, str] = {}

        for fl in selected_set:
            tinfo = tgt_map[fl]
            tsess = self.sessions[fl]
            try:
                res = tsess.confirm_candidate(
                    tinfo["projected_polygon"],
                    holes=tinfo["projected_holes"],
                    name=prev["room_name"],
                    run_export=run_export,
                    boundary_verified=True,
                    review_reasons=(),
                    objective_risks=prev.get("source_warnings", ()),
                    batch_id=batch_id,
                )
            except Exception as exc:
                res = {"status": "IO_ERROR", "message": f"{type(exc).__name__}: 写入失败"}

            if res.get("status") != "OK":
                manual_check: List[str] = []
                # Roll back current failing floor AND every previously applied floor!
                if self._restore_floor_recovery(tsess, recovery[fl], tag="aborted_batch_apply"):
                    manual_check.append(fl)
                for rfl, aborted_dir in reversed(done_floors):
                    if self._restore_floor_recovery(self.sessions[rfl], recovery[rfl], aborted_dir, tag="aborted_batch_apply"):
                        manual_check.append(rfl)
                extra = f"（需人工核对楼层：{'、'.join(manual_check)}）" if manual_check else ""
                return {
                    "status": "BATCH_FAILED",
                    "failed_floor": fl,
                    "manual_check_floors": manual_check,
                    "message": f"楼层 {fl} 写入失败（{res.get('message') or res.get('status')}），已回滚本批所有楼层{extra}。修复目录权限后可重试。",
                }

            rev_dir_str = (res.get("export") or {}).get("revision_dir")
            done_floors.append((fl, Path(rev_dir_str) if rev_dir_str else None))
            floor_ops[fl] = str(res["op_id"])
            applied.append({
                "floor": fl,
                "op_id": res["op_id"],
                "room_name": res["room_name"],
                "area_m2": res["area_m2"],
                "export": res["export"],
            })

        applied_floors = [fl for fl, _ in done_floors]
        batch_rec = {
            "batch_id": batch_id,
            "source_floor": src_floor,
            "room_name": prev["room_name"],
            "affected_floors": list(applied_floors),
            "floor_ops": floor_ops,
            "applied": applied,
        }
        self.batch_history.append(batch_rec)
        return {
            "status": "OK",
            "batch_id": batch_rec["batch_id"],
            "source_floor": src_floor,
            "room_name": prev["room_name"],
            "applied_floors": applied_floors,
            "floor_ops": floor_ops,
            "applied": applied,
        }

    def undo_batch(self, run_export: bool = True) -> Dict[str, Any]:
        """Undo the most recent cross-floor batch ONLY if EVERY affected floor's top op still matches (#29/#30)."""
        if not self.batch_history:
            return {"status": "EMPTY", "message": "没有可撤销的跨层批量操作。"}
        rec = self.batch_history[-1]
        batch_id = rec["batch_id"]
        floor_ops: Dict[str, str] = rec.get("floor_ops", {})

        # 1. Pre-flight check on ALL affected floors BEFORE mutating any state or popping batch_history!
        conflict_floors: List[Dict[str, str]] = []
        for fl in rec["affected_floors"]:
            tsess = self.sessions[fl]
            expected_op = floor_ops.get(fl, "")
            top = tsess.history[-1] if tsess.history else None
            if (
                top is None
                or top.get("op_id") != expected_op
                or top.get("batch_id") != batch_id
                or tsess.latest_op_id != expected_op
            ):
                if top is None or not any(h.get("op_id") == expected_op for h in tsess.history):
                    reason = "该层已被单独撤销或栈中不再包含本批次操作"
                else:
                    reason = "该层在本批次之后已有新的单层编辑"
                conflict_floors.append({"floor": fl, "reason": reason})

        if conflict_floors:
            desc = "、".join(f"{c['floor']}（{c['reason']}）" for c in conflict_floors)
            return {
                "status": "BATCH_UNDO_CONFLICT",
                "batch_id": batch_id,
                "conflict_floors": conflict_floors,
                "message": f"拒绝整批撤销 {batch_id}以防误撤：{desc}。请先处理冲突楼层或逐层撤销。",
            }

        # 2. Pre-flight writability probe on ALL affected floors (#30)
        for fl in rec["affected_floors"]:
            werr = _check_dir_writable(self.sessions[fl].out_dir)
            if werr:
                return {
                    "status": "BATCH_UNDO_FAILED",
                    "batch_id": batch_id,
                    "failed_floor": fl,
                    "manual_check_floors": [],
                    "message": f"楼层 {fl} 输出目录不可写（{werr}），已取消整批撤销，所有楼层与批次记录保持不变。",
                }

        # 3. Capture full recovery snapshots for all affected floors before executing any undo
        recovery = {fl: self._capture_floor_recovery(self.sessions[fl]) for fl in rec["affected_floors"]}

        # 4. Execute undo floor by floor; roll back failing floor AND already-undone floors if ANY floor fails!
        restored: List[Dict[str, Any]] = []
        done_floors: List[Tuple[str, Optional[Path]]] = []
        for fl in rec["affected_floors"]:
            tsess = self.sessions[fl]
            try:
                u = tsess.undo(run_export=run_export)
            except Exception as exc:
                u = {"status": "IO_ERROR", "message": f"{type(exc).__name__}: 写入失败"}
            if u.get("status") != "OK":
                manual_check: List[str] = []
                if self._restore_floor_recovery(tsess, recovery[fl], tag="aborted_batch_undo"):
                    manual_check.append(fl)
                for rfl, aborted_rev_dir in reversed(done_floors):
                    if self._restore_floor_recovery(self.sessions[rfl], recovery[rfl], aborted_rev_dir, tag="aborted_batch_undo"):
                        manual_check.append(rfl)
                extra = f"（需人工核对楼层：{'、'.join(manual_check)}）" if manual_check else ""
                return {
                    "status": "BATCH_UNDO_FAILED",
                    "batch_id": batch_id,
                    "failed_floor": fl,
                    "manual_check_floors": manual_check,
                    "message": f"楼层 {fl} 撤销重导失败（{u.get('message') or u.get('status')}），已恢复其余楼层与批次记录{extra}。修复目录权限后可重试。",
                }
            rev_dir_str = (u.get("export") or {}).get("revision_dir")
            done_floors.append((fl, Path(rev_dir_str) if rev_dir_str else None))
            restored.append({"floor": fl, **u})

        # 5. Pop batch_history ONLY after EVERY floor succeeded!
        self.batch_history.pop()
        return {
            "status": "OK",
            "batch_id": batch_id,
            "room_name": rec["room_name"],
            "restored_floors": [fl for fl, _ in done_floors],
            "details": restored,
        }

    def get_state(self) -> Dict[str, Any]:
        st = self.current.get_state()
        st.update({
            "multi_floor": True,
            "active_floor": self.active_floor,
            "can_undo_batch": len(self.batch_history) > 0,
            "batch_history_depth": len(self.batch_history),
            "floors": [
                {
                    "floor": fl,
                    "rooms_count": len(self.sessions[fl].rooms),
                    "review_count": len(self.sessions[fl].review_items),
                    "boundary_review_count": len(self.sessions[fl]._compute_boundary_review_items()),
                    "edit_total_area_m2": round(sum(r.polygon.area for r in self.sessions[fl].rooms), 2),
                    "last_revision": self.sessions[fl].last_revision_tag,
                }
                for fl in self.floor_order
            ],
        })
        return st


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
  #floor-bar { display: none; padding: 7px 10px; border-bottom: 1px solid #2b3648; background: #161d29; flex-wrap: wrap; gap: 5px; }
  .fl-btn { padding: 3px 8px; font-size: 11px; border-radius: 4px; background: #222d3f; border: 1px solid #384963; color: #cbd6e6; cursor: pointer; }
  .fl-btn.active { background: #2563eb; border-color: #60a5fa; color: #fff; font-weight: 600; }
  #batch-modal { display: none; position: fixed; inset: 0; background: rgba(8,12,20,0.82); z-index: 99; align-items: center; justify-content: center; padding: 20px; }
  #batch-card { background: #1c2432; border: 1px solid #3b5375; border-radius: 8px; width: 920px; max-width: 96vw; max-height: 90vh; display: flex; flex-direction: column; overflow: hidden; }
  #batch-head { padding: 12px 16px; border-bottom: 1px solid #2b3648; display: flex; justify-content: space-between; align-items: center; }
  #batch-grid { padding: 14px 16px; overflow-y: auto; display: grid; grid-template-columns: repeat(auto-fill, minmax(260px, 1fr)); gap: 12px; }
  .b-tile { background: #141923; border: 1px solid #2b3648; border-radius: 6px; padding: 9px; font-size: 11.5px; }
  .b-tile.ok { border-color: #1f8a52; }
  .b-tile.skip { border-color: #7c4a12; opacity: 0.88; }
  .b-svg { width: 100%; height: 150px; background: #0d121a; border-radius: 4px; margin: 6px 0; display: block; }
  #batch-foot { padding: 10px 16px; border-top: 1px solid #2b3648; display: flex; justify-content: flex-end; gap: 8px; }
</style>
</head>
<body>
<div id="sidebar">
  <div id="header">
    <h1>cad2ies 离线复核补框工作台</h1>
    <div id="stats">正在加载底图...</div>
  </div>
  <div id="floor-bar"></div>
  <div class="panel">
    <div class="panel-title">操作模式</div>
    <div class="btn-row">
      <button id="btn-pick" class="active" onclick="setTool('pick')">点选补框</button>
      <button id="btn-bridge" onclick="setTool('bridge')">补封口边 (2点)</button>
      <button onclick="resetView()">重置视图</button>
    </div>
    <div class="btn-row">
      <button id="btn-undo" onclick="doUndo()" disabled>撤销上一步</button>
      <button id="btn-undo-batch" class="warn-btn" onclick="doUndoBatch()" style="display:none;">撤销整批同步</button>
      <button id="btn-handoff" onclick="exportHandoff()" style="display:none;">导出交接包</button>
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

<div id="batch-modal">
  <div id="batch-card">
    <div id="batch-head">
      <div id="batch-title" style="font-weight:600;font-size:14px;">跨层批量确认预览</div>
      <button onclick="closeBatchModal()">关闭</button>
    </div>
    <div id="batch-grid"></div>
    <div id="batch-foot">
      <button onclick="closeBatchModal()">取消</button>
      <button class="primary" onclick="applyBatchSync()">确认整批同步选中楼层</button>
    </div>
  </div>
</div>

<script>
let STATE = null;
let TOOL = 'pick'; // 'pick' | 'bridge' | 'append' | 'rmseal'
let PROPOSAL = null; // full response with candidates[]
let DIAG_HIGHLIGHT = []; // diagnostic highlight rings on NO_CANDIDATE (#22)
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
  const ubBtn = document.getElementById('btn-undo-batch');
  if (ubBtn) ubBtn.style.display = s.can_undo_batch ? 'inline-block' : 'none';
  const hoBtn = document.getElementById('btn-handoff');
  if (hoBtn) hoBtn.style.display = (s.multi_floor && s.floors && s.floors.length > 1) ? 'inline-block' : 'none';
  const fb = document.getElementById('floor-bar');
  if (fb) {
    if (s.multi_floor && s.floors && s.floors.length > 1) {
      fb.style.display = 'flex';
      fb.innerHTML = s.floors.map(f =>
        `<button class="fl-btn ${f.floor===s.active_floor?'active':''}" onclick="switchFloor('${f.floor}')">` +
        `${f.floor} (${f.rooms_count}间${f.review_count?` · 漏${f.review_count}`:''})</button>`
      ).join('');
    } else {
      fb.style.display = 'none';
    }
  }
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
    const hasRisk = r.objective_risks && r.objective_risks.length > 0;
    const syncBtn = (s.multi_floor && r.boundary_verified)
      ? `<button style="padding:1px 5px;font-size:10px;background:${hasRisk?'#7c4a12':'#1d4ed8'};border-color:${hasRisk?'#f59e0b':'#60a5fa'};" onclick="event.stopPropagation();openBatchPreview(${r.index})">${hasRisk?'跨层⚠':'跨层'}</button> `
      : '';
    return `<div class="list-item" onclick="zoomTo(${r.cx},${r.cy},12)">` +
      `<span>${r.name} <span style="color:#9fb0c8;">${r.area_m2}${expStr}m²</span></span>` +
      `<span><span class="badge ${badgeCls}">${badgeTxt}</span> ${syncBtn}` +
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
  for (const dh of (DIAG_HIGHLIGHT || [])) {
    out.push(`<path d="${polyPath(dh)}" fill="rgba(244,63,94,0.38)" stroke="#fb7185" stroke-width="0.14" stroke-dasharray="0.2 0.1"/>`);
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
    objective_risks: cand.warnings || [],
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

let BATCH_PREV = null;

async function switchFloor(fl) {
  PROPOSAL = null;
  ACTIVE_IDX = 0;
  showCandidateUI();
  await api('/api/switch_floor', {floor: fl});
  await reloadState(true);
  setHud(`已切换到楼层 ${fl}。`);
}

function renderMiniOverlay(ov) {
  if (!ov) return '<div class="b-svg" style="display:flex;align-items:center;justify-content:center;color:#94a3b8;">无法对齐</div>';
  const [x0, y0, x1, y1] = ov.bounds;
  const vb = `${x0} ${-y1} ${Math.max(x1-x0,1)} ${Math.max(y1-y0,1)}`;
  let parts = [];
  for (const w of ov.walls) {
    parts.push(`<polyline points="${w.map(p=>`${p[0]},${-p[1]}`).join(' ')}" fill="none" stroke="#64748b" stroke-width="0.09"/>`);
  }
  for (const r of ov.existing_rooms) {
    parts.push(`<path d="${polyPath(r.coords)}" fill="rgba(52,211,153,0.22)" stroke="#34d399" stroke-width="0.09"/>`);
  }
  for (const r of ov.conflict_rooms) {
    parts.push(`<path d="${polyPath(r.coords)}" fill="rgba(248,113,113,0.42)" stroke="#f87171" stroke-width="0.14"/>`);
  }
  parts.push(`<path d="${polyPath(ov.projected_polygon, ov.projected_holes)}" fill="rgba(59,130,246,0.36)" fill-rule="evenodd" stroke="#60a5fa" stroke-width="0.16"/>`);
  return `<svg class="b-svg" viewBox="${vb}">${parts.join('')}</svg>`;
}

async function openBatchPreview(roomIndex) {
  setHud('正在按共同墙线对齐其他楼层并比对局部边界...');
  const res = await api('/api/batch_preview', {room_index: roomIndex});
  if (res.status !== 'OK') {
    setHud(res.message || '无法发起跨层预览');
    return;
  }
  BATCH_PREV = res;
  const riskBanner = res.source_has_risks
    ? `<div style="grid-column:1/-1;background:#3f260a;border:1px solid #d97706;border-radius:6px;padding:8px 10px;color:#fde68a;font-size:12px;">⚠ 来源轮廓仍含未修正客观风险：${res.source_warnings.join('；')}。已自动取消所有楼层默认勾选，请逐层核对叠图后再决定。</div>`
    : '';
  document.getElementById('batch-title').textContent =
    `跨层批量预览：来源 ${res.source_floor} 「${res.room_name}」(${res.area_m2} m²) · 推荐同步 ${res.eligible_floors.length} 层，默认跳过 ${res.skipped_floors.length} 层`;
  document.getElementById('batch-grid').innerHTML = riskBanner + res.targets.map(t => {
    const dis = t.can_force_check ? '' : 'disabled';
    const chk = t.default_checked ? 'checked' : '';
    const statusTxt = t.eligible
      ? `<span class="badge green">推荐同步 · 墙差 ${t.wall_diff_pct}%</span>`
      : `<span class="badge amber">默认跳过</span>`;
    const reasonHtml = t.skip_reason ? `<div style="color:#fcd34d;margin-top:4px;line-height:1.4;">⚠ ${t.skip_reason}</div>` : `<div style="color:#86efac;margin-top:4px;">✓ 墙线吻合、无重叠、房名匹配</div>`;
    return `<div class="b-tile ${t.eligible?'ok':'skip'}">` +
      `<div style="display:flex;justify-content:space-between;align-items:center;">` +
      `<label style="display:flex;align-items:center;gap:5px;cursor:pointer;font-weight:600;">` +
      `<input type="checkbox" class="batch-fl-chk" value="${t.floor}" ${chk} ${dis}> ${t.floor} (${t.area_m2} m²)</label>${statusTxt}</div>` +
      renderMiniOverlay(t.overlay) + reasonHtml + `</div>`;
  }).join('');
  document.getElementById('batch-modal').style.display = 'flex';
}

function closeBatchModal() {
  document.getElementById('batch-modal').style.display = 'none';
}

async function applyBatchSync() {
  if (!BATCH_PREV) return;
  const selected = [...document.querySelectorAll('.batch-fl-chk:checked')].map(el => el.value);
  if (!selected.length) { setHud('请至少勾选一个目标楼层。'); return; }
  closeBatchModal();
  setHud(`正在向 ${selected.join('、')} 批量同步「${BATCH_PREV.room_name}」并重导...`);
  const res = await api('/api/batch_apply', {room_index: BATCH_PREV.room_index, selected_floors: selected});
  await reloadState(false);
  if (res.status === 'OK') {
    setHud(`整批同步完成（${res.batch_id}）：已更新 ${res.applied_floors.join('、')}，未选楼层未改动，可随时点「撤销整批同步」恢复！`);
  } else {
    setHud('批量同步未执行：' + (res.message || res.status));
  }
}

async function doUndoBatch() {
  setHud('正在撤销整批跨层同步并恢复所有受影响楼层...');
  const res = await api('/api/batch_undo', {});
  await reloadState(false);
  setHud(res.status === 'OK' ? `已整批撤销 ${res.batch_id}：已恢复 ${res.restored_floors.join('、')}。` : (res.message || '无可撤销批次'));
}

async function exportHandoff() {
  setHud('正在打包全部楼层编辑图与复核状态到新交接目录...');
  const res = await api('/api/export_handoff', {});
  if (res.status === 'OK') {
    setHud(`已打包 ${res.floor_count} 层交接包（独立新目录，未覆盖旧版）：${res.dest_dir}`);
  } else {
    setHud('导出交接包失败：' + (res.message || res.status));
  }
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
    DIAG_HIGHLIGHT = [];
    ACTIVE_IDX = res.active_index || 0;
    showCandidateUI();
    const multiMsg = res.candidate_count > 1
      ? `发现 ${res.candidate_count} 个差异候选！可在左侧切换对比，并用「追加相邻片段 / 撤误封线 / 补封口边」修正。`
      : `已生成候选框「${res.suggested_name}」(${res.area_m2} m²)。`;
    setHud(multiMsg);
  } else {
    PROPOSAL = null;
    DIAG_HIGHLIGHT = res.diagnostic_highlight || [];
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


def create_server(session: WorkbenchSession | MultiFloorWorkbench, port: int = 0) -> socketserver.TCPServer:
    is_multi = isinstance(session, MultiFloorWorkbench)

    def _active() -> WorkbenchSession:
        return session.current if is_multi else session  # type: ignore[return-value]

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
            cur = _active()
            if path == "/api/switch_floor" and is_multi:
                res = session.switch_floor(str(body["floor"]))  # type: ignore[union-attr]
            elif path == "/api/batch_preview" and is_multi:
                res = session.preview_cross_floor_sync(session.active_floor, int(body["room_index"]))  # type: ignore[union-attr]
            elif path == "/api/batch_apply" and is_multi:
                res = session.apply_cross_floor_sync(
                    session.active_floor,  # type: ignore[union-attr]
                    int(body["room_index"]),
                    body.get("selected_floors", ()),
                )
            elif path == "/api/batch_undo" and is_multi:
                res = session.undo_batch()  # type: ignore[union-attr]
            elif path == "/api/export_handoff" and is_multi:
                dest = body.get("dest_dir") or str(session.out_dir / "handoff_bundle")  # type: ignore[union-attr]
                res = session.export_handoff_bundle(dest)  # type: ignore[union-attr]
            elif path == "/api/propose":
                res = cur.propose_room(body["x"], body["y"], close_mm=body.get("close_mm"))
            elif path == "/api/append_segment":
                res = cur.append_segment(
                    body["base_polygon"],
                    body.get("base_holes", ()),
                    body["x"],
                    body["y"],
                    close_mm=body.get("close_mm"),
                )
            elif path == "/api/ignore_seal":
                res = cur.ignore_seal(body["seal"])
            elif path == "/api/clear_ignored_seals":
                res = cur.clear_ignored_seals()
            elif path == "/api/confirm":
                res = cur.confirm_candidate(
                    body["polygon"],
                    holes=body.get("holes", ()),
                    name=body.get("name", ""),
                    boundary_verified=bool(body.get("boundary_verified", False)),
                    review_reasons=body.get("review_reasons", ()),
                    objective_risks=body.get("objective_risks", ()),
                )
            elif path == "/api/verify_boundary":
                res = cur.set_boundary_verified(
                    int(body["index"]),
                    verified=bool(body.get("verified", True)),
                    run_export=bool(body.get("run_export", False)),
                )
            elif path == "/api/undo":
                res = cur.undo()
            elif path == "/api/delete":
                res = cur.delete_room(int(body["index"]))
            elif path == "/api/bridge":
                res = cur.add_bridge(float(body["x1"]), float(body["y1"]), float(body["x2"]), float(body["y2"]))
            elif path == "/api/clear_bridges":
                res = cur.clear_bridges()
            else:
                self.send_error(404)
                return
            self._send_json(res)

    socketserver.TCPServer.allow_reuse_address = True
    return socketserver.TCPServer(("127.0.0.1", port), Handler)


def _resolve_input_dxfs(
    raw_inputs: Sequence[str],
    allow_incomplete_manifest: bool = False,
) -> List[Path]:
    """Resolve input DXF files or directories.

    - Ordinary directory (no handoff_manifest.json): scans *_edit_rooms.dxf (or *.dxf).
    - Handoff directory (contains handoff_manifest.json): STRICTLY validates the manifest
      (schema, floor count, uniqueness, DXF & sidecar state existence/revision). NEVER falls
      back to directory globbing (prevents silently loading stale/previous-revision DXFs, #36).
    """
    found: List[Path] = []
    for item in raw_inputs:
        p = Path(item).resolve()
        if p.is_dir():
            manifest = p / "handoff_manifest.json"
            if manifest.exists():
                try:
                    mf = json.loads(manifest.read_text(encoding="utf-8"))
                except Exception as exc:
                    raise ValueError(f"交接清单 {manifest.name} 已损坏，无法解析（拒绝按目录盲扫）: {exc}") from exc
                if not isinstance(mf, dict) or not isinstance(mf.get("floors"), list) or not mf["floors"]:
                    raise ValueError(f"交接清单 {manifest.name} 格式无效（缺少 floors 列表），拒绝按目录盲扫。")
                floors = mf["floors"]
                if mf.get("floor_count") is not None and int(mf["floor_count"]) != len(floors):
                    raise ValueError(f"交接清单 {manifest.name} 楼层计数不一致（声明 {mf['floor_count']} vs 实际 {len(floors)}）。")
                seen_fl: set[str] = set()
                mf_paths: List[Path] = []
                issues: List[str] = []
                for entry in floors:
                    fl = str(entry.get("floor") or "").strip()
                    dxf_name = str(entry.get("dxf_name") or "").strip()
                    exp_dxf_sha = str(entry.get("dxf_sha256") or "").strip().lower()
                    state_name = str(entry.get("state_name") or "").strip()
                    exp_state_sha = str(entry.get("state_sha256") or "").strip().lower()
                    exp_rev = str(entry.get("revision") or "").strip()
                    if not fl or fl in seen_fl:
                        issues.append(f"楼层标识缺失或重复: {fl!r}")
                        continue
                    seen_fl.add(fl)
                    dxf_p = (p / dxf_name).resolve() if dxf_name else None
                    if not dxf_name or dxf_p is None or not dxf_p.exists():
                        issues.append(f"楼层 {fl} 缺失清单指定的 DXF: {dxf_name or '<空>'}")
                        continue
                    if exp_dxf_sha and _file_sha256(dxf_p).lower() != exp_dxf_sha:
                        issues.append(f"楼层 {fl} DXF 内容摘要不匹配（疑似混入其他同名同版本文件）: {dxf_name}")
                        continue
                    if state_name:
                        st_p = (p / state_name).resolve()
                        if not st_p.exists():
                            issues.append(f"楼层 {fl} 缺失配套状态文件: {state_name}")
                            continue
                        if exp_state_sha and _file_sha256(st_p).lower() != exp_state_sha:
                            issues.append(f"楼层 {fl} 状态文件内容摘要不匹配: {state_name}")
                            continue
                        st_data, st_status = _load_valid_sidecar_state(dxf_p)
                        if st_status != "OK" or st_data is None:
                            issues.append(f"楼层 {fl} 配套状态文件异常 ({st_status}): {state_name}")
                            continue
                        if exp_rev and str(st_data.get("revision") or "") != exp_rev:
                            issues.append(f"楼层 {fl} 版本不匹配（清单 {exp_rev} vs 状态 {st_data.get('revision')}）")
                            continue
                    mf_paths.append(dxf_p)
                if issues:
                    if not allow_incomplete_manifest:
                        raise FileNotFoundError("交接包校验失败（拒绝加载旧版或残缺目录）：" + "；".join(issues))
                if not mf_paths:
                    raise FileNotFoundError("交接清单中没有任何有效的 DXF 文件。")
                found.extend(mf_paths)
                continue
            cand = sorted(p.glob("*_edit_rooms.dxf"))
            if not cand:
                cand = sorted(p.glob("*.dxf"))
            found.extend(cand)
        else:
            found.append(p)
    return list(dict.fromkeys(found))


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="cad2ies offline 2D click-to-fill review workbench")
    ap.add_argument("edit_dxfs", nargs="+", help="一个或多个 *_edit_rooms.dxf，或包含多层编辑图的文件夹")
    ap.add_argument("--height", type=float, default=None, help="层高 (m)，默认沿用 DXF 内保存的层高")
    ap.add_argument("--min-area", type=float, default=None, help="最小房间面积阈值 (m²，默认沿用来源设置或 1.0)")
    ap.add_argument("--allow-incomplete-manifest", action="store_true", help="交接清单缺图时仅以不完整草稿打开清单内有效楼层")
    ap.add_argument("--out", default="", help="工作台输出目录（默认在 DXF 旁新建 *_workbench）")
    ap.add_argument("--port", type=int, default=0, help="本地端口（默认随机可用端口）")
    ap.add_argument("--no-browser", action="store_true", help="只启动服务不自动弹浏览器")
    a = ap.parse_args(argv)

    dxfs = _resolve_input_dxfs(a.edit_dxfs, allow_incomplete_manifest=a.allow_incomplete_manifest)
    if not dxfs:
        raise FileNotFoundError("未找到可用的 *_edit_rooms.dxf 文件。")
    if len(dxfs) == 1:
        wb: WorkbenchSession | MultiFloorWorkbench = WorkbenchSession(dxfs[0], out_dir=a.out or None, height_m=a.height, min_area_m2=a.min_area)
    else:
        wb = MultiFloorWorkbench(dxfs, out_dir=a.out or None, height_m=a.height, min_area_m2=a.min_area)
    srv = create_server(wb, port=a.port)
    actual_port = srv.server_address[1]
    url = f"http://127.0.0.1:{actual_port}/"
    print(f"[复核补框工作台] 仅本机离线运行: {url}")
    if isinstance(wb, MultiFloorWorkbench):
        print(f"  多层跨层批量模式: {' / '.join(wb.floor_order)} ({len(wb.floor_order)} 层)")
        print(f"  输出目录: {wb.out_dir}")
    else:
        print(f"  源图只读保留: {wb.src_dxf} (模式: {wb.session_mode})")
        print(f"  输出目录: {wb.out_dir} | 楼层 {wb.floor_label} | 已有 {len(wb.rooms)} 间 | 漏框 {len(wb.review_items)} 处")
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
