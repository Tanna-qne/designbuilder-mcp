"""Round trip only explicit decisions. Reject stale workbooks and formula inputs."""
from types import SimpleNamespace
from engine import calc, digest, write_book

FIELDS = {"space_type": "选定照明类型", "oa_type": "选定新风类型", "people": "确认人数",
          "installed_w": "装灯 W", "area_m2": "面积 m²", "ez": "Ez",
          "exhaust_rate_cfm": "单位排风量 cfm/单位", "exhaust_units": "排风数量"}
HEAD = ["序号", "原始房间名", *FIELDS.values(), "记住分类", "复核原因", "候选照明类型", "历史照明 · 新风", "记录校验"]
SHEET = "人工确认"


def key(project, rooms):
    return digest("review-v1", project.scope, project.limits, project.ez, rooms)


def export(project, path, source, rooms, rows, edits, unmatched):
    signature = key(project, rooms)

    def front(book):
        title = book.add_format(dict(bold=True, bg_color="#144237", font_color="white", font_size=14))
        header = book.add_format(dict(bold=True, bg_color="#D8EDE7", font_color="#124437"))
        num = book.add_format({"num_format": "#,##0.00"})
        issue = book.add_format({"bg_color": "#FFE6CC", "font_color": "#893908"})
        stop = book.add_format({"bg_color": "#FFE1DE", "font_color": "#902D24"})
        entry = book.add_format({"bg_color": "#EDF5FF", "font_color": "#174E98"})
        detail = book.add_worksheet("房间明细")
        edit = book.add_worksheet(SHEET)
        options = book.add_worksheet("分类选项")
        blocks = book.add_worksheet("图块来源")
        options.hide()
        for sheet in (detail, edit, blocks):
            sheet.hide_gridlines(2)
            sheet.set_landscape()
            sheet.fit_to_pages(1, 0)
        for i, size in enumerate((9, 26, 13, 14, 18, 17, 23, 23, 15, 44, 38, 34, 65)):
            detail.set_column(i, i, size)
        detail.freeze_panes(4, 2)
        detail.set_row(0, 30)
        detail.merge_range("A1:M1", "房间复核    /    " + ("公开样例 · 仅试算" if project.demo else "自选参数")
                           + "    /    " + project.version, title)
        detail.merge_range("A2:M2", "蓝色输入格在「人工确认」页。填好另存后，连同原文件导回软件重算。图块仅供核对。")
        detail.write_row(3, 0, ["序号", "房间", "楼层", "面积 m²", "照明限值 W", "新风 L/s",
                                "照明类型", "新风类型", "识别", "图块线索", "候选", "项目历史", "复核原因"], header)
        edit.freeze_panes(1, 2)
        edit.write_row(0, 0, HEAD, header)
        edit.set_column(0, 0, 9)
        edit.set_column(1, 3, 26)
        edit.set_column(4, 10, 18)
        edit.set_column(11, 13, 45)
        edit.set_column(14, 14, 12, None, {"hidden": True})
        edit.set_row(0, 25)
        options.write_string(0, 3, signature)
        for col, (letter, table) in enumerate((("A", project.light), ("B", project.air))):
            options.write_column(0, col, sorted(table))
            book.define_name("Choices" + letter, f"='分类选项'!${letter}$1:${letter}${len(table)}")
            edit.data_validation(1, col+2, len(rows), col+2,
                                 {"validate": "list", "source": "=Choices"+letter})
        edit.data_validation(1, 10, len(rows), 10, {"validate": "list", "source": ["是", "否"]})
        blocks.write_row(0, 0, ["房间序号", "房间", "图块", "图层", "类别", "X (m)", "Y (m)", "单灯 W"], header)
        blocks.set_column(0, 7, 20)
        blocks.freeze_panes(1, 0)
        block_row = 0
        for idx, raw in enumerate([*rooms, {"blocks": unmatched}], 1):
            for item in raw.get("blocks", []):
                block_row += 1
                blocks.write_row(block_row, 0, [idx if idx <= len(rows) else "", raw.get("name", "未分配"),
                                                *[item.get(k) for k in ("block", "layer", "kind", "x_m", "y_m", "watts")]])
        for i, r in enumerate(rows, 1):
            line = i+3
            fmt = stop if not r["space_type"] else issue if r["review"] else None
            detail.write_row(line, 0, [i, r["name"], r["floor"]], fmt)
            for j, (tab, cell, field) in enumerate((("Lighting","D","area_m2"),
                                                    ("Lighting","H","allowance_w"),
                                                    ("Outdoor Air","M","voz_l_s")), 3):
                ref = f"'{tab}'!{cell}{i+1}"
                detail.write_formula(line, j, f'=IF(ISNUMBER({ref}),{ref},"")', num,
                                     "" if r[field] is None else r[field])
            detail.write_row(line, 6, [r[k] for k in ("space_type","oa_type","confidence","hints",
                                                       "candidates","previous","review")], fmt)
            edit.write_row(i, 0, [i, r["name"]])
            edit.write_row(i, 2, [edits.get(i, {}).get(k, "") for k in FIELDS] + ["否"], entry)
            edit.write_row(i, 11, [r["review"], r["candidates"], r["previous"], digest(signature, i)], fmt)
        detail.autofilter(3, 0, len(rows)+3, 12)
        edit.autofilter(0, 0, len(rows), len(HEAD)-1)

    args = SimpleNamespace(out=path, rooms=source, lpd=project.lpd, oa=project.oa, ez=project.ez)
    write_book(args, rows, calc.FT2_PER_M2, calc.LS_PER_CFM, front_sheets=front)


def validate(project, patch):
    for k, v in patch.items():
        if k in ("space_type", "oa_type"):
            if v not in (project.light if k == "space_type" else project.air):
                raise ValueError("分类不在当前参数表中 " + v)
        elif calc.number(str(v), k, [], positive=k in ("area_m2", "ez")) is None:
            raise ValueError("数值无效 " + FIELDS[k])


def read_edits(project, path, rooms):
    import openpyxl
    signature = key(project, rooms)
    wb = openpyxl.load_workbook(path, read_only=True, keep_links=False, data_only=False)
    try:
        if SHEET not in wb or "分类选项" not in wb or wb["分类选项"]["D1"].value != signature:
            raise ValueError("项目、参数版本或原始数据不同，不能套用该复核表")
        it = wb[SHEET].iter_rows()
        if [c.value for c in next(it)] != HEAD:
            raise ValueError("人工确认列已变化")
        edits, remember, seen = {}, set(), set()
        for cells in it:
            if any(c.data_type in ("f", "e") for c in cells):
                raise ValueError("人工确认页只接受常量，请移除公式或错误值")
            values = [c.value for c in cells]
            i = values[0]
            if (type(i) is not int or not 1 <= i <= len(rooms) or i in seen
                    or digest(signature, i) != values[-1]
                    or str(values[1] or "") != calc.field(rooms[i-1], "name")):
                raise ValueError("房间序号、名称或记录校验不匹配")
            seen.add(i)
            update = {k: str(v).strip() for k,v in zip(FIELDS, values[2:10])
                      if v is not None and str(v).strip()}
            validate(project, update)
            if update:
                edits[i] = update
            if values[10] == "是":
                if "space_type" not in update:
                    raise ValueError("记忆前请明确选定照明类型")
                if not project.db:
                    raise ValueError("请先启用本项目记忆，或把记住分类改为否")
                remember.add(i)
        if len(seen) != len(rooms):
            raise ValueError("复核表缺少房间")
        return edits, remember
    finally:
        wb.close()
