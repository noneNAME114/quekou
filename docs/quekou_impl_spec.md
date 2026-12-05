# 《缺口》实现方案：位图回查 · 管线验证 · Manifest 规范

适用约束：单机 16GB、Python 为主、语料 9,523,976 篇 JSONL（t/a/y/doi/lang/src）、按年份分片、2023–2025 可单独密封、所有随机过程固定 seed。

文中耗时和内存数字都是量级估计，以 V6 实测为准。

---

## 0. 全局约定

### 0.1 目录

```
work/
  shards/{en,zh}/y{YYYY}.jsonl     # P1、P2 明文分片
  sealed/P3_{en,zh}.tar.gpg        # P3（2023–2025）密文
  excluded/rows.jsonl              # 年份缺失或越界的行
  vocab/{vocab_id}_{lang}.parquet  # concept_id = 行号
  dup/{lang}_{block}.npy           # 标题去重掩码（仅 P2、P3）
  idx/{vocab_id}/{lang}/{block}/bucket_000.roar|.npz
  tmp/
  manifest.jsonl                   # 见第 3 节
  audit.jsonl                      # 封存/解封事件
params/  A_params.json  B_frozen.json
```

### 0.2 三个块（block）

| 块 | 年份 | 用途 |
|---|---|---|
| P1 | ≤2018 | 回测 A 训练；B 训练的一部分 |
| P2 | 2019–2022 | A 标签；B 训练的一部分 |
| P3 | 2023–2025 | B 标签（密封） |

- 每个 (lang, block) 有独立的块内 `doc_id`（uint32，从 0 起，按「年份升序、分片内行序」编号）。
- 跨块共现数直接相加，因为一篇论文只属于一个块。
- 「训练 ≤2022 共现数」= `P1 计数 + P2 计数`。
- P3 的任何文件（明文、匹配结果、位图）在 B 冻结前都不存在。

### 0.3 词表与匹配遍数

位图索引按词表区分（`vocab_id`），所以匹配遍数是真实成本：

| 词表 | 词表构建数据 | 需匹配的块 |
|---|---|---|
| `V_A` | P1 | P1、P2 |
| `V_B` | P1+P2 | P1、P2、P3（P3 在冻结后） |
| `V_P` | P1+P2+P3 | 全部 |

- `V_A` 与 `V_B` 的 P1、P2 匹配不能复用，因为最左最长匹配依赖词表本身。
- 这一点会影响任务书第三节的耗时表，要重排。

### 0.4 固定种子（`common/seed.py`）

```python
import hashlib
import numpy as np

MASTER_SEED = 20261205          # 写进 PREREG，H0 随首个 commit 推送

def rng_for(name: str) -> np.random.Generator:
    """同一个 name 永远得到同一条随机流；不同 name 互相独立。"""
    h = int.from_bytes(hashlib.sha256(name.encode("utf-8")).digest()[:8], "big")
    return np.random.Generator(np.random.PCG64(np.random.SeedSequence([MASTER_SEED, h])))
```

规则：

1. 全仓库禁用 `import random`、`np.random.seed/rand/choice/shuffle/permutation`，只用 `rng_for(name).…`。
2. `name` 用层级命名，如 `"bootstrap/R2/en/A"`、`"sim/known_lift/L3.0/k2/s17"`。多进程时 `f"{name}/worker{i}"`。
3. 抽样前先对候选做 `sorted()`，不要直接遍历 `set`。
4. 环境变量 `PYTHONHASHSEED=0`。
5. 每次调用 `rng_for` 的 name 记进该 unit 的 manifest 行（`seed_names` 字段）。
6. 用 pytest 加一条静态检查，正则扫源码，命中即失败：

```python
# tests/test_no_global_random.py
import re, pathlib
BAD = re.compile(r"import random|np\.random\.(seed|rand|randn|randint|choice|shuffle|permutation)")
def test_no_global_random():
    hits = [str(p) for p in pathlib.Path("src").rglob("*.py")
            if BAD.search(p.read_text(encoding="utf-8"))]
    assert not hits, hits
```

### 0.5 依赖

```
python>=3.11  numpy  pyroaring  psutil  pyarrow  scipy
gpg（系统命令）  git
```

- `pip freeze` 的哈希写进每次运行的 manifest。
- `pyroaring` 先钉版本，再跑第 1 节的精确性测试确认 API 行为。

---

## 1. 倒排位图索引：全量口径零共现回查

### 1.1 目标

候选对 (A, B) 的「训练期共现为 0」，按**每篇论文的全量概念集合**精确判定，不经过 top-20 截断表。

### 1.2 方案

- 每个概念一个 Roaring 位图，元素是含该概念的论文块内 `doc_id`。
- 共现数 = 两个位图交集的基数，精确，与 top-20 近似无关。
- 规模估计（需实测）：英文约 3.6M 篇 × 每篇约 30 个全量概念 ≈ 1.1 亿条记录，位图总大小约几百 MB，可全部常驻内存。中文同量级，两种语言分别建索引。

### 1.3 步骤一：按年份拆分并密封（`split_by_year.py`）

```python
import json, collections
from pathlib import Path

BLOCKS = [("P1", 1888, 2018), ("P2", 2019, 2022), ("P3", 2023, 2025)]
LANG_MAP = {"en": "en", "zh": "zh"}        # 先 Counter 一遍 lang 的真实取值，再补全映射
FIELDS = ("t", "a", "y", "doi", "lang", "src")
FLUSH_N = 5000

def block_of(y):
    for name, lo, hi in BLOCKS:
        if lo <= y <= hi:
            return name
    return None

def parse_year(v):
    try:
        return int(str(v).strip()[:4])
    except (ValueError, TypeError):
        return None

def split(src_jsonl: str, out_root: str):
    out = Path(out_root)
    buf = collections.defaultdict(list)
    n_by_lang_year = collections.Counter()         # (lang, year) -> 行数（含 2023–2025，只计数）
    nulls = collections.Counter()                  # (lang, block, field) -> 空值行数（聚合）
    n_by_lang_block = collections.Counter()

    def flush(key):
        if not buf[key]:
            return
        path = out / key
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "ab") as f:
            f.write(b"".join(buf[key]))
        buf[key].clear()

    with open(src_jsonl, "rb") as f:
        for line in f:
            rec = json.loads(line)
            lang = LANG_MAP.get(rec.get("lang"), "other")
            y = parse_year(rec.get("y"))
            blk = block_of(y) if y is not None else None
            if blk is None:
                key = "excluded/rows.jsonl"
            elif blk == "P3":
                key = f"sealed_stage/{lang}/y{y}.jsonl"
            else:
                key = f"shards/{lang}/y{y}.jsonl"
            buf[key].append(line if line.endswith(b"\n") else line + b"\n")
            if len(buf[key]) >= FLUSH_N:
                flush(key)
            if blk is not None:
                n_by_lang_year[(lang, y)] += 1
                n_by_lang_block[(lang, blk)] += 1
                for fld in FIELDS:
                    if rec.get(fld) in (None, ""):
                        nulls[(lang, blk, fld)] += 1
    for key in list(buf):
        flush(key)
    (out / "split_counts.json").write_text(json.dumps({
        "by_lang_year": {f"{k[0]}|{k[1]}": v for k, v in sorted(n_by_lang_year.items())},
        "by_lang_block": {f"{k[0]}|{k[1]}": v for k, v in sorted(n_by_lang_block.items())},
        "nulls": {f"{k[0]}|{k[1]}|{k[2]}": v for k, v in sorted(nulls.items())},
    }, ensure_ascii=False, indent=1), encoding="utf-8")
```

- **P3 的统计口径需要在 PREREG 补一条例外。** 拆分时同一遍产出的「各年行数、各字段空值数」，只计数、不检视内容，允许包含 2023–2025。V1 的空值率和 V2 的相邻年降幅需要它。除此之外，V1/V2/V3 对 P3 的任何内容级操作（含 V3 抽检 2023 年论文）都应取消或改为只用 ≤2022。
- 拆完立即封存 P3，见 §1.4。

### 1.4 步骤二：封存与解封（`common/seal.py`）

密码由「合规负责人」一人持有，不写进环境变量或脚本。

```python
import getpass, shutil, subprocess, tarfile, json
from pathlib import Path
from common.manifest import sha256_file, utcnow

def _gpg(args, passphrase: str):
    r = subprocess.run(["gpg", "--batch", "--yes", "--pinentry-mode", "loopback",
                        "--passphrase-fd", "0", *args],
                       input=(passphrase + "\n").encode(), capture_output=True)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.decode(errors="replace"))

def audit(event: str, **kw):
    with open("work/audit.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps({"event": event, "utc": utcnow(), **kw}, ensure_ascii=False) + "\n")

def seal_dir(plain_dir: str, out_file: str):
    """tar → AES256 对称加密 → 删除明文。返回密文 sha256（写进 manifest 和 PREREG 附录）。"""
    pw = getpass.getpass("seal passphrase (合规负责人输入): ")
    tar_path = shutil.make_archive(plain_dir.rstrip("/"), "tar", root_dir=plain_dir)
    _gpg(["--symmetric", "--cipher-algo", "AES256", "-o", out_file, tar_path], pw)
    Path(tar_path).unlink()
    shutil.rmtree(plain_dir)
    h = sha256_file(out_file)
    audit("seal", file=out_file, sha256=h)
    return h

def require_freeze_tag(tag="b-freeze", params_path="params/B_frozen.json"):
    """解封闸门：签名 tag 有效 + 已推送到远程 + tag 消息里的 params 哈希与文件一致。"""
    if subprocess.run(["git", "tag", "-v", tag], capture_output=True).returncode != 0:
        raise PermissionError(f"{tag} 不存在或签名无效")
    remote = subprocess.run(["git", "ls-remote", "--tags", "origin", tag],
                            capture_output=True, text=True).stdout.strip()
    if not remote:
        raise PermissionError(f"{tag} 尚未推送到远程（存证以推送事件为准）")
    msg = subprocess.run(["git", "tag", "-l", "--format=%(contents)", tag],
                         capture_output=True, text=True).stdout
    want = sha256_file(params_path)
    if f"params_sha256={want}" not in msg:
        raise PermissionError("tag 消息中的 params_sha256 与 params/B_frozen.json 不一致")

def unseal(enc_file: str, dest_dir: str):
    require_freeze_tag()
    pw = getpass.getpass("seal passphrase: ")
    tar_path = dest_dir.rstrip("/") + ".tar"
    _gpg(["--decrypt", "-o", tar_path, enc_file], pw)
    Path(dest_dir).mkdir(parents=True, exist_ok=True)
    with tarfile.open(tar_path) as t:
        t.extractall(dest_dir)
    Path(tar_path).unlink()
    audit("unseal", file=enc_file, sha256=sha256_file(enc_file))
```

- 流程：`split()` 产出 `sealed_stage/` → `seal_dir("work/sealed_stage", "work/sealed/P3.tar.gpg")`。
- B 冻结后：`unseal` → 用 `V_B` 匹配并建 P3 索引 → 删除解封目录。
- 只有 `open_block("P3")` 这一个入口能触碰 P3，见 §1.6。

### 1.5 步骤三：标题去重掩码（只对标签块）

只对 P2（回测 A 标签）和 P3（回测 B 标签）做，且在**整个标签窗口内**去重，不是按「同标题同年」。预印本在 2023、正式版在 2024 也会被去掉后者。

```python
import re, unicodedata, hashlib
import numpy as np

_KEEP = re.compile(r"[^0-9a-z\u4e00-\u9fff]+")

def title_key(t):
    s = _KEEP.sub("", unicodedata.normalize("NFKC", t or "").lower())
    if not s:
        return None
    return int.from_bytes(hashlib.blake2b(s.encode("utf-8"), digest_size=8).digest(), "big")

def dup_mask(docs_iter, n_docs: int) -> np.ndarray:
    """docs_iter 按 doc_id 升序（即年份升序）产出 (doc_id, rec)。保留窗口内最早一篇，其余标记 True。"""
    seen, mask = set(), np.zeros(n_docs, dtype=bool)
    for did, rec in docs_iter:
        k = title_key(rec.get("t"))
        if k is None:
            continue
        if k in seen:
            mask[did] = True
        else:
            seen.add(k)
    return mask
```

- 被标记的文档**不进位图**，但 `doc_id` 保持不变。
- 内存：P2 或 P3 单语言约百万量级的 8 字节哈希集合，几百 MB 内。
- 未覆盖的情形：训练块里的预印本与标签块里的正式版重复。若该概念对在预印本里已共现，训练期共现 ≠ 0，候选自动被排除，不需要额外处理。

### 1.6 步骤四：建索引（`build_index.py`）

输入：匹配器产出的 `(doc_id, np.ndarray[int32])`。数组是该篇论文**全量概念集合**去重后的 concept_id。

分两遍：先溢写到 256 个桶，再逐桶排序建位图。

```python
import numpy as np
from pathlib import Path
from pyroaring import BitMap
from common.manifest import Manifest, atomic_write, atomic_savez, guard

N_BUCKET = 256
PAIR = np.dtype([("c", "<i4"), ("d", "<u4")])
CHUNK_DOCS = 200_000

def run_spill(concept_sets, dup, tmp: Path):
    tmp.mkdir(parents=True, exist_ok=True)
    files = [open(tmp / f"spill_{b:03d}.bin", "wb") for b in range(N_BUCKET)]
    pending, n_pending = [], 0

    def flush():
        nonlocal pending, n_pending
        if not pending:
            return
        rec = np.concatenate(pending)
        b = rec["c"] % N_BUCKET
        order = np.argsort(b, kind="stable")
        rec, b = rec[order], b[order]
        cuts = np.searchsorted(b, np.arange(N_BUCKET + 1))
        for k in range(N_BUCKET):
            if cuts[k + 1] > cuts[k]:
                files[k].write(rec[cuts[k]:cuts[k + 1]].tobytes())
        pending, n_pending = [], 0
        guard()

    for did, cs in concept_sets:
        if dup is not None and dup[did]:
            continue
        if len(cs) == 0:
            continue
        r = np.empty(len(cs), PAIR)
        r["c"] = cs
        r["d"] = did
        pending.append(r)
        n_pending += 1
        if n_pending >= CHUNK_DOCS:
            flush()
    flush()
    for f in files:
        f.flush()
        f.close()

def finalize_bucket(tmp: Path, out: Path, b: int):
    raw = np.fromfile(tmp / f"spill_{b:03d}.bin", dtype=PAIR)
    blob, cid, off, ln, card = bytearray(), [], [], [], []
    if raw.size:
        raw = raw[np.lexsort((raw["d"], raw["c"]))]
        c, d = raw["c"], raw["d"]
        starts = np.flatnonzero(np.r_[True, c[1:] != c[:-1]])
        ends = np.r_[starts[1:], len(c)]
        for s, e in zip(starts, ends):
            bm = BitMap(d[s:e].tolist())          # 已排序且唯一
            bs = bm.serialize()
            cid.append(int(c[s])); off.append(len(blob)); ln.append(len(bs)); card.append(len(bm))
            blob += bs
    atomic_write(out / f"bucket_{b:03d}.roar", bytes(blob))
    atomic_savez(out / f"bucket_{b:03d}.npz",
                 cid=np.array(cid, np.int32), off=np.array(off, np.int64),
                 len=np.array(ln, np.int32), card=np.array(card, np.int32))

def build_block_index(man: Manifest, root: Path, vocab_id, lang, block,
                      concept_sets_factory, dup, params_hash, track, blocks_read):
    """concept_sets_factory：无参函数，返回 (doc_id, concept_ids) 迭代器（便于断点后重新调用）。"""
    prefix = f"idx/{vocab_id}/{lang}/{block}"
    tmp, out = root / "tmp" / prefix, root / prefix
    out.mkdir(parents=True, exist_ok=True)
    common = dict(track=track, params_hash=params_hash, vocab_id=vocab_id, lang=lang,
                  block=block, blocks_read=blocks_read)

    spill_unit = f"{prefix}/spill"
    if not man.done(spill_unit, params_hash):
        run_spill(concept_sets_factory(), dup, tmp)
        man.commit(spill_unit, sorted(tmp.glob("spill_*.bin")), stage="index_spill", **common)

    for b in range(N_BUCKET):
        unit = f"{prefix}/bucket_{b:03d}"
        if man.done(unit, params_hash, input_units=(spill_unit,)):
            continue
        finalize_bucket(tmp, out, b)
        man.commit(unit, [out / f"bucket_{b:03d}.roar", out / f"bucket_{b:03d}.npz"],
                   stage="index", input_units=(spill_unit,), **common)
    # 全部桶提交后才删溢写文件，之后重跑会因 spill 行存在但文件缺失而重做 spill
```

### 1.7 步骤五：加载与查询（`cooc_index.py`）

```python
import numpy as np
import multiprocessing as mp
from pathlib import Path
from pyroaring import BitMap
from common.seal import require_freeze_tag

class BlockIndex:
    def __init__(self, d: Path):
        self.bm = {}
        for b in range(256):
            meta = np.load(d / f"bucket_{b:03d}.npz")
            blob = (d / f"bucket_{b:03d}.roar").read_bytes()
            for c, o, n in zip(meta["cid"], meta["off"], meta["len"]):
                self.bm[int(c)] = BitMap.deserialize(blob[o:o + n])

def open_block(root: Path, vocab_id, lang, block) -> BlockIndex:
    if block == "P3":
        require_freeze_tag()                      # 唯一入口：冻结前 P3 打不开
    return BlockIndex(root / "idx" / vocab_id / lang / block)

class CooccurIndex:
    def __init__(self, blocks: dict):
        self.blocks = blocks

    @classmethod
    def open(cls, root, vocab_id, lang, use):
        return cls({u: open_block(Path(root), vocab_id, lang, u) for u in use})

    def df(self, c, use):
        return sum(len(self.blocks[u].bm[c]) for u in use if c in self.blocks[u].bm)

    def cooc(self, a, b, use) -> int:
        n = 0
        for u in use:
            bm = self.blocks[u].bm
            x, y = bm.get(a), bm.get(b)
            if x is not None and y is not None:
                n += x.intersection_cardinality(y)
        return n

    def is_zero(self, a, b, use) -> bool:
        for u in use:
            bm = self.blocks[u].bm
            x, y = bm.get(a), bm.get(b)
            if x is not None and y is not None and x.intersection_cardinality(y) > 0:
                return False
        return True

    def cooc_many(self, pairs: np.ndarray, use) -> np.ndarray:
        out = np.zeros(len(pairs), np.int32)
        for i in np.argsort(pairs[:, 0], kind="stable"):      # 同一个 a 连续访问，缓存友好
            out[i] = self.cooc(int(pairs[i, 0]), int(pairs[i, 1]), use)
        return out

_G = {}
def _init(root, vocab_id, lang, use):
    _G["ix"], _G["use"] = CooccurIndex.open(root, vocab_id, lang, use), use

def _work(chunk):
    return _G["ix"].cooc_many(chunk, _G["use"])

def cooc_parallel(pairs, root, vocab_id, lang, use, workers=4, chunk=200_000):
    order = np.argsort(pairs[:, 0], kind="stable")
    sp = pairs[order]
    parts = np.array_split(sp, max(1, len(sp) // chunk))
    with mp.Pool(workers, _init, (str(root), vocab_id, lang, tuple(use))) as p:
        res = np.concatenate(p.map(_work, parts))
    out = np.empty_like(res)
    out[order] = res
    return out
```

用法约束：

- 候选对的「训练期零共现」：回测 A 用 `use=("P1",)`，回测 B 用 `use=("P1","P2")`。
- 标签计数：A 用 `("P2",)`，B 用 `("P3",)`。正例 = 计数 ≥ 冻结的阈值。
- 内存：每个 worker 各自加载一份索引，预算 `workers × 单语言索引大小`。16GB 下英文 4 个 worker 一般够用，以实测为准。
- 速度：单次交集一般是微秒到亚毫秒级，取决于位图大小。用 §1.8 的测试 3 实测，再决定 worker 数。

### 1.8 索引自身的验收测试

1. **精确性（必须 100% 相等）**：取 20 万篇 P1 样本，用同一个 `build_block_index` 建索引，与暴力集合交集对比。
2. **封存闸门**：没有 `b-freeze` tag 时，`open_block(..., "P3")` 必须抛 `PermissionError`。
3. **吞吐基准**：随机 100 万个候选对，打印每秒交集数与峰值内存。
4. **泄漏量化（可写进报告）**：对「在 top-20 近似共现表里为 0」的随机 10 万对，统计全量口径下实际共现 >0 的比例。这个数字直接说明为什么必须回查全量。

```python
# tests/test_index_exact.py
from collections import defaultdict
import numpy as np
from common.seed import rng_for

def test_index_exact(tmp_path, sample_concept_sets):
    """sample_concept_sets: list[(doc_id, np.ndarray[int32])]，20 万篇，来自 P1。"""
    rng = rng_for("test/index_exact")
    inv = defaultdict(set)
    for did, cs in sample_concept_sets:
        for c in cs:
            inv[int(c)].add(did)
    ix = build_and_open(tmp_path, sample_concept_sets)         # 调 build_block_index + CooccurIndex.open
    concepts = np.array(sorted(inv))
    pairs = []
    for _ in range(5_000):                                      # 一半取自同一篇论文（必为正）
        did, cs = sample_concept_sets[int(rng.integers(len(sample_concept_sets)))]
        if len(cs) >= 2:
            a, b = rng.choice(cs, 2, replace=False)
            pairs.append((int(a), int(b)))
    for _ in range(5_000):                                      # 另一半随机取（多数为零）
        a, b = rng.choice(concepts, 2, replace=False)
        pairs.append((int(a), int(b)))
    for a, b in pairs:
        assert ix.cooc(a, b, ("P1",)) == len(inv[a] & inv[b])
```

---

## 2. 管线验证：五类测试

目的：在看到真实结论之前，证明管线、评价器与统计方法本身可信。

### 2.0 一处更正与一条规则风险

- **更正。** 我上一轮说「打乱年份后 lift 应回到约 1」，这不严谨。链接预测里「共同邻居越多越容易共现」是静态结构，随机切分后依然成立。正确口径是：
  - 打乱标签 → lift ≈ 1，检验的是评价器。
  - 打乱年份 → 增长率特征应回到 ≈ 1，而 AA 特征仍 > 1。
  - 真实切分 lift 减去打乱年份 lift，才是「时间特异增量」。
- **规则风险。** PREREG §0 声明「全部代码在窗口内编写」。下面这些脚本按字面都算代码。有两种处理：
  - 在窗口内写，约 1–2 小时，不涉及语料知识。
  - 在 PREREG §0 增列「数据无关通用工具」一项，在 H0 commit 里附这些脚本的哈希。其中 §2.2 的合成统计模拟不依赖语料，可以赛前跑。
  - 选哪种由你们决定，但必须在 H0 前写明，不能事后补。

### 2.1 测试清单

| # | 测试 | 通过标准 |
|---|---|---|
| T1 | 索引精确性（§1.8） | 1 万对完全相等 |
| T2 | 植入 + 预言机 / 反预言机 / 随机排序 | 见 §2.3 |
| T3 | 已知 lift 回收 + 功效模拟 | 覆盖率与功效见 §2.2 |
| T4 | 标签置换 + 年份置换 | 见 §2.4 |
| T5 | 金丝雀与块白名单审计 | 见 §3.5 |
| T6 | 时间安慰剂（≤2014 训练，2015–2018 标签） | 稳定性检验，不进主张分级，不得据此调参 |

### 2.2 统计核心：配对聚类 bootstrap + 已知 lift 模拟（`stats_core.py`）

**bootstrap 单元（这是我上一轮指出 PREREG 没定义的部分，建议原文写入）：**

- 采用 pigeonhole bootstrap（Owen 2007）：
  - 每次重采样给每个概念独立抽权重 `w_c ~ Poisson(1)`。
  - 一个概念对的权重 = `w_a × w_b`。
  - 我方与全部基线共用同一组概念权重（配对）。
- Top-K 固定，不在重采样内重新排序。理由：排序是训练数据的确定性函数，bootstrap 要刻画的是标签与概念抽样的波动。
- 基线点估计用 1000 次随机抽样均值。bootstrap 内部每次用前 100 次基线抽样，以控制算量。

```python
import numpy as np
from common.seed import rng_for

def lift_ci(a_ids, b_ids, y, ours_idx, base_idx, n_concepts, rng, n_boot=1000, inner=100):
    """
    a_ids, b_ids: int[Npool]  池内每对的两个概念，已重映射到 0..n_concepts-1
    y:            bool[Npool] 是否正例
    ours_idx:     int[K]      我方 Top-K 在池内的下标
    base_idx:     int[R, K]   基线 R 次抽样（R2 已满足 log-df 分桶与单概念≤5 次上限）
    """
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
    """
    把我方 Top-K 的标签改写成已知 lift = L 的伪标签，反复跑 lift_ci，测覆盖率与功效。
    hetero_k=None：对独立；hetero_k=1.0：概念级异质（Gamma 均值 1），检验聚类 bootstrap 是否稳健。
    """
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
            lo_ge15 += (lo >= 1.5); lo_ge20 += (lo >= 2.0); lo_ge30 += (lo >= 3.0)
        rows.append(dict(L=L, hetero_k=hetero_k, coverage=cover / n_sim, p_lo_gt_1=rej1 / n_sim,
                         p_lo_ge_1_5=lo_ge15 / n_sim, p_lo_ge_2_0=lo_ge20 / n_sim,
                         p_lo_ge_3_0=lo_ge30 / n_sim))
    return rows
```

通过标准：

- 对每个 L 与两种 `hetero_k`，`coverage ∈ [0.90, 0.99]`。
- L=1 时 `p_lo_gt_1 ≤ 0.08`。
- **强通过门槛自洽性检查：**
  - 看 L=3 行的 `p_lo_ge_3_0`。若 < 0.5，说明即使真实 lift 恰为 3，也有一半以上概率拿不到「CI 下界 ≥3.0」，强通过门槛实质不可达。
  - 此时要在 H0 前改 PREREG：降低强通过的下界，或提高 K，或承认强通过只是名义档。
  - 再看 `p_lo_ge_1_5`，它对应 H30 门「CI 下界 <1.5 即降级」的误伤率，也要写进报告。
- 模拟只重写我方 Top-K 的标签，R2 基线仍用真实标签。两者重叠极小，运行前断言 `len(set(ours_idx) & set(base_idx.ravel())) / K < 0.01`。

### 2.3 T2：植入测试与排序器极端测试

内存里给标签块位图加伪文档，**不写回磁盘**。

```python
# tests/test_plant_and_oracle.py
import numpy as np
from common.seed import rng_for

def add_fake_docs(ix_label, block, pair, k, next_id):
    for _ in range(k):
        for c in pair:
            ix_label.blocks[block].bm.setdefault(int(c), BitMap()).add(next_id)
        next_id += 1
    return next_id

def test_plant_and_oracle(ix_label, pool_pairs, n_docs_label, threshold=3, k_fake=3):
    rng = rng_for("test/plant")
    zero_in_label = pool_pairs[ix_label.cooc_many(pool_pairs, ("P2",)) == 0]
    planted = zero_in_label[rng.choice(len(zero_in_label), 500, replace=False)]
    nid = n_docs_label
    for pr in planted:
        nid = add_fake_docs(ix_label, "P2", pr, k_fake, nid)
    cnt = ix_label.cooc_many(planted, ("P2",))
    assert (cnt == k_fake).all()                       # 精确等于植入篇数

    y_all = ix_label.cooc_many(pool_pairs, ("P2",)) >= threshold
    is_pl = np.zeros(len(pool_pairs), bool)
    # 植入对在 pool 里的下标
    key = {tuple(p): i for i, p in enumerate(map(tuple, pool_pairs))}
    for p in map(tuple, planted):
        is_pl[key[p]] = True
    assert y_all[is_pl].all()                          # 植入的全部判为正例

    order_oracle = np.argsort(-is_pl.astype(float) + 1e-9 * rng.random(len(is_pl)))
    assert y_all[order_oracle[:500]].mean() == 1.0     # 预言机 P@500 = 1
    order_anti = np.argsort(is_pl.astype(float) + 1e-9 * rng.random(len(is_pl)))
    assert is_pl[order_anti[:500]].sum() == 0          # 反预言机一个植入对都不选
```

随机排序器应满足「CI 覆盖 1」：

```python
def test_random_ranker_covers_one(a_ids, b_ids, y, base_idx, n_concepts):
    cover = 0
    for s in range(100):
        rng = rng_for(f"test/random_ranker/s{s}")
        ours = rng.choice(len(y), base_idx.shape[1], replace=False)
        _, lo, hi = lift_ci(a_ids, b_ids, y, ours, base_idx, n_concepts, rng, n_boot=200, inner=50)
        cover += (lo <= 1.0 <= hi)
    assert cover >= 90
```

### 2.4 T4：置换实验

**标签置换（检验评价器）：**

```python
def test_label_permutation(a_ids, b_ids, y, ours_idx, base_idx, n_concepts):
    cover = 0
    for s in range(200):
        rng = rng_for(f"test/label_perm/s{s}")
        yp = rng.permutation(y)
        _, lo, hi = lift_ci(a_ids, b_ids, yp, ours_idx, base_idx, n_concepts, rng, n_boot=200, inner=50)
        cover += (lo <= 1.0 <= hi)
    assert cover / 200 >= 0.92
```

**年份置换（检验时间特异性，仅限 P1+P2 的 ≤2022 子样本，绝不碰 P3）：**

```python
def year_permutation_experiment(docs, run_backtest, params):
    """
    docs: list[(year, doc)]，英文，≤2022，约 100 万篇（只用非密封块）
    run_backtest(train, label, params, tag) -> {"full": (lift, lo, hi), "aa_only": (...), "growth_only": (...)}
       其中 train/label 是 list[(doc, year)]；词表、df、增长率特征全部由传入的 year 重新计算。
    """
    rng = rng_for("test/year_perm")
    years = np.array([d[0] for d in docs])
    out = {}
    for tag, ys in (("real", years), ("perm", rng.permutation(years))):
        train = [(d[1], int(y)) for d, y in zip(docs, ys) if y <= 2018]
        label = [(d[1], int(y)) for d, y in zip(docs, ys) if 2019 <= y <= 2022]
        out[tag] = run_backtest(train, label, params, tag)
    return out
```

判定与报告：

- `perm["growth_only"]` 的 lift CI 应包含 1，否则增长率特征有泄漏或实现错误。
- `perm["full"]` 的 lift 应明显低于 `real["full"]`。两者之差报告为「时间特异增量」。
- `perm["aa_only"]` > 1 是预期现象，如实报告，不作失败处理。
- 切分比例按真实的行数比例，保证 train/label 篇数与真实切分一致。

### 2.5 T6：时间安慰剂

- 训练 ≤2014，标签 2015–2018，用回测 A 调好的参数，不重调。
- 报告 lift 与 CI，用来说明效果在不同年代是否稳定。
- 使用规则：它是只读的稳定性检验。一旦据此改了参数，它就变成调参，作废。

---

## 3. Manifest 规范

### 3.1 文件与基本规则

- 位置：`work/manifest.jsonl`（追加写，一行一个 unit）。封存/解封事件另写 `work/audit.jsonl`。
- **unit** = 一组原子产出的文件（例如一个桶的 `.roar` + `.npz`）。同一 `unit` 出现多行时，最后一行生效。
- 写文件顺序：写 `*.tmp` → `fsync` → `os.replace` → 计算哈希 → 追加 manifest 行（`fsync`）。
- 崩溃恢复：
  - 阶段启动先删除所有 `*.tmp`。
  - manifest 末行若 JSON 不完整，丢弃。
  - 有文件但没有 manifest 行的 unit 视为未完成，重做。
- `Manifest.done()` 为真的条件：
  - 行存在且 `status == "complete"`。
  - `params_hash` 一致。
  - 上游 unit 的文件哈希指纹（`inputs_fp`）一致。
  - 所有文件存在且字节数一致。
- 全量校验（重算 SHA-256）只在三个时点执行：
  - 重大崩溃之后。
  - 回测 B 运行之前。
  - 提交材料之前。

### 3.2 字段表

| 字段 | 类型 | 必填 | 含义 / 规则 |
|---|---|---|---|
| `schema_version` | int | 是 | 当前为 1 |
| `unit` | str | 是 | 相对 `work/` 的逻辑路径，如 `idx/V_A/en/P1/bucket_017` |
| `stage` | str | 是 | 枚举：`split` `seal` `vocab` `match` `dup` `index_spill` `index` `graph` `candidates` `recheck` `features` `tune` `freeze` `label` `backtest` `baseline` `bootstrap` `product` `test` |
| `track` | str | 是 | `common` / `A` / `B` / `P`（产品）/ `test` |
| `status` | str | 是 | 仅 `complete`（未完成的不写行） |
| `files` | array | 是 | 每项 `{path, bytes, sha256, rows?}`，`path` 相对 `work/` |
| `params_hash` | str | 是 | 产生本 unit 的参数 JSON 的规范化 SHA-256；无参数时用 `"-"` |
| `input_units` | array | 是 | 上游 unit 名，可为空 |
| `inputs_fp` | str | 是 | 上游各文件 SHA-256 列表的规范化哈希；`done()` 用它判断上游是否变过 |
| `blocks_read` | array | 是 | 本 unit 读过的块，如 `["P1","P2"]`；不读语料则 `[]` |
| `vocab_id` | str? | 否 | `V_A` / `V_B` / `V_P` |
| `lang` | str? | 否 | `en` / `zh` |
| `block` | str? | 否 | `P1` / `P2` / `P3` |
| `year`、`bucket` | int? | 否 | 分区键 |
| `seed_names` | array | 是 | 本 unit 用过的 `rng_for` 名；不用随机则 `[]` |
| `code_commit` | str | 是 | `git rev-parse HEAD` |
| `code_dirty` | bool | 是 | 工作区是否有未提交修改；`track == "B"` 时必须为 `false`，否则拒绝提交 |
| `run_id` | str | 是 | 本次进程运行的 ID，对应 `work/runs/{run_id}.json` |
| `started_utc`、`finished_utc` | str | 是 | ISO 8601，UTC，精确到秒 |
| `secs` | float | 是 | 耗时 |
| `peak_rss_mb` | float | 是 | 进程内采样的峰值内存（由 `guard()` 更新） |
| `sealed` | bool | 是 | 文件是否为密文；P3 明文衍生物不得落盘到 `idx` 以外 |
| `notes` | str? | 否 | 简短备注，不放逻辑 |

**run 级文件** `work/runs/{run_id}.json`：

- `argv`、`python`、`platform`、`cpu_count`。
- `pip_freeze_sha256`、`env_PYTHONHASHSEED`。
- `master_seed`。
- `code_commit`、`code_dirty`。
- `started_utc`、`finished_utc`。

**回测 B 的专项要求**：

- B 的 run 文件另含 `freeze_tag`、`freeze_tag_target_commit` 和 `params_hash`（对应 `params/B_frozen.json`）。
- 运行日志存档路径写入 manifest 的 `files`。

### 3.3 实现（`common/manifest.py`）

```python
import datetime as dt, hashlib, json, os, subprocess, uuid
from pathlib import Path
import numpy as np
import psutil

SCHEMA_VERSION = 1
RUN_ID = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:6]
_PEAK_MB = [0.0]
_T0 = [dt.datetime.now(dt.timezone.utc)]

def utcnow():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")

def sha256_file(p, buf=1 << 22):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        while chunk := f.read(buf):
            h.update(chunk)
    return h.hexdigest()

def canonical_hash(obj):
    s = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(s.encode("utf-8")).hexdigest()

def _git(*a):
    return subprocess.run(["git", *a], capture_output=True, text=True).stdout.strip()

CODE_COMMIT = _git("rev-parse", "HEAD")
CODE_DIRTY = bool(_git("status", "--porcelain"))

def atomic_write(path, data: bytes):
    path = Path(path)
    tmp = Path(str(path) + ".tmp")
    with open(tmp, "wb") as f:
        f.write(data); f.flush(); os.fsync(f.fileno())
    os.replace(tmp, path)

def atomic_savez(path, **arrays):
    path = Path(path)
    tmp = Path(str(path) + ".tmp")
    with open(tmp, "wb") as f:
        np.savez(f, **arrays); f.flush(); os.fsync(f.fileno())
    os.replace(tmp, path)

def clean_tmp(root):
    for p in Path(root).rglob("*.tmp"):
        p.unlink()

def guard(min_free_gb=30, max_rss_gb=12.0, path="."):
    """在循环里定期调用：更新峰值内存；越线则写 PAUSE 并以 75 退出，由外层脚本等待后重启。"""
    rss = psutil.Process().memory_info().rss / 2**30
    _PEAK_MB[0] = max(_PEAK_MB[0], rss * 1024)
    free = psutil.disk_usage(path).free / 2**30
    if rss > max_rss_gb or free < min_free_gb:
        Path("PAUSE").write_text(f"rss={rss:.1f}G free={free:.1f}G\n")
        raise SystemExit(75)

class Manifest:
    def __init__(self, root):
        self.root = Path(root)
        self.path = self.root / "manifest.jsonl"
        self.rows = {}
        if self.path.exists():
            for line in self.path.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                try:
                    r = json.loads(line)
                except json.JSONDecodeError:
                    continue                                   # 崩溃留下的半行
                if "unit" in r:
                    self.rows[r["unit"]] = r

    def _fp(self, units):
        return canonical_hash([[f["sha256"] for f in self.rows[u]["files"]] for u in units])

    def done(self, unit, params_hash, input_units=()):
        r = self.rows.get(unit)
        if not r or r["status"] != "complete" or r["params_hash"] != params_hash:
            return False
        if any(u not in self.rows for u in input_units) or r["inputs_fp"] != self._fp(input_units):
            return False
        return all((self.root / f["path"]).exists()
                   and (self.root / f["path"]).stat().st_size == f["bytes"] for f in r["files"])

    def commit(self, unit, files, stage, track, params_hash, input_units=(), blocks_read=(),
               vocab_id=None, lang=None, block=None, year=None, bucket=None,
               seed_names=(), sealed=False, notes=None, rows=None):
        if track == "B" and CODE_DIRTY:
            raise RuntimeError("track B 要求工作区干净（code_dirty=false）")
        now = dt.datetime.now(dt.timezone.utc)
        fl = []
        for p in files:
            p = Path(p)
            fl.append({"path": str(p.relative_to(self.root)).replace("\\", "/"),
                       "bytes": p.stat().st_size, "sha256": sha256_file(p)})
        if rows is not None and fl:
            fl[0]["rows"] = rows
        row = {"schema_version": SCHEMA_VERSION, "unit": unit, "stage": stage, "track": track,
               "status": "complete", "files": fl, "params_hash": params_hash,
               "input_units": list(input_units), "inputs_fp": self._fp(input_units),
               "blocks_read": list(blocks_read), "vocab_id": vocab_id, "lang": lang,
               "block": block, "year": year, "bucket": bucket, "seed_names": list(seed_names),
               "code_commit": CODE_COMMIT, "code_dirty": CODE_DIRTY, "run_id": RUN_ID,
               "started_utc": _T0[0].isoformat(timespec="seconds"),
               "finished_utc": now.isoformat(timespec="seconds"),
               "secs": (now - _T0[0]).total_seconds(), "peak_rss_mb": round(_PEAK_MB[0], 1),
               "sealed": sealed, "notes": notes}
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
            f.flush(); os.fsync(f.fileno())
        self.rows[unit] = row
        _T0[0] = now                                           # 下一个 unit 的起点
        return row

def verify_all(man: Manifest):
    """全量重算哈希；返回不一致的 (unit, path) 列表。回测 B 之前必须跑，且必须为空。"""
    bad = []
    for u, r in man.rows.items():
        for f in r["files"]:
            p = man.root / f["path"]
            if not p.exists() or sha256_file(p) != f["sha256"]:
                bad.append((u, f["path"]))
    return bad
```

### 3.4 外层守护脚本（`run_stage.sh`）

```bash
#!/usr/bin/env bash
# 用法：./run_stage.sh python -m pipeline.build_index --vocab V_A --lang en
export PYTHONHASHSEED=0
while true; do
  "$@"; code=$?
  if [ "$code" -ne 75 ]; then exit "$code"; fi
  echo "[guard] paused ($(cat PAUSE 2>/dev/null))"
  while [ -e PAUSE ]; do sleep 30; done      # 人工处理磁盘/内存后删除 PAUSE 即继续
done
```

- 长跑期间值守的那个人负责看 `PAUSE` 和 `manifest.jsonl` 的最新行。
- 因为每个 unit 都能续跑，重启不会从头来。

### 3.5 块白名单审计（`audit_manifest.py`）

在回测 B 运行前、以及提交材料前各跑一次。它把「训练期代码不得读到标签期数据」从口头承诺变成可检查的事实。

```python
import datetime as dt, subprocess
from common.manifest import Manifest, verify_all

# (track, stage) -> 允许读取的块
ALLOWED_BLOCKS = {
    ("A", "vocab"): {"P1"}, ("A", "match"): {"P1", "P2"}, ("A", "index"): {"P1", "P2"},
    ("A", "graph"): {"P1"}, ("A", "candidates"): {"P1"}, ("A", "features"): {"P1"},
    ("A", "recheck"): {"P1"}, ("A", "label"): {"P2"}, ("A", "tune"): {"P1", "P2"},
    ("B", "vocab"): {"P1", "P2"}, ("B", "match"): {"P1", "P2", "P3"},
    ("B", "index"): {"P1", "P2", "P3"}, ("B", "graph"): {"P1", "P2"},
    ("B", "candidates"): {"P1", "P2"}, ("B", "features"): {"P1", "P2"},
    ("B", "recheck"): {"P1", "P2"}, ("B", "label"): {"P3"},
    ("B", "backtest"): {"P1", "P2", "P3"},
}

def freeze_time():
    out = subprocess.run(["git", "for-each-ref", "--format=%(creatordate:iso-strict)",
                          "refs/tags/b-freeze"], capture_output=True, text=True).stdout.strip()
    return dt.datetime.fromisoformat(out) if out else None

def audit(man: Manifest):
    bad, ft = [], freeze_time()
    for u, r in man.rows.items():
        allowed = ALLOWED_BLOCKS.get((r["track"], r["stage"]))
        if allowed is not None and not set(r["blocks_read"]) <= allowed:
            bad.append((u, "读取了白名单之外的块", r["blocks_read"]))
        if "P3" in r["blocks_read"]:
            if ft is None or dt.datetime.fromisoformat(r["started_utc"]) < ft:
                bad.append((u, "P3 在冻结 tag 之前被读取", r["started_utc"]))
        if r["track"] == "B" and r["code_dirty"]:
            bad.append((u, "B 轨 unit 的工作区不干净", ""))
    for u, p in verify_all(man):
        bad.append((u, "文件哈希不一致", p))
    return bad

if __name__ == "__main__":
    bad = audit(Manifest("work"))
    for b in bad:
        print(b)
    raise SystemExit(1 if bad else 0)
```

- T5 金丝雀：往 P2 的伪文档里植入一个不在词表里的概念 `CANARY_Z`，让它与 10 个真实概念共现。断言：`CANARY_Z` 不出现在 `V_A` 词表、候选池和任何 Top-K 里。
- 若 `V_A` 的 manifest 行 `blocks_read` 含 `P2`，审计必须报错。可以故意造一行来验证审计本身会报错。

---

## 4. 建议实施顺序与验收

| 序 | 内容 | 验收 |
|---|---|---|
| 1 | 拆分 + 封存 + 闸门（§1.3、§1.4） | `open_block("P3")` 在无 tag 时抛错；`split_counts.json` 存在 |
| 2 | manifest 与 guard（§3） | 杀进程再重启，`done()` 能正确跳过已完成的 unit |
| 3 | 去重掩码 + 位图索引（§1.5–§1.7） | T1 精确性 100%，吞吐与内存已记录 |
| 4 | `stats_core.py` + T2/T3/T4 | 覆盖率、功效表已出；强通过门槛自洽性已判 |
| 5 | 与管线对接：泄漏量化（§1.8-4）、T5 | 审计无报错；泄漏比例已记录 |
| 6 | 回测 A 之后：T6 时间安慰剂 | 只报告，不调参 |

---

## 5. 需要同步修订 PREREG / 任务书的地方

1. **P3 计数例外**：拆分同一遍允许统计 2023–2025 的各年行数与空值数，只计数、不检视内容；V1/V2/V3 对 P3 的内容级操作取消。
2. **bootstrap 定义**：写入 pigeonhole bootstrap（概念权重 Poisson(1)、对权重 `w_a·w_b`、我方与基线共用权重、Top-K 固定、bootstrap 内基线用前 100 次抽样）。
3. **标题去重口径**：按整个标签窗口去重，不是按年份。
4. **匹配遍数**：任务书第三节耗时表按 `V_A`、`V_B`、`V_P` 三套词表重排。
5. **强通过门槛**：按 §2.2 的功效模拟结果决定是否调整。
6. **窗口内代码规则**：§2.0 的二选一，在 H0 前写明。
7. **种子**：`MASTER_SEED` 写入 PREREG。
8. **审计**：把 `audit_manifest.py` 零报错列为回测 B 运行的前置条件。
