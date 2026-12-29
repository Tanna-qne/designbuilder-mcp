"""Allowlist-only error report collector for cad2ies.

Captures unexpected crashes or non-zero exits into a compact (~20-line) plain-text
report in cad2ies/error_reports/LATEST_ERROR.txt containing ONLY structured,
allowlisted technical metadata (tool, exit code, OS/Python/package versions, safe
CLI switches, exception class/errno, and sanitized file:line:function frames).

Raw exception messages, raw CSV cell values, source-code lines, local paths,
filenames, project names, and room names are NEVER written into shareable reports
(LATEST_ERROR.txt, bug_*.txt, TODAY_SUMMARY_*.txt, or the terminal summary block).
Always inspect the short report before sharing or photographing.

Optional local-only raw diagnostics: set CAD2IES_LOCAL_RAW_DIAG=1 to save full
unredacted tracebacks strictly under error_reports/local_only/ (never included in
LATEST_ERROR.txt or daily summaries).

CLI usage:
  python error_log.py summary            # Bundle today's reports into one short text file
  python error_log.py latest             # Print the latest report
"""
from __future__ import annotations

import argparse
import os
import platform
import re
import sys
import traceback
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

HERE = Path(__file__).resolve().parent
OWN_SCRIPTS = {
    "cad2ies.py",
    "room_params.py",
    "project_hub.py",
    "iesve_apply_params.py",
    "iesve_export_loads.py",
    "check_tools.py",
    "gem_preview.py",
    "review_workbench.py",
    "error_log.py",
}
SAFE_VALUE_FLAGS = {
    "--mode", "--units", "--height", "--wwr", "--core-depth", "--core-min-area",
    "--snap-wall-mm", "--close-mm", "--min-area", "--ez", "--cool-max", "--heat-max",
    "--area",
}
SAFE_BOOL_FLAGS = {
    "--ascii-gem", "--split-core", "--preview", "--desktop", "--single",
    "--no-block-openings", "--confirm", "--allow-partial", "--help", "-h",
}
SAFE_SUBCOMMANDS = {"ingest", "diff", "uvalue", "loads", "summary", "latest"}
KNOWN_EXT_RE = re.compile(r"\.(dwg|dxf|gem|aps|xml|xlsx|xls|csv|pdf|json|html|txt|py)$", re.I)


def get_report_dir(report_dir: Optional[Path | str] = None) -> Path:
    if report_dir is not None:
        return Path(report_dir)
    env = (os.environ.get("CAD2IES_ERROR_DIR") or "").strip()
    if env:
        return Path(env)
    return HERE / "error_reports"


def _sanitize_frame_filename(raw_path: str) -> str:
    """Map a stack frame file path to an allowlisted category + script basename only."""
    norm = (raw_path or "").replace("\\", "/")
    parts = [p for p in norm.split("/") if p]
    if not parts:
        return "<unknown>"
    last = parts[-1]
    if last in OWN_SCRIPTS:
        return f"cad2ies/{last}"
    lower_parts = [p.lower() for p in parts]
    if "site-packages" in lower_parts:
        idx = lower_parts.index("site-packages")
        tail = "/".join(parts[idx + 1 :])
        return f"<site-packages>/{tail}"
    if "lib" in lower_parts and last.endswith(".py"):
        idx = lower_parts.index("lib")
        tail = "/".join(parts[idx + 1 :])
        return f"<stdlib>/{tail}"
    if last.endswith(".py") and re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", last):
        return f"<external>/{last}"
    return "<external>"


def _extract_safe_frames(exc: BaseException, max_frames: int = 12) -> List[str]:
    """Extract only (sanitized_file, lineno, func_name) from traceback — never source lines or values."""
    frames: List[str] = []
    tb = exc.__traceback__
    if tb is None:
        return frames
    extracted = traceback.extract_tb(tb)
    if len(extracted) > max_frames:
        frames.append("... (earlier frames omitted) ...")
        extracted = extracted[-max_frames:]
    for fr in extracted:
        sfile = _sanitize_frame_filename(fr.filename)
        func = fr.name if re.fullmatch(r"[A-Za-z0-9_<>.-]{1,64}", fr.name or "") else "<func>"
        frames.append(f"{sfile}:{fr.lineno} in {func}")
    return frames


def sanitize_argv(argv: Sequence[str]) -> List[str]:
    """Allowlist safe flags/numbers; replace all paths, filenames, project names, and arbitrary args."""
    out: List[str] = []
    i = 0
    file_n = 0
    while i < len(argv):
        tok = str(argv[i])
        if tok in SAFE_BOOL_FLAGS or (i == 0 and tok in SAFE_SUBCOMMANDS):
            out.append(tok)
            i += 1
            continue
        if tok in SAFE_VALUE_FLAGS:
            out.append(tok)
            if i + 1 < len(argv):
                val = str(argv[i + 1])
                if re.fullmatch(r"[A-Za-z0-9.,:_*+-]{1,40}", val):
                    out.append(val)
                else:
                    out.append("<REDACTED>")
                i += 2
            else:
                i += 1
            continue
        if tok.startswith("--"):
            if "=" in tok:
                flag, val = tok.split("=", 1)
                if flag in SAFE_VALUE_FLAGS and re.fullmatch(r"[A-Za-z0-9.,:_*+-]{1,40}", val):
                    out.append(f"{flag}={val}")
                else:
                    out.append(f"{flag}=<REDACTED>")
                i += 1
            else:
                out.append(tok)
                # Redact any immediately following non-flag values (handles multi-arg flags like --compare A B)
                j = i + 1
                while j < len(argv) and not str(argv[j]).startswith("-"):
                    m = KNOWN_EXT_RE.search(str(argv[j]))
                    out.append(f"<REDACTED.{m.group(1).lower()}>" if m else "<REDACTED>")
                    j += 1
                i = j
            continue
        file_n += 1
        m = KNOWN_EXT_RE.search(tok)
        out.append(f"<INPUT_{file_n}.{m.group(1).lower()}>" if m else f"<INPUT_{file_n}>")
        i += 1
    return out


def _env_summary() -> str:
    pkgs = []
    for mod_name in ("ezdxf", "shapely", "honeybee", "honeybee_ies", "openpyxl", "iesve"):
        try:
            m = __import__(mod_name)
            ver = getattr(m, "__version__", "installed")
            pkgs.append(f"{mod_name}={ver}")
        except Exception:
            pkgs.append(f"{mod_name}=no")
    return (
        f"OS={platform.system()} {platform.release()} | "
        f"Python={platform.python_version()} | "
        + ", ".join(pkgs)
    )


def _safe_error_code(code: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "_", (code or "").strip()).strip("_")
    return cleaned[:48] if cleaned else "ERROR"


def write_error_report(
    tool_name: str,
    exit_code: int = 1,
    exc: Optional[BaseException] = None,
    error_code: str = "",
    argv: Optional[Sequence[str]] = None,
    stats: Optional[Dict[str, Any]] = None,
    report_dir: Optional[Path | str] = None,
) -> Path:
    """Write an allowlist-only shareable error report (no raw exception text or source lines)."""
    rdir = get_report_dir(report_dir)
    rdir.mkdir(parents=True, exist_ok=True)

    now = datetime.now()
    stamp = now.strftime("%Y%m%d_%H%M%S")
    safe_tool = re.sub(r"[^A-Za-z0-9_-]+", "_", tool_name).strip("_") or "tool"
    safe_args = " ".join(sanitize_argv(argv if argv is not None else sys.argv[1:]))
    safe_code = _safe_error_code(error_code or ("UNHANDLED_EXCEPTION" if exc is not None else f"EXIT_{exit_code}"))

    lines = [
        "=== cad2ies 精简错误报告（仅含异常类型与调用位置，已省略原始报错文本与路径；外发前仍请人工核对）===",
        f"Time: {now.strftime('%Y-%m-%d %H:%M:%S')} | Tool: {safe_tool} | ExitCode: {exit_code} | Code: {safe_code}",
        f"Env:  {_env_summary()}",
        f"Args: {safe_args or '(none)'}",
    ]
    if stats:
        safe_stats = []
        for k, v in stats.items():
            if not re.fullmatch(r"[A-Za-z0-9_]{1,32}", str(k)):
                continue
            if isinstance(v, (int, float, bool)):
                safe_stats.append(f"{k}={v}")
            elif isinstance(v, str) and re.fullmatch(r"[A-Za-z0-9_.:/-]{1,32}", v):
                safe_stats.append(f"{k}={v}")
        if safe_stats:
            lines.append("Stats: " + ", ".join(safe_stats))

    if exc is not None:
        err_type = type(exc).__qualname__
        errno = getattr(exc, "errno", None)
        if isinstance(errno, int):
            lines.append(f"ErrorType: {err_type} (errno={errno})")
        else:
            lines.append(f"ErrorType: {err_type}")
        frames = _extract_safe_frames(exc)
        if frames:
            lines.append("Frames:")
            lines.extend("  " + ln for ln in frames)

    lines.append("=== END OF REPORT ===")
    content = "\n".join(lines) + "\n"

    report_path = rdir / f"bug_{stamp}_{safe_tool}.txt"
    idx = 1
    while report_path.exists():
        idx += 1
        report_path = rdir / f"bug_{stamp}_{safe_tool}_{idx}.txt"
    report_path.write_text(content, encoding="utf-8")
    (rdir / "LATEST_ERROR.txt").write_text(content, encoding="utf-8")

    # Optional local-only raw traceback when explicitly enabled (never mixed into shareable files)
    if exc is not None and (os.environ.get("CAD2IES_LOCAL_RAW_DIAG") or "").strip() == "1":
        local_dir = rdir / "local_only"
        local_dir.mkdir(parents=True, exist_ok=True)
        raw_tb = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
        (local_dir / f"raw_{stamp}_{safe_tool}.log").write_text(raw_tb, encoding="utf-8")

    return report_path


def run_with_logging(
    tool_name: str,
    main_fn: Callable[[], Any],
    argv: Optional[Sequence[str]] = None,
    report_dir: Optional[Path | str] = None,
) -> int:
    """Wrap a CLI entrypoint: on crash or non-zero exit, save an allowlist-only report."""
    try:
        res = main_fn()
        rc = int(res) if isinstance(res, int) else 0
    except SystemExit as se:
        code = se.code
        if code is None or code == 0:
            return 0
        rc = int(code) if isinstance(code, int) else 1
        try:
            rp = write_error_report(
                tool_name, exit_code=rc, error_code=f"CLI_EXIT_{rc}",
                argv=argv, report_dir=report_dir,
            )
            print(f"\n[精简报错单已保存] {rp.parent / 'LATEST_ERROR.txt'}（外发或拍照前请人工核对）")
        except Exception:
            pass
        return rc
    except Exception as exc:
        try:
            rp = write_error_report(
                tool_name, exit_code=1, exc=exc, error_code="UNHANDLED_EXCEPTION",
                argv=argv, report_dir=report_dir,
            )
            print(f"\n[程序出错 · 精简报错单已保存] {rp.parent / 'LATEST_ERROR.txt'}")
            print("  已省略原始报错文本与文件路径，外发或拍照前仍请人工扫一眼确认：\n")
            print(rp.read_text(encoding="utf-8"))
        except Exception:
            print(f"\n[程序出错] {type(exc).__qualname__}")
        return 1

    if rc != 0:
        try:
            rp = write_error_report(
                tool_name, exit_code=rc, error_code=f"NONZERO_EXIT_{rc}",
                argv=argv, report_dir=report_dir,
            )
            print(f"\n[精简报错单已保存] {rp.parent / 'LATEST_ERROR.txt'}（外发或拍照前请人工核对）")
        except Exception:
            pass
    return rc


def bundle_daily_summary(
    day: Optional[str] = None,
    report_dir: Optional[Path | str] = None,
) -> Tuple[Path, int]:
    """Merge all shareable reports from a given day (YYYYMMDD, default today) into one text file."""
    rdir = get_report_dir(report_dir)
    rdir.mkdir(parents=True, exist_ok=True)
    day_str = day or datetime.now().strftime("%Y%m%d")
    matches = sorted(rdir.glob(f"bug_{day_str}_*.txt"))
    out_path = rdir / f"TODAY_SUMMARY_{day_str}.txt"
    if not matches:
        out_path.write_text(f"=== {day_str} 无报错记录 ===\n", encoding="utf-8")
        return out_path, 0
    chunks = [f"=== cad2ies 今日精简报错汇总 ({day_str}，共 {len(matches)} 条；外发前请人工核对) ===\n"]
    for i, p in enumerate(matches, start=1):
        chunks.append(f"\n--- [{i}/{len(matches)}] {p.name} ---\n")
        chunks.append(p.read_text(encoding="utf-8").strip() + "\n")
    out_path.write_text("".join(chunks), encoding="utf-8")
    return out_path, len(matches)


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="cad2ies allowlist-only error report helper")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_s = sub.add_parser("summary", help="合并今天的精简报错单为一份文件")
    p_s.add_argument("--day", default="", help="指定日期 YYYYMMDD（默认今天）")
    sub.add_parser("latest", help="打印最近一条精简报错单")
    a = ap.parse_args(argv)
    if a.cmd == "summary":
        out, n = bundle_daily_summary(day=a.day or None)
        print(f"[今日复盘汇总] 共 {n} 条记录 -> {out}")
        return 0
    if a.cmd == "latest":
        p = get_report_dir() / "LATEST_ERROR.txt"
        if not p.exists():
            print("[提示] 目前还没有任何报错记录。")
            return 0
        print(p.read_text(encoding="utf-8"))
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
