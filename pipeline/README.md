# 《缺口》下游管线脚手架（merge → graph → candidates → backtest → evidence → cards）

状态：2026-12-05 深夜建成，合成数据端到端冒烟 **29/29 通过**
（`.venv/bin/python -m pipeline.smoke_test`）。词表一落地、双线哈希对上，
按下面顺序直接跑，不再临场写代码。全部口径以 PREREG 冻结项为准；
回测/打分/证据核心为纯计数与图代码，**无大模型**（PREREG §7）。

## 阶段与命令（每语言、每遍各跑一次；`{pass}` ∈ A / B / P）

```bash
PY=.venv/bin/python
# 1) 合并五片抽取结果（--source 带出标题，供正例去重与证据取原文）
$PY -m pipeline.merge --shard 0=... --shard 1=... ... \
    --source 0=<shard_0.jsonl> ... \
    --vocab-en work_v3/vocab/V_A_en.parquet --vocab-zh work_v3/vocab/V_A_zh.parquet \
    --out runs/{pass}/merged
# 2) 构图（A: --train-max-year 2018 --blocks P1；B: 2022 --blocks P1,P2；P: 2025 --blocks P1,P2,P3）
$PY -m pipeline.graph --merged runs/{pass}/merged/merged.parquet \
    --concepts runs/{pass}/merged/concepts.parquet \
    --train-max-year <Y> --blocks <...> --out runs/{pass}/graph
# 3) 候选池（--alias 接人工过审后的别名表 [[termA, termB], ...]）
$PY -m pipeline.candidates --merged ... --concepts ... \
    --stats runs/{pass}/graph/stats_{lang}.parquet \
    --edges runs/{pass}/graph/edges_{lang}.parquet \
    --lang {lang} --train-max-year <Y> --blocks <...> [--alias alias.json] \
    --out runs/{pass}/cand_{lang}.parquet
# 4) 回测（A 可 --tune；B 必须 --threshold <A 定死值> 且不带 --tune；B 只跑一次）
$PY -m pipeline.backtest --merged ... --concepts ... --stats ... \
    --candidates runs/A/cand_{lang}.parquet --lang {lang} --round A \
    --label-years 2019-2022 --tune --out runs/A/bt_{lang}.json
# 5) 证据链（pairs 取候选池 Top 对；--candidates 可多文件）
$PY -m pipeline.evidence --merged ... --concepts ... --candidates ... \
    --source 0=... --pairs pairs.json --out runs/{pass}/evidence_{lang}.json
# 6) 站点数据（同名覆盖 site/data 的 mock；concepts 模式在 cards 之后跑）
$PY -m pipeline.cards --mode cards --lang {lang} ... --out site_data_tmp
$PY -m pipeline.cards --mode concepts ... --cards site_data_tmp/cards.json --out site_data_tmp
```

时序红线（PREREG §1/§4）：V_B 遍的 P3 匹配与 V_P 遍只能在 **B 冻结**
（代码哈希＋参数 commit＋冻结 tag 推送）之后；B 运行前必须跑块白名单审计
且零报错（实现方案 §3.5，审计脚本不在本脚手架内，见 TODO-4）。
本脚手架所有阶段默认拒绝路径含 `sealed`/`.gpg`/`p3_sealed`/`P3_` 的输入。

## 冒烟测试覆盖的口径断言

植入对检出（零共现＋CN≥5）、标题去重（同标题多篇只计一次，计数 3→2 / 2→1）、
零共现负对照、A 轮 p0 定阈值（p0_3<0.3% → ≥2)、64 组网格调参、R1–R5＋CN 的
lift 与 pigeonhole bootstrap CI、同种子重跑逐值一致、封存路径拒绝、
245 条引文 a[start:end] 校验、cards/awards/concepts 三组站点 JSON 一致性。

## TODO 登记（开放项，不许临场发明规则）

- **TODO-1（生产规模）**：graph.py 的稀疏对计数与 candidates.py 的内存候选池是
  小规模参考实现。9,523,976 篇全量下共现统计与零共现回查须按实现方案 §1 的
  位图（roaring）索引实现；V7 外推候选池可达亿级，生产候选枚举须流式化。
  本脚手架的口径实现可作对照验收，但**不要直接拿它跑全量**。
- **TODO-2（R6）**：嵌入基线（PPMI＋SVD 300 维）只登记口径、未实现
  （baselines.r6_stub）。只报告、不进判定；§3 降级阶梯③允许缩减其算力。
- **TODO-3（口径解释）**：候选门「共同邻居 ≥5」的共邻图取 NPMI top-50 邻居图
  （与 AA 特征的权重来源一致）。另一种读法（全量共现图）未采用；如终审改读法，
  须按 PREREG §14 在 A 产出 lift 前修订登记。
- **TODO-4（审计脚本）**：实现方案 §3.5 的 `audit_manifest.py`（块白名单审计）
  未在本脚手架内实现；B 运行前为硬性前置（PREREG §4），须在 B 冻结前补齐。
  本脚手架的 manifest 为简化版（stage/lang/计数），与实现方案 §3 的完整字段表
  （blocks_read、输入/输出哈希全量登记）尚有差距，补齐时一并对齐。
- **TODO-5（卡面字段落位）**：PREREG §8 要求每卡引文与 A/B 侧证据 ≥3 篇；
  site/README 的 papers[] 无 quote 字段。本脚手架以附加字段 `quote` 输出引文、
  A/B 侧证据保留在 evidence.json；最终落位（前端是否渲染）待终审确认。
  §9 时间机器展示子集（B Top-100 命中按分数 Top-5 ＋未命中 Top-2）是展示层
  过滤，不在 cards.json 生成口径内；产品卡须由 V_P 产品图遍同代码生成。
- **TODO-6（同义人工过审接入）**：别名表（硬过滤）与疑似同义桶（软惩罚的
  Jaccard 桶外来源）依赖队员人工过审产物；candidates 的 --alias 已留接口，
  过审表到位前别名表为空集（仅词形子串硬过滤生效），须在报告中如实说明。
