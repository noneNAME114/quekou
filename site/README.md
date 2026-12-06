# 《缺口》静态站 v1 · 数据接口说明

模板与数据分离：四个页面（index / awards / checkup / card）的全部动态内容
只读 `data/` 下的 JSON。加载顺序固定为 **先 `<name>.json`、后 `<name>.mock.json`**——
真实管线产出落地时，把正式文件按同名（去掉 `.mock`）放进对应目录即可，
HTML/JS 零改动。数据文件含 `"MOCK": true` 时，页面自动显示示例数据提示条。

## 文件清单与替换表

| 正式文件（管线产出） | 当前 mock | 内容 |
|---|---|---|
| `data/cards.json` | `data/cards.mock.json` | 全部选题卡 |
| `data/awards.json` | `data/awards.mock.json` | 开奖页总览 + 基线 + 完整清单 |
| `data/concepts/index.json` | `data/concepts/index.mock.json` | 概念索引（搜索与示例 chips） |
| `data/concepts/shard-<key>.json` | 同名 `.mock.json` ×7 | 按首字分片的概念详情 |

分片规则：`shardKey(概念名)` = 首字为 ASCII 字母时取其小写本身，
其余字符取 `"u" + 首字码点十六进制`（如「图」→ `u56fe`）。
前端按用户输入首字计算分片键、fetch 对应分片、再按前缀过滤。

## 字段清单

### cards.json
```
{ "MOCK": false,
  "cards": [{
    "id": "card-0001",
    "state": "hit" | "miss",
    "rank": 1 | null,              // 命中才有,按预定规则
    "verify_year": 2021 | null,    // 命中验证年份(2019–2022)
    "pair": { "a": {"name": "…", "lang": "zh"|"en"},
              "b": {"name": "…", "lang": "zh"|"en"} },
    "chain": { "mid": "中介概念名", "edge1_papers": 342, "edge2_papers": 86 },
    "papers": [{ "title": "…", "year": 2016, "lang": "中文"|"英文",
                 "source": "OpenAlex"|"Europe PMC"|"Crossref",
                 "step": 1|2, "url": "https://…" | null }],
    "trend": { "years": [2009,…,2018],
               "a": [逐年篇数], "b": [逐年篇数],
               "a_points": "可选,预计算的 480×120 点列",
               "b_points": "可选" },
    "route": [{ "title": "…", "url": …|null, "step": 1|2|3, "year": 2021 }]
      // step: 1 第一步桥梁 / 2 第二步桥梁 / 3 验证论文
      // 路线条的角色文案由前端模板按 step 生成,数据里不要放自由文本 reason
  }] }
```

### awards.json
```
{ "MOCK": false,
  "totals": { "predicted": 298, "hits": 37 },        // null → 页面渲染 [待填]
  "methods": [{ "name": "本方法 · 两步证据链", "kind": "method",
                "hits": 37, "total": 298, "rate": 0.124 },
              { "name": "基线 · 度数匹配随机", "kind": "baseline", … },
              { "name": "基线 · 随机概念对",   "kind": "baseline", … }],
  "results": [{ "rank": 1, "a": "…", "b": "…",
                "state": "hit"|"miss", "verify_year": 2021|null,
                "card_id": "card-0001" }] }          // 命中未命中同表混排
```

### concepts/shard-<key>.json
```
{ "MOCK": false,
  "concepts": [{
    "id": "c-0001", "name": "…", "lang": "zh"|"en",
    "years": [2009,…,2022], "counts": [逐年篇数],
    "neighbors":     [{ "name": "…", "cooccur": 342 }],        // 共现篇数
    "gap_partners": [{ "name": "…", "support_papers": 428,     // 支撑篇数=两步路径论文数
                        "card_id": "card-0001" | null }]
  }] }
```

### concepts/index.json
```
{ "concepts": [{ "id": "c-0001", "name": "…", "lang": "zh", "shard": "u56fe" }] }
```

`method.html`（方法与审计）为纯固定事实页，不走数据层；其口径表中的
动态数字以 `[待填]` 占位，真实值只出现在上表各数据文件渲染的页面上。

## 固定事实（写死在 HTML，不走数据层）

- 审计条：预注册 commit `3982af69`、签名标签 `prereg-v3.2`、
  语料 SHA-256 `9b09ef9a…2f23`（点击复制完整值）、9,523,976 篇、
  「回测与证据链生成全程未使用大模型」。
- 开奖页封存块：2023–2025 共 55,039 篇、封存文件 SHA-256
  `810e9588…b22c5`、揭晓日期 2026-12-19。不放任何封存集结果。
- 口径条（每页）：「在本库 952 万篇论文标题与摘要中未检出共现。」原文。
