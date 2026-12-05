#!/usr/bin/env python3
"""
《缺口》已知 lift 功效模拟（赛前方法学验算，合成数据，零语料接触）。

用途：在冻结 PREREG 前，检验强通过门槛（CI 下界）是否可达。
方法：按 quekou_impl_spec.md §2.2 的 stats_core（pigeonhole bootstrap +
known-lift 标签改写），但候选池为合成池——真实池要等窗口内计数才有，
故对 (p_base, n_concepts, pool_size) 取参数网格，结论对参数不敏感才作数。
窗口内将以真实池复跑（T3）确认。

种子：MASTER_SEED = 20261205（与 PREREG 参数表一致）。
输出：power_sim_results.json + power_sim_results.md（同目录）。
"""
import json
import time
from pathlib import Path

import numpy as np

MASTER_SEED = 20261205
OUT = Path(__file__).resolve().parent


def rng_for(tag: str) -> np.random.Generator:
    import hashlib
    h = int.from_bytes(hashlib.blake2b(tag.encode(), digest_size=4).digest(), "little")
    return np.random.Generator(np.random.PCG64(np.random.SeedSequence([MASTER_SEED, h])))


# --- 统计核心（照 spec §2.2，签名不变） -------------------------------------

def lift_ci(a_ids, b_ids, y, ours_idx, base_idx, n_concepts, rng, n_boot=1000, inner=100):
    def wp(idx, w):
        ww = w[a_ids[idx]] * w[b_ids[idx]]
        return (ww * y[idx]).sum(-1) / np.maximum(ww.sum(-1), 1e-12)

    ones = np.ones(n_concepts)
    point = wp(ours_idx, ones) / max(wp(base_idx, ones).mean(), 1e-12)
    sub = base_idx[:inner]
    boots = np.empty(n_boot)
    for i in range(n_boot):
        w = rng.poisson(1.0, n_concepts).astype(np.float64)
        pb = wp(sub, w).mean()
        boots[i] = wp(ours_idx, w) / pb if pb > 0 else np.nan
    lo, hi = np.nanpercentile(boots, [2.5, 97.5])
    return float(point), float(lo), float(hi)


def known_lift_power(a_ids, b_ids, y, ours_idx, base_idx, n_concepts,
                     Ls=(1.0, 2.0, 3.0), n_sim=200, hetero_k=None):
    K = len(ours_idx)
    p_base = float(y[base_idx].mean())
    rows = []
    for L in Ls:
        cover = rej1 = lo_ge15 = lo_ge20 = lo_ge30 = 0
        for s in range(n_sim):
            rng = rng_for(f"sim/known_lift/L{L}/k{hetero_k}/s{s}")
            p = np.full(K, min(1.0, L * p_base))
            if hetero_k:
                u = rng.gamma(hetero_k, 1.0 / hetero_k, n_concepts)
                p = np.minimum(1.0, p * u[a_ids[ours_idx]] * u[b_ids[ours_idx]])
            ys = y.copy()
            ys[ours_idx] = rng.random(K) < p
            _, lo, hi = lift_ci(a_ids, b_ids, ys, ours_idx, base_idx, n_concepts, rng,
                                n_boot=200, inner=50)
            cover += (lo <= L <= hi)
            rej1 += (lo > 1.0)
            lo_ge15 += (lo >= 1.5)
            lo_ge20 += (lo >= 2.0)
            lo_ge30 += (lo >= 3.0)
        rows.append(dict(L=L, hetero_k=hetero_k, coverage=cover / n_sim,
                         p_lo_gt_1=rej1 / n_sim, p_lo_ge_1_5=lo_ge15 / n_sim,
                         p_lo_ge_2_0=lo_ge20 / n_sim, p_lo_ge_3_0=lo_ge30 / n_sim))
    return rows


# --- 合成候选池 ---------------------------------------------------------------

def synth_pool(n_concepts: int, pool_size: int, p_base: float, K: int = 2000,
               n_base_draws: int = 1000, tag: str = "pool"):
    """概念热度 Zipf；端点按热度抽样（产生真实的概念共享集中度）；
    y 为基线正例（率 p_base）；ours 为按防刷贪心（单概念 ≤5）选出的 Top-K 形状样本；
    base 为池内随机抽 K（R2 的度匹配在此近似为同池同分布）。"""
    rng = rng_for(tag)
    ranks = np.arange(1, n_concepts + 1, dtype=np.float64)
    pop = 1.0 / (ranks + 10.0)
    pop = pop / pop.sum()
    rng.shuffle(pop)
    a = rng.choice(n_concepts, size=pool_size, p=pop)
    b = rng.choice(n_concepts, size=pool_size, p=pop)
    same = a == b
    while same.any():
        b[same] = rng.choice(n_concepts, size=int(same.sum()), p=pop)
        same = a == b
    y = rng.random(pool_size) < p_base

    # ours：按 (pop_a * pop_b) 降序贪心 + 单概念 ≤5（模拟打分偏好热门端点与防刷截断）
    score = pop[a] * pop[b]
    order = np.argsort(-score)
    cnt = np.zeros(n_concepts, dtype=np.int32)
    ours = []
    for idx in order:
        if cnt[a[idx]] >= 5 or cnt[b[idx]] >= 5:
            continue
        ours.append(idx)
        cnt[a[idx]] += 1
        cnt[b[idx]] += 1
        if len(ours) >= K:
            break
    ours_idx = np.array(ours, dtype=np.int64)

    # base 从池内 ours 之外抽样（排除标签改写对基线的污染；真实池更大，此处从严）
    rest = np.setdiff1d(np.arange(pool_size), ours_idx)
    base_idx = np.stack([rng.choice(rest, size=K, replace=False)
                         for _ in range(n_base_draws)])
    return a.astype(np.int64), b.astype(np.int64), y, ours_idx, base_idx


def write_outputs(all_rows):
    (OUT / "power_sim_results.json").write_text(
        json.dumps(all_rows, ensure_ascii=False, indent=1), encoding="utf-8")
    lines = ["# 功效模拟结果（合成池，赛前验算）",
             "",
             "| p_base | 概念数 | 池规模 | 异质 | L | 覆盖率 | P(下界>1) | P(下界≥1.5) | P(下界≥2.0) | P(下界≥3.0) |",
             "|---|---|---|---|---|---|---|---|---|---|"]
    for r in all_rows:
        lines.append(
            f"| {r['p_base']} | {r['n_concepts']} | {r['pool_size']} | "
            f"{r['hetero_k']} | {r['L']} | {r['coverage']:.2f} | {r['p_lo_gt_1']:.2f} | "
            f"{r['p_lo_ge_1_5']:.2f} | {r['p_lo_ge_2_0']:.2f} | {r['p_lo_ge_3_0']:.2f} |")
    lines += ["",
              "判读（PREREG v3.2）：强通过已固定为「点估计 ≥3.0 且 CI 下界 ≥2.0」并标注冲刺档；"
              "本模拟只报告操作特性（各 L 下的覆盖率与下界达标概率），不触发任何规则恢复。"
              "P(下界≥1.5) 对应降级门语境，一并报告。"]
    (OUT / "power_sim_results.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main():
    grid = []
    for p_base in (0.005, 0.02):
        for n_concepts in (60_000, 200_000):
            for pool_size in (300_000, 1_000_000):
                grid.append(dict(p_base=p_base, n_concepts=n_concepts, pool_size=pool_size))

    # 断点续跑：已有结果的 (cell, hetero) 组合直接跳过；每完成一个组合立即落盘。
    all_rows = []
    done_keys = set()
    existing = OUT / "power_sim_results.json"
    if existing.exists():
        try:
            all_rows = json.loads(existing.read_text(encoding="utf-8"))
            done_keys = {(r["p_base"], r["n_concepts"], r["pool_size"], r["hetero_k"])
                         for r in all_rows}
        except Exception:
            all_rows, done_keys = [], set()

    t0 = time.time()
    for cell in grid:
        tag = f"p{cell['p_base']}_c{cell['n_concepts']}_n{cell['pool_size']}"
        pool = None
        for hetero in (None, 1.0):
            key = (cell["p_base"], cell["n_concepts"], cell["pool_size"], hetero)
            if key in done_keys:
                print(f"[skip] {tag} hetero={hetero} already done", flush=True)
                continue
            if pool is None:
                pool = synth_pool(tag=tag, **cell)
            a, b, y, ours, base = pool
            rows = known_lift_power(a, b, y, ours, base, cell["n_concepts"],
                                    n_sim=100, hetero_k=hetero)
            for r in rows:
                all_rows.append({**cell, **r})
            write_outputs(all_rows)
            print(f"[{time.time()-t0:6.0f}s] done {tag} hetero={hetero}", flush=True)
    print(f"ALL DONE in {time.time()-t0:.0f}s -> {OUT}")


if __name__ == "__main__":
    main()
