"""Local review pipeline. The desktop app uses the same functions as the CLI."""
import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import subprocess
import sys
from uuid import uuid4

from engine import calc, Project, HERE, ROOT, DEFAULT_LPD, DEFAULT_OA
from exchange import export, read_edits

DXF = ROOT / "dxf_import"
DEFAULT_BLOCKS = DXF / "block_rules.json"


def run_dxf(script, *args):
    command = [sys.executable, str(DXF / script), *map(str, args)]
    result = subprocess.run(command, env={**os.environ, "PYTHONIOENCODING": "utf-8"},
                            capture_output=True, encoding="utf-8", errors="replace",
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if result.returncode:
        raise ValueError((result.stderr or result.stdout or "建模失败")[-1300:])
    return result.stderr.strip()


def inputs(path):
    if path.suffix.lower() == ".json":
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict):
            raise ValueError("JSON 应包含 rooms")
        rooms, missing = data.get("rooms"), data.get("unassigned_blocks", [])
    elif path.suffix.lower() == ".csv":
        rooms, missing = calc.read_csv(path, ("name", "area_m2")), []
    else:
        raise ValueError("支持 DXF、UTF-8 CSV 或 rooms.json")
    if not isinstance(rooms, list) or not rooms or not all(isinstance(r, dict) for r in rooms):
        raise ValueError("房间清单为空或格式不正确")
    return rooms, missing


def new_folder(root):
    root = Path(root).resolve()
    if root == ROOT or ROOT in root.parents:
        raise ValueError("请在代码仓库外选择独立的本地项目目录")
    out = root / (datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid4().hex[:6])
    out.mkdir(parents=True, exist_ok=False)
    return out


class Session:
    def __init__(self, a):
        self.args = a
        self.source = Path(a.source).resolve()
        target = Path(a.directory).resolve()
        if target == ROOT or ROOT in target.parents:
            raise ValueError("请在代码仓库外选择独立的本地项目目录")
        self.project = Project(a.directory, a.project, a.version, a.lpd, a.oa,
                               a.ez, a.rules, a.remember)
        self.model = None
        self.messages = []
        path = self.source
        if path.suffix.lower() == ".dxf":
            work = new_folder(a.directory)
            scale = {"mm": .001, "m": 1, "inch": .0254}.get(a.unit)
            extra = ("--scale", scale) if scale else ()
            self.messages.append(run_dxf("dxf_rooms.py", path, "--private", "--blocks", a.blocks,
                                         "--wall", a.wall, "--label", a.label, "--bridge", a.bridge,
                                         *extra, "--out", work))
            path = work / "rooms.json"
        self.rooms, self.unassigned = inputs(path)
        if path.suffix.lower() == ".json":
            import re
            self.rooms = [r for r in self.rooms if not re.search(calc.OUTDOOR, calc.field(r, "name"), re.I)]
            if not self.rooms:
                raise ValueError("没有室内房间，请检查房间名称")
        if all("polygon_m" in r for r in self.rooms) and path.suffix.lower() == ".json":
            self.model = path
        self.edits, self.learn = {}, set()
        if a.decisions:
            self.edits, self.learn = read_edits(self.project, a.decisions, self.rooms)
        self.refresh()

    def refresh(self):
        self.rows = self.project.run(self.rooms, self.edits)

    def save(self, gbxml=False):
        a = self.args
        if gbxml and not self.model:
            raise ValueError("导出 gbXML 需要 DXF 或带多边形的 rooms.json")
        out = new_folder(a.directory)
        export(self.project, out / "review.xlsx", self.source, self.rooms, self.rows,
               self.edits, self.unassigned)
        if gbxml:
            try:
                msg = run_dxf("rooms_to_gbxml.py", self.model, "--height", a.height,
                              "--wwr", a.wwr, "--out", out)
                self.messages.extend(line for line in msg.splitlines() if "WARNING:" in line)
                run_dxf("check_gbxml.py", out / "dxf_model.xml")
            except ValueError as ex:
                (out / "dxf_model.xml").unlink(missing_ok=True)
                raise ValueError(f"复核表已写入 {out}，模型未通过检查。{ex}") from ex
        self.project.save_choices(self.rooms, self.rows, self.learn)
        self.learn.clear()
        return out


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", type=Path)
    p.add_argument("--directory", type=Path, required=True)
    p.add_argument("--project", required=True)
    p.add_argument("--version", default="DEMO")
    p.add_argument("--lpd", type=Path, default=DEFAULT_LPD)
    p.add_argument("--oa", type=Path, default=DEFAULT_OA)
    p.add_argument("--rules", type=Path)
    p.add_argument("--blocks", type=Path, default=DEFAULT_BLOCKS)
    p.add_argument("--remember", action="store_true")
    p.add_argument("--decisions", type=Path)
    p.add_argument("--ez", type=float, default=1)
    p.add_argument("--unit", choices=("auto", "mm", "inch", "m"), default="auto")
    p.add_argument("--wall", default="A-WALL,墙")
    p.add_argument("--bridge", default="A-HEADER,A-OPENING")
    p.add_argument("--label", default="A-TEXT,A-NOTE,房间")
    p.add_argument("--height", type=float, default=3)
    p.add_argument("--wwr", type=float, default=.15)
    p.add_argument("--gbxml", action="store_true")
    return p


if __name__ == "__main__":
    p = parser()
    opts = p.parse_args()
    try:
        session = Session(opts)
        result = session.save(opts.gbxml)
        print("演示参数" if session.project.demo else "项目参数", result)
        print("房间", len(session.rows), "待复核", sum(bool(r["review"]) for r in session.rows),
              "未分配图块", len(session.unassigned))
        for message in session.messages:
            if message:
                print(message, file=sys.stderr)
    except (ValueError, OSError, ImportError) as exc:
        p.error(str(exc))
