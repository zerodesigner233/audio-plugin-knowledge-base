"""清洗规则（AU-07）：CSV 行 → Plugin + QuarantineRecord + 统计（对齐 ADR-0008 §3/§4/§8）。"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import urlparse

from pydantic import ValidationError

from .schema import (
    TOP_CATEGORY_MAP,
    Plugin,
    QuarantineRecord,
    dedupe_key,
    map_category,
    map_status,
    slug_part,
)

_URL_CAPTURE = re.compile(r"官网\s*([^\s；;，,]+)")
_DOMAIN_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9\-]*[A-Za-z0-9])?(?:\.[A-Za-z0-9\-]+)*\.[A-Za-z]{2,}(?:/.*)?$")
_STAR_RE = re.compile(r"^[★☆\s]+")
_TAG_SPLIT = re.compile(r"[/、;；,，]")
_FREE_RE = re.compile(r"免费|\bfree\b", re.IGNORECASE)

MAX_EVIDENCE_RAW = 400  # 原文超过 400 字直接 quarantine（evidence_too_long）；200–400 截断到 200


def extract_official_url(note: str | None) -> tuple[str | None, str]:
    """从 备注 的“官网 xxx”提取 official_url。返回 (url|None, 'ok'|'none'|'invalid')。"""
    m = _URL_CAPTURE.search(note or "")
    if not m:
        return None, "none"
    token = m.group(1).strip().rstrip("。.;；")
    if " " in token:
        return None, "invalid"
    low = token.lower()
    if low.startswith(("http://", "https://")):
        u = urlparse(token)
        if u.scheme in ("http", "https") and u.netloc and "." in u.netloc:
            return token, "ok"
        return None, "invalid"
    if low.startswith("www."):
        return ("https://" + token, "ok") if _DOMAIN_RE.match(token[4:]) or _DOMAIN_RE.match(token) else (None, "invalid")
    if _DOMAIN_RE.match(token):
        return "https://" + token, "ok"
    if "http" in low or "/" in token:
        return None, "invalid"
    return None, "none"


def parse_tags(raw: str | None) -> list[str]:
    text = _STAR_RE.sub("", raw or "").strip()
    if not text:
        return []
    out: list[str] = []
    for part in _TAG_SPLIT.split(text):
        p = part.strip()[:24]
        if p and p not in out:
            out.append(p)
    return out[:8]


@dataclass
class CleanResult:
    plugins: list[Plugin] = field(default_factory=list)
    quarantine: list[QuarantineRecord] = field(default_factory=list)
    stats: dict = field(default_factory=dict)


def _q(reason: str, source_row: int, raw: dict, detail: str, detected_at: str) -> QuarantineRecord:
    return QuarantineRecord(reason=reason, source_row=source_row, raw=raw, detail=detail[:200], detected_at=detected_at)


def _clean_one(row: dict, idx: int, *, dataset_version: str, verified_at: str, detected_at: str):
    """返回 ("plugin", draft, key) 或 ("quarantine", QuarantineRecord)。"""
    src_row = idx + 2  # CSV 第 1 行是表头
    raw = {k: row.get(k, "") for k in row}
    name = (row.get("插件名称") or "").strip()
    vendor = (row.get("厂商") or "").strip()
    if not name:
        return "quarantine", _q("missing_required_field", src_row, raw, "插件名称为空", detected_at)
    if not vendor:
        return "quarantine", _q("ambiguous_vendor", src_row, raw, "厂商为空（无法确认归属）", detected_at)

    raw_top = (row.get("顶层分类") or "").strip()
    top = TOP_CATEGORY_MAP.get(raw_top)
    if top is None:
        return "quarantine", _q("enum_out_of_range", src_row, raw, f"顶层分类={raw_top!r} 不在枚举", detected_at)

    raw_cat = (row.get("体系二_声学功能类别") or "").strip()
    cat, mapped = map_category(raw_cat)

    evidence_raw = (row.get("官网定位") or "").strip() or (row.get("备注") or "").strip()
    if len(evidence_raw) > MAX_EVIDENCE_RAW:
        return "quarantine", _q("evidence_too_long", src_row, raw, f"官网定位/备注 {len(evidence_raw)} 字 > {MAX_EVIDENCE_RAW}", detected_at)
    evidence = evidence_raw[:200] if evidence_raw else None

    url, url_state = extract_official_url(row.get("备注") or "")
    if url_state == "invalid":
        return "quarantine", _q("invalid_url", src_row, raw, f"官网字段不是合法 URL: {_URL_CAPTURE.search(row.get('备注') or '').group(1)[:80]}", detected_at)

    flags: list[str] = []
    if url_state == "none":
        flags.append("missing_url")
    if not mapped:
        flags.append("needs_review")

    combined = " ".join([row.get("备注") or "", row.get("评价与使用建议") or "", row.get("官网定位") or ""])
    license_status = "free" if _FREE_RE.search(combined) else "unknown"
    if license_status == "unknown":
        flags.append("missing_license")

    status = map_status(row.get("状态"))
    draft = {
        "name": name[:120],
        "vendor": vendor[:80],
        "product_line": ((row.get("细分特性(原二级)") or "").strip() or None),
        "top_category": top,
        "category": cat,
        "tags": parse_tags(row.get("具体功能(原三级)")),
        "platforms": [],
        "formats": [],
        "license_status": license_status,
        "official_url": url,
        "source_url": None,
        "source_type": "manual",
        "evidence_note": evidence,
        "price_note": None,
        "price_checked_at": None,
        "status": status,
        "last_verified_at": verified_at if (url or evidence) else None,
        "review_state": "verified" if (url and evidence and status == "active") else "pending",
        "quality_flags": flags,
        "dataset_version": dataset_version,
        "legacy_ref": ((row.get("序号") or "").strip() or None),
        "legacy_db_id": ((row.get("db_id") or "").strip() or None),
    }
    return "plugin", draft, dedupe_key(name, vendor)


def clean_rows(
    rows: list[dict],
    *,
    dataset_version: str,
    verified_at: str,
    detected_at: str,
) -> CleanResult:
    """全部行 → 去重/quarantine → 赋 plugin_id → Plugin 校验。"""
    res = CleanResult()
    seen: dict[str, dict] = {}
    kept: list[dict] = []
    merged = 0
    for idx, row in enumerate(rows):
        out = _clean_one(row, idx, dataset_version=dataset_version, verified_at=verified_at, detected_at=detected_at)
        if out[0] == "quarantine":
            res.quarantine.append(out[1])
            continue
        _, draft, key = out
        if key in seen:
            first = seen[key]
            if first["category"] != draft["category"] or first["top_category"] != draft["top_category"]:
                res.quarantine.append(
                    _q(
                        "duplicate_conflict",
                        idx + 2,
                        {k: (row.get(k) or "") for k in row},
                        f"与第 {first['_row']} 行同 dedupe_key({key}) 但 category/top_category 不同: "
                        f"{first['category']} vs {draft['category']}",
                        detected_at,
                    )
                )
                continue
            merged += 1
            if "duplicate_name" not in first["quality_flags"]:
                first["quality_flags"].append("duplicate_name")
            continue
        draft["_row"] = idx + 2
        seen[key] = draft
        kept.append(draft)

    used_ids: set[str] = set()
    for draft in kept:
        base = f"{slug_part(draft['vendor'])}-{slug_part(draft['name'])}"
        pid, n = base, 1
        while pid in used_ids:
            n += 1
            pid = f"{base}-{n}"
        used_ids.add(pid)
        draft["plugin_id"] = pid
        src_row = int(draft.pop("_row", 1) or 1)
        try:
            res.plugins.append(Plugin(**draft))
        except ValidationError as exc:  # 结构性错误才进 quarantine（正常数据不该走到这里）
            res.quarantine.append(
                _q("missing_required_field", src_row, {"plugin_id": pid, "name": draft.get("name")},
                   f"schema 校验失败: {exc.errors()[0].get('msg')}", detected_at)
            )
    res.stats = {
        "rows_in": len(rows),
        "plugins": len(res.plugins),
        "quarantined": len(res.quarantine),
        "merged_duplicates": merged,
    }
    return res
