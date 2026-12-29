"""Convert an IES VE .gem file (read back via honeybee-ies) into a 100% offline 3D HTML viewer.

Usage:
    python gem_to_3d_html.py model.gem [rooms.csv] [out.html]
"""
from __future__ import annotations

import csv
import json
import sys
from pathlib import Path

from honeybee_ies.reader import model_from_ies


HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>__TITLE__</title>
<style>
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body { font-family: "Microsoft YaHei", system-ui, sans-serif; background: #141923; color: #e6edf5; display: flex; height: 100vh; overflow: hidden; }
  #sidebar { width: 300px; background: #1c2432; border-right: 1px solid #2b3648; display: flex; flex-direction: column; }
  #header { padding: 14px 16px; border-bottom: 1px solid #2b3648; }
  #header h1 { font-size: 15px; font-weight: 600; margin-bottom: 6px; }
  #stats { font-size: 12px; color: #9fb0c8; line-height: 1.6; }
  .panel { padding: 10px 16px; border-bottom: 1px solid #2b3648; font-size: 12px; }
  .panel-title { font-weight: 600; color: #cbd6e6; margin-bottom: 6px; }
  .btn-row { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 6px; }
  button { background: #293548; color: #e6edf5; border: 1px solid #3c4d66; border-radius: 4px; padding: 4px 8px; font-size: 12px; cursor: pointer; }
  button:hover { background: #364761; }
  button.active { background: #2b7de9; border-color: #4d97f5; color: #fff; }
  label.chk { display: inline-flex; align-items: center; gap: 5px; margin-right: 10px; margin-top: 4px; cursor: pointer; }
  input[type=range] { width: 100%; margin-top: 4px; }
  #search { width: 100%; padding: 6px 8px; background: #141923; border: 1px solid #3c4d66; border-radius: 4px; color: #e6edf5; font-size: 12px; margin-bottom: 6px; }
  #room-list { flex: 1; overflow-y: auto; padding: 6px 10px; }
  .room-item { padding: 6px 8px; border-radius: 4px; cursor: pointer; font-size: 12px; display: flex; justify-content: space-between; align-items: center; gap: 6px; }
  .room-item:hover { background: #263144; }
  .room-item.selected { background: #2b7de9; color: #fff; }
  .badge { font-size: 10px; padding: 1px 5px; border-radius: 3px; background: #2e4c36; color: #9be8a8; }
  .badge.bad { background: #6b2424; color: #ffb3b3; }
  #main { flex: 1; position: relative; }
  canvas { width: 100%; height: 100%; display: block; cursor: grab; }
  canvas:active { cursor: grabbing; }
  #hud { position: absolute; left: 14px; top: 14px; background: rgba(20,25,35,0.86); border: 1px solid #2b3648; border-radius: 6px; padding: 10px 12px; font-size: 12px; pointer-events: none; max-width: 340px; line-height: 1.6; }
  #legend { position: absolute; right: 14px; bottom: 14px; background: rgba(20,25,35,0.86); border: 1px solid #2b3648; border-radius: 6px; padding: 8px 12px; font-size: 11px; display: flex; gap: 12px; flex-wrap: wrap; }
  .lg { display: inline-flex; align-items: center; gap: 5px; }
  .sw { width: 11px; height: 11px; border-radius: 2px; display: inline-block; }
  #help { position: absolute; left: 14px; bottom: 14px; background: rgba(20,25,35,0.75); border: 1px solid #2b3648; border-radius: 6px; padding: 6px 10px; font-size: 11px; color: #9fb0c8; }
</style>
</head>
<body>
<div id="sidebar">
  <div id="header">
    <h1>__TITLE__</h1>
    <div id="stats"></div>
  </div>
  <div class="panel">
    <div class="panel-title">楼层筛选</div>
    <div class="btn-row" id="floor-btns"></div>
    <div class="panel-title" style="margin-top:8px">楼层炸开间距：<span id="explode-val">0</span> m</div>
    <input id="explode" type="range" min="0" max="12" step="0.5" value="0">
    <div style="margin-top:6px">
      <label class="chk"><input type="checkbox" id="show-roof"> 显示屋顶/顶板</label>
      <label class="chk"><input type="checkbox" id="wireframe"> 线框透视</label>
      <label class="chk"><input type="checkbox" id="show-int" checked> 突出配对内墙</label>
    </div>
    <div class="btn-row" style="margin-top:8px">
      <button id="btn-iso">等轴测</button>
      <button id="btn-top">俯视</button>
      <button id="btn-front">正视</button>
      <button id="btn-reset">重置</button>
    </div>
  </div>
  <div class="panel" style="padding-bottom:6px; border-bottom:none">
    <input id="search" placeholder="搜索房间名 / 编号 (如 宿舍、走道、RM000010)...">
  </div>
  <div id="room-list"></div>
</div>
<div id="main">
  <canvas id="cv"></canvas>
  <div id="hud">点击左侧或画面中的房间查看详情</div>
  <div id="help">左键拖动旋转 · 滚轮缩放 · 右键/Shift+拖动平移</div>
  <div id="legend">
    <span class="lg"><span class="sw" style="background:#5a8fd6"></span>外墙</span>
    <span class="lg"><span class="sw" style="background:#e6a84c"></span>配对内墙</span>
    <span class="lg"><span class="sw" style="background:#38d9f5"></span>外窗</span>
    <span class="lg"><span class="sw" style="background:#f2746b"></span>内门</span>
    <span class="lg"><span class="sw" style="background:#4f5d73"></span>楼板</span>
    <span class="lg"><span class="sw" style="background:#3bd671"></span>当前选中</span>
    <span class="lg"><span class="sw" style="background:#e53935"></span>不闭合</span>
  </div>
</div>
<script>
const DATA = __DATA_JSON__;

const cv = document.getElementById('cv');
const ctx = cv.getContext('2d');
const hud = document.getElementById('hud');
const roomListEl = document.getElementById('room-list');

const floors = [...new Set(DATA.rooms.map(r => r.floor))];
let activeFloor = 'ALL';
let selectedId = null;
let explode = 0;
let showRoof = false;
let wireframe = false;
let showInt = true;

// Camera state
let yaw = -0.65, pitch = 0.55, scale = 14, panX = 0, panY = 0;
const cx0 = DATA.center[0], cy0 = DATA.center[1], cz0 = DATA.center[2];

document.getElementById('stats').innerHTML =
  `房间: <b>${DATA.rooms.length}</b> 间 · 闭合: <b>${DATA.solid_count}/${DATA.rooms.length}</b><br>` +
  `总面积: <b>${DATA.total_area.toFixed(1)} m²</b> · 楼层: ${floors.join(' / ')}<br>` +
  `外窗: ${DATA.window_count} · 内门: ${DATA.door_count} · 来源: GEM 实读回检`;

// Floor buttons
const fb = document.getElementById('floor-btns');
function addFloorBtn(label, val) {
  const b = document.createElement('button');
  b.textContent = label;
  if (val === activeFloor) b.classList.add('active');
  b.onclick = () => {
    activeFloor = val;
    [...fb.children].forEach(x => x.classList.remove('active'));
    b.classList.add('active');
    renderList();
    draw();
  };
  fb.appendChild(b);
}
addFloorBtn('全部', 'ALL');
floors.forEach(f => addFloorBtn(f, f));

// Controls
document.getElementById('explode').oninput = e => {
  explode = parseFloat(e.target.value);
  document.getElementById('explode-val').textContent = explode.toFixed(1);
  draw();
};
document.getElementById('show-roof').onchange = e => { showRoof = e.target.checked; draw(); };
document.getElementById('wireframe').onchange = e => { wireframe = e.target.checked; draw(); };
document.getElementById('show-int').onchange = e => { showInt = e.target.checked; draw(); };
document.getElementById('btn-iso').onclick = () => { yaw = -0.65; pitch = 0.55; draw(); };
document.getElementById('btn-top').onclick = () => { yaw = 0; pitch = 1.56; draw(); };
document.getElementById('btn-front').onclick = () => { yaw = 0; pitch = 0.08; draw(); };
document.getElementById('btn-reset').onclick = () => {
  yaw = -0.65; pitch = 0.55; panX = 0; panY = 0;
  fitScale(); draw();
};
document.getElementById('search').oninput = renderList;

function renderList() {
  const q = document.getElementById('search').value.trim().toLowerCase();
  roomListEl.innerHTML = '';
  for (const r of DATA.rooms) {
    if (activeFloor !== 'ALL' && r.floor !== activeFloor) continue;
    if (q && !(r.name.toLowerCase().includes(q) || r.id.toLowerCase().includes(q) || r.floor.toLowerCase().includes(q))) continue;
    const div = document.createElement('div');
    div.className = 'room-item' + (r.id === selectedId ? ' selected' : '');
    div.innerHTML = `<span><b>[${r.floor}]</b> ${r.name} <span style="opacity:.65">${r.area.toFixed(1)}m²</span></span>` +
      `<span class="badge ${r.solid ? '' : 'bad'}">${r.solid ? '闭合' : '异常'}</span>`;
    div.onclick = () => { selectRoom(r.id); };
    roomListEl.appendChild(div);
  }
}

function selectRoom(id) {
  selectedId = (selectedId === id) ? null : id;
  renderList();
  const r = DATA.rooms.find(x => x.id === selectedId);
  if (r) {
    hud.innerHTML =
      `<b>${r.name}</b> (${r.id})<br>` +
      `楼层: ${r.floor} · 面积: ${r.area.toFixed(2)} m² · 标高: ${r.z.toFixed(1)} m<br>` +
      `实体校验: <b style="color:${r.solid ? '#7ee787' : '#ff7b72'}">${r.solid ? '100% 闭合' : '不闭合'}</b><br>` +
      `外墙面: ${r.ext_w} · 配对内墙: ${r.int_w} · 外窗: ${r.wins} · 内门: ${r.doors}`;
  } else {
    hud.textContent = '点击左侧或画面中的房间查看详情';
  }
  draw();
}

function fitScale() {
  const span = Math.max(DATA.span, 10);
  scale = Math.min(cv.width, cv.height) / (span * 1.45);
}

function resize() {
  cv.width = cv.clientWidth * devicePixelRatio;
  cv.height = cv.clientHeight * devicePixelRatio;
  ctx.setTransform(1, 0, 0, 1, 0, 0);
  fitScale();
  draw();
}
window.addEventListener('resize', resize);

// Projection
function project(x, y, z, zShift) {
  const dx = x - cx0, dy = y - cy0, dz = (z + zShift) - cz0;
  const cy = Math.cos(yaw), sy = Math.sin(yaw);
  const cp = Math.cos(pitch), sp = Math.sin(pitch);
  const rx = dx * cy - dy * sy;
  const ry = dx * sy + dy * cy;
  const rz = dz;
  const px = rx;
  const py = ry * sp - rz * cp;
  const depth = ry * cp + rz * sp;
  return [cv.width / 2 + panX * devicePixelRatio + px * scale,
          cv.height / 2 + panY * devicePixelRatio + py * scale,
          depth];
}

let lastPolys = [];

function draw() {
  ctx.fillStyle = '#141923';
  ctx.fillRect(0, 0, cv.width, cv.height);

  const items = [];
  for (const r of DATA.rooms) {
    if (activeFloor !== 'ALL' && r.floor !== activeFloor) continue;
    const zShift = r.f_idx * explode;
    const isSel = (r.id === selectedId);
    for (const f of r.faces) {
      if (f.t === 'R' && !showRoof && !isSel) continue;
      const pts = f.p.map(pt => project(pt[0], pt[1], pt[2], zShift));
      let dSum = 0;
      for (const p of pts) dSum += p[2];
      const depth = dSum / pts.length + (f.t === 'WIN' || f.t === 'DR' ? 0.05 : 0);
      items.push({ pts, depth, t: f.t, rid: r.id, solid: r.solid, isSel });
    }
  }
  // Back-to-front painter's sort
  items.sort((a, b) => a.depth - b.depth);
  lastPolys = items;

  ctx.lineJoin = 'round';
  for (const it of items) {
    const pts = it.pts;
    if (pts.length < 3) continue;
    ctx.beginPath();
    ctx.moveTo(pts[0][0], pts[0][1]);
    for (let i = 1; i < pts.length; i++) ctx.lineTo(pts[i][0], pts[i][1]);
    ctx.closePath();

    let fill = null, stroke = '#2a3548', lw = 0.8 * devicePixelRatio;
    if (it.isSel) {
      fill = it.t === 'WIN' ? 'rgba(56,217,245,0.9)' : 'rgba(59,214,113,0.58)';
      stroke = '#7ee787';
      lw = 1.6 * devicePixelRatio;
    } else if (!it.solid) {
      fill = 'rgba(229,57,53,0.55)';
      stroke = '#ff8a80';
      lw = 1.4 * devicePixelRatio;
    } else if (it.t === 'WIN') {
      fill = 'rgba(56,217,245,0.78)';
      stroke = '#9beeff';
      lw = 1.1 * devicePixelRatio;
    } else if (it.t === 'DR') {
      fill = 'rgba(242,116,107,0.82)';
      stroke = '#ffc2bd';
      lw = 1.1 * devicePixelRatio;
    } else if (it.t === 'IW') {
      fill = showInt ? 'rgba(230,168,76,0.34)' : 'rgba(90,143,214,0.22)';
      stroke = showInt ? 'rgba(230,168,76,0.75)' : 'rgba(130,175,235,0.45)';
    } else if (it.t === 'EW') {
      fill = 'rgba(90,143,214,0.34)';
      stroke = 'rgba(135,180,240,0.65)';
    } else if (it.t === 'F') {
      fill = 'rgba(79,93,115,0.30)';
      stroke = 'rgba(110,126,150,0.4)';
    } else if (it.t === 'R') {
      fill = 'rgba(130,145,170,0.20)';
      stroke = 'rgba(160,175,200,0.35)';
    }
    if (!wireframe && fill) {
      ctx.fillStyle = fill;
      ctx.fill();
    }
    ctx.strokeStyle = stroke;
    ctx.lineWidth = lw;
    ctx.stroke();
  }
}

// Mouse interactions
let dragging = false, panMode = false, lx = 0, ly = 0, moved = false;
cv.addEventListener('contextmenu', e => e.preventDefault());
cv.addEventListener('mousedown', e => {
  dragging = true; moved = false;
  panMode = (e.button === 2 || e.shiftKey);
  lx = e.clientX; ly = e.clientY;
});
window.addEventListener('mousemove', e => {
  if (!dragging) return;
  const dx = e.clientX - lx, dy = e.clientY - ly;
  if (Math.abs(dx) + Math.abs(dy) > 3) moved = true;
  lx = e.clientX; ly = e.clientY;
  if (panMode) {
    panX += dx; panY += dy;
  } else {
    yaw -= dx * 0.008;
    pitch = Math.max(-1.55, Math.min(1.56, pitch + dy * 0.008));
  }
  draw();
});
window.addEventListener('mouseup', e => {
  if (dragging && !moved && e.target === cv) {
    // Hit test front-to-back
    const rect = cv.getBoundingClientRect();
    const mx = (e.clientX - rect.left) * devicePixelRatio;
    const my = (e.clientY - rect.top) * devicePixelRatio;
    for (let i = lastPolys.length - 1; i >= 0; i--) {
      if (pointInPoly(mx, my, lastPolys[i].pts)) {
        selectRoom(lastPolys[i].rid);
        break;
      }
    }
  }
  dragging = false;
});
cv.addEventListener('wheel', e => {
  e.preventDefault();
  scale *= (e.deltaY < 0 ? 1.12 : 0.89);
  scale = Math.max(1, Math.min(500, scale));
  draw();
}, { passive: false });

function pointInPoly(x, y, pts) {
  let inside = false;
  for (let i = 0, j = pts.length - 1; i < pts.length; j = i++) {
    const xi = pts[i][0], yi = pts[i][1], xj = pts[j][0], yj = pts[j][1];
    if (((yi > y) !== (yj > y)) && (x < (xj - xi) * (y - yi) / ((yj - yi) || 1e-9) + xi)) {
      inside = !inside;
    }
  }
  return inside;
}

renderList();
resize();
</script>
</body>
</html>
"""


def build_html(gem_path: Path, rooms_csv: Path | None, out_html: Path, title: str) -> dict:
    model = model_from_ies(str(gem_path))

    csv_meta = {}
    if rooms_csv and rooms_csv.exists():
        with rooms_csv.open(encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                rid = (row.get("room_id") or "").strip()
                if rid:
                    csv_meta[rid] = row

    # Detect unique floor z levels
    z_levels = sorted({round(min(v.z for v in r.geometry.vertices), 2) for r in model.rooms})
    z_to_idx = {z: i for i, z in enumerate(z_levels)}

    all_x, all_y, all_z = [], [], []
    rooms_json = []
    solid_count = 0
    win_total = 0
    door_total = 0
    total_area = 0.0

    for r in model.rooms:
        z_min = round(min(v.z for v in r.geometry.vertices), 2)
        f_idx = z_to_idx[z_min]
        meta = csv_meta.get(r.identifier, {})
        floor = meta.get("floor") or f"F{f_idx + 1}"
        name = meta.get("name") or r.display_name or r.identifier
        is_solid = not bool(r.check_solid(0.001, 1, False))
        if is_solid:
            solid_count += 1
        area = round(r.floor_area, 2)
        total_area += r.floor_area

        faces_out = []
        ext_w = int_w = wins = doors = 0
        for fc in r.faces:
            ft = fc.type.name
            is_int = (fc.boundary_condition.name == "Surface")
            if ft == "Wall":
                code = "IW" if is_int else "EW"
                if is_int:
                    int_w += 1
                else:
                    ext_w += 1
            elif ft == "Floor":
                code = "F"
            else:
                code = "R"
            pts = [[round(p.x, 3), round(p.y, 3), round(p.z, 3)] for p in fc.geometry.boundary]
            for p in pts:
                all_x.append(p[0]); all_y.append(p[1]); all_z.append(p[2])
            faces_out.append({"t": code, "p": pts})
            for ap in fc.apertures:
                wins += 1; win_total += 1
                apts = [[round(p.x, 3), round(p.y, 3), round(p.z, 3)] for p in ap.geometry.boundary]
                faces_out.append({"t": "WIN", "p": apts})
            for dr in fc.doors:
                doors += 1; door_total += 1
                dpts = [[round(p.x, 3), round(p.y, 3), round(p.z, 3)] for p in dr.geometry.boundary]
                faces_out.append({"t": "DR", "p": dpts})

        rooms_json.append({
            "id": r.identifier,
            "name": name,
            "floor": floor,
            "f_idx": f_idx,
            "z": z_min,
            "area": area,
            "solid": is_solid,
            "ext_w": ext_w,
            "int_w": int_w,
            "wins": wins,
            "doors": doors,
            "faces": faces_out,
        })

    cx = (min(all_x) + max(all_x)) / 2 if all_x else 0
    cy = (min(all_y) + max(all_y)) / 2 if all_y else 0
    cz = (min(all_z) + max(all_z)) / 2 if all_z else 0
    span = max((max(all_x) - min(all_x)) if all_x else 10, (max(all_y) - min(all_y)) if all_y else 10, (max(all_z) - min(all_z)) if all_z else 10)

    payload = {
        "rooms": rooms_json,
        "center": [round(cx, 3), round(cy, 3), round(cz, 3)],
        "span": round(span, 2),
        "solid_count": solid_count,
        "total_area": round(total_area, 2),
        "window_count": win_total,
        "door_count": door_total,
    }
    html = HTML_TEMPLATE.replace("__TITLE__", title).replace("__DATA_JSON__", json.dumps(payload, ensure_ascii=False))
    out_html.write_text(html, encoding="utf-8")
    return {
        "rooms": len(rooms_json),
        "solid": solid_count,
        "total_area": round(total_area, 1),
        "windows": win_total,
        "doors": door_total,
        "html_bytes": out_html.stat().st_size,
    }


if __name__ == "__main__":
    gem = Path(sys.argv[1])
    csv_p = Path(sys.argv[2]) if len(sys.argv) > 2 and sys.argv[2] else None
    out_p = Path(sys.argv[3]) if len(sys.argv) > 3 else gem.with_suffix(".3d.html")
    title = sys.argv[4] if len(sys.argv) > 4 else gem.stem
    stats = build_html(gem, csv_p, out_p, title)
    print(json.dumps(stats, ensure_ascii=False))
