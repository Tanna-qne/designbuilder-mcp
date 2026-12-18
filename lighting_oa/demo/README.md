# 办公空间参数试算

只用于随仓库提供的示例，采用两份公开资料的英制数值，未按任何特定认证方案配套选版。正式项目请核实适用版本和空间用途后另建参数表。默认模板保持空白。

- [ASHRAE Handbook 2021，Fundamentals 第 18 章表 2](https://handbook.ashrae.org/handbooks/F21/IP/F21_Ch18/F21_Ch18_ip.aspx) 转引 90.1-2019 表 9.6.1，照明功率密度以 W/ft² 计。
- [ASHRAE 62.1-2016 Addendum s 表 6.2.2.1](https://www.ashrae.org/file%20library/technical%20resources/standards%20and%20guidelines/standards%20addenda/62.1-2016/62_1_2016_s_20190726.pdf) 用于每人新风量、单位面积新风量和缺省密度，单位分别是 cfm/人、cfm/ft² 和人/1000 ft²。

在 lighting_oa 目录下运行。输出 CSV 只需标准库，输出 XLSX 请安装 XlsxWriter。

```sh
python lighting_oa.py demo/office_7.csv --lpd demo/lpd_2019_demo.csv --oa demo/oa_2016s_demo.csv --ez 1 --strict --out office_7.xlsx
python lighting_oa.py example_rooms.csv --lpd demo/lpd_2019_demo.csv --oa demo/oa_2016s_demo.csv --ez 1 --strict --out review_12.xlsx
python demo/test_demo.py
```

## 两组预期结果

1. 从原样例选出 7 间，共 600 m²，照明限值合计约 4045.29 W，各房间 Voz 合计约 326.77 L/s，返回 0。Ez 取 1.0 是本次测试假设。没有实际安装功率，不能判断照明是否合格。房间风量合计不等于多区域系统室外进风量。
2. 全部 12 间，共 660 m²，5 间待复核，严格模式写出结果后返回 1。卫生间和复印区要核对排风，服务器间与试衣间需确认通风分类，Mystery Room 用途未知。保留空值，照明、新风总量均不输出。

经理室按小型独立办公室（≤250 ft²），储藏室按可进入的干货储藏间（≥50 ft²），接待区照明按一般大堂、新风按前台，Pantry 按办公楼员工休息室计算。会议室采用输入的 12 人。走廊没有人员分量，用 Rp=0 表示。程序按名称匹配，**不会自动判断面积分档**，不能直接将本示例的映射套用于其他房间。
