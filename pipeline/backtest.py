"""回测 harness（PREREG §4 冻结设计；纯计数/图实现，无大模型）。

流程（单语言、单轮次）：
1. 标签窗文档按归一化标题在整个窗口内去重（同名只计一次）后，
   对候选池逐对数标签共现篇数；
2. 正例阈值：--round A 时由本图全量计数定死（p0_3<0.3% → ≥2 篇，否则 ≥3 篇；
   只数不评——本步只输出计数与 p0，定阈值后才算 lift）；--round B 必须显式
   传 --threshold（用 A 定死的值），B 不重定；
3. 我方打分（权重来自 --weights；--round A 可 --tune 在 64 组预注册网格上调，
   目标 P@2000，同分取权重总和更小者）+ 两段贪心防刷选 Top-K；
4. 基线 R1/R2/R3/R4/R5 + CN 对照（同资格池；点估计用 1000 次抽样均值，
   R3/R4/R5/CN 为确定性排序）；
5. lift 与 95% CI：pigeonhole bootstrap（Owen 2007）配对重采样——每概念
   w_c ~ Poisson(1)，对权重 w_a·w_b，我方与基线共用同一组权重；Top-K 固定
   不重选；bootstrap 内随机基线用其前 100 次抽样。P@K 分母口径（加权）为
   Top-K 内 Σ(w_a·w_b)，点估计 w≡1 时即 K。

封存守护：任一输入路径命中封存特征即拒绝（common.guard_input_path）。
"""
from __future__ import annotations

import argparse
import itertools
import json
from pathlib import Path

import numpy as np
import pyarrow.parquet as pq

from . import baselines
from .candidates import score_pool, select_topk
from .common import append_manifest, guard_input_path, rng_for

WEIGHT_GRID_AA = (0.5, 1.0, 1.5, 2.0)
WEIGHT_GRID_G = (0.0, 0.5, 1.0, 1.5)
WEIGHT_GRID_P = (0.0, 0.5, 1.0, 2.0)
BOOTSTRAP_INNER_BASELINE_SAMPLES = 100  # PREREG：bootstrap 内基线用前 100 次抽样


def label_counts(pool: list[dict], merged, lang: str,
                 label_years: tuple[int, int]) -> tuple[np.ndarray, dict]:
    """标签窗（去重后）逐对共现计数。返回 (counts, 去重统计)。"""
    m_lang = merged.column("lang").to_pylist()
    m_y = merged.column("y").to_pylist()
    m_title = merged.column("title_norm").to_pylist()
    m_cids = merged.column("concept_ids").to_pylist()
    pair_index = {(r["a"], r["b"]): i for i, r in enumerate(pool)}
    counts = np.zeros(len(pool), dtype=np.int64)
    seen_titles: set[str] = set()
    n_label_docs = n_dedup_dropped = 0
    lo, hi = label_years
    for i in range(len(m_lang)):
        if m_lang[i] != lang or not (lo <= m_y[i] <= hi):
            continue
        title = m_title[i]
        if title:
            if title in seen_titles:
                n_dedup_dropped += 1
                continue
            seen_titles.add(title)
        n_label_docs += 1
        cs = sorted(set(int(c) for c in m_cids[i]))
        for x in range(len(cs)):
            for z in range(x + 1, len(cs)):
                idx = pair_index.get((cs[x], cs[z]))
                if idx is not None:
                    counts[idx] += 1
    return counts, {"label_docs_after_dedup": n_label_docs,
                    "dedup_dropped": n_dedup_dropped}


def p_at_k(selection: list[int], positives: np.ndarray) -> float:
    if not selection:
        return 0.0
    return float(positives[selection].sum() / len(selection))


def weighted_p_at_k(selection: list[int], positives: np.ndarray,
                    pool: list[dict], w: np.ndarray) -> float:
    if not selection:
        return float("nan")
    num = den = 0.0
    for i in selection:
        pw = w[pool[i]["a"]] * w[pool[i]["b"]]
        den += pw
        if positives[i]:
            num += pw
    return num / den if den > 0 else float("nan")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="回测 harness（单语言单轮次）")
    ap.add_argument("--merged", required=True)
    ap.add_argument("--concepts", required=True)
    ap.add_argument("--stats", required=True)
    ap.add_argument("--candidates", required=True)
    ap.add_argument("--lang", required=True, choices=["en", "zh"])
    ap.add_argument("--round", required=True, choices=["A", "B"])
    ap.add_argument("--label-years", required=True, help="如 2019-2022")
    ap.add_argument("--threshold", type=int, default=None,
                    help="正例阈值（B 必填；A 由 p0 规则定死）")
    ap.add_argument("--weights", default=None, help="wAA,wG,wP（如 1.5,0.5,1）")
    ap.add_argument("--tune", action="store_true", help="仅 A：在预注册网格上调权重")
    ap.add_argument("--k", type=int, default=2000)
    ap.add_argument("--baseline-samples", type=int, default=1000)
    ap.add_argument("--bootstrap", type=int, default=1000)
    ap.add_argument("--out", required=True)
    ap.add_argument("--allow-sealed", action="store_true")
    args = ap.parse_args(argv)

    for p in (args.merged, args.concepts, args.stats, args.candidates):
        guard_input_path(p, allow_sealed=args.allow_sealed)
    if args.tune and args.round != "A":
        raise SystemExit("调参只允许在回测 A（PREREG §4/§14）")
    if args.round == "B" and args.threshold is None:
        raise SystemExit("回测 B 必须显式传 --threshold（用 A 定死的值，B 不重定）")

    merged = pq.read_table(args.merged)
    stats_t = pq.read_table(args.stats)
    cand_t = pq.read_table(args.candidates)
    df = {int(g): int(d) for g, d in zip(stats_t.column("gid").to_pylist(),
                                         stats_t.column("df_train").to_pylist())}
    pool = []
    for a, b, cn, aa, gr, syn, raa, rgr in zip(
            cand_t.column("a").to_pylist(), cand_t.column("b").to_pylist(),
            cand_t.column("cn").to_pylist(), cand_t.column("aa").to_pylist(),
            cand_t.column("growth").to_pylist(),
            cand_t.column("syn_penalty").to_pylist(),
            cand_t.column("rank_aa").to_pylist(),
            cand_t.column("rank_growth").to_pylist()):
        pool.append({"a": int(a), "b": int(b), "cn": int(cn), "aa": float(aa),
                     "growth": float(gr), "syn_penalty": int(syn),
                     "rank_aa": float(raa), "rank_growth": float(rgr)})
    if not pool:
        raise SystemExit("候选池为空，停")

    lo, hi = (int(x) for x in args.label_years.split("-"))
    counts, dedup = label_counts(pool, merged, args.lang, (lo, hi))
    p0 = {f"p0_{k}": float((counts >= k).mean()) for k in (2, 3)}
    threshold = args.threshold
    if args.round == "A":
        threshold = 2 if p0["p0_3"] < 0.003 else 3
    positives = (counts >= threshold).astype(np.int64)

    pair_a = [r["a"] for r in pool]
    pair_b = [r["b"] for r in pool]

    def select_with(weights):
        scores = score_pool(pool, *weights)
        order = sorted(range(len(pool)), key=lambda i: -scores[i])
        chosen, anti = select_topk(order, pair_a, pair_b, args.k)
        return chosen, anti

    tune_log = None
    if args.tune:
        best = None
        tune_log = []
        for w in itertools.product(WEIGHT_GRID_AA, WEIGHT_GRID_G, WEIGHT_GRID_P):
            chosen, _ = select_with(w)
            pk = p_at_k(chosen, positives)
            tune_log.append({"weights": list(w), "p_at_k": pk})
            key = (pk, -sum(w))
            if best is None or key > best[0]:
                best = (key, w, chosen)
        weights = best[1]
        our_topk, anti = select_with(weights)
    else:
        if args.weights is None:
            raise SystemExit("须传 --weights 或 --tune（A）")
        weights = tuple(float(x) for x in args.weights.split(","))
        our_topk, anti = select_with(weights)
    our_pk = p_at_k(our_topk, positives)

    # ---- 基线 ----
    seed_base = f"baseline/{args.lang}/{args.round}"
    r1 = baselines.r1_samples(pool, args.k, args.baseline_samples, f"{seed_base}/R1")
    # 先有我方 Top-K 才能定 R2 的匹配分布
    r2 = baselines.r2_samples(pool, df, our_topk, args.k,
                              args.baseline_samples, f"{seed_base}/R2")
    det = {"R3": baselines.r3_selection(pool, df, args.k),
           "R4": baselines.r4_selection(pool, args.k),
           "R5": baselines.r5_selection(pool, args.k),
           "CN": baselines.cn_selection(pool, args.k)}
    base_pk = {"R1": float(np.mean([p_at_k(s, positives) for s in r1])),
               "R2": float(np.mean([p_at_k(s, positives) for s in r2]))}
    for name, sel in det.items():
        base_pk[name] = p_at_k(sel, positives)

    # ---- pigeonhole bootstrap（配对） ----
    max_gid = max(max(pair_a), max(pair_b))
    rng = rng_for(f"bootstrap/{args.lang}/{args.round}")
    stoch = {"R1": r1[:BOOTSTRAP_INNER_BASELINE_SAMPLES],
             "R2": r2[:BOOTSTRAP_INNER_BASELINE_SAMPLES]}
    lifts: dict[str, list[float]] = {name: [] for name in base_pk}
    for _ in range(args.bootstrap):
        w = rng.poisson(1.0, size=max_gid + 1).astype(float)
        our_w = weighted_p_at_k(our_topk, positives, pool, w)
        if not np.isfinite(our_w):
            continue
        for name in base_pk:
            if name in stoch:
                vals = [weighted_p_at_k(s, positives, pool, w) for s in stoch[name]]
                vals = [v for v in vals if np.isfinite(v)]
                bw = float(np.mean(vals)) if vals else float("nan")
            else:
                bw = weighted_p_at_k(det[name], positives, pool, w)
            if np.isfinite(bw) and bw > 0:
                lifts[name].append(our_w / bw)
    base_report = {}
    for name, pk in base_pk.items():
        arr = np.array(lifts[name]) if lifts[name] else np.array([np.nan])
        base_report[name] = {
            "p_at_k": pk,
            "lift": (our_pk / pk) if pk > 0 else None,
            "lift_ci95": [float(np.nanpercentile(arr, 2.5)),
                          float(np.nanpercentile(arr, 97.5))],
            "bootstrap_valid": int(np.isfinite(arr).sum()),
        }

    result = {"stage": "backtest", "lang": args.lang, "round": args.round,
              "label_years": [lo, hi], "pool": len(pool), **dedup,
              "p0": p0, "threshold": threshold,
              "positives_in_pool": int(positives.sum()),
              "weights": list(weights), "tune": tune_log,
              "our_p_at_k": our_pk, "anti_gaming": anti,
              "baselines": base_report,
              "seed_names": [f"{seed_base}/R1", f"{seed_base}/R2",
                             f"bootstrap/{args.lang}/{args.round}"]}
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    append_manifest(out.parent / "manifest.jsonl",
                    {k: result[k] for k in ("stage", "lang", "round", "threshold",
                                            "our_p_at_k")})
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
