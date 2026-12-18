"""可选真实账单测试：设 OVERSEAS_TAX_E2E_DIR 指向外部月结单目录后运行。
只读取外部目录、输出到临时目录；不在技能包写入真实账单/密码/结果。
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SKILL = Path(__file__).resolve().parent.parent
EXTRACT = SKILL / "scripts" / "extract_pdf.py"


@unittest.skipUnless(os.environ.get("OVERSEAS_TAX_E2E_DIR"), "未设置 OVERSEAS_TAX_E2E_DIR，跳过真实账单提取 E2E")
class TestRealExtractionE2E(unittest.TestCase):
    def test_extract_real_statements_generic(self):
        src = Path(os.environ["OVERSEAS_TAX_E2E_DIR"])
        self.assertTrue(src.is_dir(), src)
        with tempfile.TemporaryDirectory(prefix="generic_extract_e2e_") as td:
            out = Path(td) / "extract"
            r = subprocess.run([sys.executable, str(EXTRACT), str(src), str(out)], capture_output=True, text=True)
            env_pw = [x.strip() for x in os.environ.get("OVERSEAS_TAX_PDF_PASSWORDS", "").split(",") if x.strip()]
            expect_ok = os.environ.get("OVERSEAS_TAX_E2E_ALL_OK", "0") == "1"
            if expect_ok:
                self.assertEqual(r.returncode, 0, r.stderr[-2000:])
            else:
                self.assertIn(r.returncode, (0, 1), r.stderr[-2000:])
            m = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
            self.assertGreater(m["pdf_count"], 0)
            self.assertEqual(len(m["files"]), m["pdf_count"])
            for e in m["files"]:
                # 本来就要检查的基本字段；任何状态都应有明确状态
                self.assertIn(e["status"], {"ok", "duplicate", "password_failed", "empty_text", "error"})
                if e["status"] == "ok":
                    self.assertTrue((out / e["text_file"]).exists())
                    self.assertGreater(e["chars"], 0)
            # 密码不得泄露到任何提取产物（manifest/文本文件名）
            raw_manifest = (out / "manifest.json").read_text(encoding="utf-8")
            for pw in env_pw:
                if len(pw) >= 4:
                    self.assertNotIn(pw, raw_manifest)
            self.assertNotIn("password_used\": \"", raw_manifest)  # 应为布尔字段 password_matched
            # 通用输出：不得出现任何预设券商模板命名/硬编码清单
            names = " ".join(p.name.lower() for p in out.rglob("*"))
            for bad in ("longbridge", "phillip", "bosco", "tengda", "chief"):
                self.assertNotIn(bad, names)


if __name__ == "__main__":
    unittest.main()
