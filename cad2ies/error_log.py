"""Auto-desensitized error collector for cad2ies.

Captures unexpected crashes or non-zero exits into a compact (~25-line) plain-text
report in cad2ies/error_reports/LATEST_ERROR.txt with ALL local paths, filenames,
project names, and room names stripped out — safe to photograph or review offline
without leaking any client/company data.

CLI usage:
  python error_log.py summary            # Bundle today's reports into one short text file
  python error_log.py latest             # Print the latest desensitized report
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
    "error_log.py",
}
SAFE_VALUE_FLAGS = {
    "--mode", "--units", "--height", "--wwr", "--core-depth", "--core-min-area",
    "--snap-wall-mm", "--close-mm", "--min-area", "--ez", "--cool-max", "--heat-max",
    "--area",
}
SAFE_BOOL_FLAGS = {
    "--ascii-gem", "--split-core", "--preview", "--desktop", "--single",
    "--no-block-openings", "--confirm", "--help", "-h",
}
SAFE_SUBCOMMANDS = {"ingest", "diff", "uvalue", "loads", "summary", "latest"}
KNOWN_EXT_RE = re.compile(r"\.(dwg|dxf|gem|aps|xml|xlsx|xls|csv|pdf|json|html|txt|py)$", re.I)

# Match Windows drive paths, UNC paths, and POSIX user paths (quoted or unquoted)
_WIN_PATH_RE = re.compile(r"[A-Za-z]:\\[^\r\n\"'<>|*?\t,;]+")
_UNC_PATH_RE = re.compile(r"\\\\[^\s\"'<>|*?\r\n,;]+")
_POSIX_USER_RE = re.compile(r"/(?:Users|home|mnt|var|tmp)/[^\s\"'<>|*?\r\n,;]+")
_BARE_DATA_FILE_RE = re.compile(r"[^\s\"'<>|*?/\\:,;]+\.(?:dwg|dxf|gem|aps|xml|xlsx|xls|csv|pdf)\b", re.I)


def get_report_dir(report_dir: Optional[Path | str] = None) -> Path:
    if report_dir is not None:
        return Path(report_dir)
    env = (os.environ.get("CAD2IES_ERROR_DIR") or "").strip()
    if env:
        return Path(env)
    return HERE / "error_reports"


def _redact_path_str(raw: str) -> str:
    norm = raw.replace("\\", "/")
    parts = [p for p in norm.split("/") if p]
    if parts:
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
    m = KNOWN_EXT_RE.search(raw)
    return f"<REDACTED_PATH.{m.group(1).lower()}>" if m else "<REDACTED_PATH>"


def sanitize_text(text: str) -> str:
    """Strip local paths, filenames, and user directories while keeping technical frames."""
    if not text:
        return ""
    s = _WIN_PATH_RE.sub(lambda m: _redact_path_str(m.group(0)), text)
    s = _UNC_PATH_RE.sub(lambda m: _redact_path_str(m.group(0)), s)
    s = _POSIX_USER_RE.sub(lambda m: _redact_path_str(m.group(0)), s)
    s = _BARE_DATA_FILE_RE.sub(
        lambda m: f"<REDACTED_FILE.{m.group(0).rsplit('.', 1)[-1].lower()}>"
        if not m.group(0).startswith("<REDACTED")
        else m.group(0),
        s,
    )
    return s


def sanitize_argv(argv: Sequence[str]) -> List[str]:
    """Keep safe switches/numbers and replace all file paths, project names, and custom strings."""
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
                # Only keep short ASCII numeric/enum values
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
                # Redact following value if present and not another flag
                if i + 1 < len(argv) and not str(argv[i + 1]).startswith("-"):
                    m = KNOWN_EXT_RE.search(str(argv[i + 1]))
                    out.append(f"<REDACTED.{m.group(1).lower()}>" if m else "<REDACTED>")
                    i += 2
                else:
                    i += 1
            continue
        # Positional argument (likely a file/folder path or project name)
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


def write_error_report(
    tool_name: str,
    exit_code: int = 1,
    exc: Optional[BaseException] = None,
    summary_msg: str = "",
    argv: Optional[Sequence[str]] = None,
    stats: Optional[Dict[str, Any]] = None,
    report_dir: Optional[Path | str] = None,
) -> Path:
    """Write a compact, desensitized error report and update LATEST_ERROR.txt."""
    rdir = get_report_dir(report_dir)
    rdir.mkdir(parents=True, exist_ok=True)

    now = datetime.now()
    stamp = now.strftime("%Y%m%d_%H%M%S")
    safe_tool = re.sub(r"[^A-Za-z0-9_-]+", "_", tool_name).strip("_") or "tool"
    safe_args = " ".join(sanitize_argv(argv if argv is not None else sys.argv[1:]))

    lines = [
        "=== cad2ies 脱敏错误报告（已隐藏路径/文件名/项目名，请拍照前快速扫一眼）===",
        f"Time: {now.strftime('%Y-%m-%d %H:%M:%S')} | Tool: {safe_tool} | ExitCode: {exit_code}",
        f"Env:  {_env_summary()}",
        f"Args: {safe_args or '(none)'}",
    ]
    if stats:
        # Only keep primitive numeric/boolean/short-ASCII diagnostic stats (never raw client text)
        safe_stats = []
        for k, v in stats.items():
            if isinstance(v, (int, float, bool)):
                safe_stats.append(f"{k}={v}")
            elif isinstance(v, str) and re.fullmatch(r"[A-Za-z0-9_.:/-]{1,32}", v):
                safe_stats.append(f"{k}={v}")
        if safe_stats:
            lines.append("Stats: " + ", ".join(safe_stats))

    if summary_msg:
        lines.append("Reason: " + sanitize_text(summary_msg).strip())

    if exc is not None:
        tb_lines = traceback.format_exception(type(exc), exc, exc.__traceback__)
        # Keep the last ~14 lines of sanitized traceback so the whole report fits in one phone photo
        cleaned = [sanitize_text(ln).rstrip() for ln in "".join(tb_lines).splitlines() if ln.strip()]
        if len(cleaned) > 14:
            cleaned = ["... (earlier frames omitted) ..."] + cleaned[-14:]
        lines.append("Traceback:")
        lines.extend("  " + ln for ln in cleaned)

    lines.append("=== END OF REPORT ===")
    content = "\n".join(lines) + "\n"

    report_path = rdir / f"bug_{stamp}_{safe_tool}.txt"
    idx = 1
    while report_path.exists():
        idx += 1
        report_path = rdir / f"bug_{stamp}_{safe_tool}_{idx}.txt"
    report_path.write_text(content, encoding="utf-8")
    (rdir / "LATEST_ERROR.txt").write_text(content, encoding="utf-8")
    return report_path


def run_with_logging(
    tool_name: str,
    main_fn: Callable[[], Any],
    argv: Optional[Sequence[str]] = None,
    report_dir: Optional[Path | str] = None,
) -> int:
    """Wrap a CLI entrypoint: on crash or non-zero exit, save a desensitized report and tell the user."""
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
                tool_name, exit_code=rc, summary_msg=f"CLI exited with code {code}",
                argv=argv, report_dir=report_dir,
            )
            print(f"\n[脱敏报错单已保存] {rp.parent / 'LATEST_ERROR.txt'}（不含文件名/项目名，拍这一屏即可带回家复盘）")
        except Exception:
            pass
        return rc
    except Exception as exc:
        try:
            rp = write_error_report(
                tool_name, exit_code=1, exc=exc, summary_msg=f"{type(exc).__name__}",
                argv=argv, report_dir=report_dir,
            )
            print(f"\n[程序出错 · 脱敏报错单已保存] {rp.parent / 'LATEST_ERROR.txt'}")
            print("  已自动隐藏文件路径和项目名；用手机拍下面这份短报告即可回家一起复盘：\n")
            print(rp.read_text(encoding="utf-8"))
        except Exception:
            traceback.print_exc()
        return 1

    if rc != 0:
        try:
            rp = write_error_report(
                tool_name, exit_code=rc, summary_msg=f"Returned non-zero exit code {rc}",
                argv=argv, report_dir=report_dir,
            )
            print(f"\n[脱敏报错单已保存] {rp.parent / 'LATEST_ERROR.txt'}（不含文件名/项目名，可带回家复盘）")
        except Exception:
            pass
    return rc


def bundle_daily_summary(
    day: Optional[str] = None,
    report_dir: Optional[Path | str] = None,
) -> Tuple[Path, int]:
    """Merge all desensitized reports from a given day (YYYYMMDD, default today) into one text file."""
    rdir = get_report_dir(report_dir)
    rdir.mkdir(parents=True, exist_ok=True)
    day_str = day or datetime.now().strftime("%Y%m%d")
    matches = sorted(rdir.glob(f"bug_{day_str}_*.txt"))
    out_path = rdir / f"TODAY_SUMMARY_{day_str}.txt"
    if not matches:
        out_path.write_text(f"=== {day_str} 无报错记录 ===\n", encoding="utf-8")
        return out_path, 0
    chunks = [f"=== cad2ies 今日脱敏报错汇总 ({day_str}，共 {len(matches)} 条) ===\n"]
    for i, p in enumerate(matches, start=1):
        chunks.append(f"\n--- [{i}/{len(matches)}] {p.name} ---\n")
        chunks.append(p.read_text(encoding="utf-8").strip() + "\n")
    out_path.write_text("".join(chunks), encoding="utf-8")
    return out_path, len(matches)


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="cad2ies desensitized error report helper")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_s = sub.add_parser("summary", help="合并今天的脱敏报错单为一份文件")
    p_s.add_argument("--day", default="", help="指定日期 YYYYMMDD（默认今天）")
    sub.add_parser("latest", help="打印最近一条脱敏报错单")
    a = ap.parse_args(argv)
    if a.cmd == "summary":
        out, n = bundle_daily_summary(day=a.day or None)
        print(f"[今日复盘汇总] 共 {n} 条脱敏记录 -> {out}")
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
