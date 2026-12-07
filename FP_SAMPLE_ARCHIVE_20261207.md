# 公示卡误报率抽查 — 抽样清单存档记录（2026-12-07）

> 依据 PREREG §10 与执行协议 false_positive_check_protocol_20261207.md
> （主 Muse 钉死版）。本记录提交时点之前，执行方（豆包工作）未发出任何
> OpenAlex 查询（含预取），此点由执行方在报告中明示、主 Muse 据此存档。
> 抽样由脚本 draw_sample.py（种子 20261208）在 Lewis 本机执行，未改一行。

## §1 抽样框计数（与协议钉死数逐位一致，停手点未触发）

- zh：卡库 146，命中剔除 49，展示剔除 10，入框 87。
- en：卡库 123，命中剔除 23，展示剔除 10，入框 90。
- frame_total = 177，seed = 20261208。

## §2 存档件哈希（原件在 Lewis 本机，后补入仓；以哈希为绑定锚）

| 文件 | 字节 | sha256 |
|---|---|---|
| frame_and_order.csv | 5,952 | f4dd8d3e8766a5d6cbf336cd61f8020411a6cd2cf638b5afcbed7903ad071fe5 |
| hits_card_ids.txt（72 行） | 1,008 | b09f1a889b5c9a432d772bbac67d74363248917a09125cfb8207dc0728728783 |
| cards_zh.json（抽样输入，146 条） | 6,048 | 6cce9728aaf7956ad9b4b505dd4419a94f9fa5e7bb561bb7c81f49997d4cb5b9 |
| cards_en.json（抽样输入，123 条） | 5,083 | ace98aad7eea2325e97590bc2cef4351de08e1ca8d874127df4306980b3a0c3a |

顺序文件分段：1–50 sample、51–100 expansion、101–177 replacement（77）。
样本前五：1 en:card-0042、2 zh:card-0090、3 zh:card-0066、4 en:card-0067、
5 zh:card-0097。

## §3 两处数据口径说明（执行方落数方式，主 Muse 认可，不改规则）

1. card_id 双语重号：上架卡 id 为 card-0001… 双语各自编号（1–123 重号）。
   抽样件内加语言前缀（zh:card-XXXX / en:card-XXXX）防误剔；卡面 id 与
   已发包装载路径未动。记录表出表时按冒号拆回 (lang, card-XXXX)。
2. rank 取冻结总排名：展示 100 卡按 topk 位置 1–100；补卡 69 张从
   awards.json results 取各自 topk 位次（zh 120–1968 / en 277–1974）。
   卡 JSON 原有 rank 字段为「命中名次」，未采用。

## §4 后续（存档确认后执行）

按协议 §3 预取并逐条字面核验 1–50 号，出 §5 五份记录表；「待裁」原样上报。
处置按 PREREG §10：点估计 >15% 启用 51–100 扩样，n=100 Wilson CI 下界判定；
推翻率永远按原始 50 张报告。结果回主 Muse 入《回测一页纸》与台账。
