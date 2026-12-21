# services/plugins_kb —— B2 音频插件知识库数据产品（D2 / A 线的领域数据底座）

**状态：AU-07 清洗 pipeline 已完成；AU-06（官网复核批次）待做**

复用：`hermes_platform` + DES-04 契约（`contracts/plugin.schema.json`，v1）。
输入：`plugins_optimized-verified.csv`（默认 `D:/Hermes/work/plugin_chains/plugins_optimized-verified.csv`，可用 `HERMES_PLUGINS_CSV` 覆盖；
当前 664 行 × 14 列）。`verified_batch_a.json` 本机不存在 → 本轮只接 CSV（batch 导入留待 AU-06）。

## 结构

```
services/plugins_kb/
  pipeline/schema.py   # Pydantic v2 Plugin / QuarantineRecord（与 contract 字段/枚举一一对应）；CATEGORY_MAP 39 项、
                       # TOP_CATEGORY_MAP 3 项、STATUS_MAP；normalize / dedupe_key(sha1 16) / slug_part（ASCII-only）/ map_category / map_status
  pipeline/clean.py    # CSV 行 → 清洗 → quarantine（8 个原因码里的 7 个已可实现）+ 去重合并 + plugin_id 去重后缀
  pipeline/build.py    # build()：Top200 门禁 + 输出 5 个文件 + manifest（输入/输出 sha256）；CLI: python -m pipeline.build --out data
  tests/test_pipeline.py   # 14 条：schema/枚举、URL 提取、清洗规则、quarantine 原因、去重冲突、
                           # 两次构建 outputs hash 一致、Top200 无 URL 进 quarantine、真实 CSV 不变量
  data/                # 构建产物（入库，manifest 可复算）
    plugins_all.json / plugins_all.csv        清洗后主表（按 plugin_id 排序）
    plugins_top200.json / plugins_top200.csv  效果器按原序前 200
    quarantine.jsonl                          坏数据（带 reason/source_row/raw/detail）
    manifest.json                             counts + input_hashes + outputs(sha256) + dataset_version(v1: 2026.12.1)
```

## 当前构建结果（dataset_version 2026.12.1，输入 sha256 记录在 `data/manifest.json`）

| 指标 | 值 |
|---|---|
| rows_in | 664 |
| plugins_total | 633（= 664 − 17 quarantine − 14 合并重复） |
| quarantined | 19（16 ambiguous_vendor + 1 evidence_too_long + 2 no_usable_url_top200） |
| merged_duplicates | 14（10 组同名同厂商：Waves StudioVerse×3 / TrueVerb×3 / V-EQ3 + 重复条目等） |
| top200 | 198 / 200（`top200_completeness = 0.99 ≥ 0.95`，2 条无官网 URL 已 quarantine） |
| verified / pending / stale | 452 / 181 / 0（verified = 有 URL + 有 evidence + status=active） |
| license_unknown | 592 / 633（仅 41 条文本带“免费/free”→ free；补 license 是 AU-06 的活） |

口径说明：
- `review_state=verified` 是“CSV 已复核快照 + 有官网 URL + 有官网定位摘录 + 状态已更新”的合成判定；
  `last_verified_at` 统一填快照复核日 `2026-12-20`（CSV 无逐行复核日期，AU-06 再回写精确日期）。
- `license_unknown` 比例仍高，**未声称 ≥90%**（DES-04 的目标是后续 AU-06 复核批次的产出）。
- 去重键 = `sha1(normalize(name)|normalize(vendor)|formats)` 前 16 位；`normalize` 保留 CJK、丢符号/大小写；
  `plugin_id` 只保留 ASCII（`w-a-production-djfx` 这类），重名 slug 追加 `-2`

## 截图

- `docs/evidence/e2e/`：Playwright 浏览器 E2E 截图证据（D2 为 audio_analyzer）
- 对应 case study：无（AU-06/AU-07 未纳入 case study 范围，TODO：EV-01 v2）

## 已知限制

- `verified_batch_a.json` 本机不存在 → 本轮只接 CSV（batch 导入留待 AU-06）。
- `license_unknown` 比例仍高（592/633），未声称 ≥90%（DES-04 的目标是后续 AU-06 复核批次的产出）。
- `review_state=verified` 是“CSV 已复核快照 + 有官网 URL + 有官网定位摘录 + 状态已更新”的合成判定，非逐行复核。
- `last_verified_at` 统一填快照复核日 `2026-12-20`（CSV 无逐行复核日期，AU-06 再回写精确日期）。
- AU-06 官网复核批次：50 条中 45 verified（90%），5 quarantine（403/520/content_mismatch）。

## 运行

```bash
cd D:/xiangmu/hermes/services/plugins_kb
D:/python/python.exe -m pipeline.build --out data            # 重建产物 + manifest
cd ../.. && D:/python/python.exe scripts/run_tests.py        # 全部单测（含 plugins_kb 14 条）
```
同输入两次构建 `manifest.outputs` 的 sha256 完全一致（`generated_at` 不进 outputs，quarantine.detected_at 固定为复核日）。
