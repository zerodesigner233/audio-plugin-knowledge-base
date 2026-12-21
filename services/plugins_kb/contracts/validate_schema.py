#!/usr/bin/env python3
"""DES-04 契约校验：plugin.schema.json 结构自洽 + ADR-0008 覆盖所有 quarantine 原因码 + 源 CSV 现状核对。

用法：D:/python/python.exe services/plugins_kb/contracts/validate_schema.py
"""
from __future__ import annotations

import csv
import json
import pathlib

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[2]
SCHEMA = json.loads((HERE / "plugin.schema.json").read_text(encoding="utf-8"))
ADR = (ROOT / "docs" / "adr" / "0008-plugins-kb-schema.md").read_text(encoding="utf-8")
CSV_PATH = pathlib.Path(r"D:/Hermes/work/plugin_chains/plugins_optimized-verified.csv")


def main() -> int:
    errs: list[str] = []
    enums = SCHEMA["x-hermes-enums"]
    defs = SCHEMA["$defs"]

    # 1) required 字段都在 properties 里
    for name in ("Plugin", "Chain", "Step", "QuarantineRecord"):
        node = defs[name]
        props = set(node["properties"])
        for req in node.get("required", []):
            if req not in props:
                errs.append(f"{name}: required 字段 {req} 不在 properties")

    # 2) 属性里的 enum 必须与 x-hermes-enums 同名清单一致
    reverse = {
        "top_category": enums["top_category"], "category": enums["category"], "license_status": enums["license_status"],
        "source_type": enums["source_type"], "status": enums["status"], "review_state": enums["review_state"],
    }
    p = defs["Plugin"]["properties"]
    for field, expected in reverse.items():
        got = p[field]["enum"]
        if got != expected:
            errs.append(f"Plugin.{field} enum 与 x-hermes-enums 不一致: {got} vs {expected}")
    for field, key in (("platforms", "platforms"), ("formats", "formats")):
        got = p[field]["items"]["enum"]
        if got != enums[key]:
            errs.append(f"Plugin.{field} items enum 不一致")
    if defs["QuarantineRecord"]["properties"]["reason"]["enum"] != enums["quarantine_reasons"]:
        errs.append("QuarantineRecord.reason 与 x-hermes-enums.quarantine_reasons 不一致")

    # 3) ADR 必须覆盖所有 quarantine 原因码（每条一行示例）
    for code in enums["quarantine_reasons"]:
        if f"| {code} |" not in ADR:
            errs.append(f"ADR-0008 缺少 quarantine 原因码示例: {code}")

    # 4) 源 CSV 现状（只提示，不作为失败项）
    csv_note = ""
    if CSV_PATH.exists():
        with CSV_PATH.open(encoding="utf-8-sig", newline="") as fh:
            rows = list(csv.reader(fh))
        csv_note = f"csv_rows={len(rows) - 1} cols={len(rows[0])} (ADR 写的是 664 条/14 列)"
        if len(rows) - 1 != 664:
            csv_note += "  ← 数据已变化，更新 ADR-0008 §8"

    print(f"enums={list(enums)} csv: {csv_note}")
    if errs:
        print("PLUGINS KB SCHEMA VALIDATION FAILED:")
        for e in errs:
            print(" -", e)
        return 1
    print("PLUGINS KB SCHEMA VALIDATION OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
