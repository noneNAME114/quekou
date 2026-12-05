# 《缺口》语料来源与许可清单

用途：知乎黑客松 S3 提交材料附件，说明本作品所用论文摘要语料的来源、许可依据与使用边界。
版本：2026-12-01（备赛窗版）。

## 一、语料总览

- 内容：学术论文的**标题＋摘要**及元数据，不含全文。
- 字段：{t 标题， a 摘要， y 年份， doi, lang 语言， src 来源库}。无作者、期刊、关键词字段。
- 规模：原始抓取 10,102,257 条（2026-12-01 完成）；规划快照去重合并 6,230,198 篇（中文 2,456,590 / 英文 3,773,608），年份 1888–2026。最终冻结快照的条数与校验值随 PREREG 定稿一并记录。
- 本作品对语料的使用方式：仅对标题＋摘要做计算分析（概念抽取、共现统计、回测）；产品展示时每处只引用原文 1–2 句作为证据，并标注标题、年份、DOI 与来源库，且经程序校验出处属实。**不对外发布摘要全文或摘要数据库，不提供原文下载。**

## 二、逐源说明

### 1. OpenAlex
- 运营方：OurResearch（非营利组织）。
- 获取方式：OpenAlex 公开 API / 数据快照。
- 本库条数（原始抓取）：英文 150,000 条，另有 `abstracts_oa` 抓取线 6,018,393 条（该线以 OpenAlex 为源，含中文子集，抓取于 2026-12-01 到达 600 万上限）。
- 许可：**全部数据以 CC0 公共领域许可发布**——官方帮助文档原文："everything is released under a CC0 public-domain license, with no 'personal use only' carve-out and no permission to ask"；CC0 不要求署名，本项目仍在引用处标注来源。
- 依据链接：https://help.openalex.org/data/how-its-built/ ；https://help.openalex.org/api/

### 2. Crossref
- 运营方：Crossref（非营利会员组织，DOI 注册机构）。
- 获取方式：Crossref REST API。
- 本库条数（原始抓取）：3,301,762 条。
- 许可（分两层，须分开说）：
  - 书目元数据（含参考文献）属于事实信息、不受版权保护；Crossref 自行生成的数据以 **CC0** 发布——官方原文："Almost all of the metadata we hold is reusable without restriction… The majority of metadata is considered to be 'facts' which are not copyrightable and are thus in the public domain (CC0)."
  - **摘要的版权归出版方或作者所有**——官方原文："Abstracts: Copyright held by publisher or author"；Crossref 依其与会员的协议获得分发摘要的许可。
  - 本项目据此的自我约束：Crossref 来源的摘要**仅作计算分析与每处 1–2 句的证据引用**，不整段展示、不再分发摘要集合。
- 依据链接：https://www.crossref.org/documentation/retrieve-metadata/

### 3. Europe PMC
- 运营方：EMBL-EBI（欧洲生物信息学研究所）。
- 获取方式：Europe PMC REST API。
- 本库条数（原始抓取）：英文 632,014 条 / 中文 88 条。
- 许可：Europe PMC 的**开放获取子集**由逐篇采用 Creative Commons 许可（以 CC BY 家族为主）的文章构成，官方说明该子集"可通过 Europe PMC 开放 API 与批量下载用于文本与数据挖掘"（"The Europe PMC open access subset is available for text and data mining via the Europe PMC open APIs and bulk downloads"）。逐篇许可随原文而定。
- 本项目据此的自我约束：与 Crossref 同口径——仅作计算分析与短句证据引用，并标注来源；不利用其全文资源。
- 依据链接：https://plus.europepmc.org/user-guide/preprintfaqs

## 三、使用边界（红线）

1. 只使用上述三个公开来源；**知网、万方、维普等付费墙语料不在来源之内**，未抓取任何付费全文。
2. 语料只用于本作品的概念共现计算与回测；展示层引文每处 1–2 句，附标题、年份、DOI、来源，可逐条回溯原文。
3. 不出售、不公开分发语料本体；如权利人对某条记录提出异议，删除该记录并记录处理结果。
4. 覆盖局限如实声明：三源偏生物医学；只有标题＋摘要、无全文；2026 年数据不完整（本作品标签窗口只用到 2025 年）。

## 四、数据资产复用声明

本语料是队长在赛前为其他学生项目自建并持续维护的数据资产。本次比赛复用的是**数据资产本身**；《缺口》的概念抽取管线、共现图、打分方法、回测与全部产品功能，均为 2026-12-05 10:00 – 12-07 10:00 比赛窗口内的全新构建，不复用任何既有产品的代码与界面。

## 五、来源×语言审计（2026-12-02 补记）

对最终冻结快照 `merged_final.jsonl`（9,523,976 篇，SHA-256 `9b09ef9a58669317da424df7dad0b2dbe00fe9c29b47662ed1e1475b70228f23`）按 src×lang 全量统计，结果如下（审计明细：`corpus_src_lang_audit.json`）：

| 来源 | 英文 (en) | 中文 (zh) | 小计 |
|---|---|---|---|
| Crossref | 2,986,324 | 0 | 2,986,324 |
| Europe PMC | 509,690 | 87 | 509,777 |
| OpenAlex | 140,035 | 5,887,840 | 6,027,875 |
| **合计** | **3,636,049** | **5,887,927** | **9,523,976** |

审计结论（与前文口径一致，特此留痕）：

1. **中文语料 99.998% 来自 OpenAlex**（5,887,840 / 5,887,927），其余仅 Europe PMC 87 篇。中文部分不存在知网/万方/维普等付费墙来源的入口，与第三节红线相符。
2. Crossref 只贡献英文记录（2,986,324 篇，占英文 82.1%）；其摘要按第二节口径仅作计算分析与短句证据引用。
3. 三源合计与冻结快照条数（9,523,976）逐项对平，无未归属来源。
