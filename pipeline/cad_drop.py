"""Run local generic CAD intake from the Windows file picker or one drawing path."""
import argparse
import json
from pathlib import Path
import shutil
import sys
import tempfile
import webbrowser

import flow
from cad_proxy_check import MissingWallGeometry


def build(source, output, height=3.0, dxf=None, decisions=None):
    source = Path(source).resolve()
    if source.suffix.lower() not in (".dwg",".dxf") or not source.is_file():
        raise ValueError("請選取單一 DWG 或 DXF 檔案")
    with tempfile.TemporaryDirectory(prefix="cad-input-") as tmp:
        folder = Path(tmp)
        shutil.copyfile(source,folder/source.name)
        settings = dict(project=source.stem, cad_package=True, draft_height_m=height, gbxml=True, dxf=dxf or {})
        (folder/"settings.json").write_text(json.dumps(settings,allow_nan=False),encoding="utf8")
        return flow.run(folder,output,decisions)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("drawing",nargs="?")
    parser.add_argument("--out",type=Path,default=Path.home()/"CAD_Review")
    parser.add_argument("--height",type=float,default=3.0)
    parser.add_argument("--scale",type=float,help="metres per drawing unit")
    parser.add_argument("--mapping",type=Path,help="DXF layer settings (JSON)")
    parser.add_argument("--decisions",type=Path,help="reviewed spreadsheet")
    parser.add_argument("--no-open",action="store_true")
    parser.add_argument("--sheets",action="store_true",help="Separate plan candidates for review only")
    parser.add_argument("--graph-root",type=Path,help="Optional verified CAD2Graph checkout for --sheets")
    args = parser.parse_args()
    if not args.drawing:
        from tkinter import Tk, filedialog
        root = Tk()
        root.withdraw()
        args.drawing = filedialog.askopenfilename(title="選擇 CAD 圖紙",filetypes=[("CAD","*.dwg *.dxf")])
        root.destroy()
        if not args.drawing:
            return 0
    if args.sheets:
        from cad_sheet_review import run
        if args.mapping or args.decisions:
            parser.error("--sheets does not apply mappings or review decisions")
        try:
            page = run(args.drawing,args.out,args.scale,args.graph_root)
        except (ValueError,RuntimeError,OSError) as exc:
            print("未完成拆圖。",exc,file=sys.stderr)
            return 1
        print(page)
        if not args.no_open:
            webbrowser.open(page.resolve().as_uri())
        return 0
    if args.graph_root:
        parser.error("--graph-root requires --sheets")
    opts = {}
    try:
        opts = json.loads(args.mapping.read_text(encoding="utf-8-sig")) if args.mapping else {}
        if not isinstance(opts,dict):
            raise ValueError("圖層設定應為 JSON 物件")
        if args.scale is not None:
            opts["scale"] = args.scale
        try:
            dest = build(args.drawing,args.out,args.height,opts,args.decisions)
        except ValueError as exc:
            if args.no_open or "dxf.scale" not in str(exc) or "scale" in opts:
                raise
            from tkinter import Tk, simpledialog
            root = Tk()
            root.withdraw()
            value = simpledialog.askfloat("確認圖紙單位",
                "無法確定比例，請核對已知尺寸。每圖面單位是多少米？\n"
                "毫米填 0.001，公分填 0.01，米填 1。未知請取消。",parent=root,minvalue=1e-12)
            root.destroy()
            if value is None:
                return 0
            opts["scale"] = value
            dest = build(args.drawing,args.out,args.height,opts,args.decisions)
    except MissingWallGeometry as exc:
        if not args.no_open:
            from tkinter import messagebox
            messagebox.showwarning("圖紙需轉換", str(exc))
        print("未生成草模。",exc,file=sys.stderr)
        return 1
    except (OSError, ValueError, RuntimeError) as exc:
        if not args.no_open and not args.mapping and not args.decisions and args.scale is None and not opts:
            from cad_rescue import try_review
            partial, detail = try_review(Path(args.drawing), args.out, str(exc))
            if partial:
                print(detail)
                webbrowser.open(detail.resolve().as_uri())
                return 0
        print("未生成草模。",exc,file=sys.stderr)
        return 1
    page = dest/"rooms.html"
    print(page)
    if not args.no_open:
        webbrowser.open(page.as_uri())
    return 0


if __name__=="__main__":
    sys.exit(main())
