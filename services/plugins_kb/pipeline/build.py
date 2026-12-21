"""构建入口（AU-07）：pluggins CSV → 清洗 → Top200 + quarantine + manifest（确定性、可复算 hash）。

产物（默认 services/plugins_kb/data/）：
  plugins_all.json / plugins_all.csv      清洗后主表（去重）
  plugins_top200.json / plugins_top200.csv Top200（效果器按原序前 200）
  quarantine.jsonl                         坏数据（带原因）
  manifest.json                            计数 + 输入 hash + 输出 hash + version

用法：D:/python/python.exe -m pipeline.build --out data
（cwd = services/plugins_kb；或用环境变量 HERMES_PLUGINS_CSV 指定输入 CSV）
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import os
from datetime import UTC, datetime
from pathlib import Path

from .clean import clean_rows
from .schema import Plugin, QuarantineRecord, dedupe_key

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CSV_PATH = Path(os.environ.get("HERMES_PLUGINS_CSV", r"D:/Hermes/work/plugin_chains/plugins_optimized-verified.csv"))
DEFAULT_DATASET_VERSION = "2026.12.1"
DEFAULT_VERIFIED_AT = "2026-12-20"

CSV_COLUMNS = [
    "plugin_id", "name", "vendor", "product_line", "top_category", "category", "license_status",
    "official_url", "evidence_note", "status", "last_verified_at", "review_state", "quality_flags",
    "dataset_version", "legacy_ref",
]

TOP200_REQUIRED_FIELDS = (
    "name", "vendor", "category", "license_status", "official_url_or_source_url", "source_type", "status", "last_verified_at",
)


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _plugin_json_bytes(plugins: list[Plugin]) -> bytes:
    payload = [p.model_dump() for p in sorted(plugins, key=lambda p: p.plugin_id)]
    return (json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")


def _plugin_csv_bytes(plugins: list[Plugin]) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(CSV_COLUMNS)
    for p in sorted(plugins, key=lambda p: p.plugin_id):
        d = p.model_dump()
        d["quality_flags"] = ";".join(d["quality_flags"])
        w.writerow(["" if d[c] is None else d[c] for c in CSV_COLUMNS])
    return buf.getvalue().encode("utf-8")


def _quarantine_bytes(records: list[QuarantineRecord]) -> bytes:
    lines = [
        json.dumps(r.model_dump(), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        for r in sorted(records, key=lambda r: (r.source_row, r.reason))
    ]
    return ("\n".join(lines) + ("\n" if lines else "")).encode("utf-8")


def _is_complete(p: Plugin) -> bool:
    checks = {
        "name": bool(p.name),
        "vendor": bool(p.vendor),
        "category": bool(p.category),
        "license_status": bool(p.license_status),
        "official_url_or_source_url": bool(p.official_url or p.source_url),
        "source_type": bool(p.source_type),
        "status": bool(p.status),
        "last_verified_at": bool(p.last_verified_at),
    }
    return all(checks.values())


def build(
    csv_path: str | os.PathLike | None = None,
    out_dir: str | os.PathLike | None = None,
    *,
    dataset_version: str = DEFAULT_DATASET_VERSION,
    generated_at: str | None = None,
    verified_at: str = DEFAULT_VERIFIED_AT,
    top_n: int = 200,
    write: bool = True,
) -> dict:
    """构建并（可选）写盘；返回 manifest dict。"""
    csv_path = Path(csv_path) if csv_path else DEFAULT_CSV_PATH
    out_dir = Path(out_dir) if out_dir else ROOT / "data"
    generated_at = generated_at or datetime.now(UTC).isoformat(timespec="seconds")

    raw_bytes = csv_path.read_bytes()
    rows = list(csv.DictReader(io.StringIO(raw_bytes.decode("utf-8-sig"))))
    clean = clean_rows(rows, dataset_version=dataset_version, verified_at=verified_at, detected_at=verified_at)
    plugins = clean.plugins
    quarantine = list(clean.quarantine)

    # 去重后主表重复必须为 0（用 dedupe_key 再算一遍作为门禁断言）
    keys = [dedupe_key(p.name, p.vendor) for p in plugins]
    if len(set(keys)) != len(keys):
        raise AssertionError("去重后主表仍有重复 dedupe_key（pipeline bug）")

    # Top200：效果器按原序（CSV 序号顺序）前 top_n 条；无可用 URL 的进 quarantine(no_usable_url_top200)
    effects = [p for p in plugins if p.top_category == "effect"]
    top = effects[:top_n]
    top_ok: list[Plugin] = []
    for p in top:
        if p.official_url or p.source_url:
            top_ok.append(p)
        else:
            _digits = "".join(ch for ch in (p.legacy_ref or "") if ch.isdigit())
            quarantine.append(
                QuarantineRecord(
                    reason="no_usable_url_top200",
                    source_row=int(_digits) if _digits else 1,
                    raw={"plugin_id": p.plugin_id, "name": p.name, "legacy_ref": p.legacy_ref},
                    detail="Top200 范围内 official_url 与 source_url 均为空",
                    detected_at=verified_at,
                )
            )
    complete = sum(1 for p in top_ok if _is_complete(p))
    denom = min(top_n, len(effects)) or top_n  # 效果器不足 200 时按实际条数算完整率
    completeness = round(complete / denom, 4) if denom else 0.0

    outputs: dict[str, bytes] = {
        "plugins_all.json": _plugin_json_bytes(plugins),
        "plugins_all.csv": _plugin_csv_bytes(plugins),
        "plugins_top200.json": _plugin_json_bytes(top_ok),
        "plugins_top200.csv": _plugin_csv_bytes(top_ok),
        "quarantine.jsonl": _quarantine_bytes(quarantine),
    }
    manifest = {
        "schema_version": "v1",
        "dataset_version": dataset_version,
        "generated_at": generated_at,
        "counts": {
            "plugins_total": len(plugins),
            "rows_in": len(rows),
            "top200": len(top_ok),
            "effect_rows_available": len(effects),
            "verified": sum(1 for p in plugins if p.review_state == "verified"),
            "stale": sum(1 for p in plugins if p.review_state == "stale"),
            "pending": sum(1 for p in plugins if p.review_state == "pending"),
            "quarantined": len(quarantine),
            "quarantined_rows": len(clean.quarantine),
            "merged_duplicates": clean.stats.get("merged_duplicates", 0),
            "top200_complete_fields": complete,
            "top200_completeness": completeness,
            "top200_no_url": len(top) - len(top_ok),
            "license_unknown": sum(1 for p in plugins if p.license_status == "unknown"),
        },
        "input_hashes": {csv_path.name: _sha256(raw_bytes)},
        "outputs": {name: _sha256(data) for name, data in sorted(outputs.items())},
    }
    if write:
        out_dir.mkdir(parents=True, exist_ok=True)
        for name, data in outputs.items():
            (out_dir / name).write_bytes(data)
        (out_dir / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
    return manifest


def main() -> int:
    ap = argparse.ArgumentParser(description="B2 plugins KB clean pipeline (AU-07)")
    ap.add_argument("--csv", default=str(DEFAULT_CSV_PATH))
    ap.add_argument("--out", default=str(ROOT / "data"))
    ap.add_argument("--version", default=DEFAULT_DATASET_VERSION)
    ap.add_argument("--verified-at", default=DEFAULT_VERIFIED_AT)
    args = ap.parse_args()
    m = build(args.csv, args.out, dataset_version=args.version, verified_at=args.verified_at)
    print(json.dumps(m["counts"], ensure_ascii=False, indent=2))
    print("outputs:", json.dumps(m["outputs"], ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
