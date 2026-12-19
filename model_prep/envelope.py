"""Steady-state plane assemblies. All film resistances are given explicitly."""
from collections import defaultdict
from math import fsum, isfinite, isclose
from prep_io import number, read_csv, save

FIELDS = "assembly layer material thickness_mm lambda_w_mk fixed_r rsi rse".split()
SUMMARY = ["构件", "层数", "Rsi", "材料总热阻", "Rse", "总热阻", "U (W/m²K)", "项目目标上限", "比较"]
DETAIL = ["构件", "序号", "材料", "厚度 (mm)", "导热系数 (W/mK)", "层热阻 (m²K/W)", "热阻来源"]


def calculate(path):
    groups = defaultdict(dict)
    constants = defaultdict(dict)
    for n, row in enumerate(read_csv(path, FIELDS, ["target_u"]), 2):
        tag = f"{path.name} 第 {n} 行 "
        key = row["assembly"]
        if not key or not row["material"]:
            raise ValueError(tag+"构件与材料名不能为空")
        pos = number(row["layer"], tag+"层号", integer=True, positive=True)
        if pos in groups[key]:
            raise ValueError(tag+"同构件层号重复")
        for col in ("rsi", "rse", "target_u"):
            if row.get(col):
                v = number(row[col], tag+col, positive=(col == "target_u"))
                if constants[key].setdefault(col, v) != v:
                    raise ValueError(tag+col+" 同构件取值不一致")
        if row["fixed_r"]:
            if row["thickness_mm"] or row["lambda_w_mk"]:
                raise ValueError(tag+"固定热阻与厚度法只能选一种")
            r = number(row["fixed_r"], tag+"热阻", positive=True)
            d = k = None
        else:
            d = number(row["thickness_mm"], tag+"厚度", positive=True)
            k = number(row["lambda_w_mk"], tag+"导热系数", positive=True)
            r = d / 1000 / k
        if not isfinite(r) or r <= 0:
            raise ValueError(tag+"热阻超出计算范围")
        groups[key][pos] = [key, pos, row["material"], d, k, r, "给定热阻" if d is None else "厚度 / 导热系数"]
    summary, details = [], []
    for key, layers in groups.items():
        if sorted(layers) != list(range(1, len(layers)+1)):
            raise ValueError(key+" 层号需从 1 连续递增")
        cfg = constants[key]
        if not {"rsi", "rse"} <= cfg.keys():
            raise ValueError(key+" 缺内外表面热阻 rsi / rse")
        core = fsum(row[5] for row in layers.values())
        total = fsum([core, cfg["rsi"], cfg["rse"]])
        u = 1 / total
        if not isfinite(u):
            raise ValueError(key+" 传热系数超出范围")
        limit = cfg.get("target_u")
        status = "未设目标"
        if limit is not None:
            over = u > limit and not isclose(u, limit, rel_tol=1e-12)
            status = "超过目标" if over else "未超过目标"
        summary.append([key, len(layers), cfg["rsi"], core, cfg["rse"], total, u, limit, status])
        details.extend(layers[n] for n in sorted(layers))
    return summary, details


def run(path, dest):
    summary, details = calculate(path)
    save(dest/"u_values.csv", SUMMARY, summary)
    save(dest/"resistances.csv", DETAIL, details)
    return summary
