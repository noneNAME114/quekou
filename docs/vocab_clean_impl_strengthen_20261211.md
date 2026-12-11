# 词表清洗实现强化报告（2026-12-11）

冻结规则 `docs/vocab_cleaning_rules_v1.md`（tag `vocab-clean-v1`，afd53d1）一字未改。
只强化实现。脚本 `pilot_vocab_clean_v2.py`，同试点协议（25k zh + 25k en，≤2018，
种子 20261211，零共现 + 共同邻居≥5，NPMI top-50，Adamic-Adar，Top 20；
df 保留 10–5000 两语统一）。无 LLM、未碰回测标签、未查重。

## 结果（真概念对，逐对判定见下）

| 轮次 | zh Top20 真 | en Top20 真 | 残留主类型 |
|---|---|---|---|
| 基线 v1 实现 | 4/20 | 3/20 | 残片簇、句式碎片、出版商名、拼写变体 |
| 强化轮1 | ~6/20 | ~9/20 | zh 低频残片（熵样本太小）；en HTML 实体/期刊缩写/短语变体 |
| 强化轮2 | 11/20（+3 临界） | 14/20（+2 临界） | zh 谱法测定类家族残片、通用词；en 外语词、缩写变体对 |
| 强化轮3（zh） | 11/20（+3 临界） | 同轮2 | zh 回收率在/免疫组/扫描电类尾残片、通用词 |

## 强化手段 → 冻结规则映射

- R1a 包含比独立性检验：短形式被长形式包含且 df_长 ≥ 0.7·df_短 → 短形式几乎
  不在长形式外独立出现，删（R1「能独立指称才可并存」的操作化；v1 用 ≥1.0，
  且子串枚举漏后缀——bug 已修）。zh 删 107,734；en 子 n-gram + 单词字符子串
  （短切片比 0.5）删 6,353。
- R1b 边界熵残片检验（zh）：完整词邻居多变，残片一侧近乎固定。20 万篇样本
  （仅清洗统计，候选协议不变；全量时流式扫全库）occ≥30 且左/右最大邻居
  占比 ≥0.70（句首/句尾不计）删；R1b2 家族残片：occ≥50 且一侧 top-3 邻居
  占比 ≥0.90（谱法测定←色/光/质谱法测定），或一侧 ≤3 种邻居且 top-3 ≥0.95
  （用免疫组→化/织）。删 18,444。代价：标准偏差（语料中几乎只以相对标准偏差
  出现）被删，精确率优先口径下接受，如实披露。
- R1c 单拉丁字母粘连汉字（组化s、c法同）删（R1/R4 残片签名）；CT检查 类保留。
- R1d 变体簇归一（en）：拼写（our→or、ae→e、ise→ize、ß→ss 等）+ 复数词干 +
  短语逐 token 归一 + 去空格等价（poly ethylene=polyethylene），组内只留 df
  最高者（R1 重叠变体只留完整形式）。删 4,491 + 5,788。
- R3b 扩展实现：数字+汉字混合串（0例）按无空格字母数字混合串拒。
- R4a 英文功能词 token（the/of/were/and…）→ 句式碎片非完整短语，拒。删 189,125
  （en 词表本以句式 n-gram 为主）。x ray diffraction 类无功能词保留。
- R4b 英文单词长 ≤2 或单字母 token（x 除外）→ 非完整词，拒。
- R4c HTML 实体 token（gt/lt/amp…）→ 标记残片，拒。
- R4d 期刊缩写 token（appl/polym/sci…，仅多词条）→ 截断词残片，拒。
- R3x 公司后缀 token（inc/ltd/corp…）→ 机构名非概念，拒。**临界标注**：依据
  R3 规则正文「品牌名不得入表」，冻结黑名单为该类示例；若 Lewis 认为黑名单
  为穷尽清单，此条应撤（影响小：177 条）。

## 未用手段（拿不准是否越界，单列待裁）

1. 通用词过滤（主要/可用于/日内/最後/這個；en substituted 类动词形）：是完整词，
   冻结规则无「非概念通用词」条目，属桥接过滤另案，未用。
2. 外语词过滤（en 语料中德/葡语 dass/sehr/desempenho 等 4 对残留）：语言过滤
   不在冻结规则内，未用。
3. R2 虚词表扩充（在：回收率在/率在 尾残片）：虚词表冻结钉死，扩充即改规则，
   未用；如要治尾残片须 v2。
4. 繁简归一（個人/結果/內容/市場）：变体归一可归 R1d，但文本侧不映射则只删
   繁体形损召回；本轮繁体对本身是真概念对，未处理。
5. 缩写-全称变体对（lc ms × performance liquid chromatography）：缩写展开
   词典不在冻结规则内，未用。
6. 扩展 R3c 品牌黑名单：未用（R3x 仅公司后缀，见上临界标注）。

## 逐对判定（轮3 zh / 轮2 en）

zh 真（11）：企业×艺术、企业×作品、個人×結果、大鼠×细胞增殖、作品×应用、
大鼠×流式细胞、內容×市場、癌组织×血清、灵敏度×线性关系、波长×质谱、
对照组×问题——两端皆可独立指称的完整概念。
zh 临界（3）：大鼠×治疗前（时间短语）、主要×对照组（主要为通用词）、
两组×预后（两组为通用分组词）。
zh 假（6）：回收率在×灵敏度、灵敏度×率在（尾残片在）、免疫组×患者血
（双残片）、日内×检出（日内通用+检出残片）、最後×這個（通用词）、
催化剂×扫描电（扫描电残片）。

en 真（14）：coordination×derivatives、metastatic×squamous、
apoptosis×median、crustal×stratigraphic、enantioselective×one pot、
disubstituted×one pot、asymmetric×butyl、energy transfer×ground state、
chromatographic separation×elution、palladium×total synthesis、
one pot×total synthesis、one pot×palladium、disubstituted×total synthesis、
derivatives×disubstituted（后者临界偏真）。
en 临界（1）：coordination×substituted（substituted 动词/形容词形）。
en 假（5）：abstract die×abstract es、sehr×zusammenfassung、
desempenho×plantas、delineamento×sendo（外语词）、
lc ms×performance liquid chromatography（缩写-全称变体对）。

## 词表规模

zh 500,000 → 清洗后 281,111；en 300,000 → 64,871。试点候选 zh 7,584、en 12,818。

## 达标判断

**建议进全量清洗 + 回测 A。** 依据：Top 20 真概念对 zh 4→11、en 3→14，
残留从「系统性残片簇」变为可枚举的尾部类型（通用词/外语词/尾残片），
且剩余类型大多需改规则（v2）才能治，继续在实现层迭代收益递减（轮2→轮3
zh 真对数未增）。全量注意：① 熵统计流式扫全库（zh 5.9M 篇 Python 逐字
n-gram 约数小时，建议优化或 50 万篇样本估计并披露）；② 双指标照冻结声明
报（真概念对精确率主、P@2000 辅，不与作废 2.45% 比）；③ 标准偏差类误杀
在局限一节披露。是否出 v2 治通用词/虚词在/外语词，由 Lewis 裁；v1 数字
如实保留。口径仍为「在本库内未检出共现」。
