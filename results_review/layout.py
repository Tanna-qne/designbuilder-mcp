"""Workbook sections and explicit source units shared by the exporter and tests."""

# key, worksheet, title, column labels, widths, chart value column
SHEETS = [
    ("cases","方案比较","各方案用电与基准差额",
     ["方案","用电量 (kWh)","节电量 (kWh)","节电率","最大小时用电 (kWh)","首次峰值时刻"],
     [23,20,20,16,25,23],None),
    ("monthly","基准月报","基准方案每月用电",
     ["月份","用电量 (kWh)","非使用时段 (kWh)","最大小时用电 (kWh)","记录小时数"],
     [17,21,25,26,18],"C"),
    ("alerts","逐时异常","基准用电待复核时段",
     ["时刻","CSV 行号","时段","用电 (kWh)","同组中位数 (kWh)","复核建议"],
     [19,13,14,16,23,76],None),
    ("rooms","房间负荷","房间设计峰值与单位面积负荷",
     ["编号","房间名","用途","面积 (m²)","冷量 (kW)","热量 (kW)","冷 (W/m²)","热 (W/m²)","复核建议"],
     [13,25,15,14,14,14,16,16,47],None),
    ("weather","月度气象","室外干球温度、相对湿度与度日数",
     ["月份","天数","均温 (°C)","最低 (°C)","最高 (°C)","平均湿度 (%)","高湿小时数","采暖度日 (K·d)","制冷度日 (K·d)"],
     [13,11,14,14,14,18,18,20,20],"D")
]


def sections(data, demo):
    r = data["limits"]
    note = {
        "cases":"正值表示节电，负值表示增耗。基准为零时节电率无定义。请核实各方案的面积、气象和用能范围。",
        "monthly":"小时用电按月求和。非使用时段由 occupied 列指定。" if data["schedule"] else "未提供使用时刻表，非使用时段用电留空。",
        "alerts":f"同一钟点及使用状态至少 5 条才比较。突增须超过中位数的 {r['spike_ratio']:g} 倍且增加至少 {r['min_rise_kwh']:g} kWh。",
        "rooms":f"筛查阈值为冷 {r['cooling_w_m2']:g}、热 {r['heating_w_m2']:g} W/m²。同类至少 3 间时再查 {r['peer_ratio']:g} 倍偏差。缺项留空。",
        "weather":f"逐日均温法，采暖基准 {r['heat_base_c']:g}°C，制冷基准 {r['cool_base_c']:g}°C。相对湿度达到 {r['humid_pct']:g}% 计为高湿。"
    }
    if data["schedule"]:
        note["alerts"] += f" 非使用时段另查使用时段中位数的 {r['off_ratio']:.0%}。"
    else:
        note["alerts"] += " 未提供使用时刻表，跳过时段规则。"
    out = []
    for key, name, title, labels, widths, chart in SHEETS:
        origin = "合成练习数据" if demo else "本地 CSV"
        scope = origin + "    " + (data["period"] if key != "rooms" else "房间设计峰值，不能直接相加作为系统峰值")
        if not data[key]:
            scope += "    " + ("未触发已启用规则" if key == "alerts" and data["cases"] else "未提供对应数据")
        out.append(dict(key=key, name=name, title=title, labels=labels, widths=widths,
                        chart=chart, scope=scope, note=note[key], rows=data[key]))
    return out


def formulas(key, n):
    if key == "cases":
        return {"D": f'$C$8-C{n}', "E": f'IFERROR(D{n}/$C$8,"n.a.")'}
    if key == "rooms":
        return {k:f'IF(OR({source}{n}="",E{n}<=0),"",{source}{n}*1000/E{n})'
                for k, source in (("H","F"),("I","G"))}
    return {}


