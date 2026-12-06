"""《缺口》管线公共件：种子、口径、路径守护、标题归一化、哈希与 manifest。

规则来源：PREREG.md（冻结）与《实现方案》§0.4/§3。回测/打分核心只用计数与图，
不调用任何大模型（PREREG §7）。
"""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from pathlib import Path

import numpy as np

MASTER_SEED = 20261205  # PREREG 注册参数表：MASTER_SEED = 20261205

# 站点口径条（site/README.md 固定事实，原文一字不改）
CALIBRE = "在本库 952 万篇论文标题与摘要中未检出共现。"

# PREREG §8 单卡缺口声明模板（数字以图内实际篇数替换）
GAP_STATEMENT = (
    "在本语料（{n} 篇{lang_name}论文，截至 2025 年，OpenAlex / Crossref / Europe PMC "
    "三源合并）中，检索到 {a} 与 {b} 共现 0 篇"
)

SEALED_PATTERNS = re.compile(r"(sealed|\.gpg$|p3_sealed|P3_)", re.IGNORECASE)


class SealedInputError(RuntimeError):
    """输入路径命中封存特征（P3 密封件）时抛出。B 冻结前任何 unit 禁读 P3。"""


def rng_for(name: str) -> np.random.Generator:
    """实现方案 §0.4：同一 name 永远同一随机流，不同 name 独立。

    全管线禁用全局随机（import random / np.random.seed 等），只用本函数。
    """
    h = int.from_bytes(hashlib.sha256(name.encode("utf-8")).digest()[:8], "big")
    return np.random.Generator(np.random.PCG64(np.random.SeedSequence([MASTER_SEED, h])))


def guard_input_path(path: str | Path, *, allow_sealed: bool = False) -> Path:
    """封存守护：路径含 sealed/.gpg/p3_sealed/P3_ 特征即拒绝（按路径判定）。

    B 冻结后解封 P3 须显式传 allow_sealed=True，且调用方必须在 manifest 中
    记录冻结 tag；默认一律拒绝，宁可误拦不可误读。
    """
    p = Path(path)
    if not allow_sealed and SEALED_PATTERNS.search(str(p)):
        raise SealedInputError(
            f"拒绝读取疑似封存输入：{p}（B 冻结前禁读 P3；解封须显式 allow_sealed 并记录冻结 tag）"
        )
    return p


def sha256_file(path: str | Path, prefix: int | None = None) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    digest = h.hexdigest()
    return digest[:prefix] if prefix else digest


def normalize_title(t: str) -> str:
    """PREREG 参数表附注：小写、全半角统一（NFKC）、去标点与空白、去首尾空格。

    实现：NFKC → lower → 仅保留字母/数字/CJK 字符（标点与空白一并去除）。
    """
    if not t:
        return ""
    s = unicodedata.normalize("NFKC", t).lower()
    return "".join(ch for ch in s if ch.isalnum())


def block_of_year(y: int) -> str:
    """PREREG §1 分区：P1 ≤2018 / P2 2019–2022 / P3 2023–2025 / P0 其余。"""
    if y is None or y < 0:
        return "P0"
    if y <= 2018:
        return "P1"
    if y <= 2022:
        return "P2"
    if y <= 2025:
        return "P3"
    return "P0"


def write_json(obj, path: str | Path) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")
    return p


def append_manifest(manifest_path: str | Path, record: dict) -> None:
    p = Path(manifest_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
