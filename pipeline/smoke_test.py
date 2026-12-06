"""端到端冒烟测试：在合成数据（形状与真实输入一致）上跑完整链
merge → graph → candidates → backtest(A) → evidence → cards → concepts，
并断言 PREREG 关键口径：植入对检出、标题去重、零共现负对照、封存拒绝、
引文 a[start:end] 校验、口径条原文、awards/cards 一致性、种子确定性。

用法：.venv/bin/python -m pipeline.smoke_test [--keep]
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

import pyarrow.parquet as pq

ROOT = Path(__file__).resolve().parent.parent
FAILURES: list[str] = []


def check(cond: bool, label: str):
    print(("PASS " if cond else "FAIL ") + label)
    if not cond:
        FAILURES.append(label)


def run(*argv: str, expect_fail: bool = False) -> subprocess.CompletedProcess:
    cmd = [sys.executable, "-m", *[a for a in argv]]
    r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True)
    if expect_fail:
        if r.returncode == 0:
            print("FAIL 期望失败却成功：" + " ".join(argv))
            FAILURES.append("expect_fail:" + argv[1])
        return r
    if r.returncode != 0:
        print("FAIL 阶段失败：" + " ".join(argv))
        print(r.stdout[-2000:])
        print(r.stderr[-3000:])
        FAILURES.append("stage:" + argv[1])
        raise SystemExit(1)
    return r


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--keep", action="store_true")
    args = ap.parse_args(argv)
    tmp = Path(tempfile.mkdtemp(prefix="quekou_smoke_"))
    fx = tmp / "fixtures"
    print(f"workdir: {tmp}")

    run("pipeline.make_fixtures", "--out", str(fx))
    man = json.loads((fx / "manifest.json").read_text(encoding="utf-8"))

    merged_dir = tmp / "merged"
    run("pipeline.merge",
        "--shard", f"0={fx}/extract_0.parquet", "--shard", f"1={fx}/extract_1.parquet",
        "--source", f"0={fx}/shard_0.jsonl", "--source", f"1={fx}/shard_1.jsonl",
        "--vocab-en", str(fx / "V_A_en.parquet"), "--vocab-zh", str(fx / "V_A_zh.parquet"),
        "--out", str(merged_dir))
    mrep = json.loads((merged_dir / "merge_report.json").read_text(encoding="utf-8"))
    check(mrep["docs_total"] == man["docs_total"], "merge 文档数与生成器一致")
    check(mrep["blocks"].get("P1") == man["blocks"]["P1"]
          and mrep["blocks"].get("P2") == man["blocks"]["P2"], "merge 块计数一致")
    check(mrep["concepts_total"] == man["vocab_rows"]["en"] + man["vocab_rows"]["zh"],
          "merge 概念总数一致")

    graph_dir = tmp / "graph"
    run("pipeline.graph", "--merged", str(merged_dir / "merged.parquet"),
        "--concepts", str(merged_dir / "concepts.parquet"),
        "--train-max-year", "2018", "--blocks", "P1", "--out", str(graph_dir))

    cand: dict[str, Path] = {}
    for lang in ("en", "zh"):
        out = tmp / f"cand_{lang}.parquet"
        r = run("pipeline.candidates", "--merged", str(merged_dir / "merged.parquet"),
                "--concepts", str(merged_dir / "concepts.parquet"),
                "--stats", str(graph_dir / f"stats_{lang}.parquet"),
                "--edges", str(graph_dir / f"edges_{lang}.parquet"),
                "--lang", lang, "--train-max-year", "2018", "--blocks", "P1",
                "--df-min", "5", "--out", str(out))
        cand[lang] = out
        rep = json.loads(r.stdout.strip().splitlines()[-1])
        print(f"  {lang} 候选池：{rep['pool']}")
    pool_en = pq.read_table(cand["en"]).to_pylist()
    pool_pairs_en = {(r["a"], r["b"]) for r in pool_en}

    def key(a: int, b: int) -> tuple[int, int]:
        return (min(a, b), max(a, b))

    p1 = man["planted"]["en"]["alpha"]
    p2 = man["planted"]["en"]["beta"]
    p3 = man["planted"]["en"]["gamma"]
    check(key(p1["a_gid"], p1["b_gid"]) in pool_pairs_en, "植入对1（en）进候选池")
    check(key(p2["a_gid"], p2["b_gid"]) in pool_pairs_en, "植入对2（en）进候选池")
    check(key(p3["a_gid"], p3["b_gid"]) in pool_pairs_en, "植入对3（en）进候选池")
    neg = man["cooccurring_pair"]
    check((neg["a_gid"], neg["b_gid"]) not in pool_pairs_en
          and (neg["b_gid"], neg["a_gid"]) not in pool_pairs_en,
          "训练期真共现对被零共现回查排除（负对照）")
    check(len(pool_en) >= 20, f"en 候选池规模 ≥20（实际 {len(pool_en)}）")
    pool_zh = pq.read_table(cand["zh"]).to_pylist()
    pz = man["planted"]["zh"]["main"]
    check(key(pz["a_gid"], pz["b_gid"]) in {(r["a"], r["b"]) for r in pool_zh},
          "植入对（zh）进候选池")

    # 标签计数与去重（进程内复核，与 harness 同函数）
    sys.path.insert(0, str(ROOT))
    from pipeline.backtest import label_counts
    merged_tbl = pq.read_table(merged_dir / "merged.parquet")
    pool_dicts = [{k: r[k] for k in ("a", "b", "cn", "aa", "growth",
                                     "syn_penalty", "rank_aa", "rank_growth")}
                  for r in pool_en]
    counts, dedup = label_counts(pool_dicts, merged_tbl, "en", (2019, 2022))
    idx = {f"{r['a']}:{r['b']}": i for i, r in enumerate(pool_dicts)}

    def cnt(p) -> int:
        a, b = key(p["a_gid"], p["b_gid"])
        return int(counts[idx[f"{a}:{b}"]])

    check(cnt(p1) == 2, "植入对1 去重后标签计数 = 2（3 篇中 2 篇同标题）")
    check(cnt(p2) == 1, "植入对2 去重后标签计数 = 1（2 篇同标题）")
    check(cnt(p3) == 0, "植入对3 标签计数 = 0")
    check(dedup["dedup_dropped"] >= 2, "标题去重确实丢弃了重复篇")

    bt_files = {}
    for lang in ("en", "zh"):
        out = tmp / f"bt_{lang}.json"
        run("pipeline.backtest", "--merged", str(merged_dir / "merged.parquet"),
            "--concepts", str(merged_dir / "concepts.parquet"),
            "--stats", str(graph_dir / f"stats_{lang}.parquet"),
            "--candidates", str(cand[lang]), "--lang", lang, "--round", "A",
            "--label-years", "2019-2022", "--tune", "--k", "100",
            "--baseline-samples", "60", "--bootstrap", "30", "--out", str(out))
        bt_files[lang] = json.loads(out.read_text(encoding="utf-8"))
    bt = bt_files["en"]
    check(bt["threshold"] == 2, f"回测 A 阈值由 p0 定死 = 2（实际 {bt['threshold']}）")
    check(bt["weights"] is not None and len(bt["tune"]) == 64,
          "A 轮调参走完 64 组预注册网格")
    for name in ("R1", "R2", "R3", "R4", "R5"):
        b = bt["baselines"][name]
        check(b["lift"] is not None and b["lift_ci95"][0] <= b["lift_ci95"][1],
              f"基线 {name} lift 与 CI 完整")
    # 确定性：同种子重跑，结果逐值一致
    out2 = tmp / "bt_en_2.json"
    run("pipeline.backtest", "--merged", str(merged_dir / "merged.parquet"),
        "--concepts", str(merged_dir / "concepts.parquet"),
        "--stats", str(graph_dir / "stats_en.parquet"),
        "--candidates", str(cand["en"]), "--lang", "en", "--round", "A",
        "--label-years", "2019-2022", "--tune", "--k", "100",
        "--baseline-samples", "60", "--bootstrap", "30", "--out", str(out2))
    bt2 = json.loads(out2.read_text(encoding="utf-8"))
    check(bt["our_p_at_k"] == bt2["our_p_at_k"]
          and bt["baselines"]["R2"]["lift"] == bt2["baselines"]["R2"]["lift"],
          "同种子重跑结果逐值一致（确定性）")

    # 封存拒绝：任何阶段读 sealed 路径必须失败
    run("pipeline.backtest", "--merged", str(fx / "sealed" / "P3_sealed.tar.gpg"),
        "--concepts", str(merged_dir / "concepts.parquet"),
        "--stats", str(graph_dir / "stats_en.parquet"),
        "--candidates", str(cand["en"]), "--lang", "en", "--round", "B",
        "--label-years", "2023-2025", "--threshold", "2", "--weights", "1,0.5,1",
        "--out", str(tmp / "bt_sealed.json"), expect_fail=True)
    print("PASS 封存路径被 harness 拒绝")

    # 证据链
    top_pairs = sorted(pool_en, key=lambda r: -r["aa"])[:30]
    pairs_file = tmp / "pairs.json"
    pairs_file.write_text(json.dumps(
        [{"a": r["a"], "b": r["b"]} for r in top_pairs]), encoding="utf-8")
    ev_file = tmp / "evidence_en.json"
    run("pipeline.evidence", "--merged", str(merged_dir / "merged.parquet"),
        "--concepts", str(merged_dir / "concepts.parquet"),
        "--candidates", str(cand["en"]),
        "--source", f"0={fx}/shard_0.jsonl", "--source", f"1={fx}/shard_1.jsonl",
        "--pairs", str(pairs_file), "--out", str(ev_file))
    ev = json.loads(ev_file.read_text(encoding="utf-8"))
    src_recs = {}
    for s in (0, 1):
        with open(fx / f"shard_{s}.jsonl", encoding="utf-8") as f:
            for ln, line in enumerate(f):
                src_recs[(s, ln)] = json.loads(line)
    n_checked = 0
    ok = True
    for entry in ev.values():
        for group in ("a_side", "b_side", "bridge_papers_1", "bridge_papers_2",
                      "verify_papers"):
            for pe in entry[group]:
                rec = src_recs[(pe["shard"], pe["doc_local"])]
                s0, e0 = pe["quote_span"]
                if rec["a"][s0:e0] != pe["quote"]:
                    ok = False
                n_checked += 1
    check(ok and n_checked > 0, f"全部引文通过 a[start:end] 校验（{n_checked} 条）")
    a1, b1 = key(p1["a_gid"], p1["b_gid"])
    ev1 = ev.get(f"{a1}:{b1}")
    check(ev1 is not None and len(ev1["verify_papers"]) >= 1,
          "植入对1 有命中验证论文")

    # 站点数据
    site_out = tmp / "site_data"
    run("pipeline.cards", "--mode", "cards", "--lang", "en",
        "--merged", str(merged_dir / "merged.parquet"),
        "--concepts", str(merged_dir / "concepts.parquet"),
        "--candidates", str(cand["en"]),
        "--stats", str(graph_dir / "stats_en.parquet"),
        "--evidence", str(ev_file), "--backtest", str(tmp / "bt_en.json"),
        "--k", "100", "--display", "100", "--out", str(site_out))
    from pipeline.common import CALIBRE
    cards = json.loads((site_out / "cards.json").read_text(encoding="utf-8"))
    awards = json.loads((site_out / "awards.json").read_text(encoding="utf-8"))
    check(cards["MOCK"] is False and cards["calibre"] == CALIBRE,
          "cards.json 带固定口径条原文")
    hit_cards = [c for c in cards["cards"] if c["state"] == "hit"]
    card1 = [c for c in cards["cards"]
             if {c["pair"]["a"]["name"], c["pair"]["b"]["name"]} == {p1["a"], p1["b"]}]
    check(len(card1) == 1 and card1[0]["state"] == "hit"
          and card1[0]["verify_year"] in (2019, 2020, 2021, 2022),
          "植入对1 成命中卡且 verify_year 在标签窗内")
    check(awards["totals"]["hits"] == len(hit_cards),
          "awards 总命中与 cards 命中卡数一致")
    check(awards["totals"]["predicted"] == len(awards["results"]),
          "awards results 覆盖全部 Top-K")
    check(all(c["gap_statement"].endswith("共现 0 篇") for c in cards["cards"]),
          "每卡带 §8 缺口声明")
    run("pipeline.cards", "--mode", "concepts",
        "--merged", str(merged_dir / "merged.parquet"),
        "--concepts", str(merged_dir / "concepts.parquet"),
        "--candidates-en", str(cand["en"]), "--candidates-zh", str(cand["zh"]),
        "--stats-en", str(graph_dir / "stats_en.parquet"),
        "--stats-zh", str(graph_dir / "stats_zh.parquet"),
        "--edges-en", str(graph_dir / "edges_en.parquet"),
        "--edges-zh", str(graph_dir / "edges_zh.parquet"),
        "--cards", str(site_out / "cards.json"), "--out", str(site_out))
    index = json.loads((site_out / "concepts" / "index.json").read_text(encoding="utf-8"))
    check(len(index["concepts"]) == mrep["concepts_total"], "概念索引条数一致")
    zkey = None
    for c in index["concepts"]:
        if c["name"] == pz["a"]:
            zkey = c["shard"]
    shard_file = site_out / "concepts" / f"shard-{zkey}.json"
    check(shard_file.exists(), "zh 概念分片文件按分片键生成")
    zshard = json.loads(shard_file.read_text(encoding="utf-8"))
    zc = [c for c in zshard["concepts"] if c["name"] == pz["a"]]
    check(zc and any(gp["name"] == pz["b"] for gp in zc[0]["gap_partners"]),
          "zh 植入对出现在 gap_partners")

    print()
    if FAILURES:
        print(f"SMOKE FAILED: {len(FAILURES)} 项")
        return 1
    print("SMOKE OK：全链通过")
    if not args.keep:
        print(f"（临时目录保留备查：{tmp}）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
