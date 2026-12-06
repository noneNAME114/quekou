"""站点数据导出（site/README.md 接口；HTML 零改动，同名覆盖 mock）。

两种模式：
- --mode cards（单语言）：读回测结果 + 候选池 + 证据 → cards.json、awards.json。
  卡片取回测 Top-100（按我方分数）；awards.results 覆盖全部 Top-K。
  命中/未命中按回测标签口径（标题去重后计数 ≥ 阈值）；verify_year 为
  去重后标签窗内首次共现年份。
- --mode concepts：读两语言 stats/edges/候选池 → concepts/index.json 与
  concepts/shard-<key>.json（分片键规则见 site/README.md）；
  gap_partners.support_papers = 最佳桥接的两步路径论文数（edge1+edge2）。

口径：cards.json 顶层带固定口径条 CALIBRE（原文）；每卡另带 gap_statement
（PREREG §8 按图实际篇数措辞）。TODO(见 README)：§8 引文与 §9 展示子集的
最终落位待前端/终审确认，当前以附加字段形式并行输出，不改既有字段。
"""
from __future__ import annotations

import argparse
import json
from collections import defaultdict
from pathlib import Path

import numpy as np
import pyarrow.parquet as pq

from .backtest import label_counts
from .candidates import score_pool, select_topk
from .common import CALIBRE, GAP_STATEMENT, append_manifest, guard_input_path

LANG_NAME = {"en": "英文", "zh": "中文"}


def shard_key(name: str) -> str:
    if not name:
        return "u0"
    ch = name[0]
    if ch.isascii() and ch.isalpha():
        return ch.lower()
    return "u" + format(ord(ch), "x")


def load_pool(cand_path: str) -> list[dict]:
    ct = pq.read_table(cand_path)
    pool = []
    for a, b, cn, aa, gr, syn, raa, rgr, br in zip(
            ct.column("a").to_pylist(), ct.column("b").to_pylist(),
            ct.column("cn").to_pylist(), ct.column("aa").to_pylist(),
            ct.column("growth").to_pylist(), ct.column("syn_penalty").to_pylist(),
            ct.column("rank_aa").to_pylist(), ct.column("rank_growth").to_pylist(),
            ct.column("bridges").to_pylist()):
        pool.append({"a": int(a), "b": int(b), "cn": int(cn), "aa": float(aa),
                     "growth": float(gr), "syn_penalty": int(syn),
                     "rank_aa": float(raa), "rank_growth": float(rgr),
                     "bridges": [int(x) for x in (br or [])]})
    return pool


def first_cooccur_year(pool_rows: list[dict], merged, lang: str,
                       label_years: tuple[int, int]) -> dict[int, int | None]:
    """选中对在（去重后）标签窗内的首次共现年份。"""
    m_lang = merged.column("lang").to_pylist()
    m_y = merged.column("y").to_pylist()
    m_title = merged.column("title_norm").to_pylist()
    m_cids = merged.column("concept_ids").to_pylist()
    wanted = {(r["a"], r["b"]): i for i, r in enumerate(pool_rows)}
    seen: set[str] = set()
    first: dict[int, int] = {}
    lo, hi = label_years
    for i in range(len(m_lang)):
        if m_lang[i] != lang or not (lo <= m_y[i] <= hi):
            continue
        t = m_title[i]
        if t:
            if t in seen:
                continue
            seen.add(t)
        cs = sorted(set(int(c) for c in m_cids[i]))
        for x in range(len(cs)):
            for z in range(x + 1, len(cs)):
                idx = wanted.get((cs[x], cs[z]))
                if idx is not None and idx not in first:
                    first[idx] = int(m_y[i])
    return {i: first.get(i) for i in range(len(pool_rows))}


def mode_cards(args) -> int:
    for p in (args.merged, args.concepts, args.candidates, args.evidence,
              args.backtest, args.stats):
        guard_input_path(p, allow_sealed=args.allow_sealed)
    merged = pq.read_table(args.merged)
    concepts = pq.read_table(args.concepts)
    terms = {int(g): t for g, t in zip(concepts.column("gid").to_pylist(),
                                       concepts.column("term").to_pylist())}
    stats_t = pq.read_table(args.stats)
    yearly = {int(g): (ys, cs) for g, ys, cs in zip(
        stats_t.column("gid").to_pylist(), stats_t.column("years").to_pylist(),
        stats_t.column("counts").to_pylist())}
    bt = json.loads(Path(args.backtest).read_text(encoding="utf-8"))
    evidence = json.loads(Path(args.evidence).read_text(encoding="utf-8"))
    pool = load_pool(args.candidates)
    weights = tuple(bt["weights"])
    scores = score_pool(pool, *weights)
    order = sorted(range(len(pool)), key=lambda i: -scores[i])
    topk, _anti = select_topk(order, [r["a"] for r in pool],
                              [r["b"] for r in pool], args.k)
    lo, hi = bt["label_years"]
    counts, _ = label_counts(pool, merged, args.lang, (lo, hi))
    positives = counts >= bt["threshold"]
    topk_rows = [pool[i] for i in topk]
    first_year = first_cooccur_year(topk_rows, merged, args.lang, (lo, hi))

    # 本图实际篇数（该语言、≤2025、非 P0）——PREREG §8 声明数字
    m_lang = merged.column("lang").to_pylist()
    m_block = merged.column("block").to_pylist()
    m_y = merged.column("y").to_pylist()
    n_graph = sum(1 for i in range(len(m_lang))
                  if m_lang[i] == args.lang and m_block[i] != "P0" and m_y[i] <= 2025)

    display = topk[:args.display]
    hit_rank: dict[int, int] = {}
    rank = 0
    for pos, i in enumerate(display):
        if positives[i]:
            rank += 1
            hit_rank[pos] = rank
    cards = []
    for pos, i in enumerate(display):
        r = pool[i]
        ev = evidence.get(f"{r['a']}:{r['b']}", {})
        hit = bool(positives[i])
        trend_years, trend_a, trend_b = [], [], []
        if r["a"] in yearly and r["b"] in yearly:
            ys_a, cs_a = yearly[r["a"]]
            ys_b, cs_b = yearly[r["b"]]
            trend_years = ys_a[-10:]
            trend_a = cs_a[-10:]
            trend_b = cs_b[-10:]
        papers = []
        for pe in ev.get("bridge_papers_1", []):
            papers.append({"title": pe["title"], "year": pe["year"],
                           "lang": pe["lang"], "source": pe["source"],
                           "step": 1, "url": pe["url"], "quote": pe["quote"]})
        for pe in ev.get("bridge_papers_2", []):
            papers.append({"title": pe["title"], "year": pe["year"],
                           "lang": pe["lang"], "source": pe["source"],
                           "step": 2, "url": pe["url"], "quote": pe["quote"]})
        route = []
        if papers:
            route.append({"title": papers[0]["title"], "url": papers[0]["url"],
                          "step": 1, "year": papers[0]["year"]})
        step2 = [p for p in papers if p["step"] == 2]
        if step2:
            route.append({"title": step2[0]["title"], "url": step2[0]["url"],
                          "step": 2, "year": step2[0]["year"]})
        if hit and ev.get("verify_papers"):
            vp = ev["verify_papers"][0]
            route.append({"title": vp["title"], "url": vp["url"], "step": 3,
                          "year": first_year[pos]})
        cards.append({
            "id": f"card-{pos + 1:04d}",
            "state": "hit" if hit else "miss",
            "rank": hit_rank.get(pos),
            "verify_year": first_year[pos] if hit else None,
            "pair": {"a": {"name": terms[r["a"]], "lang": args.lang},
                     "b": {"name": terms[r["b"]], "lang": args.lang}},
            "chain": {"mid": ev.get("bridge_name"),
                      "edge1_papers": ev.get("edge1_papers", 0),
                      "edge2_papers": ev.get("edge2_papers", 0)},
            "papers": papers,
            "trend": {"years": trend_years, "a": trend_a, "b": trend_b},
            "route": route,
            "gap_statement": GAP_STATEMENT.format(
                n=f"{n_graph:,}", lang_name=LANG_NAME[args.lang],
                a=terms[r["a"]], b=terms[r["b"]]),
        })
    card_id_of = {i: cards[pos]["id"] for pos, i in enumerate(display)}

    methods = [{"name": "本方法 · 两步证据链", "kind": "method",
                "hits": int(positives[topk].sum()), "total": len(topk),
                "rate": bt["our_p_at_k"]}]
    name_map = {"R2": "基线 · 度数匹配随机", "R1": "基线 · 随机概念对",
                "R3": "基线 · df 乘积排序", "R4": "基线 · 增长率排序",
                "R5": "基线 · Adamic–Adar 单特征"}
    for key in ("R2", "R1", "R3", "R4", "R5"):
        b = bt["baselines"].get(key)
        if b:
            methods.append({"name": name_map[key], "kind": "baseline",
                            "hits": int(round(b["p_at_k"] * len(topk))),
                            "total": len(topk), "rate": b["p_at_k"]})
    results = []
    for pos, i in enumerate(topk):
        r = pool[i]
        results.append({"rank": pos + 1, "a": terms[r["a"]], "b": terms[r["b"]],
                        "state": "hit" if positives[i] else "miss",
                        "verify_year": first_year[pos] if positives[i] else None,
                        "card_id": card_id_of.get(i)})
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "cards.json").write_text(json.dumps(
        {"MOCK": False, "calibre": CALIBRE, "cards": cards},
        ensure_ascii=False, indent=1), encoding="utf-8")
    (out / "awards.json").write_text(json.dumps(
        {"MOCK": False,
         "totals": {"predicted": len(topk), "hits": int(positives[topk].sum())},
         "methods": methods, "results": results},
        ensure_ascii=False, indent=1), encoding="utf-8")
    report = {"stage": "cards", "lang": args.lang, "cards": len(cards),
              "results": len(results)}
    append_manifest(out / "manifest.jsonl", report)
    print(json.dumps(report, ensure_ascii=False))
    return 0


def mode_concepts(args) -> int:
    concepts = pq.read_table(guard_input_path(args.concepts,
                                              allow_sealed=args.allow_sealed))
    terms = {int(g): t for g, t in zip(concepts.column("gid").to_pylist(),
                                       concepts.column("term").to_pylist())}
    lang_of = {int(g): lg for g, lg in zip(concepts.column("gid").to_pylist(),
                                           concepts.column("lang").to_pylist())}
    merged = pq.read_table(guard_input_path(args.merged,
                                            allow_sealed=args.allow_sealed))
    m_cids = merged.column("concept_ids").to_pylist()
    m_block = merged.column("block").to_pylist()
    m_y = merged.column("y").to_pylist()
    postings: dict[int, set[int]] = defaultdict(set)
    for i, cs in enumerate(m_cids):
        if m_block[i] == "P0" or m_y[i] > 2025:
            continue
        for c in cs:
            postings[int(c)].add(i)

    stats_by_lang = {}
    for lang in ("en", "zh"):
        st = pq.read_table(guard_input_path(
            getattr(args, f"stats_{lang}"), allow_sealed=args.allow_sealed))
        stats_by_lang[lang] = {int(g): (ys, cs) for g, ys, cs in zip(
            st.column("gid").to_pylist(), st.column("years").to_pylist(),
            st.column("counts").to_pylist())}
        et = pq.read_table(guard_input_path(
            getattr(args, f"edges_{lang}"), allow_sealed=args.allow_sealed))
        stats_by_lang[lang + "_edges"] = [
            (int(a), int(b), int(c)) for a, b, c in zip(
                et.column("a").to_pylist(), et.column("b").to_pylist(),
                et.column("cooc").to_pylist())]

    card_id_of_pair = {}
    if args.cards:
        cj = json.loads(Path(args.cards).read_text(encoding="utf-8"))
        name_to_gid = {t: g for g, t in terms.items()}
        for card in cj["cards"]:
            ga = name_to_gid.get(card["pair"]["a"]["name"])
            gb = name_to_gid.get(card["pair"]["b"]["name"])
            if ga is not None and gb is not None:
                card_id_of_pair[(min(ga, gb), max(ga, gb))] = card["id"]

    gap_partners: dict[int, list[dict]] = defaultdict(list)
    for lang in ("en", "zh"):
        pool = load_pool(getattr(args, f"candidates_{lang}"))
        for r in pool:
            support = 0
            for c in r["bridges"]:
                support = max(support,
                              len(postings[r["a"]] & postings[c])
                              + len(postings[r["b"]] & postings[c]))
            for me, other in ((r["a"], r["b"]), (r["b"], r["a"])):
                gap_partners[me].append({
                    "name": terms[other], "support_papers": support,
                    "card_id": card_id_of_pair.get((min(me, other), max(me, other)))})

    neighbors: dict[int, list[dict]] = defaultdict(list)
    for lang in ("en", "zh"):
        for a, b, cooc in stats_by_lang[lang + "_edges"]:
            neighbors[a].append({"name": terms[b], "cooccur": cooc})
            neighbors[b].append({"name": terms[a], "cooccur": cooc})

    all_gids = sorted(terms.keys(), key=lambda g: (lang_of[g], g))
    index = {"MOCK": False, "concepts": []}
    shards: dict[str, list[dict]] = defaultdict(list)
    for n, g in enumerate(all_gids, start=1):
        cid = f"c-{n:04d}"
        lang = lang_of[g]
        key = shard_key(terms[g])
        index["concepts"].append({"id": cid, "name": terms[g], "lang": lang,
                                  "shard": key})
        ys, cs = stats_by_lang[lang].get(g, ([], []))
        nbrs = sorted(neighbors.get(g, []), key=lambda x: -x["cooccur"])[:8]
        gps = sorted(gap_partners.get(g, []),
                     key=lambda x: -x["support_papers"])[:8]
        shards[key].append({"id": cid, "name": terms[g], "lang": lang,
                            "years": ys, "counts": cs,
                            "neighbors": nbrs, "gap_partners": gps})
    out = Path(args.out)
    (out / "concepts").mkdir(parents=True, exist_ok=True)
    (out / "concepts" / "index.json").write_text(
        json.dumps(index, ensure_ascii=False, indent=1), encoding="utf-8")
    for key, lst in shards.items():
        (out / "concepts" / f"shard-{key}.json").write_text(json.dumps(
            {"MOCK": False, "concepts": lst}, ensure_ascii=False, indent=1),
            encoding="utf-8")
    report = {"stage": "concepts", "concepts": len(all_gids),
              "shard_files": len(shards)}
    append_manifest(out / "manifest.jsonl", report)
    print(json.dumps(report, ensure_ascii=False))
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="站点数据导出")
    ap.add_argument("--mode", required=True, choices=["cards", "concepts"])
    ap.add_argument("--merged", required=True)
    ap.add_argument("--concepts", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--allow-sealed", action="store_true")
    ap.add_argument("--lang", choices=["en", "zh"])
    ap.add_argument("--candidates", help="cards 模式：本语言候选 parquet")
    ap.add_argument("--candidates-en")
    ap.add_argument("--candidates-zh")
    ap.add_argument("--stats", help="cards 模式：本语言 stats parquet")
    ap.add_argument("--stats-en")
    ap.add_argument("--stats-zh")
    ap.add_argument("--edges-en")
    ap.add_argument("--edges-zh")
    ap.add_argument("--evidence")
    ap.add_argument("--backtest")
    ap.add_argument("--cards", help="concepts 模式：已生成的 cards.json（回链 card_id）")
    ap.add_argument("--k", type=int, default=2000)
    ap.add_argument("--display", type=int, default=100,
                    help="cards.json 收录的展示卡数（回测 Top-N）")
    args = ap.parse_args(argv)
    if args.mode == "cards":
        if not all([args.lang, args.candidates, args.stats, args.evidence,
                    args.backtest]):
            raise SystemExit("cards 模式须传 --lang/--candidates/--stats/--evidence/--backtest")
        return mode_cards(args)
    if not all([args.candidates_en, args.candidates_zh, args.stats_en,
                args.stats_zh, args.edges_en, args.edges_zh]):
        raise SystemExit("concepts 模式须传两语言的 candidates/stats/edges")
    return mode_concepts(args)


if __name__ == "__main__":
    raise SystemExit(main())
