"""合并阶段：五台队员机的抽取 parquet → 主机统一表。

输入（每片）：抽取 parquet，列 doc_local(int64) / y(int32) / lang / concept_ids(list<int32>)，
concept_ids 是该语言词表（vocab 文件行号）的本地编号（补遗 v1 §3/§7）。
可选 --source：该片的源 jsonl（与抽取输入同一文件、行序一致），用于带出
title_norm（正例标题去重，PREREG §4）与后续证据链取原文。

输出（--out 目录）：
- merged.parquet：doc_id（全局唯一）、block_doc_id（块内编号，实现方案 §0.2：
  按 (lang, block) 内「年份升序、分片内行序」编号）、lang、block、y、shard、
  doc_local、title_norm、concept_ids（全局概念编号）
- concepts.parquet：gid、lang、local_id、term、df_vocab
- merge_report.json：计数与哈希

全局概念编号：按 (lang 排序 en<zh, local_id) 顺序分配，确定性、与机器无关。
P0 记录（y 不可解析或 ≥2026）只计数、标 block=P0，不进任何图（PREREG §1）。
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from .common import append_manifest, block_of_year, guard_input_path, normalize_title, sha256_file

LANG_ORDER = {"en": 0, "zh": 1}


def load_vocab(path: Path) -> list[str]:
    t = pq.read_table(path, columns=["term", "df"])
    return t.column("term").to_pylist(), t.column("df").to_pylist()


def read_source_titles(path: Path) -> list[str]:
    titles = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                titles.append("")
                continue
            rec = json.loads(line)
            titles.append(normalize_title(rec.get("t", "")))
    return titles


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="合并分片抽取结果")
    ap.add_argument("--shard", action="append", required=True,
                    help="分片号=抽取parquet路径，可重复，如 --shard 0=out_0.parquet")
    ap.add_argument("--source", action="append", default=[],
                    help="分片号=源jsonl路径（可选，与抽取输入行序一致），可重复")
    ap.add_argument("--vocab-en", required=True)
    ap.add_argument("--vocab-zh", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--allow-sealed", action="store_true",
                    help="仅 B 冻结后解封 P3 时使用（须在 manifest 记录冻结 tag）")
    args = ap.parse_args(argv)

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    sources = {}
    for item in args.source:
        k, v = item.split("=", 1)
        sources[int(k)] = guard_input_path(v, allow_sealed=args.allow_sealed)

    # ---- 概念全局编号 ----
    concept_rows = []
    offsets: dict[str, int] = {}
    gid = 0
    for lang in sorted(LANG_ORDER, key=LANG_ORDER.get):
        vpath = guard_input_path(args.vocab_en if lang == "en" else args.vocab_zh,
                                 allow_sealed=args.allow_sealed)
        terms, dfs = load_vocab(vpath)
        offsets[lang] = gid
        for local_id, (term, df) in enumerate(zip(terms, dfs)):
            concept_rows.append({"gid": gid, "lang": lang, "local_id": local_id,
                                 "term": term, "df_vocab": int(df)})
            gid += 1
    concepts = pa.table({
        "gid": pa.array([r["gid"] for r in concept_rows], pa.int64()),
        "lang": pa.array([r["lang"] for r in concept_rows]),
        "local_id": pa.array([r["local_id"] for r in concept_rows], pa.int64()),
        "term": pa.array([r["term"] for r in concept_rows]),
        "df_vocab": pa.array([r["df_vocab"] for r in concept_rows], pa.int64()),
    })
    pq.write_table(concepts, out / "concepts.parquet")

    # ---- 文档合并 ----
    docs = []  # (lang, block, y, shard, doc_local, title_norm, [global concept ids])
    report_shards = []
    for item in args.shard:
        k, v = item.split("=", 1)
        shard_id = int(k)
        path = guard_input_path(v, allow_sealed=args.allow_sealed)
        t = pq.read_table(path)
        cols = {name: t.column(name).to_pylist() for name in t.column_names}
        titles = None
        if shard_id in sources:
            titles = read_source_titles(sources[shard_id])
            if len(titles) != t.num_rows:
                raise ValueError(
                    f"shard {shard_id}: 源文件行数 {len(titles)} 与抽取行数 {t.num_rows} 不一致，停")
        n_concepts = 0
        for i in range(t.num_rows):
            lang = cols["lang"][i]
            if lang not in offsets:
                raise ValueError(f"shard {shard_id} 行 {i}: 未知 lang={lang!r}，停")
            local_ids = cols["concept_ids"][i] or []
            gids = [offsets[lang] + int(x) for x in local_ids]
            n_concepts += len(gids)
            y = int(cols["y"][i])
            docs.append((lang, block_of_year(y), y, shard_id, int(cols["doc_local"][i]),
                         titles[i] if titles else "", gids))
        report_shards.append({"shard": shard_id, "rows": t.num_rows,
                              "concepts": n_concepts,
                              "input_sha256": sha256_file(path)})

    # 全局 doc_id 与块内编号：按 (lang, block, y, shard, doc_local) 确定性排序
    docs.sort(key=lambda d: (LANG_ORDER[d[0]], d[1], d[2], d[3], d[4]))
    block_counters: dict[tuple[str, str], int] = {}
    rows = {k: [] for k in ("doc_id", "block_doc_id", "lang", "block", "y",
                             "shard", "doc_local", "title_norm", "concept_ids")}
    for doc_id, (lang, block, y, shard_id, doc_local, title_norm, gids) in enumerate(docs):
        key = (lang, block)
        b = block_counters.get(key, 0)
        block_counters[key] = b + 1
        rows["doc_id"].append(doc_id)
        rows["block_doc_id"].append(b)
        rows["lang"].append(lang)
        rows["block"].append(block)
        rows["y"].append(y)
        rows["shard"].append(shard_id)
        rows["doc_local"].append(doc_local)
        rows["title_norm"].append(title_norm)
        rows["concept_ids"].append(sorted(set(gids)))
    merged = pa.table({
        "doc_id": pa.array(rows["doc_id"], pa.int64()),
        "block_doc_id": pa.array(rows["block_doc_id"], pa.int64()),
        "lang": pa.array(rows["lang"]),
        "block": pa.array(rows["block"]),
        "y": pa.array(rows["y"], pa.int32()),
        "shard": pa.array(rows["shard"], pa.int32()),
        "doc_local": pa.array(rows["doc_local"], pa.int64()),
        "title_norm": pa.array(rows["title_norm"]),
        "concept_ids": pa.array(rows["concept_ids"], pa.list_(pa.int64())),
    })
    pq.write_table(merged, out / "merged.parquet")

    from collections import Counter
    block_counts = Counter(d[1] for d in docs)
    report = {"stage": "merge", "docs_total": len(docs),
              "blocks": dict(block_counts), "shards": report_shards,
              "concepts_total": len(concept_rows),
              "merged_sha256": sha256_file(out / "merged.parquet")}
    (out / "merge_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    append_manifest(out / "manifest.jsonl", report)
    print(json.dumps(report, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
