"""候选与打分阶段（PREREG §4 冻结口径）。

候选对资格（同图内）：
- 两端概念 df_train ≥ df 下限（默认 50）且 ≤ 训练期总篇数 × 0.5%；
- 训练期共现 = 0 —— 按全量概念集合的倒排表精确回查，不用截断表；
- 共邻图上 2-hop 且共同邻居 ≥5（共邻图 = NPMI top-50 邻居图）；
- 同义硬过滤：别名表命中、或归一化词形互为子串 → 直接剔除；
  软惩罚：邻居 Jaccard >0.6（未经别名表确认）→ syn_penalty=1。

特征（PREREG 参数表）：
- AA(a,b) = Σ_{c∈共同邻居} (w_ac·w_bc)/log(2+d_c)，w 为 NPMI 边权（负截 0），
  d_c 为 c 在邻居图中的度；
- 增长率特征 = 两端 g(c) 的均值；
- AA 与增长率在候选池内做秩次归一化（分位，废 min-max）；
- score = w_AA·rankAA + w_g·rankG − w_p·syn_penalty。

Top-K 选择：两段贪心防刷（单概念上限 3 → 放宽 5），K=2000 时不同概念须 ≥1200，
放宽到 5 仍不足记「候选池过度集中」（该图主张封顶弱通过，PREREG §2/§4）。
"""
from __future__ import annotations

import argparse
import json
import math
from collections import defaultdict
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from .common import append_manifest, guard_input_path

DF_MIN_DEFAULT = 50          # PREREG 参数表：df 下限 ≥50（全训练期）
DF_MAX_FRAC = 0.005          # PREREG 参数表：df 上限 = 训练期总篇数 0.5%
CN_MIN = 5                   # PREREG 参数表：共同邻居门槛 ≥5
JACCARD_SYN = 0.6            # PREREG 参数表：邻居 Jaccard >0.6 → 疑似同义软惩罚
DEFAULT_K = 2000             # PREREG：P@2000 为判定口径
DISTINCT_MIN_FOR_K2000 = 1200


def rank_normalize(values: np.ndarray) -> np.ndarray:
    """秩次归一化：分位（并列取平均秩），输出 [0,1]。"""
    n = len(values)
    if n == 0:
        return values.astype(float)
    order = np.argsort(values, kind="stable")
    ranks = np.empty(n, dtype=float)
    i = 0
    while i < n:
        j = i
        while j + 1 < n and values[order[j + 1]] == values[order[i]]:
            j += 1
        ranks[order[i:j + 1]] = (i + j) / 2.0
        i = j + 1
    return ranks / max(n - 1, 1)


def select_topk(order: list[int], pair_a: list[int], pair_b: list[int],
                k: int) -> tuple[list[int], dict]:
    """两段贪心：第一段单概念上限 3，不足 K 时第二段放宽到 5 补齐。

    order 为按分数降序的候选下标序。返回（选中的下标列表, 防刷统计）。
    """
    counts: dict[int, int] = defaultdict(int)
    chosen: list[int] = []
    chosen_set: set[int] = set()
    for cap in (3, 5):
        for idx in order:
            if len(chosen) >= k:
                break
            if idx in chosen_set:
                continue
            a, b = pair_a[idx], pair_b[idx]
            if counts[a] >= cap or counts[b] >= cap:
                continue
            chosen.append(idx)
            chosen_set.add(idx)
            counts[a] += 1
            counts[b] += 1
        if len(chosen) >= k:
            break
    distinct = len(counts)
    over = (k >= DEFAULT_K) and distinct < DISTINCT_MIN_FOR_K2000
    return chosen, {"actual_k": len(chosen), "distinct_concepts": distinct,
                    "over_concentrated": bool(over)}


def build_candidates(lang: str, stats: dict, edges: list[tuple[int, int, float]],
                     postings: dict[int, np.ndarray], terms: dict[int, str],
                     alias_pairs: set[tuple[int, int]], df_min: int,
                     n_train_docs: int) -> list[dict]:
    """edges: (a_gid, b_gid, npmi)。postings: gid -> 训练窗 doc 下标数组（全量口径）。"""
    df = stats["df_train"]
    growth = stats["growth"]
    df_max = n_train_docs * DF_MAX_FRAC
    eligible = {g for g, d in df.items() if df_min <= d <= df_max}
    adj: dict[int, dict[int, float]] = defaultdict(dict)
    for a, b, w in edges:
        if a in eligible and b in eligible:
            adj[a][b] = max(w, 0.0)
            adj[b][a] = max(w, 0.0)
    degree = {g: len(nbrs) for g, nbrs in adj.items()}

    # 2-hop 枚举：a < b，共同邻居集合非空先行，再验门槛与零共现
    pair_bridges: dict[tuple[int, int], list[int]] = defaultdict(list)
    concepts_sorted = sorted(adj.keys())
    for a in concepts_sorted:
        for c in adj[a]:
            for b in adj[c]:
                if b <= a:
                    continue
                pair_bridges[(a, b)].append(c)
    out = []
    for (a, b), bridges in pair_bridges.items():
        if len(bridges) < CN_MIN:
            continue
        # 零共现精确回查（全量概念集合倒排交集）
        pa_, pb_ = postings.get(a), postings.get(b)
        if pa_ is not None and pb_ is not None and len(pa_) and len(pb_):
            if np.intersect1d(pa_, pb_, assume_unique=True).size > 0:
                continue
        # 同义硬过滤：别名表 / 词形子串
        ta, tb = terms.get(a, ""), terms.get(b, "")
        if (a, b) in alias_pairs or (ta and tb and (ta in tb or tb in ta)):
            continue
        aa = 0.0
        bridge_scores = []
        for c in bridges:
            w = adj[a][c] * adj[b][c] / math.log(2 + degree[c])
            aa += w
            bridge_scores.append((c, w))
        bridge_scores.sort(key=lambda x: -x[1])
        na, nb = set(adj[a]), set(adj[b])
        union = len(na | nb)
        jaccard = (len(na & nb) / union) if union else 0.0
        out.append({"a": a, "b": b, "cn": len(bridges), "aa": aa,
                    "growth": (growth[a] + growth[b]) / 2.0,
                    "syn_penalty": 1 if jaccard > JACCARD_SYN else 0,
                    "bridges": [c for c, _ in bridge_scores[:5]]})
    out.sort(key=lambda r: (r["a"], r["b"]))
    # 秩次归一化（池内）
    if out:
        rank_aa = rank_normalize(np.array([r["aa"] for r in out]))
        rank_g = rank_normalize(np.array([r["growth"] for r in out]))
        for r, ra, rg in zip(out, rank_aa, rank_g):
            r["rank_aa"] = float(ra)
            r["rank_growth"] = float(rg)
    return out


def score_pool(pool: list[dict], w_aa: float, w_g: float, w_p: float) -> list[float]:
    return [w_aa * r["rank_aa"] + w_g * r["rank_growth"] - w_p * r["syn_penalty"]
            for r in pool]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="候选池构建（单语言）")
    ap.add_argument("--merged", required=True)
    ap.add_argument("--concepts", required=True)
    ap.add_argument("--stats", required=True, help="graph 阶段 stats_{lang}.parquet")
    ap.add_argument("--edges", required=True, help="graph 阶段 edges_{lang}.parquet")
    ap.add_argument("--lang", required=True, choices=["en", "zh"])
    ap.add_argument("--train-max-year", type=int, required=True)
    ap.add_argument("--blocks", default="P1")
    ap.add_argument("--df-min", type=int, default=DF_MIN_DEFAULT)
    ap.add_argument("--alias", default=None,
                    help="别名表 json：[[termA, termB], ...]（可选）")
    ap.add_argument("--out", required=True)
    ap.add_argument("--allow-sealed", action="store_true")
    args = ap.parse_args(argv)

    merged = pq.read_table(guard_input_path(args.merged, allow_sealed=args.allow_sealed))
    concepts = pq.read_table(guard_input_path(args.concepts, allow_sealed=args.allow_sealed))
    stats_t = pq.read_table(guard_input_path(args.stats, allow_sealed=args.allow_sealed))
    edges_t = pq.read_table(guard_input_path(args.edges, allow_sealed=args.allow_sealed))

    terms = {g: t for g, t in zip(concepts.column("gid").to_pylist(),
                                  concepts.column("term").to_pylist())}
    stats = {"df_train": {}, "growth": {}}
    for g, d, gr in zip(stats_t.column("gid").to_pylist(),
                        stats_t.column("df_train").to_pylist(),
                        stats_t.column("growth").to_pylist()):
        stats["df_train"][g] = int(d)
        stats["growth"][g] = float(gr)
    edges = [(int(a), int(b), float(w)) for a, b, w in zip(
        edges_t.column("a").to_pylist(), edges_t.column("b").to_pylist(),
        edges_t.column("npmi").to_pylist())]

    blocks = set(args.blocks.split(","))
    m_lang = merged.column("lang").to_pylist()
    m_block = merged.column("block").to_pylist()
    m_y = merged.column("y").to_pylist()
    m_cids = merged.column("concept_ids").to_pylist()
    postings: dict[int, list[int]] = defaultdict(list)
    n_train = 0
    for i in range(len(m_lang)):
        if m_lang[i] != args.lang or m_block[i] not in blocks or m_y[i] > args.train_max_year:
            continue
        for c in m_cids[i]:
            postings[int(c)].append(n_train)
        n_train += 1
    postings = {g: np.array(v, dtype=np.int64) for g, v in postings.items()}

    alias_pairs: set[tuple[int, int]] = set()
    if args.alias:
        term_to_gid = {t: g for g, t in terms.items()}
        for ta, tb in json.loads(Path(args.alias).read_text(encoding="utf-8")):
            if ta in term_to_gid and tb in term_to_gid:
                x, y = term_to_gid[ta], term_to_gid[tb]
                alias_pairs.add((min(x, y), max(x, y)))

    pool = build_candidates(args.lang, stats, edges, postings, terms,
                            alias_pairs, args.df_min, n_train)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    tbl = pa.table({
        "a": pa.array([r["a"] for r in pool], pa.int64()),
        "b": pa.array([r["b"] for r in pool], pa.int64()),
        "cn": pa.array([r["cn"] for r in pool], pa.int64()),
        "aa": pa.array([r["aa"] for r in pool], pa.float64()),
        "growth": pa.array([r["growth"] for r in pool], pa.float64()),
        "syn_penalty": pa.array([r["syn_penalty"] for r in pool], pa.int64()),
        "rank_aa": pa.array([r["rank_aa"] for r in pool], pa.float64()),
        "rank_growth": pa.array([r["rank_growth"] for r in pool], pa.float64()),
        "bridges": pa.array([r["bridges"] for r in pool], pa.list_(pa.int64())),
    })
    pq.write_table(tbl, out)
    report = {"stage": "candidates", "lang": args.lang, "pool": len(pool),
              "train_docs": n_train, "df_min": args.df_min}
    append_manifest(out.parent / "manifest.jsonl", report)
    print(json.dumps(report, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
