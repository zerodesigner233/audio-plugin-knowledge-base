"""plugins_kb 冒烟测试（ST-01，unittest，不依赖 pytest）。"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

SERVICE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = SERVICE_ROOT.parents[1]

for _p in (REPO_ROOT / "platform", SERVICE_ROOT):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))


def _py_env() -> dict[str, str]:
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join([str(REPO_ROOT / "platform"), str(SERVICE_ROOT)])
    env.setdefault("PYTHONIOENCODING", "utf-8")
    env.setdefault("PYTHONUTF8", "1")
    return env


class TestPluginsKbSmoke(unittest.TestCase):
    def test_import(self) -> None:
        import pipeline
        from pipeline import build, schema

        self.assertIsNotNone(pipeline)
        self.assertTrue(hasattr(build, "build"))
        self.assertTrue(hasattr(schema, "Plugin"))

    def test_build_cli_help(self) -> None:
        proc = subprocess.run(
            [sys.executable, "-m", "pipeline.build", "--help"],
            cwd=str(SERVICE_ROOT),
            env=_py_env(),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("--out", proc.stdout)

    def test_manifest_json_valid(self) -> None:
        manifest_path = SERVICE_ROOT / "data" / "manifest.json"
        self.assertTrue(manifest_path.is_file(), f"missing {manifest_path}")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertIn("counts", manifest)
        self.assertIn("outputs", manifest)

    def test_negative_invalid_url_rejected(self) -> None:
        from pipeline.schema import Plugin
        from pydantic import ValidationError

        with self.assertRaises(ValidationError):
            Plugin(
                plugin_id="bad-plugin",
                name="Bad",
                vendor="Test",
                top_category="effect",
                category="eq",
                license_status="free",
                official_url="not-a-valid-url",
                source_type="official",
                status="active",
                dataset_version="2026.12.1",
            )


if __name__ == "__main__":
    unittest.main()
