# -*- coding: utf-8 -*-
"""把产品明细 xlsx 编译成 skill 内置的五金名称库 standards/hardware-library.json。

用法:
    python build_hw_library.py <产品明细.xlsx> [输出 json]

规则：
- 只取五金类行（铰链/抽轨/拉手/反弹器/气撑/衣通/拉篮/米箱/裤架/挂衣钩/五金套件），
  安装费、工艺费、抵扣、改色、开孔、小样/展板等非产品行剔除。
- 品牌从名称里按白名单识别，写入该类别 brands；全名写入 products（报告里原样展示）。
- 拉手/衣通/挂衣钩标 `policy: "hint"`：名称对不上只提示、不判 R16（这三类描述性写法普遍）。
- 重新导出产品明细后重跑本脚本即可更新，不要手工编辑 JSON。
"""
import sys
import os
import re
import json
import collections

# 类别 → (别名, 判定关键词)。顺序有讲究：先铰链再抽轨，避免「反弹铰链」被算成反弹器。
CATS = [
    ("铰链", ("铰链", "合页", "烟斗铰", "烟斗合页", "阻尼铰"), ("铰链", "合页")),
    ("抽轨", ("抽轨", "导轨", "滑轨", "反弹轨", "托底轨", "三节轨", "骑马抽"),
     ("抽轨", "导轨", "滑轨", "反弹轨", "托底轨", "三节轨", "骑马抽")),
    ("气撑", ("气撑", "气压撑", "翻门撑", "支撑杆"), ("气撑",)),
    ("拉篮", ("拉篮", "碗篮", "调味篮", "抽屉篮"), ("拉篮", "碗篮", "调味篮")),
    ("裤架", ("裤架", "裤抽"), ("裤架", "裤抽")),
    ("衣通", ("衣通", "挂衣杆", "衣杆"), ("衣通", "挂衣杆", "衣杆")),
    ("挂衣钩", ("挂衣钩", "衣钩"), ("挂衣钩", "衣钩")),
    ("米箱", ("米箱", "米桶"), ("米箱", "米桶")),
    ("反弹器", ("反弹器", "碰珠", "弹跳", "按弹"), ("反弹器", "碰珠")),
    ("拉手", ("拉手", "把手", "拉手条", "暗拉手"), ("拉手", "把手")),
    ("五金套件", ("五金套件", "配件包", "门五金"), ("五金", "配件包")),
]
# 非产品行：安装/加工/费用/抵扣/改色/开孔/样品/展板/返厂
EXCLUDE = ("安装", "工艺_", "加工", "费用", "抵扣", "改色", "开孔", "合页孔", "小样", "展板",
           "返厂", "改制", "免拉手门型", "封边免拉手", "混油免拉手", "木皮免拉手", "木制免拉手")
# 品牌白名单（按产品明细实际出现的厂家/系列名维护）
BRANDS = ["百隆", "DTC", "图特", "Salice", "海蒂诗", "FGV", "KEL", "LAMP", "Akrd", "OPK",
          "OT", "希勒", "阿玛尼", "悍高", "苏世博", "严选", "左邻", "舍尔弗"]
# 名称对不上只提示、不判红线：这三类在明细里品牌维度缺失/描述性写法普遍
HINT_CATS = ("拉手", "衣通", "挂衣钩")


def read_names(path):
    """读产品明细：优先「销售名称/产品名称/名称」列，否则第一列。"""
    import openpyxl
    wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    ws = wb.worksheets[0]
    rows = ws.iter_rows(values_only=True)
    header = next(rows, None) or ()
    idx = 0
    for i, h in enumerate(header):
        if h and any(k in str(h) for k in ("销售名称", "产品名称", "名称")):
            idx = i
            break
    names = []
    for r in rows:
        if idx < len(r) and r[idx] is not None:
            s = str(r[idx]).strip()
            if s:
                names.append(s)
    return names, [str(h or "").strip() for h in header], idx


def cat_of(name):
    for cat, _aliases, kws in CATS:
        if any(k in name for k in kws):
            return cat
    return ""


def brands_of(name):
    up = name.upper()
    return [b for b in BRANDS if b.upper() in up]


def main():
    if len(sys.argv) < 2:
        raise SystemExit("用法: python build_hw_library.py <产品明细.xlsx> [输出 json]")
    src = sys.argv[1]
    out = sys.argv[2] if len(sys.argv) > 2 else os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "standards", "hardware-library.json")

    names, header, col = read_names(src)
    groups = collections.defaultdict(list)
    dropped = []
    for n in names:
        c = cat_of(n)
        if not c:
            continue
        if any(b in n for b in EXCLUDE):
            dropped.append(n)
            continue
        if n not in groups[c]:
            groups[c].append(n)

    categories = []
    for cat, aliases, _kws in CATS:
        arr = groups.get(cat) or []
        if not arr:
            continue
        brands = collections.Counter()
        for n in arr:
            for b in brands_of(n):
                brands[b] += 1
        categories.append({
            "name": cat,
            "aliases": list(aliases),
            "brands": [b for b, _ in brands.most_common()],
            "products": sorted(arr),
            # strict = 名称对不上判 R16；hint = 只提示不判红
            "policy": "hint" if cat in HINT_CATS else "strict",
        })

    data = {
        "_note": "五金名称库。products 为产品明细里的完整销售名称，brands 为该公司在该类别实际供应的品牌；"
                 "判定只看名称/品牌是否与库一致，规格缺失只提醒。改动请重跑 tools/build_hw_library.py。",
        "meta": {
            "source": os.path.basename(src),
            "header": header,
            "column": header[col] if col < len(header) else "",
            "rows_total": len(names),
            "rows_hardware": sum(len(c["products"]) for c in categories),
            "dropped_non_product": len(dropped),
        },
        "categories": categories,
    }
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    with open(out, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=1)

    print("读取 %d 行（列：%s）" % (len(names), data["meta"]["column"]))
    for c in categories:
        print("  %-5s 产品 %3d 项 / 品牌 %s%s"
              % (c["name"], len(c["products"]), "、".join(c["brands"]) or "（仅按名称）",
                 "  [提示类：名称对不上不判红]" if c["policy"] == "hint" else ""))
    print("剔除非产品行 %d 条（安装/工艺/抵扣/改色等）" % len(dropped))
    print("→ %s  (%.1f KB)" % (out, os.path.getsize(out) / 1024))


if __name__ == "__main__":
    main()
