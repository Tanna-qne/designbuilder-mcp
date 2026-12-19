"""Small, synthetic training inputs; no customer data or official assumptions."""
import envelope
import timetable
from prep_io import save


def write(folder, year):
    folder.mkdir()
    (folder/"DEMO.txt").write_text("练习参数，不代表规范、设计值或法定假期。", encoding="utf-8")
    (folder/"year.txt").write_text(str(year), encoding="utf-8")
    cols = ["floor", "room_id", "name", "area_m2", "people", "installed_w"]
    old = [["1F", "101", "办公室", 120, 15, 900], ["1F", "102", "会议室", 32, 12, 240],
           ["1F", "103", "库房", 25, "", 90], ["1F", "105", "接待处", 45, 6, 300]]
    new = [["1F", "101", "办公室", 145, 15, 900], ["1F", "102", "会议室", 32, 20, 240],
           ["1F", "104", "机房", 18, "", 110], old[-1]]
    save(folder/"old.csv", cols, old)
    save(folder/"new.csv", cols, new)
    save(folder/"layers.csv", [*envelope.FIELDS, "target_u"], [
        ["外墙 A", 1, "抹灰", 20, 0.8, "", 0.11, 0.04, 0.5],
        ["外墙 A", 2, "混凝土", 200, 1.6, "", "", "", ""],
        ["外墙 A", 3, "保温层", 60, 0.04, "", "", "", ""],
        ["屋面 B", 1, "混凝土", 160, 1.6, "", 0.10, 0.04, 0.4],
        ["屋面 B", 2, "保温层", 100, 0.04, "", "", "", ""],
        ["屋面 B", 3, "已知热阻层", "", "", 0.12, "", "", ""]])
    save(folder/"profiles.csv", timetable.FIELDS, [
        ["workday", 0, 7, 0, 0, 0.05, 0.15, 0],
        ["workday", 7, 8, 0, 0, 0.1, 0.2, 1],
        ["workday", 8, 12, 1, 0.9, 1, 0.85, 1],
        ["workday", 12, 13, 1, 0.3, 0.5, 0.45, 1],
        ["workday", 13, 18, 1, 0.9, 1, 0.85, 1],
        ["workday", 18, 24, 0, 0, 0.05, 0.15, 0],
        ["weekend", 0, 24, 0, 0, 0.05, 0.15, 0],
        ["holiday", 0, 24, 0, 0, 0.02, 0.1, 0]])
    save(folder/"calendar.csv", ["date", "day_type"], [
        [f"{year}-01-01", "holiday"], [f"{year}-01-02", "workday"]])
    save(folder/"hourly.csv", ["timestamp", "base_kwh"],
         [[f"{year}-01-{d:02} {h:02}:00", 18 if d == 2 and 8 <= h < 18 else 2]
          for d in (1, 2) for h in range(24)])
