"""通用提取 + 台账计算 单元测试（全部合成数据，无任何真实账户信息）。"""
from __future__ import annotations

import csv
from decimal import Decimal
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SKILL = Path(__file__).resolve().parent.parent
EXTRACT = SKILL / "scripts" / "extract_pdf.py"
CALC = SKILL / "scripts" / "calc_tax.py"

COLS = ["id", "account", "broker", "broker_country", "country", "currency", "tax_category", "asset_type",
        "code", "name", "date", "proceeds", "cost_basis", "reported_pnl", "income", "foreign_tax",
        "tag", "note", "source_file", "source_page", "source_quote"]
EVID = {"source_file": "extracted/example_statement.pdf", "source_page": "1",
        "source_quote": "示例月结单 — 非真实数据"}


def row(**kw):
    base = {c: "" for c in COLS}
    base.update({"account": "示例账户", "broker": "示例券商", "broker_country": "HK", "asset_type": "stock",
                 "code": "00001", "name": "示例公司", "source_file": EVID["source_file"],
                 "source_page": EVID["source_page"], "source_quote": EVID["source_quote"]})
    base.update(kw)
    return base


class TestGenericWorkflow(unittest.TestCase):
    def make_case(self, td: Path) -> tuple[Path, Path]:
        rows = [
            row(id="us-win", country="US", broker_country="US", currency="USD", tax_category="property_transfer",
                date="2026-06-30", proceeds="1200.00", cost_basis="1000.00"),
            row(id="hk-loss", country="HK", currency="HKD", tax_category="property_transfer",
                date="2026-07-01", proceeds="400.00", cost_basis="1000.00"),
            row(id="sg-win", country="SG", broker_country="SG", currency="SGD", tax_category="property_transfer",
                date="2026-08-01", proceeds="1300.00", cost_basis="1000.00"),
            row(id="us-div", country="US", broker_country="US", currency="USD", tax_category="dividend",
                asset_type="cash", code="", name="示例股息", date="2026-06-02", income="100.00", foreign_tax="10.00"),
            row(id="hk-div", country="HK", currency="HKD", tax_category="dividend",
                asset_type="cash", code="", name="示例股息2", date="2026-06-03", income="50.00"),
            row(id="hk-int", country="HK", currency="HKD", tax_category="interest",
                asset_type="cash", code="", name="示例利息", date="2026-06-30", income="20.00"),
            row(id="promo", country="HK", currency="HKD", tax_category="occasional", asset_type="cash",
                code="", name="活动现金券", date="2026-10-31", income="100.00", tag="promo_cash"),
            row(id="reward", country="US", broker_country="US", currency="USD", tax_category="property_transfer",
                date="2026-09-25", proceeds="50.00", cost_basis="0.00", tag="reward_stock", name="开户赠股"),
            row(id="opt-report", country="US", broker_country="US", currency="USD", tax_category="property_transfer",
                asset_type="option", date="2026-07-15", reported_pnl="25.00", tag=""),
            row(id="old-row", country="HK", currency="HKD", tax_category="property_transfer",
                date="2025-12-31", proceeds="100.00", cost_basis="50.00"),
        ]
        ledger = td / "ledger.csv"
        with ledger.open("w", encoding="utf-8-sig", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=COLS); w.writeheader(); w.writerows(rows)
        fx = td / "fx.json"
        fx.write_text(json.dumps({"USD": 1, "HKD": 1, "SGD": 1, "CNY": 1}), encoding="utf-8")
        return ledger, fx

    def run_calc(self, td: Path, *extra) -> subprocess.CompletedProcess:
        ledger, fx = self.make_case(td)
        out = td / "out"
        return subprocess.run([sys.executable, str(CALC), "--ledger", str(ledger), "--fx-file", str(fx),
                               "--start", "2026-01-01", "--end", "2026-11-30", "--out", str(out), *extra],
                              capture_output=True, text=True)

    def test_default_arithmetic_credit_and_notice(self):
        with tempfile.TemporaryDirectory() as d:
            td = Path(d)
            r = self.run_calc(td)
            self.assertEqual(r.returncode, 0, r.stderr)
            # US broker notice must be explicit in stdout, JSON and HTML
            notice = "美国与中国之间不存在 CRS 税务信息自动互换机制，相关账户信息不会通过 CRS 自动交换，请自行评估申报与合规影响。"
            self.assertIn(notice, r.stdout)
            out = td / "out"
            self.assertTrue((out / "report.html").exists() and (out / "result.json").exists())
            j = json.loads((out / "result.json").read_text(encoding="utf-8"))
            self.assertEqual(j["meta"]["us_broker_crs_notice"], notice)
            self.assertTrue(j["meta"]["flags"]["us_broker"])
            h = (out / "report.html").read_text(encoding="utf-8")
            self.assertIn(notice, h); self.assertNotIn("http://", h); self.assertNotIn("https://", h)
            # property: +200 (US), -600 (HK), +300 (SG), +50 (reward), +25 (option reported), old row excluded by period
            self.assertEqual(j["property_transfer"]["global_net_cny"], "-25.00")
            self.assertEqual(j["property_transfer"]["global_tax_cny"], "0.00")
            # country property tax: US (200+50+25)*20%=55, HK 0, SG 60 => 115
            self.assertEqual(j["property_transfer"]["country_scope_tax_cny"], "115.00")
            # other gross 100+50+20 = 170; gross tax 34; foreign paid 10; credit used 10
            self.assertEqual(j["other_income"]["other_gross_cny"], "170.00")
            self.assertEqual(j["other_income"]["tax_gross_cny"], "34.00")
            self.assertEqual(j["other_income"]["foreign_tax_credit_used_cny"], "10.00")
            # global total = max(0, 0 + 34 - 10) = 24; country = 115 + 34 - 10 = 139
            self.assertEqual(j["scenarios"]["global_property_netting"]["total_tax_cny"], "24.00")
            self.assertEqual(j["scenarios"]["country_separate_netting"]["total_tax_cny"], "139.00")
            self.assertTrue(all(c["ok"] for c in j["checks"]))
            # evidence + formulas on every detail row
            for x in j["property_transfer"]["detail"]:
                self.assertTrue(x["evidence"]["source_quote"])
                self.assertTrue(x["formula"])
            self.assertEqual({x["id"] for x in j["prepared_excluded"]}, {"old-row", "promo"})
            self.assertEqual(len(j["prepared_excluded"]), 2)  # old row + promo (occasional not enabled)
            for fn in ("audit_property_transfer.csv", "audit_income.csv", "audit_ledger.csv"):
                self.assertTrue((out / fn).exists(), fn)

    def test_include_occasional_keeps_reward_in_property(self):
        with tempfile.TemporaryDirectory() as d:
            td = Path(d)
            r = self.run_calc(td, "--include-occasional")
            self.assertEqual(r.returncode, 0, r.stderr)
            j = json.loads((td / "out" / "result.json").read_text(encoding="utf-8"))
            self.assertEqual(j["other_income"]["other_gross_cny"], "270.00")
            self.assertEqual(j["other_income"]["tax_gross_cny"], "54.00")
            # credit limit US: (US property 275 + other 100)*20%=75, paid 10 -> 10; total global 0+54-10=44
            self.assertEqual(j["scenarios"]["global_property_netting"]["total_tax_cny"], "44.00")
            # country property 115; other 54 -10 = 44 => 159
            self.assertEqual(j["scenarios"]["country_separate_netting"]["total_tax_cny"], "159.00")
            # 工具不自动把奖励改列偶然所得：reward_stock 仍留在财产转让明细
            self.assertIn("reward", {x["id"] for x in j["property_transfer"]["detail"]})
            # 已移除的自动改列开关不得再被接受
            with tempfile.TemporaryDirectory() as d2:
                r2 = self.run_calc(Path(d2), "--treat-reward-stock-as-occasional")
                self.assertNotEqual(r2.returncode, 0)

    def test_validation_errors(self):
        with tempfile.TemporaryDirectory() as d:
            td = Path(d)
            ledger, fx = self.make_case(td)
            # missing evidence
            bad = td / "bad.csv"
            with ledger.open(encoding="utf-8-sig") as fh:
                rows = list(csv.DictReader(fh))
            rows[0]["source_quote"] = ""
            with bad.open("w", encoding="utf-8-sig", newline="") as fh:
                w = csv.DictWriter(fh, fieldnames=COLS); w.writeheader(); w.writerows(rows)
            r = subprocess.run([sys.executable, str(CALC), "--ledger", str(bad), "--fx-file", str(fx), "--out", str(td/"o1")],
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 2); self.assertIn("source_quote", r.stderr)
            # missing FX currency
            fx.write_text(json.dumps({"HKD": 1}), encoding="utf-8")
            r = subprocess.run([sys.executable, str(CALC), "--ledger", str(ledger), "--fx-file", str(fx), "--out", str(td/"o2")],
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 2); self.assertIn("缺少", r.stderr)
            # missing proceeds/cost and reported pnl
            rows[0].update({"proceeds": "", "cost_basis": "", "reported_pnl": "", "source_quote": "示例月结单 — 非真实数据"})
            with bad.open("w", encoding="utf-8-sig", newline="") as fh:
                w = csv.DictWriter(fh, fieldnames=COLS); w.writeheader(); w.writerows(rows)
            fx.write_text(json.dumps({"USD": 1, "HKD": 1, "SGD": 1}), encoding="utf-8")
            r = subprocess.run([sys.executable, str(CALC), "--ledger", str(bad), "--fx-file", str(fx), "--out", str(td/"o3")],
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 2); self.assertIn("property_transfer", r.stderr)

    def test_reported_pnl_mismatch_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            td = Path(d)
            rows = [row(id="x", broker_country="HK", country="HK", currency="HKD", tax_category="property_transfer",
                        date="2026-01-02", proceeds="100", cost_basis="90", reported_pnl="99")]
            ledger = td / "l.csv"; fx = td / "fx.json"
            with ledger.open("w", encoding="utf-8-sig", newline="") as fh:
                w = csv.DictWriter(fh, fieldnames=COLS); w.writeheader(); w.writerows(rows)
            fx.write_text('{"HKD":1}', encoding="utf-8")
            r = subprocess.run([sys.executable, str(CALC), "--ledger", str(ledger), "--fx-file", str(fx), "--out", str(td/"o")],
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 2); self.assertIn("不一致", r.stderr)


class TestGenericExtraction(unittest.TestCase):
    def _make_pdf(self, path: Path, text: str, password: str | None = None):
        import pymupdf
        doc = pymupdf.open()
        page = doc.new_page()
        page.insert_text((72, 72), text, fontsize=11)
        if password:
            doc.save(str(path), encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw=password, owner_pw=password + "-owner")
        else:
            doc.save(str(path))
        doc.close()

    def test_extract_generic_any_pdf_and_hidden_skip(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / "statements"
            (root / "random-broker").mkdir(parents=True)
            (root / ".hidden").mkdir()
            self._make_pdf(root / "random-broker" / "stmt.pdf", "ACCOUNT STATEMENT\nMember FINRA / SIPC\nBalance 123.45\n")
            self._make_pdf(root / ".hidden" / "ignore.pdf", "SECRET HIDDEN TEST\n")
            out = Path(d) / "work"
            r = subprocess.run([sys.executable, str(EXTRACT), str(root), str(out)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            m = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(m["pdf_count"], 1)
            e = m["files"][0]
            self.assertEqual(e["status"], "ok")
            self.assertFalse(e["encrypted"])
            self.assertIn("FINRA", e["us_broker_indicators"]); self.assertIn("SIPC", e["us_broker_indicators"])
            self.assertTrue((out / e["text_file"]).exists())
            self.assertIn("Balance 123.45", (out / e["text_file"]).read_text(encoding="utf-8"))

    def test_encrypted_pdf_password_not_written_to_manifest(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / "s"; root.mkdir()
            self._make_pdf(root / "a.pdf", "ENCRYPTED SAMPLE TEXT", password="synthetic-pw-123")
            out = Path(d) / "w"
            # no password -> status password_failed, exit 1
            env = os.environ.copy(); env.pop("OVERSEAS_TAX_PDF_PASSWORDS", None)
            r = subprocess.run([sys.executable, str(EXTRACT), str(root), str(out)], capture_output=True, text=True, env=env)
            self.assertEqual(r.returncode, 1)
            m = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(m["files"][0]["status"], "password_failed")
            # with env password -> ok and manifest must not contain password
            env["OVERSEAS_TAX_PDF_PASSWORDS"] = "wrong-one,synthetic-pw-123"
            r = subprocess.run([sys.executable, str(EXTRACT), str(root), str(out)], capture_output=True, text=True, env=env)
            self.assertEqual(r.returncode, 0, r.stderr)
            txt = (out / "manifest.json").read_text(encoding="utf-8")
            self.assertNotIn("synthetic-pw-123", txt)
            m = json.loads(txt)
            self.assertEqual(m["files"][0]["status"], "ok")
            self.assertTrue(m["files"][0]["password_matched"])


if __name__ == "__main__":
    unittest.main()
