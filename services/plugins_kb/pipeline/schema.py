"""Pydantic schema 与枚举映射（AU-07，对齐 DES-04 contracts/plugin.schema.json v1）。"""
from __future__ import annotations

import hashlib
import re
import unicodedata
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

TopCategory = Literal["effect", "instrument", "effect_midi_utility", "other"]
Category = Literal[
    "eq", "comp", "reverb", "delay", "modulation", "saturation", "pitch", "filter",
    "multi_fx", "synth", "sampler", "utility", "meter", "midi", "other",
]
LicenseStatus = Literal["free", "trial", "commercial", "subscription", "bundle", "discontinued", "unknown"]
SourceType = Literal["manual", "official", "vendor", "community"]
Status = Literal["active", "discontinued", "renamed", "unknown"]
QualityFlag = Literal["missing_url", "ambiguous_vendor", "duplicate_name", "needs_review", "stale", "missing_license"]
ReviewState = Literal["pending", "verified", "stale", "quarantined"]
QuarantineReason = Literal[
    "missing_required_field", "invalid_url", "enum_out_of_range", "duplicate_conflict",
    "ambiguous_vendor", "name_vendor_mismatch", "evidence_too_long", "no_usable_url_top200",
]

# ---- 源 CSV 列 → 枚举映射（ADR-0008 §8）----
TOP_CATEGORY_MAP: dict[str, str] = {
    "效果器": "effect",
    "音源": "instrument",
    "效果器(MIDI辅助)": "effect_midi_utility",
}

CATEGORY_MAP: dict[str, str] = {
    "混响": "reverb",
    "压缩": "comp",
    "多效果": "multi_fx",
    "均衡与滤波": "eq",
    "采样乐器体系 (Acoustic & Drum Samplers)": "sampler",
    "饱和染色": "saturation",
    "调制与音高": "modulation",
    "延迟": "delay",
    "合成器·模拟与波表": "synth",
    "立体声与声像": "utility",
    "分析与工具": "meter",
    "鼓与打击": "sampler",
    "前级与音箱": "saturation",
    "Multi-FX, Glitch & Creative (创意多效果与声音设计)": "multi_fx",
    "Lo-Fi/位深": "saturation",
    "音色·采样回放": "sampler",
    "System & Utilities (系统与实用工具)": "utility",
    "Distortion, Saturation & Lo-Fi (失真/饱和/低保真)": "saturation",
    "Dynamics & Transient (动态与瞬态)": "comp",
    "电子合成体系 (Synthesis & Modeling)": "synth",
    "人声处理": "other",
    "铺底与氛围": "other",
    "MIDI 与作曲": "midi",
    "Modulation & Pitch (调制与音高)": "modulation",
    "Filters & EQ (滤波与均衡)": "eq",
    "键盘与钢琴": "sampler",
    "算法与MIDI创作体系 (Algorithmic & MIDI)": "midi",
    "失真与过载": "saturation",
    "Dedicated & Amp Sim (专用处理与音箱通道条)": "saturation",
    "Stereo & Spatial (立体声与声像)": "utility",
    "限制与门限": "comp",
    "通道条": "multi_fx",
    "音色·多引擎与特殊": "sampler",
    "Time & Delay (时间与延迟)": "delay",
    "Analysis & Metering (分析与音频计量)": "meter",
    "氛围与实验音景体系 (Atmospheric & Soundscape)": "other",
    "吉他与贝斯": "sampler",
    "Space & Reverb (空间与混响)": "reverb",
    "复古模拟合成": "synth",
}

STATUS_MAP_ACTIVE = {"已更新"}
STATUS_MAP_DISCONTINUED_PREFIX = ("已清退", "已删除", "已从库移除", "重复条目")

_WS_RE = re.compile(r"\s+")
_NON_WORD_RE = re.compile(r"[^0-9a-z\u4e00-\u9fff]+")
_TAG_JUNK_RE = re.compile(r"[★☆★\s]+")


class Plugin(BaseModel):
    """单条插件记录。字段/枚举与 contracts/plugin.schema.json 的 $defs.Plugin 一一对应。

    注：schema 文件的 allOf（official_url|source_url 至少一个）在 Top200 完整率门禁里强制，
    主表允许缺 URL 的行存在并带 quality_flags=["missing_url"]（ADR-0008 §4：missing_url 是标记不是 quarantine）。
    """

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    plugin_id: str = Field(pattern=r"^[a-z0-9]+(-[a-z0-9]+)*$")
    name: str = Field(min_length=1, max_length=120)
    vendor: str = Field(min_length=1, max_length=80)
    product_line: str | None = Field(default=None, max_length=80)
    top_category: TopCategory
    category: Category
    tags: list[str] = Field(default_factory=list, max_length=8)
    platforms: list[Literal["win", "mac", "linux"]] = Field(default_factory=list)
    formats: list[Literal["VST2", "VST3", "AU", "AAX", "CLAP"]] = Field(default_factory=list)
    license_status: LicenseStatus
    official_url: str | None = Field(default=None, pattern=r"^https?://")
    source_url: str | None = Field(default=None, pattern=r"^https?://")
    source_type: SourceType
    evidence_note: str | None = Field(default=None, max_length=200)
    price_note: str | None = Field(default=None, max_length=80)
    price_checked_at: str | None = None
    status: Status
    last_verified_at: str | None = None
    review_state: ReviewState = "pending"
    quality_flags: list[QualityFlag] = Field(default_factory=list)
    dataset_version: str = Field(pattern=r"^\d{4}\.\d{2}\.\d+$")
    legacy_ref: str | None = None
    legacy_db_id: str | None = None


class QuarantineRecord(BaseModel):
    reason: QuarantineReason
    source_row: int = Field(ge=1, description="原 CSV 行号（含表头行=1）")
    raw: dict
    detail: str | None = Field(default=None, max_length=200)
    detected_at: str


# ---- 归一化工具 ----
def normalize(text: str | None) -> str:
    """NFKC → 小写 → 去掉非 [0-9a-z CJK] 字符。"""
    s = unicodedata.normalize("NFKC", text or "").lower()
    return _NON_WORD_RE.sub("", s)


def dedupe_key(name: str, vendor: str, formats: list[str] | tuple[str, ...] = ()) -> str:
    """sha1(normalize(name)|normalize(vendor)|sorted formats) 前 16 位 hex（ADR-0008 §3）。"""
    payload = f"{normalize(name)}|{normalize(vendor)}|{','.join(sorted(formats))}"
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()[:16]


_ASCII_SLUG_RE = re.compile(r"[^0-9a-z]+")


def slug_part(text: str) -> str:
    """plugin_id 的一段：只保留 ASCII 小写字母数字（用 - 连接，符合 ^[a-z0-9]+(-[a-z0-9]+)*$）；
    全中文/空串时退化用哈希前缀，保证确定性。"""
    s = unicodedata.normalize("NFKC", text or "").lower()
    s = _ASCII_SLUG_RE.sub("-", s).strip("-")[:40].strip("-")
    if s:
        return s
    return "x" + hashlib.sha1(normalize(text).encode("utf-8")).hexdigest()[:8]


def map_category(raw: str | None) -> tuple[str, bool]:
    """返回 (category, mapped)。未命中 → 'other'（不 quarantine，但打 needs_review 标记）。"""
    key = (raw or "").strip()
    if key in CATEGORY_MAP:
        return CATEGORY_MAP[key], True
    return "other", False


def map_status(raw: str | None) -> str:
    s = (raw or "").strip()
    if s in STATUS_MAP_ACTIVE:
        return "active"
    if s.startswith(STATUS_MAP_DISCONTINUED_PREFIX):
        return "discontinued"
    return "unknown"
