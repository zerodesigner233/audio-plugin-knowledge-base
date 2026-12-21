#!/usr/bin/env python3
"""AU-06 官网复核批次 A：沿 verify_queue.json 取前 N（默认 50）条效果器，用 httpx 打开官网核对。

产出：
  services/plugins_kb/verified_batch_a.json   50 条记录（verified=true/false + evidence_note + verified_at + official_url）
  services/plugins_kb/quarantine_a.json       失败条目（reason: http_404/dns_fail/timeout/blocked_403/content_mismatch/no_url...）
约束：evidence_note ≤ 30 字（页面 title / meta description 的短摘录）；不整篇复制；不写实时价格。
用法：D:/python/python.exe services/plugins_kb/scripts/fetch_verify_batch.py [--limit 50]
"""
from __future__ import annotations

import argparse
import html
import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

KB = Path(__file__).resolve().parents[1]
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0 Safari/537.36 hermes-verify/0.1"
)
TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)
DESC_RES = (
    re.compile(r'<meta[^>]+name=["\']description["\'][^>]+content=["\']([^"\']+)["\']', re.I | re.S),
    re.compile(r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+name=["\']description["\']', re.I | re.S),
    re.compile(r'<meta[^>]+property=["\']og:description["\'][^>]+content=["\']([^"\']+)["\']', re.I | re.S),
)
FREE_RE = re.compile(r"(free\s+(download|version|plug-?in|vst|demo)|freeware|try\s+for\s+free|download\s+free)", re.I)
TRIAL_RE = re.compile(r"\b(free\s+trial|trial\s+version|\d+[- ]day\s+trial)\b", re.I)


def _clean(text: str) -> str:
    t = html.unescape(TITLE_RE.sub(r"\1", text) if False else text)
    t = re.sub(r"\s+", " ", t).strip()
    return t


def _excerpt(text: str, limit: int = 30) -> str:
    t = _clean(text)
    return t[:limit].rstrip() if len(t) > limit else t


def _tokens_ok(haystack: str, needle: str) -> bool:
    words = [w for w in re.split(r"[^0-9a-zA-Z\u4e00-\u9fff]+", needle.lower()) if len(w) >= 4]
    if not words:
        words = [w for w in re.split(r"[^0-9a-zA-Z\u4e00-\u9fff]+", needle.lower()) if len(w) >= 2]
    return any(w in haystack for w in words)


def normalize_queue(raw: list[dict]) -> list[dict]:
    """兼容 AU-05 新队列 schema（plugin,name,vendor,official_url,source_page,checked_at,confidence）
    与 AU-06 旧 schema（queue_no,plugin_id,name,vendor,category,official_url,legacy_ref）。"""
    out: list[dict] = []
    for idx, it in enumerate(raw, start=1):
        norm = dict(it)
        norm["queue_no"] = it.get("queue_no", idx)
        norm["plugin_id"] = it.get("plugin_id") or it.get("plugin")
        norm.setdefault("category", it.get("category"))
        out.append(norm)
    return out


def check_one(item: dict, timeout: float) -> dict:
    import httpx

    url = (item.get("official_url") or "").strip()
    base = {
        "queue_no": item["queue_no"], "plugin_id": item["plugin_id"], "name": item["name"],
        "vendor": item["vendor"], "official_url": url, "verified_at": datetime.now(UTC).date().isoformat(),
    }
    if not url:
        return {**base, "verified": False, "reason": "no_url", "detail": "official_url 为空"}

    import time

    resp = None
    last_err: tuple[str, str] | None = None
    for attempt in range(2):  # 瞬时失败（TLS EOF / 5xx / 超时）重试一次
        try:
            with httpx.Client(timeout=timeout, follow_redirects=True, headers={"User-Agent": UA}) as client:
                resp = client.get(url)
            if resp.status_code >= 500 and attempt == 0:
                time.sleep(1.5)
                continue
            break
        except httpx.TimeoutException:
            last_err = ("timeout", f"请求超时（>{timeout}s）")
        except httpx.ConnectError as exc:
            msg = str(exc)
            reason = "dns_fail" if ("getaddrinfo" in msg or "Name or service" in msg or "nodename" in msg) else "connection_error"
            last_err = (reason, msg[:160])
        except Exception as exc:  # noqa: BLE001 —— SSL 等
            name = type(exc).__name__.lower()
            reason = "tls_error" if "ssl" in name else "connection_error"
            last_err = (reason, f"{type(exc).__name__}: {str(exc)[:140]}")
        if attempt == 0:
            time.sleep(1.5)
    if resp is None:
        assert last_err is not None
        return {**base, "verified": False, "reason": last_err[0], "detail": last_err[1]}

    status = resp.status_code
    if status in (401, 403):
        return {**base, "verified": False, "reason": "blocked_403", "detail": f"HTTP {status}（可能需要登录/反爬）"}
    if status in (404, 410):
        return {**base, "verified": False, "reason": "http_404", "detail": f"HTTP {status}"}
    if status == 429:
        return {**base, "verified": False, "reason": "rate_limited_429", "detail": "HTTP 429"}
    if status >= 400:
        return {**base, "verified": False, "reason": f"http_{status}", "detail": f"HTTP {status}"}

    body = resp.text or ""
    title = ""
    m = TITLE_RE.search(body)
    if m:
        title = _clean(m.group(1))
    desc = ""
    for rx in DESC_RES:
        md = rx.search(body)
        if md and len(md.group(1).strip()) >= 8:
            desc = _clean(md.group(1))
            break
    lower = body[:400_000].lower()
    vendor_match = _tokens_ok(lower, item["vendor"])
    name_match = _tokens_ok(lower, item["name"])
    if not (title or desc) or not (vendor_match or name_match):
        return {
            **base, "verified": False, "reason": "content_mismatch", "http_status": status,
            "final_url": str(resp.url), "page_title": title[:80],
            "detail": f"title/desc 缺失或页面不含厂商/产品词（vendor_match={vendor_match}, name_match={name_match}）",
        }
    excerpt_src = desc if desc else title
    license_hint = "free" if FREE_RE.search(excerpt_src + " " + title) else ("trial" if TRIAL_RE.search(body[:200_000]) else None)
    return {
        **base,
        "verified": True,
        "http_status": status,
        "final_url": str(resp.url),
        "page_title": title[:80],
        "vendor_match": vendor_match,
        "name_match": name_match,
        "license_hint": license_hint,
        "evidence_note": _excerpt(excerpt_src, 30),
        "fetched_bytes": len(resp.content),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=50)
    ap.add_argument("--timeout", type=float, default=15.0)
    ap.add_argument("--workers", type=int, default=8)
    args = ap.parse_args()

    raw_queue = json.loads((KB / "verify_queue.json").read_text(encoding="utf-8"))
    batch = normalize_queue(raw_queue)[: args.limit]
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        results = list(pool.map(lambda it: check_one(it, args.timeout), batch))
    results.sort(key=lambda r: r["queue_no"])

    verified = [r for r in results if r.get("verified")]
    failed = [r for r in results if not r.get("verified")]
    out = {
        "batch": "a",
        "source_queue": "verify_queue.json",
        "scope": f"top {args.limit} 效果器（按 plugins_top200 原序）",
        "verified_at": datetime.now(UTC).date().isoformat(),
        "fetcher": "services/plugins_kb/scripts/fetch_verify_batch.py（httpx，非 browser-use 自动浏览；只取标题/meta 短摘录）",
        "total": len(results),
        "verified_count": len(verified),
        "quarantined_count": len(failed),
        "items": results,
    }
    (KB / "verified_batch_a.json").write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    quarantine = {
        "batch": "a",
        "total": len(failed),
        "items": [
            {k: r.get(k) for k in ("queue_no", "plugin_id", "name", "vendor", "official_url", "reason", "detail", "http_status", "final_url")}
            for r in failed
        ],
    }
    (KB / "quarantine_a.json").write_text(json.dumps(quarantine, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")

    print(f"total={len(results)} verified={len(verified)} ({len(verified)/max(1,len(results)):.0%}) quarantined={len(failed)}")
    from collections import Counter

    print("fail reasons:", dict(Counter(r["reason"] for r in failed)))
    for r in verified[:6]:
        print("OK", r["queue_no"], r["name"][:28], "|", r["official_url"][:40], "|", r["evidence_note"])
    for r in failed[:8]:
        print("FAIL", r["queue_no"], r["name"][:28], "|", r.get("official_url", "")[:40], "|", r["reason"], "|", r["detail"][:80])
    return 0 if len(verified) >= 40 else 1


if __name__ == "__main__":
    raise SystemExit(main())
