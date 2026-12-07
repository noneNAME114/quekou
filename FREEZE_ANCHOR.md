# FREEZE 锚定记录 — 回测 B 冻结（2026-12-07）

本文件是回测 B 冻结的公开时间戳锚点。冻结本体 `FREEZE.md` 产生于队长本机
（`D:\queque\quekou\FREEZE.md`，本机无 git 仓库），其完整内容以哈希承诺：

- **FREEZE.md SHA-256：`8563699c03dd98173555f6d191a925d0afe3281e488b5dbf4962d618e9a655c3`**
- 大小：13,322 B / 142 行
- 冻结时点：2026-12-07 10:25:14 CST（02:25:14 UTC）
- 本仓 tag `freeze-b-20261207` 指向本锚定提交。FREEZE.md 本体将于终局传输时
  逐字加入本仓，任何人可复核其 SHA-256 与上列值一致。

## 冻结参数（自 bt_A 结果逐字沿用，B 不重定）

| 项 | en | zh |
|---|---|---|
| threshold | 2 | 2 |
| weights | [0.5, 0.0, 0.0] | [1.0, 1.5, 0.0] |
| k | 2000 | 2000 |
| B 标签年 | 2023–2025 | 2023–2025 |

en 调参退化事实（收敛至纯 AA、与基线 R5 同源、lift 1.0 构造使然）已在计划书
与 FREEZE.md §2 如实公示，不作处置。

## 核心产物哈希（2026-12-07 10:25 CST 时点）

| 文件 | 字节 | SHA-256 |
|---|---|---|
| cand_B_en.parquet | 597,314,140 | 7cd00da9d4a664e7905218d289779ec1e4ebffc2229606c56cd7ce1bf093e43a |
| cand_B_zh.parquet | 90,045,708 | 91382b02ff299d819daa9bd6c12ea77a32f988c228c11f55db26a524458b1b19 |
| bt_A_en.json | 7,046 | a07d01f579eb000862e210373a649bed1d31aced57e381e194d80549fc6c8dfe |
| bt_A_zh.json | 7,037 | 4f4b23b12e1e6dd9d53ccfdb132de1edf321644cef7857185f56693c6fccf188 |
| graph_report.json | 515 | f4775a23d06ae4ef5214af97fcdffc6356f12a1bf79e5eef08beb2b3301f7d39 |
| manifest.jsonl（冻结时点快照） | 17,452 | d933d5fb07984cff267bb5776822fdbea4907f81b11cba5a6be7441d887ba369 |

## 审计结论

前置审计（2026-12-07 09:32 CST 实跑）8 项报错全部归位为预声明/已裁例外
E1（跨机覆盖行，VM 侧已核验）/ E2（折叠阶段，无独立 unit）/ E3（结构性许可
读取，未触发）/ E4（graph_A/pairs_en.npy 按指令明示删除，该行此一项不可复核，
原行未改）。门槛按**两机并集 + E1–E4** 口径达成——零报错为并集口径，非字面
达成。全文见 FREEZE.md §6。

## 执行约束

bt_B 按 FREEZE.md §5 命令原文双语各跑一次（`--allow-sealed`），任何错误停手
不重跑；结果只报队长，不落盘到提交包。冻结后参数、候选池、图产物不得回改。
