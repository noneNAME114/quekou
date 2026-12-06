"""证据链阶段（PREREG §8）：为候选对抽取可程序校验的原文证据。

每条引文必须通过校验 a[start:end] == 引文（a 为摘要原文），100% 通过才进卡。
取证范围：A 侧证据（只含 A 的论文）≥3 篇、B 侧 ≥3 篇、桥接证据
（A–C、B–C 论文各若干，C 为共同邻居桥接概念），外加命中验证论文
（标签窗内同时含 A、B 的论文，供命中卡 route step 3）。

输入源 jsonl 按 (shard, doc_local=行号) 流式挑取所需记录，不整表载入。
输出 evidence.json：{pair_key: {...}}，pair_key = "a_gid:b_gid"。
"""
from __future__ import annotations

import argparse
import json
import re
from collections import defaultdict
from pathlib import Path

import pyarrow.parquet as pq

from .common import append_manifest, guard_input_path

SENT_END = re.compile(r"[。！？.!?\n]")


def sentence_spans(text: str) -> list[tuple[int, int]]:
    spans = []
    start = 0
    for m in SENT_END.finditer(text):
        end = m.end()
        spans.append((start, end))
        start = end
    if start < len(text):
        spans.append((start, len(text)))
    return spans


def find_quote(abstract: str, term: str, lang: str) -> dict | None:
    """在摘要中找首个含 term 的句子，返回 {quote, start, end} 并自校验。"""
    if not abstract or not term:
        return None
    hay = abstract.lower() if lang == "en" else abstract
    needle = term.lower() if lang == "en" else term
    for s, e in sentence_spans(abstract):
        seg = abstract[s:e]
        seg_hay = seg.lower() if lang == "en" else seg
        if needle in seg_hay:
            stripped = seg.strip()
            if not stripped:
                continue
            start = abstract.index(stripped, s)
            end = start + len(stripped)
            assert abstract[start:end] == stripped, "引文校验失败（内部错误）"
            return {"quote": stripped, "start": start, "end": end}
    return None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="证据链抽取")
    ap.add_argument("--merged", required=True)
    ap.add_argument("--concepts", required=True)
    ap.add_argument("--candidates", action="append", required=True,
                    help="候选 parquet（含 bridges 列）；可重复（多语言/多文件）")
    ap.add_argument("--source", action="append", required=True,
                    help="分片号=源jsonl路径，可重复")
    ap.add_argument("--pairs", required=True,
                    help='待取证概念对 json：[{"a": gid, "b": gid}, ...]')
    ap.add_argument("--max-year", type=int, default=2025)
    ap.add_argument("--out", required=True)
    ap.add_argument("--allow-sealed", action="store_true")
    args = ap.parse_args(argv)

    guard_input_path(args.merged, allow_sealed=args.allow_sealed)
    guard_input_path(args.concepts, allow_sealed=args.allow_sealed)
    sources = {}
    for item in args.source:
        k, v = item.split("=", 1)
        sources[int(k)] = guard_input_path(v, allow_sealed=args.allow_sealed)

    merged = pq.read_table(args.merged)
    concepts = pq.read_table(args.concepts)
    terms = {int(g): t for g, t in zip(concepts.column("gid").to_pylist(),
                                       concepts.column("term").to_pylist())}
    lang_of = {int(g): lg for g, lg in zip(concepts.column("gid").to_pylist(),
                                            concepts.column("lang").to_pylist())}
    bridges_of: dict[tuple[int, int], list[int]] = {}
    for cand_path in args.candidates:
        ct = pq.read_table(guard_input_path(cand_path, allow_sealed=args.allow_sealed))
        for a, b, br in zip(ct.column("a").to_pylist(), ct.column("b").to_pylist(),
                            ct.column("bridges").to_pylist()):
            bridges_of[(int(a), int(b))] = [int(x) for x in (br or [])]

    pairs = [(int(p["a"]), int(p["b"]))
             for p in json.loads(Path(args.pairs).read_text(encoding="utf-8"))]

    # 文档侧索引：(shard, doc_local) -> merged 行；概念 -> 文档行集合
    m_shard = merged.column("shard").to_pylist()
    m_local = merged.column("doc_local").to_pylist()
    m_y = merged.column("y").to_pylist()
    m_block = merged.column("block").to_pylist()
    m_cids = merged.column("concept_ids").to_pylist()
    doc_key = {(int(m_shard[i]), int(m_local[i])): i for i in range(len(m_shard))}
    postings: dict[int, list[int]] = defaultdict(list)
    for i, cs in enumerate(m_cids):
        if m_block[i] == "P0" or m_y[i] > args.max_year:
            continue
        for c in cs:
            postings[int(c)].append(i)

    def doc_order(i: int):
        return (m_y[i], m_shard[i], m_local[i])

    needed: set[tuple[int, int]] = set()

    def pick_docs(concept_sets: list[set[int]], limit: int) -> list[int]:
        """取同时含 concept_sets 中每个集合至少一个概念的文档（确定性排序）。"""
        cand = None
        for s in concept_sets:
            rows = set()
            for c in s:
                rows.update(postings.get(c, []))
            cand = rows if cand is None else cand & rows
        chosen = sorted(cand or [], key=doc_order)[:limit]
        for i in chosen:
            needed.add((int(m_shard[i]), int(m_local[i])))
        return chosen

    # 先定每对要取的文档，再统一流式读源文件
    plan: dict[str, dict] = {}
    for a, b in pairs:
        bridges = bridges_of.get((a, b), [])
        best_bridge, best_support = None, -1
        counts = {}
        for c in bridges:
            e1 = len(set(postings.get(a, [])) & set(postings.get(c, [])))
            e2 = len(set(postings.get(b, [])) & set(postings.get(c, [])))
            counts[c] = (e1, e2)
            if e1 + e2 > best_support:
                best_support, best_bridge = e1 + e2, c
        entry = {"a": a, "b": b, "bridge": best_bridge,
                 "edge1_papers": counts[best_bridge][0] if best_bridge else 0,
                 "edge2_papers": counts[best_bridge][1] if best_bridge else 0}
        not_b = [i for i in postings.get(a, []) if b not in set(m_cids[i])]
        not_a = [i for i in postings.get(b, []) if a not in set(m_cids[i])]
        entry["_a_side"] = sorted(not_b, key=doc_order)[:6]
        entry["_b_side"] = sorted(not_a, key=doc_order)[:6]
        if best_bridge is not None:
            entry["_ac"] = pick_docs([{a}, {best_bridge}], 4)
            entry["_bc"] = pick_docs([{b}, {best_bridge}], 4)
        else:
            entry["_ac"], entry["_bc"] = [], []
        entry["_ab"] = pick_docs([{a}, {b}], 3)
        for key in ("_a_side", "_b_side"):
            for i in entry[key]:
                needed.add((int(m_shard[i]), int(m_local[i])))
        plan[f"{a}:{b}"] = entry

    # 流式读源文件，挑 needed 记录
    records: dict[tuple[int, int], dict] = {}
    for shard_id, path in sources.items():
        want = {loc for (s, loc) in needed if s == shard_id}
        if not want:
            continue
        with open(path, encoding="utf-8") as f:
            for ln, line in enumerate(f):
                if ln in want:
                    records[(shard_id, ln)] = json.loads(line)
                if len(records) >= len(needed):
                    break

    def paper_entry(i: int, term_gid: int) -> dict | None:
        rec = records.get((int(m_shard[i]), int(m_local[i])))
        if rec is None:
            return None
        q = find_quote(rec.get("a", ""), terms[term_gid], lang_of[term_gid])
        if q is None:
            return None
        doi = rec.get("doi") or ""
        return {"title": rec.get("t", ""), "year": int(rec.get("y") or m_y[i]),
                "lang": "英文" if rec.get("lang") == "en" else "中文",
                "source": rec.get("src", ""), "doi": doi,
                "url": (f"https://doi.org/{doi}" if doi else None),
                "quote": q["quote"], "quote_span": [q["start"], q["end"]],
                "shard": int(m_shard[i]), "doc_local": int(m_local[i])}

    out_data = {}
    n_quotes = 0
    for key, entry in plan.items():
        a, b, c = entry["a"], entry["b"], entry["bridge"]

        def collect(rows, term_gid, limit):
            got = []
            for i in rows:
                pe = paper_entry(i, term_gid)
                if pe:
                    got.append(pe)
                    if len(got) >= limit:
                        break
            return got

        a_side = collect(entry["_a_side"], a, 3)
        b_side = collect(entry["_b_side"], b, 3)
        ac = collect(entry["_ac"], a, 2) if c is not None else []
        bc = collect(entry["_bc"], b, 2) if c is not None else []
        ab = []
        for i in entry["_ab"]:
            pe = paper_entry(i, a)
            if pe:
                ab.append(pe)
        n_quotes += len(a_side) + len(b_side) + len(ac) + len(bc) + len(ab)
        out_data[key] = {"a": a, "b": b, "bridge": c,
                         "bridge_name": terms.get(c) if c is not None else None,
                         "edge1_papers": entry["edge1_papers"],
                         "edge2_papers": entry["edge2_papers"],
                         "a_side": a_side, "b_side": b_side,
                         "bridge_papers_1": ac, "bridge_papers_2": bc,
                         "verify_papers": ab}
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(out_data, ensure_ascii=False, indent=1), encoding="utf-8")
    report = {"stage": "evidence", "pairs": len(out_data), "quotes_verified": n_quotes}
    append_manifest(out.parent / "manifest.jsonl", report)
    print(json.dumps(report, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
