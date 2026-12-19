"""Optional Excel export. Cache formula results for non-calculating viewers."""
import math


def write_book(args, rows, ft2, ls, *, front_sheets=None):
    import xlsxwriter

    with xlsxwriter.Workbook(str(args.out), {"strings_to_formulas": False,
                                             "strings_to_urls": False}) as book:
        header = book.add_format({"bg_color": "#17465B", "font_color": "white", "bold": True})
        number = book.add_format({"num_format": "#,##0.00"})
        computed = book.add_format({"num_format": "#,##0.00", "bg_color": "#E4F3EF"})
        warning = book.add_format({"bg_color": "#FFE3AD", "font_color": "#763900"})

        def sheet(title, columns, widths):
            ws = book.add_worksheet(title)
            ws.freeze_panes(1, 1)
            ws.set_row(0, 25)
            ws.write_row(0, 0, columns, header)
            ws.hide_gridlines(2)
            ws.set_landscape()
            ws.fit_to_pages(1, 0)
            ws.repeat_rows(0)
            for i, width in enumerate(widths):
                ws.set_column(i, i, width)
            return ws

        if front_sheets:
            front_sheets(book)
        summary = sheet("Summary", ["Group", "Name", "Rooms", "Area m²", "Allowance W",
                                    "Installed W", "Sum Voz cfm", "Sum Voz L/s", "Exhaust cfm",
                                    "Review rows", "Lighting OK"], [15, 26, 12] + [19]*8)
        common = ["Room", "Floor", "System", "Area m²"]
        light = sheet("Lighting", common + ["Lighting type", "Matched by", "LPD W/ft²",
                                            "Allowance W", "Installed W", "Within limit", "Source row"],
                      [30, 14, 16, 14, 26, 26, 15, 17, 16, 16, 14])
        air = sheet("Outdoor Air", common + ["OA type", "People", "Source", "Rp", "Ra", "Ez",
                                             "Vbz cfm", "Voz cfm", "Voz L/s", "Exh cfm/unit",
                                             "Exh units", "Exhaust cfm", "Source row"],
                    [30, 14, 16, 14, 26, 12, 24] + [14]*10)
        info = sheet("Assumptions", ["Setting", "Value"], [26, 95])
        review = sheet("Review Required", ["Source row", "Room", "Reason at export", "Current type",
                                            "Keyword candidates", "Confirm space_type",
                                            "Confirm OA type", "Note"],
                       [11, 28, 70, 22, 30, 26, 26, 30])
        if front_sheets:
            review.hide()  # The local review workflow has its own editable sheet.
        # Dropdown sources. Kept on a hidden sheet: list literals are capped at 255 chars.
        light_types, air_types = getattr(args, "review_lists", ([], []))
        lists = book.add_worksheet("Lists")
        lists.write_row(0, 0, ["space_type", "oa_type"])
        lists.write_column(1, 0, light_types)
        lists.write_column(1, 1, air_types)
        lists.hide()
        if getattr(args, "review_key", None):
            lists.write_string("D1", args.review_key)
        candidates = getattr(args, "review_candidates", {})
        for i, pair in enumerate([
                ("Source", args.rooms.name), ("Lighting table", args.lpd.name),
                ("Outdoor air table", args.oa.name), ("Default Ez", args.ez),
                ("ft² per m²", ft2), ("L/s per cfm", ls),
                ("Scope", "Sum of room Voz only. Not system intake or certification."),
                ("Blank totals", "At least one input missing or invalid, or optional field not supplied."),
                ("Changes", "Review flags and group membership reflect input at export. Edit source and rerun."),
                ("Exhaust", "User-specified rate × units. Check units and applicability per project."),
                ("Lighting", "Row check only. Whole-project comparison on Summary excludes extra allowances.")
        ], 1):
            info.write_row(i, 0, pair)

        def formula(ws, i, col, expression, result):
            ws.write_formula(i, col, "=" + expression, computed, "" if result is None else result)

        count = 0
        for i, r in enumerate(rows, 1):
            n = i + 1
            for ws in (light, air):
                ws.write_row(i, 0, [r["name"], r["floor"], r["system"]])
            light.write(i, 3, r["area_m2"], number)
            light.write_row(i, 4, [r["space_type"], r["classified_by"], r["lpd_w_ft2"]])
            formula(light, i, 7, f'IF(AND(ISNUMBER(D{n}),D{n}>0,ISNUMBER(G{n}),G{n}>=0),D{n}*G{n}*Assumptions!$B$6,"")', r["allowance_w"])
            light.write(i, 8, r["installed_w"], number)
            formula(light, i, 9, f'IF(AND(COUNT(H{n}:I{n})=2,I{n}>=0),IF(I{n}<=H{n},"YES","NO"),"")', r["lighting_ok"])
            light.write(i, 10, r["source_row"])
            formula(air, i, 3, f'IF(ISNUMBER(Lighting!D{n}),Lighting!D{n},"")', r["area_m2"])
            air.write_row(i, 4, [r[k] for k in ("oa_type", "people", "people_from",
                                                  "rp_cfm_p", "ra_cfm_ft2", "ez")])
            formula(air, i, 10, f'IF(AND(ISNUMBER(D{n}),D{n}>0,COUNT(H{n}:I{n})=2,MIN(H{n}:I{n})>=0,OR(H{n}=0,AND(ISNUMBER(F{n}),F{n}>=0))),IF(H{n}=0,0,F{n}*H{n})+D{n}*I{n}*Assumptions!$B$6,"")', r["vbz_cfm"])
            formula(air, i, 11, f'IF(AND(COUNT(J{n}:K{n})=2,J{n}>0),K{n}/J{n},"")', r["voz_cfm"])
            formula(air, i, 12, f'IF(ISNUMBER(L{n}),L{n}*Assumptions!$B$7,"")', r["voz_l_s"])
            air.write_row(i, 13, [r["exhaust_rate_cfm"], r["exhaust_units"]])
            formula(air, i, 15, f'IF(AND(COUNT(N{n}:O{n})=2,MIN(N{n}:O{n})>=0),N{n}*O{n},"")', r["exhaust_cfm"])
            air.write(i, 16, r["source_row"])
            if r["review"]:
                count += 1
                review.write_row(count, 0, [r["source_row"], r["name"], r["review"], r["space_type"],
                                            candidates.get(r["source_row"], "")], warning)

        groups = [("All", "", rows)]
        for key in ("floor", "system"):
            grouped = {}
            for r in rows:
                grouped.setdefault(r[key], []).append(r)
            if any(grouped):
                groups.extend((key, label, group) for label, group in grouped.items())
        last = len(rows) + 1
        for i, (key, label, group) in enumerate(groups, 1):
            n = i + 1
            summary.write_row(i, 0, [key, label, len(group)])
            checks = sum(bool(r["review"]) for r in group)
            summary.write(i, 9, checks, warning if checks else None)
            for col, (ws, letter, field) in enumerate([
                    ("Lighting", "D", "area_m2"), ("Lighting", "H", "allowance_w"),
                    ("Lighting", "I", "installed_w"), ("Outdoor Air", "L", "voz_cfm"),
                    ("Outdoor Air", "M", "voz_l_s"), ("Outdoor Air", "P", "exhaust_cfm")], 3):
                values = [r[field] for r in group]
                total = None if None in values else math.fsum(values)
                cells = f"'{ws}'!{letter}2:{letter}{last}"
                if key == "All":
                    expr = f'IF(COUNT({cells})=C{n},SUM({cells}),"")'
                else:
                    letter = "B" if key == "floor" else "C"
                    match = f'--EXACT(Lighting!{letter}2:{letter}{last},B{n})'
                    expr = f'IF(SUMPRODUCT({match},--ISNUMBER({cells}))=C{n},SUMPRODUCT({match},{cells}),"")'
                formula(summary, i, col, expr, total)
            ok = ""
            if not checks and all(r["installed_w"] is not None for r in group):
                ok = "YES" if math.fsum(r["installed_w"] for r in group) <= math.fsum(
                    r["allowance_w"] for r in group) else "NO"
            formula(summary, i, 10, f'IF(AND(J{n}=0,COUNT(E{n}:F{n})=2),IF(F{n}<=E{n},"YES","NO"),"")', ok)
        if count:
            for col, letter, items in ((5, "A", light_types), (6, "B", air_types)):
                if items:
                    review.data_validation(1, col, count, col, {
                        "validate": "list", "source": f"=Lists!${letter}$2:${letter}${len(items) + 1}",
                        "input_title": "Confirm type",
                        "input_message": "Pick a type, save, then rerun with --apply_review"})
            review.autofilter(0, 0, count, 7)
