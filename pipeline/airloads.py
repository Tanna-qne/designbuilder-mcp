"""Moist air on a dry-air mass basis, SI. ASHRAE Fundamentals ch. 1, ideal gas."""
from math import exp, log, isfinite
from prep_io import number, read_csv, save

INPUT = "case outdoor_c outdoor_rh indoor_c indoor_rh pressure_kpa outdoor_m3_h".split()
STATE = ["工况","位置","干球 °C","相对湿度 %","气压 kPa","含湿量 g/kg干空气",
         "焓 kJ/kg干空气","露点或霜点 °C","比容 m³/kg干空气"]
LOAD = ["工况","新风量 m³/h","干空气 kg/s","显热 kW","潜热 kW","总热 kW","净处理方向"]


def saturation(t):
    """Saturation pressure in Pa, over ice below the triple point."""
    k = t + 273.15
    if t <= 0.01:
        terms = (6.3925247, -9.677843e-3, 6.2215701e-7, 2.0747825e-9, -9.484024e-13)
        reciprocal, logarithm = -5674.5359, 4.1635019
    else:
        terms = (1.3914993, -0.048640239, 4.1764768e-5, -1.4452093e-8)
        reciprocal, logarithm = -5800.2206, 6.5459673
    return exp(reciprocal/k + logarithm*log(k) + sum(c*k**i for i,c in enumerate(terms)))


def state(t, rh, p):
    if not (-60 <= t <= 70 and 0 <= rh <= 100 and 50 <= p <= 120):
        raise ValueError("请核对干球温度 (-60 至 70 °C)、湿度 (0 至 100 %) 和绝对气压 (50 至 120 kPa)")
    pv = saturation(t)*rh/100
    w = 0.621945*pv/(p*1000-pv)
    h = 1.006*t + w*(2501+1.86*t)
    volume = 287.042*(t+273.15)*(1+1.607858*w)/(p*1000)
    dew = None
    if pv >= saturation(-100):
        lo, hi = -100, t
        for _ in range(42):
            mid = (lo+hi)/2
            if saturation(mid) < pv:
                lo = mid
            else:
                hi = mid
        dew = (lo+hi)/2
    return [t, rh, p, 1000*w, h, dew, volume]


def calculate(outside, inside, flow):
    mass = flow/3600/outside[6]
    total = mass*(outside[4]-inside[4])
    sensible = mass*(1.006+1.86*outside[3]/1000)*(outside[0]-inside[0])
    if not isfinite(total) or not isfinite(sensible):
        raise ValueError("风量超出计算范围")
    return [flow, mass, sensible, total-sensible, total,
            "净冷量" if total > 0 else "净热量" if total < 0 else "相抵或无风量"]


def run(path, dest):
    states, loads, seen = [], [], set()
    for n, row in enumerate(read_csv(path, INPUT, []), 2):
        name = row["case"]
        if not name or name in seen:
            raise ValueError(f"air.csv 第 {n} 行工况名空白或重复")
        seen.add(name)
        try:
            a, b, c, d, p, flow = [float(row[k]) for k in INPUT[1:]]
            outside, inside = state(a,b,p), state(c,d,p)
            result = calculate(outside, inside, number(flow, "新风量"))
        except ValueError as exc:
            raise ValueError(f"air.csv 第 {n} 行 {exc}") from exc
        states.extend([[name,"室外",*outside],[name,"室内",*inside]])
        loads.append([name,*result])
    save(dest/"air_states.csv", STATE, states)
    save(dest/"fresh_air.csv", LOAD, loads)
    return states, loads
