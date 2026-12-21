"""AU-07 pipeline 单测：schema / 清洗 / quarantine / 去重 / 确定性构建 / 真实 CSV 不变量。"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import tempfile
import unittest
from pathlib import Path

from pipeline.build import DEFAULT_CSV_PATH, build
from pipeline.clean import clean_rows, extract_official_url, parse_tags
from pipeline.schema import CATEGORY_MAP, TOP_CATEGORY_MAP, Plugin, dedupe_key, normalize, slug_part
from pydantic import ValidationError

PLUGIN_ID_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
VALID_QUARANTINE = {
    "missing_required_field", "invalid_url", "enum_out_of_range", "duplicate_conflict",
    "ambiguous_vendor", "name_vendor_mismatch", "evidence_too_long", "no_usable_url_top200",
}


def row(**kw) -> dict:
    base = {
        "序号": "*1", "插件名称": "X", "厂商": "Acme", "顶层分类": "效果器", "体系一_工作流应用": "Track FX",
        "体系二_声学功能类别": "饱和染色", "细分特性(原二级)": "", "具体功能(原三级)": "★★★★☆ 削波限制器",
        "评价与使用建议": "简单削波", "官网定位": "Clip distortion with oversampling", "当前friendly_name": "x",
        "状态": "已更新", "db_id": "1", "备注": "官网 acme-audio.com；判定：定位一致",
    }
    base.update(kw)
    return base


def synthetic_rows() -> list[dict]:
    return [
        row(序号="*1", 插件名称="Test Clip", 厂商="TestLabs", 备注="官网 testlabs.com；判定：一致"),
        row(**{"序号": "*2", "插件名称": "Test Delay", "厂商": "TestLabs", "体系二_声学功能类别": "延迟", "具体功能(原三级)": "★★★☆☆ 延迟", "备注": "官网 testlabs.com"}),
        row(序号="*3", 插件名称="Bad Top", 顶层分类="插件"),  # enum_out_of_range
        row(序号="*4", 插件名称="Bad URL", 备注="官网 http:/bad url"),  # invalid_url
        row(序号="*5", 插件名称="No Vendor", 厂商=""),  # ambiguous_vendor
        row(序号="*6", 插件名称="Test Clip", 厂商="TestLabs", 备注="官网 testlabs.com；判定：一致"),  # 合并重复
        row(序号="*7", 插件名称="Test Delay", 厂商="TestLabs", 体系二_声学功能类别="混响", 备注="官网 testlabs.com"),  # duplicate_conflict
        row(序号="*8", 插件名称="Long Evidence", 官网定位="长" * 450),  # evidence_too_long
        row(序号="*9", 插件名称="No Site", 厂商="NoSiteCo", 备注="", 官网定位="无官网页面记录"),  # missing_url
        row(序号="*10", 插件名称="FreeThing", 厂商="FreeCo", 备注="官网 freeco.io；免费版", 状态="已更新"),
        row(序号="*11", 插件名称="SynthOne", 厂商="SynthCo", 顶层分类="音源", 体系二_声学功能类别="合成器·模拟与波表",
            状态="已清退（归档丢失）", 备注="官网 synthco.io"),
    ]


def write_csv(path: Path, rows: list[dict]) -> bytes:
    cols = list(rows[0].keys())
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=cols, lineterminator="\n")
    w.writeheader()
    w.writerows(rows)
    data = buf.getvalue().encode("utf-8")
    path.write_bytes(data)
    return data


def run_clean(rows: list[dict]):
    return clean_rows(rows, dataset_version="2026.12.1", verified_at="2026-12-20", detected_at="2026-12-20T00:00:00+00:00")


class SchemaAndHelpersTest(unittest.TestCase):
    def test_normalize_and_dedupe_key(self):
        self.assertEqual(normalize("Waves V-EQ3 "), "wavesveq3")
        k1 = dedupe_key("Waves V-EQ3", "Waves")
        k2 = dedupe_key("waves v eq3", "waves")
        self.assertEqual(k1, k2)
        self.assertEqual(len(k1), 16)
        self.assertNotEqual(k1, dedupe_key("Waves V-EQ4", "Waves"))

    def test_slug_part_ascii_only(self):
        self.assertEqual(slug_part("2B Played Music"), "2b-played-music")
        self.assertEqual(slug_part('W.A Production（原始清单写"厂商待确认"）'), "w-a-production")
        self.assertTrue(slug_part("中文厂商名").startswith("x"))
        self.assertRegex(slug_part("中文厂商名"), r"^x[0-9a-f]{8}$")

    def test_category_map_covers_39_raw_values_into_enum(self):
        self.assertEqual(len(CATEGORY_MAP), 39)
        allowed = set(Plugin.model_fields["category"].annotation.__args__)
        self.assertTrue(set(CATEGORY_MAP.values()) <= allowed)
        self.assertEqual(CATEGORY_MAP["混响"], "reverb")
        self.assertEqual(CATEGORY_MAP["Multi-FX, Glitch & Creative (创意多效果与声音设计)"], "multi_fx")
        self.assertEqual(TOP_CATEGORY_MAP["效果器(MIDI辅助)"], "effect_midi_utility")

    def test_plugin_schema_rejects_bad_enum_and_extra(self):
        base = dict(
            plugin_id="acme-x", name="X", vendor="Acme", top_category="effect", category="reverb",
            license_status="unknown", source_type="manual", status="active", dataset_version="2026.12.1",
        )
        Plugin(**base)  # ok
        with self.assertRaises(ValidationError):
            Plugin(**{**base, "category": "bogus"})
        with self.assertRaises(ValidationError):
            Plugin(**{**base, "not_a_field": 1})
        with self.assertRaises(ValidationError):
            Plugin(**{**base, "plugin_id": "Acme X"})
        with self.assertRaises(ValidationError):
            Plugin(**{**base, "official_url": "ftp://x.io"})

    def test_extract_official_url(self):
        self.assertEqual(extract_official_url("官网 2bplayed.com；判定：一致"), ("https://2bplayed.com", "ok"))
        self.assertEqual(extract_official_url("官网 https://x.io/p?a=1。"), ("https://x.io/p?a=1", "ok"))
        self.assertEqual(extract_official_url("官网 www.foo.com"), ("https://www.foo.com", "ok"))
        self.assertEqual(extract_official_url("官网 http:/bad"), (None, "invalid"))
        self.assertEqual(extract_official_url("官网 http://localhost"), (None, "invalid"))
        self.assertEqual(extract_official_url("官网 无独立官网"), (None, "none"))
        self.assertEqual(extract_official_url(""), (None, "none"))

    def test_parse_tags_strip_stars_and_split(self):
        self.assertEqual(parse_tags("★★★★☆ 削波限制器"), ["削波限制器"])
        self.assertEqual(parse_tags("★★★☆☆ 创意立体声 / 乒乓延迟、空间感"), ["创意立体声", "乒乓延迟", "空间感"])
        self.assertEqual(parse_tags(""), [])
        self.assertEqual(len(parse_tags("/".join(f"t{i}" for i in range(20)))), 8)


class CleanRulesTest(unittest.TestCase):
    def test_quarantine_reasons_and_counts(self):
        res = run_clean(synthetic_rows())
        reasons = sorted(q.reason for q in res.quarantine)
        self.assertEqual(
            reasons,
            ["ambiguous_vendor", "duplicate_conflict", "enum_out_of_range", "evidence_too_long", "invalid_url"],
        )
        self.assertEqual(res.stats["rows_in"], 11)
        self.assertEqual(res.stats["merged_duplicates"], 1)
        self.assertEqual(len(res.plugins), 5)  # Test Clip, Test Delay, No Site, FreeThing, SynthOne
        self.assertEqual(res.stats["plugins"] + res.stats["quarantined"] + res.stats["merged_duplicates"], 11)
        for q in res.quarantine:
            self.assertIn(q.reason, VALID_QUARANTINE)
            self.assertGreaterEqual(q.source_row, 1)
            self.assertTrue(q.detail)
        by_reason = {q.reason: q for q in res.quarantine}
        self.assertEqual(by_reason["enum_out_of_range"].source_row, 4)  # 表头=1 → 第 3 行数据 = row 4
        self.assertEqual(by_reason["ambiguous_vendor"].source_row, 6)

    def test_clean_fields_flags_and_review_state(self):
        res = run_clean(synthetic_rows())
        by_name = {p.name: p for p in res.plugins}
        clip = by_name["Test Clip"]
        self.assertEqual(clip.category, "saturation")
        self.assertEqual(clip.official_url, "https://testlabs.com")
        self.assertEqual(clip.status, "active")
        self.assertEqual(clip.review_state, "verified")
        self.assertEqual(clip.last_verified_at, "2026-12-20")
        self.assertIn("duplicate_name", clip.quality_flags)  # 被合并的重复
        self.assertEqual(clip.tags, ["削波限制器"])
        no_site = by_name["No Site"]
        self.assertIn("missing_url", no_site.quality_flags)
        self.assertEqual(no_site.review_state, "pending")
        self.assertIn("missing_license", no_site.quality_flags)
        self.assertIsNone(no_site.official_url)
        free = by_name["FreeThing"]
        self.assertEqual(free.license_status, "free")
        synth = by_name["SynthOne"]
        self.assertEqual(synth.top_category, "instrument")
        self.assertEqual(synth.category, "synth")
        self.assertEqual(synth.status, "discontinued")
        self.assertEqual(synth.review_state, "pending")  # 非 active 不算 verified
        for p in res.plugins:
            self.assertRegex(p.plugin_id, PLUGIN_ID_RE)

    def test_plugin_id_collision_gets_suffix(self):
        rows = [row(序号="*1", 插件名称="Same", 厂商="Acme"), row(序号="*2", 插件名称="Same", 厂商="Acme!")]
        # 第二个 dedupe_key: normalize("Acme!")=="acme" 与第一个相同 → 会被当重复；换不同 vendor 但 slug 相同
        rows = [row(序号="*1", 插件名称="Same", 厂商="Acme"), row(序号="*2", 插件名称="Same", 厂商="Acme!!!")]
        res = run_clean(rows)
        self.assertEqual(len(res.plugins), 1)  # 归一后同厂商同名 → 合并
        rows2 = [
            row(序号="*1", 插件名称="Thing", 厂商="Acme"),
            row(序号="*2", 插件名称="Thing", 厂商="ACME"),
        ]
        self.assertEqual(len(run_clean(rows2).plugins), 1)
        # 不同 name 但 slug 相同（非 ASCII 差异被 slug 丢掉）→ 追加 -2
        # 中文后缀在 normalize(去重键) 里保留、在 slug(plugin_id) 里被丢掉 → 同 slug 不同 dedupe_key
        rows3 = [
            row(序号="*1", 插件名称="Alpha 测试", 厂商="Acme"),
            row(序号="*2", 插件名称="Alpha 试用", 厂商="Acme"),
        ]
        res3 = run_clean(rows3)
        self.assertEqual(len(res3.plugins), 2)
        ids = sorted(p.plugin_id for p in res3.plugins)
        self.assertEqual(ids, ["acme-alpha", "acme-alpha-2"])

    def test_evidence_truncated_between_200_and_400(self):
        r = row(序号="*1", 插件名称="MidLen", 厂商="MidCo", 官网定位="记" * 250)
        res = run_clean([r])
        self.assertEqual(len(res.plugins), 1)
        self.assertEqual(len(res.plugins[0].evidence_note), 200)


class BuildDeterminismTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.csv_path = self.dir / "plugins.csv"
        self.csv_bytes = write_csv(self.csv_path, synthetic_rows())

    def tearDown(self):
        self.tmp.cleanup()

    def test_two_builds_same_outputs_hash(self):
        m1 = build(self.csv_path, self.dir / "out1", generated_at="2026-12-20T00:00:00+00:00")
        m2 = build(self.csv_path, self.dir / "out2", generated_at="2026-12-21T00:00:00+00:00")
        self.assertEqual(m1["outputs"], m2["outputs"])  # 同输入两次构建产物 hash 一致（与 generated_at 无关）
        for name in m1["outputs"]:
            self.assertEqual((self.dir / "out1" / name).read_bytes(), (self.dir / "out2" / name).read_bytes(), name)
        self.assertEqual(m1["input_hashes"]["plugins.csv"], hashlib.sha256(self.csv_bytes).hexdigest())
        self.assertNotEqual(m1["generated_at"], m2["generated_at"])

    def test_manifest_counts_and_output_files(self):
        out = self.dir / "out"
        m = build(self.csv_path, out)
        c = m["counts"]
        self.assertEqual(c["plugins_total"], 5)
        self.assertEqual(c["quarantined_rows"], 5)   # 清洗阶段（bad rows）
        self.assertEqual(c["quarantined"], 6)        # 含 Top200 门禁（No Site 无 URL）1 条
        self.assertEqual(c["merged_duplicates"], 1)
        self.assertEqual(c["plugins_total"] + c["quarantined_rows"] + c["merged_duplicates"], 11)
        self.assertEqual(c["verified"] + c["stale"] + c["pending"], c["plugins_total"])
        self.assertEqual(c["top200"], 3)             # 效果器保留 4 个 → 去掉 No Site 后 3 个
        self.assertEqual(c["top200_no_url"], 1)
        self.assertEqual(c["top200_completeness"], 0.75)  # 3/4（分母 = min(top_n, effects) = 4）
        for name in ("plugins_all.json", "plugins_all.csv", "plugins_top200.json", "plugins_top200.csv", "quarantine.jsonl", "manifest.json"):
            self.assertTrue((out / name).exists(), name)
        manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["outputs"], m["outputs"])
        all_rows = json.loads((out / "plugins_all.json").read_text(encoding="utf-8"))
        self.assertEqual(len(all_rows), 5)
        q_lines = [json.loads(x) for x in (out / "quarantine.jsonl").read_text(encoding="utf-8").splitlines() if x]
        self.assertEqual(len(q_lines), 6)
        self.assertEqual(sorted(x["reason"] for x in q_lines).count("no_usable_url_top200"), 1)

    def test_top200_no_url_quarantined(self):
        rows = [
            row(序号="*1", 插件名称="NoUrl Effect", 厂商="A1", 备注="", 官网定位="无官网页面记录"),
            row(序号="*2", 插件名称="Good Effect", 厂商="A2"),
            row(序号="*3", 插件名称="Third Effect", 厂商="A3"),
        ]
        csv_path = self.dir / "t.csv"
        write_csv(csv_path, rows)
        m = build(csv_path, self.dir / "t_out", top_n=2)
        self.assertEqual(m["counts"]["top200"], 1)
        self.assertEqual(m["counts"]["top200_no_url"], 1)
        self.assertEqual(m["counts"]["top200_completeness"], 0.5)
        q = [json.loads(x) for x in (self.dir / "t_out" / "quarantine.jsonl").read_text(encoding="utf-8").splitlines() if x]
        self.assertEqual([x["reason"] for x in q], ["no_usable_url_top200"])
        self.assertEqual(q[0]["source_row"], 1)


class RealCsvBuildTest(unittest.TestCase):
    def test_real_csv_invariants(self):
        if not DEFAULT_CSV_PATH.exists():
            self.skipTest(f"真实 CSV 不存在: {DEFAULT_CSV_PATH}")
        with tempfile.TemporaryDirectory() as tmp:
            m = build(DEFAULT_CSV_PATH, tmp)
            c = m["counts"]
            self.assertEqual(c["rows_in"], 664)
            self.assertEqual(c["plugins_total"] + c["quarantined_rows"] + c["merged_duplicates"], c["rows_in"])
            self.assertGreaterEqual(c["top200_completeness"], 0.95)
            self.assertEqual(c["top200"] + c["top200_no_url"], 200)
            all_rows = json.loads((Path(tmp) / "plugins_all.json").read_text(encoding="utf-8"))
            self.assertEqual(len(all_rows), c["plugins_total"])
            keys = [dedupe_key(r["name"], r["vendor"]) for r in all_rows]
            self.assertEqual(len(set(keys)), len(keys))  # 去重后重复 = 0
            self.assertTrue(all(PLUGIN_ID_RE.match(r["plugin_id"]) for r in all_rows))
            q = [json.loads(x) for x in (Path(tmp) / "quarantine.jsonl").read_text(encoding="utf-8").splitlines() if x]
            self.assertTrue({x["reason"] for x in q} <= VALID_QUARANTINE)
            # 已提交产物与当前 CSV 一致时，重建 hash 必须完全相同（CSV 变了就跳过并把差异暴露给 manifest）
            committed = Path(__file__).resolve().parents[1] / "data" / "manifest.json"
            if committed.exists():
                cm = json.loads(committed.read_text(encoding="utf-8"))
                if cm["input_hashes"] == m["input_hashes"]:
                    self.assertEqual(cm["outputs"], m["outputs"])


if __name__ == "__main__":
    unittest.main()
