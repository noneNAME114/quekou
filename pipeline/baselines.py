"""基线（PREREG §4，同一资格池内抽样/排序，重复取均值）。

- R1 纯随机：资格池内均匀抽样（字面口径，不施加防刷贪心）；
- R2 度匹配随机（主基线）：按 log-df 分 10 桶，抽样分布与我方 Top-K 的
  （桶,桶）联合分布一致，并施加与我方相同的两段贪心防刷约束；
- R3 朴素强基线：仅按 df 乘积排序 + 同一防刷贪心；
- R4 增长率基线：仅按两端增长率均值排序 + 同一防刷贪心；
- R5 链接预测基线：仅按 Adamic–Adar 单特征排序 + 同一防刷贪心；
- CN 对照：仅按共同邻居数排序 + 同一防刷贪心（只报告）；
- R6 嵌入基线：只报告、不进判定 —— 见 r6_stub（TODO）。
"""
from __future__ import annotations

import math
from collections import Counter

import numpy as np

from .candidates import select_topk
from .common import rng_for


def _greedy_by_order(pool: list[dict], order: list[int], k: int) -> list[int]:
    chosen, _ = select_topk(order,
                            [r["a"] for r in pool], [r["b"] for r in pool], k)
    return chosen


def r1_samples(pool: list[dict], k: int, n_samples: int, seed_name: str) -> list[list[int]]:
    rng = rng_for(seed_name)
    n = len(pool)
    return [rng.choice(n, size=min(k, n), replace=False).tolist()
            for _ in range(n_samples)]


def _buckets(pool: list[dict], df: dict[int, int]) -> dict[int, int]:
    logs = {g: math.log10(max(d, 1)) for g, d in df.items()
            if any(g in (r["a"], r["b"]) for r in pool)}
    if not logs:
        return {}
    lo, hi = min(logs.values()), max(logs.values())
    span = (hi - lo) or 1.0
    return {g: min(9, int((v - lo) / span * 10)) for g, v in logs.items()}


def r2_samples(pool: list[dict], df: dict[int, int], our_topk: list[int],
               k: int, n_samples: int, seed_name: str) -> list[list[int]]:
    rng = rng_for(seed_name)
    bucket = _buckets(pool, df)
    pair_bucket = [(min(bucket[r["a"]], bucket[r["b"]]),
                    max(bucket[r["a"]], bucket[r["b"]])) for r in pool]
    target = Counter(pair_bucket[i] for i in our_topk)
    weights = np.array([target.get(pb, 0) for pb in pair_bucket], dtype=float)
    if weights.sum() == 0:
        weights = np.ones(len(pool))
    weights /= weights.sum()
    out = []
    for _ in range(n_samples):
        draws = rng.choice(len(pool), size=4 * k, replace=True, p=weights).tolist()
        out.append(_greedy_by_order(pool, draws, k))
    return out


def r3_selection(pool: list[dict], df: dict[int, int], k: int) -> list[int]:
    order = sorted(range(len(pool)),
                   key=lambda i: -(df[pool[i]["a"]] * df[pool[i]["b"]]))
    return _greedy_by_order(pool, order, k)


def r4_selection(pool: list[dict], k: int) -> list[int]:
    order = sorted(range(len(pool)), key=lambda i: -pool[i]["growth"])
    return _greedy_by_order(pool, order, k)


def r5_selection(pool: list[dict], k: int) -> list[int]:
    order = sorted(range(len(pool)), key=lambda i: -pool[i]["aa"])
    return _greedy_by_order(pool, order, k)


def cn_selection(pool: list[dict], k: int) -> list[int]:
    order = sorted(range(len(pool)), key=lambda i: -pool[i]["cn"])
    return _greedy_by_order(pool, order, k)


def r6_stub(*_args, **_kwargs):
    """TODO(R6)：PPMI 共现矩阵 + 截断 SVD 300 维 + 余弦排序（只报告，不进判定）。

    PREREG §4 登记其口径；§3 降级阶梯第③档允许缩小其算力。回测 A/B 的判定
    不依赖 R6，未实现不阻塞主链；实现后在本函数补齐并走同一防刷约束。
    """
    raise NotImplementedError("R6 嵌入基线未实现（只报告项，见 PREREG §4 与降级阶梯③）")
