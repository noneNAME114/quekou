"""构图阶段：训练窗口内概念统计 + NPMI 邻居图。

输入：merge 的 merged.parquet / concepts.parquet。
输出（--out 目录，每语言一份）：
- stats_{lang}.parquet：gid、df_train、years（训练窗逐年）、counts（逐年篇数）、
  growth（PREREG 参数表：g(c)=log((df_近5年+1)/(df_前5年+1))，以训练截止年 Y 计，
  近 5 年=[Y-4,Y]，前 5 年=[Y-9,Y-5]）
- edges_{lang}.parquet：a、b、cooc、npmi —— 每概念按 NPMI 保留 top-50 邻居
  （PREREG 参数表），NPMI ≤0 的边不入图；无向边取并集（任一端保留即入图）。

口径：共现 = 同篇全量概念集合内同现（PREREG §4 全量口径），不用 top-20 截断。
本实现是小规模参考实现（稀疏对计数）；全量生产的位图回查路径见实现方案 §1
（TODO-PROD，见 pipeline/README.md）。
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

TOPK_NEIGHBORS = 50  # PREREG 参数表：邻居保留每概念 top-50（按 NPMI）


def build_lang(docs_concepts: list[list[int]], doc_years: list[int],
               train_max_year: int, n_concepts: int):
    """docs_concepts/doc_years 已按训练窗过滤。返回 (df, year_counts, edges)。"""
    years_sorted = sorted(set(doc_years))
    year_idx = {y: i for i, y in enumerate(years_sorted)}
    df = np.zeros(n_concepts, dtype=np.int64)
    year_counts = np.zeros((n_concepts, len(years_sorted)), dtype=np.int64)
    pair_counts: dict[int, int] = {}
    for concepts, y in zip(docs_concepts, doc_years):
        yi = year_idx[y]
        cs = sorted(set(concepts))
        for c in cs:
            df[c] += 1
            year_counts[c, yi] += 1
        # 稀疏对计数：pair key = a * n_concepts + b (a<b)
        for i in range(len(cs)):
            a = cs[i]
            base = a * n_concepts
            for j in range(i + 1, len(cs)):
                key = base + cs[j]
                pair_counts[key] = pair_counts.get(key, 0) + 1
    n_docs = len(docs_concepts)
    # NPMI 边：先算每对 npmi，再按概念保留 top-50
    per_concept: dict[int, list[tuple[float, int, int]]] = defaultdict(list)
    for key, cooc in pair_counts.items():
        a, b = divmod(key, n_concepts)
        if df[a] == 0 or df[b] == 0:
            continue
        p_ab = cooc / n_docs
        p_a = df[a] / n_docs
        p_b = df[b] / n_docs
        pmi = math.log(p_ab / (p_a * p_b))
        npmi = pmi / (-math.log(p_ab)) if p_ab < 1.0 else 0.0
        if npmi <= 0:
            continue  # PREREG：邻居边 NPMI ≤0 不入图
        per_concept[a].append((npmi, b, cooc))
        per_concept[b].append((npmi, a, cooc))
    edge_set: dict[tuple[int, int], tuple[float, int]] = {}
    for a, lst in per_concept.items():
        lst.sort(key=lambda x: (-x[0], x[1]))
        for npmi, b, cooc in lst[:TOPK_NEIGHBORS]:
            key = (a, b) if a < b else (b, a)
            edge_set[key] = (npmi, cooc)
    edges = [(a, b, v[1], v[0]) for (a, b), v in sorted(edge_set.items())]
    return df, years_sorted, year_counts, edges


def growth_of(year_counts_row: np.ndarray, years: list[int], cutoff: int) -> float:
    def span(lo: int, hi: int) -> int:
        return int(sum(int(year_counts_row[years.index(y)])
                       for y in years if lo <= y <= hi))
    recent = span(cutoff - 4, cutoff)
    prev = span(cutoff - 9, cutoff - 5)
    return math.log((recent + 1) / (prev + 1))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="构建训练窗概念统计与 NPMI 邻居图")
    ap.add_argument("--merged", required=True)
    ap.add_argument("--concepts", required=True)
    ap.add_argument("--train-max-year", type=int, required=True,
                    help="训练截止年（回测 A=2018，B/产品按轮次）")
    ap.add_argument("--blocks", default="P1",
                    help="计入训练的块，逗号分隔（A: P1；B: P1,P2）")
    ap.add_argument("--out", required=True)
    ap.add_argument("--allow-sealed", action="store_true")
    args = ap.parse_args(argv)

    merged = pq.read_table(guard_input_path(args.merged, allow_sealed=args.allow_sealed))
    concepts = pq.read_table(guard_input_path(args.concepts, allow_sealed=args.allow_sealed))
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    blocks = set(args.blocks.split(","))

    m = {name: merged.column(name).to_pylist()
         for name in ("lang", "block", "y", "concept_ids")}
    c_lang = concepts.column("lang").to_pylist()
    c_gid = concepts.column("gid").to_pylist()
    lang_gids: dict[str, list[int]] = {}
    for g, lg in zip(c_gid, c_lang):
        lang_gids.setdefault(lg, []).append(g)
    gid_to_local = {}
    for lg, gids in lang_gids.items():
        for i, g in enumerate(sorted(gids)):
            gid_to_local[g] = i

    report = {"stage": "graph", "train_max_year": args.train_max_year,
              "blocks": sorted(blocks), "langs": {}}
    for lang, gids in sorted(lang_gids.items()):
        gids_sorted = sorted(gids)
        sel = [(m["concept_ids"][i], m["y"][i]) for i in range(len(m["lang"]))
               if m["lang"][i] == lang and m["block"][i] in blocks
               and m["y"][i] <= args.train_max_year]
        docs_local = [[gid_to_local[c] for c in cs if c in gid_to_local]
                      for cs, _ in sel]
        years = [y for _, y in sel]
        df, years_sorted, year_counts, edges = build_lang(
            docs_local, years, args.train_max_year, len(gids_sorted))
        growth = [growth_of(year_counts[i], years_sorted, args.train_max_year)
                  for i in range(len(gids_sorted))]
        stats = pa.table({
            "gid": pa.array(gids_sorted, pa.int64()),
            "df_train": pa.array(df, pa.int64()),
            "years": pa.array([years_sorted] * len(gids_sorted),
                               pa.list_(pa.int32())),
            "counts": pa.array([row.tolist() for row in year_counts],
                               pa.list_(pa.int64())),
            "growth": pa.array(growth, pa.float64()),
        })
        pq.write_table(stats, out / f"stats_{lang}.parquet")
        edge_tbl = pa.table({
            "a": pa.array([gids_sorted[e[0]] for e in edges], pa.int64()),
            "b": pa.array([gids_sorted[e[1]] for e in edges], pa.int64()),
            "cooc": pa.array([e[2] for e in edges], pa.int64()),
            "npmi": pa.array([e[3] for e in edges], pa.float64()),
        })
        pq.write_table(edge_tbl, out / f"edges_{lang}.parquet")
        report["langs"][lang] = {"train_docs": len(sel), "edges": len(edges),
                                 "concepts_with_df": int((df > 0).sum())}
    (out / "graph_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    append_manifest(out / "manifest.jsonl", report)
    print(json.dumps(report, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
