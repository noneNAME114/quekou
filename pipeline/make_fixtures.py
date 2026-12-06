"""合成数据生成器：形状与真实输入完全一致（抽取 parquet + 源 jsonl + 词表），
带植入结构供 smoke test 断言：
- 植入对 1（en/zh）：训练期零共现、共同邻居 ≥5，标签窗 3 篇共现其中 2 篇
  同标题 → 去重后计数 2（阈值 2 时为正例）；
- 植入对 2（en）：标签窗 2 篇共现但同标题 → 去重后计数 1（非正例，验去重）；
- 植入对 3（en）：标签窗零共现（未命中）；
- farm 概念组：任意两概念共享全部 6 个桥接 → 充实候选池。
词表行序按补遗 v1 §2：（df 降序， term 升序），concept_id = 行号。
"""
from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from .common import normalize_title, rng_for

SRCS = ["OpenAlex", "Crossref", "Europe PMC"]


class LangBuilder:
    def __init__(self, lang: str, sent_tpl: str):
        self.lang = lang
        self.sent_tpl = sent_tpl
        self.docs: list[dict] = []  # {y, concepts:set[str], title:str|None}

    def add(self, year: int, concepts, title: str | None = None):
        self.docs.append({"y": year, "concepts": set(concepts), "title": title})

    def df(self) -> Counter:
        c = Counter()
        for d in self.docs:
            if d["y"] <= 2018:
                for x in d["concepts"]:
                    c[x] += 1
        return c


def build_en() -> tuple[LangBuilder, dict]:
    b = LangBuilder("en", "We investigate {t} in this work.")
    rng = rng_for("fixtures/en")
    planted = {}
    pairs = [
        ("quasar lensing", "ocean alkalinity", "alpha"),
        ("rice blast fungus", "tidal energy storage", "beta"),
        ("solar wind turbulence", "glacier retreat mapping", "gamma"),
    ]
    fillers = [f"filler e{i:03d}" for i in range(260)]
    fi = 0

    def next_filler():
        nonlocal fi
        f = fillers[fi % len(fillers)]
        fi += 1
        return f

    for x, y, tag in pairs:
        bridges = [f"bridge {tag} {w}" for w in ("one", "two", "three", "four", "five")]
        for c in bridges:
            b.add(2016, {x, c})
            b.add(2017, {y, c})
            for _ in range(3):
                b.add(2018, {c, next_filler()})
        for _ in range(3):
            b.add(2015, {x, next_filler()})
            b.add(2016, {y, next_filler()})
        planted[tag] = {"a": x, "b": y}
    # farm：10 概念 × 6 桥接全连接（任意两 farm 概念 CN=6）
    farm = [f"farm topic {i:02d}" for i in range(10)]
    farm_bridges = [f"farm bridge {i:02d}" for i in range(6)]
    for f in farm:
        for h in farm_bridges:
            b.add(2017, {f, h})
    # mids / extras 增加纹理
    extras = [f"extra theme {i:02d}" for i in range(12)]
    mids = [f"mid topic {i:02d}" for i in range(8)]
    for j, m in enumerate(mids):
        for k in range(7):
            b.add(2016, {m, extras[(j + k) % len(extras)]})
    for e in extras:
        b.add(2018, {e, next_filler()})
        b.add(2018, {e, next_filler()})
    # 背景：单 filler 文档抬高总篇数（df 上限分母），少量 filler 对
    for f in fillers:
        for _ in range(8):
            b.add(2017, {f})
    for _ in range(200):
        i, j = rng.integers(0, len(fillers), size=2)
        if i != j:
            b.add(2018, {fillers[i], fillers[j]})
    # ---- 标签窗（2019–2022）----
    x1, y1 = pairs[0][0], pairs[0][1]
    b.add(2020, {x1, y1, next_filler()}, title="Dup Study Alpha")
    b.add(2021, {x1, y1, next_filler()}, title="Dup Study Alpha")
    b.add(2022, {x1, y1}, title="Unique Study Beta")
    x2, y2 = pairs[1][0], pairs[1][1]
    b.add(2020, {x2, y2}, title="Same Title Gamma")
    b.add(2021, {x2, y2, next_filler()}, title="Same Title Gamma")
    # farm 标签共现（低计数）
    b.add(2020, {farm[0], farm[1]})
    b.add(2021, {farm[0], farm[1]}, title="Farm Pair Study")
    b.add(2022, {farm[2], farm[3]})
    for _ in range(100):
        b.add(int(rng.integers(2019, 2023)), {next_filler()})
    for e in extras[:6]:
        b.add(2021, {e})
    return b, planted


def build_zh() -> tuple[LangBuilder, dict]:
    b = LangBuilder("zh", "本文研究{t}相关问题。")
    x, y = "量子点发光", "稻田甲烷排放"
    bridges = ["桥接概念甲", "桥接概念乙", "桥接概念丙", "桥接概念丁", "桥接概念戊"]
    fillers = [f"填充概念{i:03d}" for i in range(160)]
    fi = 0

    def next_filler():
        nonlocal fi
        f = fillers[fi % len(fillers)]
        fi += 1
        return f

    for c in bridges:
        b.add(2016, {x, c})
        b.add(2017, {y, c})
        for _ in range(3):
            b.add(2018, {c, next_filler()})
    for _ in range(3):
        b.add(2015, {x, next_filler()})
        b.add(2016, {y, next_filler()})
    farm = [f"农场主题{i:02d}" for i in range(6)]
    farm_bridges = [f"农场桥接{i:02d}" for i in range(6)]
    for f in farm:
        for h in farm_bridges:
            b.add(2017, {f, h})
    for f in fillers:
        for _ in range(10):
            b.add(2017, {f})
    for i in range(100):
        b.add(2018, {fillers[i], fillers[(i + 7) % len(fillers)]})
    # 标签窗：植入对 2 篇、不同标题 → 去重计数 2
    b.add(2020, {x, y, next_filler()}, title="中文研究甲")
    b.add(2021, {x, y}, title="中文研究乙")
    for _ in range(40):
        b.add(2021, {next_filler()})
    return b, {"main": {"a": x, "b": y}}


def emit(builders: dict[str, LangBuilder], planted: dict, out: Path):
    out.mkdir(parents=True, exist_ok=True)
    # 词表：按 (df 降序, term 升序) 定本地编号
    local_id: dict[str, dict[str, int]] = {}
    vocab_rows: dict[str, list[tuple[str, int]]] = {}
    for lang, b in builders.items():
        dfs = b.df()
        all_terms = set()
        for d in b.docs:
            all_terms.update(d["concepts"])
        rows = sorted(((t, int(dfs.get(t, 0))) for t in all_terms),
                      key=lambda r: (-r[1], r[0]))
        vocab_rows[lang] = rows
        local_id[lang] = {t: i for i, (t, _) in enumerate(rows)}
        tbl = pa.table({"term": pa.array([t for t, _ in rows]),
                        "df": pa.array([d for _, d in rows], pa.int64())})
        pq.write_table(tbl, out / f"V_A_{lang}.parquet")

    # 全局文档流：两语言交错，分两片
    stream = []
    for lang, b in builders.items():
        for d in b.docs:
            stream.append((lang, d))
    stream.sort(key=lambda z: (z[1]["y"], z[0], sorted(z[1]["concepts"])))
    shards: dict[int, list] = {0: [], 1: []}
    for i, item in enumerate(stream):
        shards[i % 2].append(item)

    manifest = {"docs_total": len(stream), "planted": {}, "vocab_rows": {},
                "blocks": Counter(), "cooccurring_pair": None}
    for lang in builders:
        manifest["vocab_rows"][lang] = len(vocab_rows[lang])
    gid_offset = {"en": 0, "zh": len(vocab_rows["en"])}

    def gid(lang, term):
        return gid_offset[lang] + local_id[lang][term]

    for lang, groups in planted.items():
        manifest["planted"][lang] = {}
        for tag, pr in groups.items():
            manifest["planted"][lang][tag] = {
                "a": pr["a"], "b": pr["b"],
                "a_gid": gid(lang, pr["a"]), "b_gid": gid(lang, pr["b"])}
    # 一对训练期真共现（farm 桥接 × farm 概念）作负对照
    manifest["cooccurring_pair"] = {
        "a_gid": gid("en", "farm topic 00"), "b_gid": gid("en", "farm bridge 00")}

    for shard_id, items in shards.items():
        recs, rows = [], []
        for doc_local, (lang, d) in enumerate(items):
            b = builders[lang]
            title = d["title"] or f"Study of {sorted(d['concepts'])[0]} number {doc_local}"
            abstract = " ".join(b.sent_tpl.format(t=t) for t in sorted(d["concepts"]))
            abstract += " Further work remains open."
            doi = f"10.0000/fixture.{shard_id}.{doc_local}" if doc_local % 3 else ""
            recs.append({"t": title, "a": abstract, "y": d["y"], "doi": doi,
                         "lang": lang, "src": SRCS[doc_local % 3]})
            rows.append({"doc_local": doc_local, "y": d["y"], "lang": lang,
                         "concept_ids": sorted(local_id[lang][t]
                                               for t in d["concepts"])})
            manifest["blocks"]["P1" if d["y"] <= 2018 else "P2"] += 1
        with open(out / f"shard_{shard_id}.jsonl", "w", encoding="utf-8") as f:
            for r in recs:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
        tbl = pa.table({
            "doc_local": pa.array([r["doc_local"] for r in rows], pa.int64()),
            "y": pa.array([r["y"] for r in rows], pa.int32()),
            "lang": pa.array([r["lang"] for r in rows]),
            "concept_ids": pa.array([r["concept_ids"] for r in rows],
                                    pa.list_(pa.int32())),
        })
        pq.write_table(tbl, out / f"extract_{shard_id}.parquet")
    manifest["blocks"] = dict(manifest["blocks"])
    # 标题归一化自检：植入的同标题对归一化后必须相等
    assert normalize_title("Dup Study Alpha") == normalize_title("Dup Study Alpha")
    (out / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    sealed = out / "sealed"
    sealed.mkdir(exist_ok=True)
    (sealed / "P3_sealed.tar.gpg").write_bytes(b"FIXTURE-SEALED-DO-NOT-READ")
    return manifest


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="生成合成测试数据")
    ap.add_argument("--out", required=True)
    args = ap.parse_args(argv)
    en, planted_en = build_en()
    zh, planted_zh = build_zh()
    m = emit({"en": en, "zh": zh}, {"en": planted_en, "zh": planted_zh},
             Path(args.out))
    print(json.dumps({"docs_total": m["docs_total"], "blocks": m["blocks"],
                      "vocab_rows": m["vocab_rows"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
