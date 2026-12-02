"""IFC 的構造資料 → honeybee 構造(牆、樓板、屋頂、窗)。給 ifc_import.py 用。

每個構件照這個順序取資料, 取不到才往下:
1. IFC 直接給的 U 值(Pset_WallCommon / SlabCommon / RoofCommon / WindowCommon 的 ThermalTransmittance)。
2. IFC 的材料層(IfcMaterialLayerSet): 材料有熱性質(Pset_MaterialThermal)就用; 多數軟體只寫材料名稱,
   這時照名稱裡的關鍵字查下面 MATERIALS 表的典型值(導熱係數、密度、比熱, 參考 ISO 10456 / CIBSE Guide A)。
3. honeybee 預設構造。

有 U 值又有材料層: 用材料層, 再調熱阻最大那層的導熱係數讓總 U 值等於 IFC 的值(厚度、蓄熱量不變)。
只有 U 值: 用 honeybee 同類預設構造的層次, 一樣調到 IFC 的 U 值。
U 值照 honeybee 的算法含室內外表面熱阻(和 IFC/建築師填的 U 值同定義)。
窗只認 U 值(與 SHGC, 若有); 沒有就用預設的雙層玻璃。
"""
import re
from collections import Counter, defaultdict

import ifcopenshell.util.element as ifc_element

# 名稱關鍵字 → (導熱係數 W/mK, 密度 kg/m³, 比熱 J/kgK); 由上往下比對, 先比到的算。
# "air" 類是空氣層, 用固定熱阻(m²K/W)。典型值, 只在 IFC 沒給熱性質時才用。
MATERIALS = [
    # 輕鋼架/木架/擱柵層: 大部分是空腔, 不知道有沒有塞保溫, 當空氣層
    (r"stud|framing|joist|dimensional lumber|擱柵", ("air", 0.18)),
    (r"\bair\b|air ?space|air ?gap|cavity|luft", ("air", 0.18)),
    (r"insulat|mineral ?wool|rock ?wool|glass ?wool|\beps\b|\bxps\b|\bpir\b|\bpur\b|polystyr|d[äa]mm|保溫|隔熱",
     (0.035, 30, 1400)),
    (r"leichtbeton|lightweight concrete|aerated|porenbeton|\baac\b|輕質混凝土", (0.25, 800, 1000)),
    (r"concrete block|\bcmu\b|block", (0.80, 1400, 1000)),
    (r"stahlbeton|reinforced|concrete|beton|cast in situ|混凝土", (2.0, 2300, 1000)),
    (r"brick|ziegel|clinker|磚", (0.77, 1700, 800)),
    (r"plasterboard|gypsum|drywall|gips|石膏", (0.25, 900, 1000)),
    (r"plaster|render|putz|stucco|灰泥", (0.70, 1400, 1000)),
    (r"screed|estrich|mortar|grout|mörtel|砂漿", (1.40, 2000, 1000)),
    (r"tile|ceramic|fliese|磁磚", (1.30, 2300, 840)),
    (r"wood|timber|lumber|plywood|osb|sheathing|holz|flooring|parquet|木", (0.13, 500, 1600)),
    (r"grass|soil|earth|substrate|gravel|kies|土", (1.0, 1700, 1000)),
    (r"membrane|epdm|bitumen|barrier|vapou?r|foil|folie|防水", (0.17, 1100, 1000)),
    (r"glass|glas|玻璃", (1.0, 2500, 750)),
    (r"steel|stahl|metal|alumin|鋼|鋁", (50.0, 7800, 450)),
    (r"stone|granite|marble|naturstein|石", (2.3, 2600, 1000)),
]
UNKNOWN = (1.0, 1800, 1000)  # 名稱認不出來的材料: 當一般實心建材

KIND_DEFAULT = {  # honeybee 預設構造集裡的對應構造
    "exterior_wall": ("wall_set", "exterior_construction"),
    "interior_wall": ("wall_set", "interior_construction"),
    "roof": ("roof_ceiling_set", "exterior_construction"),
    "ground_floor": ("floor_set", "ground_construction"),
    "interior_floor": ("floor_set", "interior_construction"),
    "door": ("door_set", "exterior_construction"),
}
KIND_EN = {"exterior_wall": "Ext Wall", "interior_wall": "Int Wall", "roof": "Roof", "ground_floor": "Ground Floor",
           "interior_floor": "Int Floor", "window": "Window", "door": "Door"}
KIND_LABEL = {"exterior_wall": "外牆", "interior_wall": "內牆", "roof": "屋頂", "ground_floor": "地面樓板",
              "interior_floor": "樓層間樓板", "window": "窗", "door": "外門"}


def _pset_value(el, key):
    for props in ifc_element.get_psets(el).values():
        v = props.get(key)
        if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0:
            return float(v)
    return None


def _is_external(el):
    for name, props in ifc_element.get_psets(el).items():
        if name.endswith("Common") and isinstance(props.get("IsExternal"), bool):
            return props["IsExternal"]
    return None


def _lookup(name):
    low = (name or "").lower()
    for pat, val in MATERIALS:
        if re.search(pat, low):
            return val, True
    return UNKNOWN, False


def _layers(el):
    """[(名稱, 厚度 m, 資料)]; 資料 = ('air', R) 或 (k, ρ, cp); 外加認不出的材料名稱。沒有材料層回傳 None。"""
    mat = ifc_element.get_material(el, should_skip_usage=True)
    if mat is None and el.is_a("IfcRoof"):  # 屋頂的材料常寫在組成它的樓板上
        parts = [p for p in ifc_element.get_decomposition(el) if p.is_a("IfcSlab")]
        mat = ifc_element.get_material(parts[0], should_skip_usage=True) if parts else None
    if mat is None or not mat.is_a("IfcMaterialLayerSet"):
        return None, []
    out, unknown = [], []
    for layer in mat.MaterialLayers:
        t = float(layer.LayerThickness or 0)
        if t <= 0.0005:
            continue
        name = layer.Material.Name if layer.Material else "?"
        props = {}
        if layer.Material:
            for p in ifc_element.get_psets(layer.Material).values():
                props.update({k: v for k, v in p.items() if isinstance(v, (int, float)) and v})
        if props.get("ThermalConductivity"):
            data = (float(props["ThermalConductivity"]), float(props.get("MassDensity") or 1800),
                    float(props.get("SpecificHeatCapacity") or 1000))
        else:
            data, known = _lookup(name)
            if not known:
                unknown.append(name)
        out.append((name, t, data))
    return (out or None), unknown


FINISH = 0.05  # 比這薄的樓板多半是另外畫的地坪面材(Revit 常見), 不拿來代表樓板
FLOOR_TYPES = ("FLOOR", "NOTDEFINED", "None", "")


def _thickness(layers):
    return sum(t for _, t, _ in layers) if layers else None


def _signature(u, layers):
    return (round(u, 3) if u else None,
            tuple((n, round(t, 4), d) for n, t, d in layers) if layers else None)


def read_elements(f):
    """IFC 構件 → {'by_guid': {guid: 構件資料}, 'groups': {種類: [構件資料]}}。"""
    by_guid, groups = {}, defaultdict(list)
    slabs = f.by_type("IfcSlab")
    has_baseslab = any(str(x.PredefinedType) == "BASESLAB" for x in slabs)

    def elevation(el):
        return getattr(ifc_element.get_container(el), "Elevation", None)

    # 最低一層「有結構樓板」的樓層算地面層(最低的樓層常是只有基礎的 T/FDN)
    floor_elevs = []
    for x in slabs:
        if str(x.PredefinedType or "") in FLOOR_TYPES and elevation(x) is not None:
            t = _thickness(_layers(x)[0])
            if t is None or t >= FINISH:
                floor_elevs.append(elevation(x))
    lowest = min(floor_elevs) if floor_elevs else None

    def add(el, kind, u_key):
        layers, unknown = _layers(el) if kind != "window" else (None, [])
        u = _pset_value(el, u_key)
        area = _pset_value(el, "NetArea") or _pset_value(el, "GrossArea") or _pset_value(el, "NetSideArea") \
            or _pset_value(el, "Area") or 1.0
        d = {"guid": el.GlobalId, "name": el.Name or el.GlobalId, "kind": kind, "u": u, "layers": layers,
             "unknown": unknown, "area": area, "external": _is_external(el),
             "shgc": _pset_value(el, "SolarHeatGainTransmittance") if kind == "window" else None}
        by_guid[el.GlobalId] = d
        groups[kind].append(d)

    for w in f.by_type("IfcWall"):
        add(w, "wall", "ThermalTransmittance")  # 內外牆等對應到模型的面之後再分(很多 IFC 沒寫 IsExternal)
    for r in f.by_type("IfcRoof"):
        add(r, "roof", "ThermalTransmittance")
    for s in slabs:
        ptype = str(s.PredefinedType or "")
        if ptype == "ROOF":
            kind = "roof"
        elif ptype == "BASESLAB":
            kind = "ground_floor"
        elif ptype in FLOOR_TYPES:
            elev = elevation(s)
            on_lowest = lowest is not None and elev is not None and abs(elev - lowest) < 0.01
            kind = "ground_floor" if on_lowest and not has_baseslab else "interior_floor"
        else:
            continue  # LANDING 等
        add(s, kind, "ThermalTransmittance")
    for d in f.by_type("IfcDoor"):
        if _is_external(d) is not False:
            add(d, "door", "ThermalTransmittance")  # 哪些真的是外門由 ifc_import 放上外牆的結果決定
    for w in f.by_type("IfcWindow"):
        if _is_external(w) is not False:
            add(w, "window", "ThermalTransmittance")
    return {"by_guid": by_guid, "groups": groups}


def _representative(items):
    """同一種構件裡面積最大的那種構造(相同 U 值與材料層算同一種)。"""
    weight = Counter()
    first = {}
    solid = [d for d in items if d["layers"] is None or _thickness(d["layers"]) >= FINISH]
    for d in solid or items:
        sig = _signature(d["u"], d["layers"])
        if sig == (None, None):
            continue
        weight[sig] += d["area"]
        first.setdefault(sig, d)
    if not weight:
        return None
    return first[weight.most_common(1)[0][0]]


class ConstructionBuilder:
    """把構件資料做成 honeybee 構造; 相同的資料共用同一個構造。"""

    def __init__(self):
        from honeybee_energy.lib.constructionsets import generic_construction_set
        self.generic = generic_construction_set
        self.cache = {}
        self.materials = {}
        self.used_ids = set()

    def _ident(self, base):
        from honeybee.typing import clean_ep_string
        base = re.sub(r"[^ -~]+", "", clean_ep_string(base)).strip()[:80] or "IFC Construction"
        ident, i = base, 1
        while ident in self.used_ids:
            i += 1
            ident = f"{base} {i}"
        self.used_ids.add(ident)
        return ident

    def opaque(self, d):
        """→ (OpaqueConstruction, 來源說明) 或 (None, None)。"""
        from honeybee_energy.construction.opaque import OpaqueConstruction
        from honeybee_energy.material.opaque import EnergyMaterial, EnergyMaterialNoMass
        if d is None or (d["u"] is None and d["layers"] is None):
            return None, None
        key = (d["kind"],) + _signature(d["u"], d["layers"])
        if key in self.cache:
            return self.cache[key]
        ident = self._ident(f"IFC {KIND_EN[d['kind']]} {d['name']}")
        u, mats, source = d["u"], None, None
        if d["layers"]:
            mats = []
            for name, t, data in d["layers"]:
                mkey = (name, round(t, 4), data)  # 同樣的材料共用一個(內牆兩面的石膏板才認得出是對稱的)
                if mkey not in self.materials:
                    mid = self._ident(f"IFC {name} {t * 1000:.0f}mm")
                    self.materials[mkey] = EnergyMaterialNoMass(mid, data[1]) if data[0] == "air"                         else EnergyMaterial(mid, t, *data)
                mats.append(self.materials[mkey])
            source = "IFC 材料層"
            if d["unknown"]:
                source += f"(認不出的材料當一般建材: {', '.join(sorted(set(d['unknown'])))[:80]})"
            if u:
                source = "IFC U 值(材料層調到 U 值)"
            if d["kind"] == "interior_wall" and [m.identifier for m in mats] != [m.identifier for m in mats[::-1]]:
                # 內牆兩側房間共用同一個構造, EnergyPlus 要求層次對稱; 不對稱就改用預設內牆層次, U 值不變
                u = u or OpaqueConstruction(ident + " tmp", mats).u_factor
                mats = None
                source = "IFC 材料層不對稱, 用預設內牆層次調到同樣 U 值"
        if mats is None:
            set_name, attr = KIND_DEFAULT[d["kind"]]
            mats = [m.duplicate() for m in getattr(getattr(self.generic, set_name), attr).materials]
            for m in mats:
                m.identifier = self._ident(f"{ident} {m.identifier}")
            if source is None:
                source = "IFC U 值(預設層次調到 U 值)"
        con = OpaqueConstruction(ident, mats)
        if u:
            con = self._match_u(con, u)
        self.cache[key] = (con, source)
        return con, source

    def _match_u(self, con, u):
        """調熱阻最大那層(通常是保溫層)的導熱係數, 讓含表面熱阻的 U 值 = u; 做不到就等比例調所有層。

        調過的材料改名(加上構造名稱), 不會改到別的構造共用的同名材料。
        """
        from honeybee_energy.construction.opaque import OpaqueConstruction
        from honeybee_energy.material.opaque import EnergyMaterial
        films = con.r_factor - con.r_value
        need = 1.0 / u - films  # 材料層需要的總熱阻
        mats = list(con.materials)
        mass = [i for i, m in enumerate(mats) if isinstance(m, EnergyMaterial)]
        if not mass or need <= 0.01:
            return con

        def adjusted(i, k):
            m = mats[i].duplicate()
            m.identifier = self._ident(f"{con.identifier} {mats[i].identifier}"[:70] + f" k{k:.3f}")
            m.conductivity = k
            mats[i] = m

        big = max(mass, key=lambda i: mats[i].thickness / mats[i].conductivity)
        others = sum(m.r_value for j, m in enumerate(mats) if j != big)
        if need - others > 0.01:
            adjusted(big, mats[big].thickness / (need - others))
        else:
            scale = sum(m.r_value for m in mats) / need
            for i in mass:
                adjusted(i, mats[i].conductivity * scale)
        return OpaqueConstruction(con.identifier, mats)

    def window(self, d):
        from honeybee_energy.construction.window import WindowConstruction
        from honeybee_energy.material.glazing import EnergyWindowMaterialSimpleGlazSys
        if d is None or d["u"] is None:
            return None, None
        shgc = d["shgc"] if d["shgc"] and d["shgc"] < 1 else self.generic.aperture_set.window_construction.shgc
        key = ("window", round(d["u"], 3), round(shgc, 3))
        if key in self.cache:
            return self.cache[key]
        ident = self._ident(f"IFC Window U{d['u']:.2f}")
        mat = EnergyWindowMaterialSimpleGlazSys(self._ident(ident + " Glazing"), d["u"], shgc)
        res = (WindowConstruction(ident, [mat]), "IFC U 值" + ("" if d["shgc"] else "(SHGC 用預設)"))
        self.cache[key] = res
        return res


def apply(hb_model, elements, wall_of_face, placed_doors=None):
    """把構造放進 honeybee 模型。wall_of_face(face) → IfcWall 的 GlobalId 或 None(外牆逐面對應)。

    回傳給熱區表/報告用的摘要 {種類: {...}}。
    """
    from honeybee.boundarycondition import Outdoors
    from honeybee.facetype import Wall
    from honeybee_energy.construction.opaque import OpaqueConstruction
    from honeybee_energy.constructionset import ConstructionSet

    builder = ConstructionBuilder()
    walls = [w for w in hb_model.rooms for w in w.faces
             if isinstance(w.type, Wall) and isinstance(w.boundary_condition, Outdoors)]
    face_wall = {id(face): wall_of_face(face) for face in walls}
    outside = {g for g in face_wall.values() if g}
    groups = defaultdict(list, {k: list(v) for k, v in elements["groups"].items() if k != "wall"})
    for d in elements["groups"].get("wall", []):
        ext = d["external"] if d["external"] is not None else d["guid"] in outside
        groups["exterior_wall" if ext else "interior_wall"].append(dict(d, kind="exterior_wall" if ext else "interior_wall"))

    summary = {}
    cset = ConstructionSet("IFC Construction Set")
    chosen = {}
    if placed_doors is not None:  # 只算真的放上外牆的門(沒標內外的室內門不算)
        groups["door"] = [d for d in groups.get("door", []) if d["guid"] in placed_doors]
    for kind in ("exterior_wall", "interior_wall", "roof", "ground_floor", "interior_floor", "door"):
        rep = _representative(groups.get(kind, []))
        con, source = builder.opaque(rep)
        chosen[kind] = con
        set_name, attr = KIND_DEFAULT[kind]
        if con is not None:
            setattr(getattr(cset, set_name), attr, con)
        default = getattr(getattr(builder.generic, set_name), attr)
        summary[kind] = {"label": KIND_LABEL[kind], "source": source or "honeybee 預設",
                         "construction": (con or default).identifier,
                         "u_value": round((con or default).u_factor, 3), "ifc_elements": len(groups.get(kind, []))}
    if chosen["interior_floor"] is not None:  # 樓板和下層的天花板是同一個構造, 層次反過來
        floor = chosen["interior_floor"]
        cset.roof_ceiling_set.interior_construction = OpaqueConstruction(
            builder._ident(floor.identifier + " Ceiling"), list(reversed(floor.materials)))
    win, win_source = builder.window(_representative(groups.get("window", [])))
    if win is not None:
        cset.aperture_set.window_construction = win
        cset.aperture_set.operable_construction = win
        cset.aperture_set.skylight_construction = win  # 天窗通常沒有自己的資料, 用窗的
    wdef = builder.generic.aperture_set.window_construction
    summary["window"] = {"label": KIND_LABEL["window"], "source": win_source or "honeybee 預設",
                         "construction": (win or wdef).identifier, "u_value": round((win or wdef).u_factor, 3),
                         "ifc_elements": len(groups.get("window", []))}

    for room in hb_model.rooms:
        room.properties.energy.construction_set = cset

    # 外牆逐面: 每面外牆用它所在那道 IFC 牆的構造(同一棟常有好幾種外牆)
    matched = 0
    per_wall = Counter()
    for face in walls:
        d = elements["by_guid"].get(face_wall[id(face)])
        if d is None:
            continue
        con, _ = builder.opaque(dict(d, kind="exterior_wall"))
        if con is not None:
            face.properties.energy.construction = con
            matched += 1
            per_wall[f"{con.identifier} (U {con.u_factor:.2f})"] += face.area
    summary["exterior_wall"]["faces_matched"] = f"{matched}/{len(walls)}"
    summary["exterior_wall"]["by_construction_m2"] = {k: round(v, 1) for k, v in per_wall.most_common()}
    return summary
