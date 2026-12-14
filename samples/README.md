# 回归样本

放**已脱敏**的图纸与期望结果，用来在改代码或改判据后验证没有跑偏。

> **本包不带样本**：出于脱敏要求，随包分发版只保留本说明。
> 日常回归靠 `python tests/test_regression.py`（基于 ezdxf 现场合成 DXF，不依赖图纸文件，断言数以实跑为准）；
> 需要真实图纸回归时，按下面结构自行放 2–3 份脱敏图。

## 建议放什么

| 文件 | 用途 |
|---|---|
| `<case>/drawing.dxf` | 脱敏后的 DXF（客户名、电话、地址全部替换） |
| `<case>/expected.json` | 关键结论：应命中哪几条红线、总分区间、页数 |
| `<case>/notes.md` | 这张图当初踩过什么坑、为什么要留 |

## 回归怎么做

```bash
python workflow/run_all.py "samples/<case>/drawing.dxf" "samples/<case>/out"
```

跑完比对 `out/facts.json` 与 `expected.json` 的关键字段（`contact_hits` / `title_block` /
`key_info` / `order_no` / `cabinets`）。判据变更后重点看红线命中条数是否变化。

## 注意

- 样本不进生产流水线，只是回归用
- 图纸体积大（40MB 级），不必都留；留 2–3 份覆盖「普通图 / 天正图 / 含大量 OLE」即可
- 没脱敏的图**不要**放进来
