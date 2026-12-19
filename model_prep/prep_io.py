"""Shared input validation and Excel-friendly CSV output."""
import csv
import math
from pathlib import Path


def read_csv(path, required, optional=None):
    with Path(path).open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.reader(stream, strict=True)
        fields = [s.strip() for s in next(reader, [])]
        if "" in fields or len(fields) != len(set(fields)) or not set(required) <= set(fields):
            raise ValueError(f"{path.name} 表头重复或缺项，需要 {', '.join(required)}")
        if optional is not None:
            extra = set(fields) - set(required) - set(optional)
            if extra:
                raise ValueError(f"{path.name} 未知列 {sorted(extra)}")
        rows = []
        for parts in reader:
            if len(parts) != len(fields):
                raise ValueError(f"{path.name} 第 {reader.line_num} 行列数不对")
            rows.append(dict(zip(fields, (s.strip() for s in parts))))
    if not rows:
        raise ValueError(f"{path.name} 只有表头")
    return rows


def number(value, label, *, positive=False, integer=False, high=None):
    try:
        v = float(value)
        if (isinstance(value, bool) or not math.isfinite(v) or v < 0 or
                (positive and v == 0) or (integer and not v.is_integer()) or
                (high is not None and v > high)):
            raise ValueError
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"{label} 数值无效，请核对单位、范围和空白项") from None
    return int(v) if integer else v


def safe(value):
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@", "＝", "＋", "－", "＠")):
        return "'" + value
    return value


def save(path, header, rows):
    with path.open("x", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow([safe(v) for v in header])
        writer.writerows([safe(v) for v in line] for line in rows)
