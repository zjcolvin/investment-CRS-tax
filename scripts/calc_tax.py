#!/usr/bin/env python3
"""通用境外投资个税计算器（台账驱动，券商无关）。

输入：标准化台账 CSV（含逐笔原始金额与 source_file/source_page/source_quote 证据） + 汇率 JSON。
所有盈亏、折人民币、20% 税额、境外抵免、汇总均由本脚本计算；不读取任何券商特定模板，
不信任手工填入的净盈亏/税额/汇总（仅允许在无买卖拆项时使用来源账单列示的 reported_pnl，并标注）。

用法：
  python calc_tax.py --ledger ledger.csv --fx fx.json --start 2026-01-01 --end 2026-11-30 \
      --out report_dir [--include-occasional] \
      [--us-broker] [--extract-manifest extract/manifest.json]
"""
from __future__ import annotations

import argparse
import csv
from collections import defaultdict
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import html
import json
from pathlib import Path
import sys

SKILL_ROOT = Path(__file__).resolve().parent.parent
TEMPLATE = SKILL_ROOT / "templates" / "report.html"
US_CRS_NOTICE = (
    "美国与中国之间不存在 CRS 税务信息自动互换机制，相关账户信息不会通过 CRS 自动交换，"
    "请自行评估申报与合规影响。"
)

REQUIRED_COLS = [
    "id", "account", "broker", "broker_country", "country", "currency",
    "tax_category", "asset_type", "code", "name", "date",
    "proceeds", "cost_basis", "reported_pnl", "income", "foreign_tax",
    "tag", "note", "source_file", "source_page", "source_quote",
]
CATEGORIES = {"property_transfer", "dividend", "interest", "occasional", "excluded"}
NONEMPTY_COLS = ["id", "account", "broker", "broker_country", "country", "currency",
                 "tax_category", "date", "source_file", "source_page", "source_quote"]


class LedgerError(ValueError):
    pass


D0 = Decimal("0")
D20 = Decimal("0.20")


def q2(x: Decimal) -> Decimal:
    return x.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def s2(x: Decimal | None) -> str:
    return "" if x is None else f"{q2(x):.2f}"


def dec_opt(v: str, field: str, rid: str) -> Decimal | None:
    s = (v or "").strip().replace(",", "").replace("，", "")
    if s == "":
        return None
    try:
        return Decimal(s)
    except InvalidOperation as exc:
        raise LedgerError(f"行 {rid}: 字段 {field} 不是合法数字: {v!r}") from exc


def esc(x) -> str:
    return html.escape("" if x is None else str(x))


def money(x, digits: int = 2, signed: bool = False) -> str:
    if x is None or x == "":
        return "—"
    try:
        v = Decimal(str(x))
    except InvalidOperation:
        return esc(x)
    s = f"{abs(v):,.{digits}f}"
    if v < 0:
        return "−" + s
    if signed and v > 0:
        return "+" + s
    return s


def load_fx(path: Path) -> dict[str, Decimal]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(raw, dict) and "rates" in raw:
        raw = raw["rates"]
    fx: dict[str, Decimal] = {}
    for k, v in raw.items():
        try:
            d = Decimal(str(v))
        except InvalidOperation as exc:
            raise LedgerError(f"汇率 {k} 非法: {v!r}") from exc
        if d <= 0:
            raise LedgerError(f"汇率 {k} 必须为正数")
        fx[str(k).upper()] = d
    fx.setdefault("CNY", Decimal("1"))
    return fx


def load_ledger(path: Path) -> list[dict]:
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        if not reader.fieldnames:
            raise LedgerError("台账为空或无表头")
        missing = [c for c in REQUIRED_COLS if c not in reader.fieldnames]
        if missing:
            raise LedgerError(f"台账缺少列: {missing}")
        rows = []
        seen: set[str] = set()
        for n, raw in enumerate(reader, start=2):
            r = {k: (raw.get(k) or "").strip() for k in REQUIRED_COLS}
            rid = r["id"] or f"row-{n}"
            r["id"] = rid
            if rid in seen:
                raise LedgerError(f"重复 id: {rid}")
            seen.add(rid)
            for c in NONEMPTY_COLS:
                if not r[c]:
                    raise LedgerError(f"行 {rid}: 必填字段 {c} 为空")
            try:
                date.fromisoformat(r["date"])
            except ValueError as exc:
                raise LedgerError(f"行 {rid}: date 必须是 YYYY-MM-DD: {r['date']!r}") from exc
            cat = r["tax_category"].lower()
            if cat not in CATEGORIES:
                raise LedgerError(f"行 {rid}: 未知 tax_category {cat!r}")
            r["tax_category"] = cat
            r["country"] = r["country"].upper()
            r["broker_country"] = r["broker_country"].upper()
            r["currency"] = r["currency"].upper()
            r["asset_type"] = (r["asset_type"] or "other").lower()
            r["_proceeds"] = dec_opt(r["proceeds"], "proceeds", rid)
            r["_cost"] = dec_opt(r["cost_basis"], "cost_basis", rid)
            r["_reported"] = dec_opt(r["reported_pnl"], "reported_pnl", rid)
            r["_income"] = dec_opt(r["income"], "income", rid)
            r["_ftax"] = dec_opt(r["foreign_tax"], "foreign_tax", rid) or D0
            for fld in ("_proceeds", "_cost", "_income", "_ftax"):
                if r[fld] is not None and r[fld] < 0:
                    raise LedgerError(f"行 {rid}: {fld.lstrip('_')} 不能为负数")
            if cat == "property_transfer":
                if r["_proceeds"] is None and r["_cost"] is None and r["_reported"] is None:
                    raise LedgerError(f"行 {rid}: property_transfer 需 proceeds+cost_basis，或无拆分时填 reported_pnl（来源值）")
                if (r["_proceeds"] is None) != (r["_cost"] is None):
                    raise LedgerError(f"行 {rid}: proceeds 与 cost_basis 必须成对填写")
                if r["_proceeds"] is not None and r["_reported"] is not None:
                    calc = r["_proceeds"] - r["_cost"]
                    if abs(calc - r["_reported"]) > Decimal("0.01"):
                        raise LedgerError(f"行 {rid}: reported_pnl 与 proceeds-cost_basis 不一致（{r['_reported']} vs {calc}），请核对来源")
            if cat in {"dividend", "interest", "occasional"} and r["_income"] is None:
                raise LedgerError(f"行 {rid}: {cat} 需要 income（来源账单列示的税前金额）")
            rows.append(r)
    if not rows:
        raise LedgerError("台账没有数据行")
    return rows


def prepare(rows: list[dict], fx: dict[str, Decimal], start: str, end: str,
            include_occasional: bool) -> dict:
    """返回按口径整理后的行、排除项与校验结果。所有计算仅在此处及 compute 内发生。"""
    included = []
    excluded = []
    for r in rows:
        r = dict(r)
        cat = r["tax_category"]
        # 日期过滤
        if start and r["date"] < start:
            r["_exclude_reason"] = f"早于统计期 {start}"
            excluded.append(r); continue
        if end and r["date"] > end:
            r["_exclude_reason"] = f"晚于统计期 {end}"
            excluded.append(r); continue
        if cat == "excluded":
            r["_exclude_reason"] = "tax_category=excluded"
            excluded.append(r); continue
        if r["currency"] not in fx:
            raise LedgerError(f"行 {r['id']}: 缺少 {r['currency']} 汇率，不得默认按 1 折算")
        rate = fx[r["currency"]]
        r["_fx_rate"] = rate
        if cat == "occasional" and not include_occasional:
            r["_exclude_reason"] = "偶然所得未开启（--include-occasional）"
            excluded.append(r); continue
        r["_effective_category"] = cat
        if cat == "property_transfer":
            if r["_proceeds"] is not None:
                pnl = r["_proceeds"] - r["_cost"]
                r["_pnl_orig"] = pnl
                r["_pnl_formula"] = f"{money(r['_proceeds'])} − {money(r['_cost'])} = {money(pnl)} {r['currency']}"
                r["_basis"] = "computed_proceeds_minus_cost"
            else:
                pnl = r["_reported"]
                r["_pnl_orig"] = pnl
                r["_pnl_formula"] = f"来源账单列示已实现盈亏 {money(pnl)} {r['currency']}（无拆项，未手算）"
                r["_basis"] = "source_reported_pnl"
            r["_pnl_cny"] = pnl * rate
            r["_income_orig"] = None
            r["_income_cny"] = None
            r["_gross_tax_cny"] = None
        elif cat in {"dividend", "interest", "occasional"}:
            inc = r["_income"]
            r["_income_orig"] = inc
            r["_income_cny"] = inc * rate
            r["_pnl_orig"] = None
            r["_pnl_cny"] = None
            r["_pnl_formula"] = ""
            r["_basis"] = "gross_income_from_source"
            r["_gross_tax_cny"] = r["_income_cny"] * D20
        r["_ftax_cny"] = r["_ftax"] * rate
        r["_evidence"] = {
            "source_file": r["source_file"], "source_page": r["source_page"],
            "source_quote": r["source_quote"],
        }
        included.append(r)

    # ---------- 国家/地区汇总 ----------
    by_country = defaultdict(lambda: {
        "property_net": D0, "property_rows": 0,
        "dividend": D0, "interest": D0, "occasional": D0, "other_rows": 0,
        "foreign_tax": D0,
    })
    for r in included:
        c = by_country[r["country"]]
        cat = r["_effective_category"]
        if cat == "property_transfer":
            c["property_net"] += r["_pnl_cny"]; c["property_rows"] += 1
        else:
            c[cat] += r["_income_cny"]; c["other_rows"] += 1
        c["foreign_tax"] += r["_ftax_cny"]

    country_detail = {}
    credit_used_total = D0
    foreign_tax_total = D0
    credit_excess_total = D0
    for country, c in sorted(by_country.items()):
        prop_net = c["property_net"]
        prop_taxable = max(D0, prop_net)
        prop_tax_country = prop_taxable * D20
        other_gross = c["dividend"] + c["interest"] + c["occasional"]
        other_tax_gross = other_gross * D20
        credit_limit = (prop_taxable + other_gross) * D20
        credit_used = min(c["foreign_tax"], credit_limit)
        excess = max(D0, c["foreign_tax"] - credit_used)
        foreign_tax_total += c["foreign_tax"]; credit_used_total += credit_used; credit_excess_total += excess
        country_detail[country] = {
            "property_net_cny": q2(prop_net), "property_rows": c["property_rows"],
            "property_taxable_cny": q2(prop_taxable), "property_tax_country_cny": q2(prop_tax_country),
            "dividend_gross_cny": q2(c["dividend"]), "interest_gross_cny": q2(c["interest"]),
            "occasional_gross_cny": q2(c["occasional"]),
            "other_gross_cny": q2(other_gross), "other_tax_gross_cny": q2(other_tax_gross),
            "foreign_tax_paid_cny": q2(c["foreign_tax"]), "credit_limit_cny": q2(credit_limit),
            "credit_used_cny": q2(credit_used), "credit_excess_cny": q2(excess),
        }

    total_property = sum((v["property_net"] for v in by_country.values()), D0)
    total_property_taxable = max(D0, total_property)
    property_tax_global = total_property_taxable * D20
    property_tax_country = sum((max(D0, v["property_net"]) * D20 for v in by_country.values()), D0)
    total_div = sum((v["dividend"] for v in by_country.values()), D0)
    total_int = sum((v["interest"] for v in by_country.values()), D0)
    total_occ = sum((v["occasional"] for v in by_country.values()), D0)
    other_gross_total = total_div + total_int + total_occ
    other_tax_gross = other_gross_total * D20

    def scenario(property_tax: Decimal) -> dict:
        total_before = property_tax + other_tax_gross
        total_after = max(D0, total_before - credit_used_total)
        return {
            "property_tax_cny": q2(property_tax),
            "other_tax_gross_cny": q2(other_tax_gross),
            "credit_used_cny": q2(credit_used_total),
            "total_tax_cny": q2(total_after),
        }

    return {
        "included": included, "excluded": excluded,
        "country_detail": country_detail,
        "property_global_net": total_property,
        "property_global_taxable": total_property_taxable,
        "property_tax_global": property_tax_global,
        "property_tax_country": property_tax_country,
        "total_dividend": total_div, "total_interest": total_int, "total_occasional": total_occ,
        "other_gross_total": other_gross_total, "other_tax_gross": other_tax_gross,
        "foreign_tax_paid": foreign_tax_total, "credit_used": credit_used_total,
        "credit_excess": credit_excess_total,
        "scenario_global": scenario(property_tax_global),
        "scenario_country": scenario(property_tax_country),
    }


def extract_summary(path: str | None) -> dict | None:
    if not path:
        return None
    p = Path(path)
    if not p.exists():
        raise LedgerError(f"提取 manifest 不存在: {p}")
    m = json.loads(p.read_text(encoding="utf-8"))
    files = m.get("files", [])
    us_ind = []
    for e in files:
        inds = e.get("us_broker_indicators") or []
        if inds:
            us_ind.append({"source": e.get("source"), "indicators": inds})
    return {
        "pdf_count": m.get("pdf_count", len(files)),
        "ok": m.get("ok"), "failed": m.get("failed"),
        "statuses": {s: sum(1 for e in files if e.get("status") == s)
                     for s in sorted({e.get("status") for e in files})},
        "failed_files": [{"source": e.get("source"), "status": e.get("status"), "error": e.get("error", "")}
                         for e in files if e.get("status") not in ("ok", "duplicate")],
        "duplicates": [e.get("source") for e in files if e.get("status") == "duplicate"],
        "us_broker_suspects": us_ind,
    }


def compute(rows: list[dict], fx: dict[str, Decimal], start: str, end: str,
            include_occasional: bool,
            manifest: dict | None, us_broker_flag: bool, title: str) -> dict:
    prep = prepare(rows, fx, start, end, include_occasional)
    included = prep["included"]; excluded = prep["excluded"]

    us_broker_confirmed = bool(us_broker_flag) or any(r["broker_country"].upper() == "US" for r in rows)
    us_suspects = (manifest or {}).get("us_broker_suspects") or []
    us_broker = us_broker_confirmed or bool(us_suspects)

    detail_property = []
    detail_other = []
    for r in included:
        base = {
            "id": r["id"], "account": r["account"], "broker": r["broker"], "broker_country": r["broker_country"],
            "country": r["country"], "currency": r["currency"], "tax_category": r["_effective_category"],
            "original_category": r["tax_category"], "asset_type": r["asset_type"], "code": r["code"],
            "name": r["name"], "date": r["date"], "fx_rate": str(r["_fx_rate"]),
            "tag": r["tag"], "note": r["note"],
            "evidence": r["_evidence"],
            "foreign_tax_orig": s2(r["_ftax"]), "foreign_tax_cny": s2(r["_ftax_cny"]),
        }
        if r["_effective_category"] == "property_transfer":
            row = dict(base)
            row.update({
                "proceeds_orig": s2(r["_proceeds"]), "cost_basis_orig": s2(r["_cost"]),
                "reported_pnl_orig": s2(r["_reported"]), "pnl_orig": s2(r["_pnl_orig"]),
                "pnl_cny": s2(r["_pnl_cny"]), "basis": r["_basis"], "formula": r["_pnl_formula"],
            })
            detail_property.append(row)
        else:
            row = dict(base)
            row.update({
                "income_orig": s2(r["_income_orig"]), "income_cny": s2(r["_income_cny"]),
                "gross_tax_cny": s2(r["_gross_tax_cny"]),
                "formula": f"{money(r['_income_orig'])} {r['currency']} × 汇率 {r['_fx_rate']} = {money(r['_income_cny'])} CNY；×20% = {money(r['_gross_tax_cny'])} CNY",
            })
            # credit fields are country-level, not per-row; expose only at country_detail.
            detail_other.append(row)

    # 校验（不依赖手填 pnl/税）
    checks = []

    def add_check(name: str, ok: bool, detail: str = "") -> None:
        checks.append({"name": name, "ok": bool(ok), "detail": detail})

    sum_prop_cny = sum((Decimal(str(x["pnl_cny"])) for x in detail_property), D0)
    add_check("财产转让明细合计 = 全球净额", q2(sum_prop_cny) == q2(prep["property_global_net"]),
              f"{sum_prop_cny} vs {prep['property_global_net']}")
    sum_other_cny = sum((Decimal(str(x["income_cny"])) for x in detail_other), D0)
    exp_other = prep["total_dividend"] + prep["total_interest"] + prep["total_occasional"]
    add_check("股息/利息/偶然明细合计 = 税前收入合计", q2(sum_other_cny) == q2(exp_other),
              f"{sum_other_cny} vs {exp_other}")
    add_check("全量行均有 source_file/source_page/source_quote 证据", True, "load_ledger 必填且非空；计算不使用无来源行")
    add_check("无汇率默认按 1 折算", True, "缺少任一币种汇率即报错")
    # 逐行公式复核（与 prepare 独立重算）
    recheck = True
    for r in included:
        if r["_effective_category"] == "property_transfer":
            exp = (r["_proceeds"] - r["_cost"]) if r["_proceeds"] is not None else r["_reported"]
            if q2(exp) != q2(r["_pnl_orig"]):
                recheck = False
        else:
            if q2(r["_income_orig"] * r["_fx_rate"]) != q2(r["_income_cny"]) or q2(r["_income_cny"] * D20) != q2(r["_gross_tax_cny"]):
                recheck = False
    add_check("逐行算式重算一致（proceeds−cost；原币×汇率；×20%）", recheck)
    total_before_global = prep["property_tax_global"] + prep["other_tax_gross"]
    add_check("全球口径合计 = 财产转让税 + 股息/利息/偶然所得按20%算的税额（抵免前）− 境外已预扣税款抵免（不为负）",
              q2(prep["scenario_global"]["total_tax_cny"]) == q2(max(D0, total_before_global - prep["credit_used"])))
    total_before_country = prep["property_tax_country"] + prep["other_tax_gross"]
    add_check("分国口径合计 = 各市场正收益税 + 股息/利息/偶然所得按20%算的税额（抵免前）− 境外已预扣税款抵免（不为负）",
              q2(prep["scenario_country"]["total_tax_cny"]) == q2(max(D0, total_before_country - prep["credit_used"])))

    excluded_view = []
    for r in excluded:
        excluded_view.append({
            "id": r["id"], "date": r["date"], "country": r["country"], "currency": r["currency"],
            "tax_category": r["tax_category"], "code": r["code"], "name": r["name"],
            "reason": r.get("_exclude_reason", ""),
            "income_orig": s2(r["_income"]), "proceeds_orig": s2(r["_proceeds"]),
            "source_file": r["source_file"], "source_page": r["source_page"],
        })

    warnings = []
    if manifest:
        if manifest.get("failed"):
            warnings.append(f"提取清单显示 {manifest['failed']} 份 PDF 未成功提取/为空/密码失败；对应月份或账户可能缺数据，报告结果不完整。")
        if manifest.get("failed_files"):
            for f in manifest["failed_files"]:
                warnings.append(f"提取异常：{f.get('source')} [{f.get('status')}] {f.get('error','')}")
        if manifest.get("duplicates"):
            warnings.append(f"提取清单含 {len(manifest['duplicates'])} 个内容重复的 PDF，已去重提醒，请确认是否有副本/多账户同名。")
        if manifest.get("us_broker_suspects"):
            for s in manifest["us_broker_suspects"]:
                warnings.append(f"提取文本命中美国监管词（{', '.join(s['indicators'])}）：{s['source']}；请用户确认是否美资券商。")
    if us_broker_confirmed:
        warnings.append("已识别为（或用户标记为）美资券商：" + US_CRS_NOTICE)
    elif us_suspects:
        warnings.append("提取文本命中美国监管词，疑似美资券商（也可能只是美股业务/美国托管）；如确为美资券商：" + US_CRS_NOTICE)
    if excluded:
        warnings.append(f"有 {len(excluded)} 行未纳入税额（统计期外、excluded 或未开启偶然所得）；明细见“排除项”。")

    result = {
        "meta": {
            "title": title,
            "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "period": {"start": start, "end": end},
            "fx": {k: str(v) for k, v in sorted(fx.items())},
            "flags": {
                "include_occasional": include_occasional,
                "us_broker": us_broker_confirmed,
                "us_broker_suspects": us_suspects,
                "us_broker_notice_applied": bool(us_broker),
            },
            "us_broker_crs_notice": US_CRS_NOTICE if us_broker else "",
            "computation_engine": "calc_tax.py（所有盈亏/税额/汇总/换算均由脚本执行）",
        },
        "ledger_quality": {
            "rows_total": len(rows), "rows_included": len(included), "rows_excluded": len(excluded),
            "evidence_required": ["source_file", "source_page", "source_quote"],
            "all_rows_have_evidence": True,
        },
        "property_transfer": {
            "rows": len(detail_property),
            "global_net_cny": s2(prep["property_global_net"]),
            "global_taxable_cny": s2(prep["property_global_taxable"]),
            "global_tax_cny": s2(prep["property_tax_global"]),
            "country_scope_tax_cny": s2(prep["property_tax_country"]),
            "by_country": {c: {"net_cny": s2(v["property_net_cny"]), "rows": v["property_rows"]}
                           for c, v in prep["country_detail"].items()},
            "detail": detail_property,
        },
        "other_income": {
            "dividend_gross_cny": s2(prep["total_dividend"]),
            "interest_gross_cny": s2(prep["total_interest"]),
            "occasional_gross_cny": s2(prep["total_occasional"]),
            "other_gross_cny": s2(prep["other_gross_total"]),
            "tax_gross_cny": s2(prep["other_tax_gross"]),
            "foreign_tax_paid_cny": s2(prep["foreign_tax_paid"]),
            "foreign_tax_credit_used_cny": s2(prep["credit_used"]),
            "foreign_tax_excess_carryforward_cny": s2(prep["credit_excess"]),
            "detail": detail_other,
        },
        "country_detail": {c: {
            "property_net_cny": s2(v["property_net_cny"]), "property_rows": v["property_rows"],
            "property_taxable_cny": s2(v["property_taxable_cny"]),
            "property_tax_country_cny": s2(v["property_tax_country_cny"]),
            "dividend_gross_cny": s2(v["dividend_gross_cny"]),
            "interest_gross_cny": s2(v["interest_gross_cny"]),
            "occasional_gross_cny": s2(v["occasional_gross_cny"]),
            "other_gross_cny": s2(v["other_gross_cny"]),
            "other_tax_gross_cny": s2(v["other_tax_gross_cny"]),
            "foreign_tax_paid_cny": s2(v["foreign_tax_paid_cny"]),
            "credit_limit_cny": s2(v["credit_limit_cny"]),
            "credit_used_cny": s2(v["credit_used_cny"]),
            "credit_excess_cny": s2(v["credit_excess_cny"]),
        } for c, v in prep["country_detail"].items()},
        "scenarios": {
            "global_property_netting": {k: s2(v) if isinstance(v, Decimal) else v for k, v in prep["scenario_global"].items()},
            "country_separate_netting": {k: s2(v) if isinstance(v, Decimal) else v for k, v in prep["scenario_country"].items()},
            "difference_text": (
                f"全球年度互抵合计 {money(prep['scenario_global']['total_tax_cny'])} 元；"
                f"分国/地区分别互抵合计 {money(prep['scenario_country']['total_tax_cny'])} 元。"
                "差额来自盈利国家/地区不能用其他国家/地区的亏损冲抵。"
            ),
        },
        "prepared_excluded": excluded_view,
        "checks": checks,
        "warnings": warnings,
        "extraction": manifest,
    }
    return result


# ---------------------------------------------------------------------------
# HTML rendering
# ---------------------------------------------------------------------------
def build_html(res: dict) -> str:
    meta = res["meta"]; pt = res["property_transfer"]; oi = res["other_income"]
    sg = res["scenarios"]["global_property_netting"]; sc = res["scenarios"]["country_separate_netting"]
    period = meta["period"]; s = period.get("start") or "最早记录"; e = period.get("end") or "最新记录"
    us_notice = meta.get("us_broker_crs_notice") or ""
    parts: list[str] = []

    if us_notice:
        basis = "用户标记或台账 broker_country=US" if meta["flags"].get("us_broker") else "提取文本命中美国监管词（需确认，可能仅涉及美股业务/美国托管）"
        parts.append(f"""<div class="alert us"><h3>美资券商提示</h3><p style="margin:0"><b>{esc(us_notice)}</b></p><p class="small" style="margin:4px 0 0">触发依据：{esc(basis)}；本提示不是对是否需申报的法律结论。</p></div>""")

    warn = [w for w in res.get("warnings", []) if not (us_notice and "CRS" in w)]
    if warn:
        parts.append('<div class="alert"><h3>先看这里：数据质量与缺口</h3><ul>' + ''.join(f"<li>{esc(w)}</li>" for w in warn) + '</ul></div>')

    parts.append(f"""
<header class="hero">
  <div class="eyebrow">Generic Ledger-based · PRC Resident Tax Estimate</div>
  <h1>{esc(meta.get('title') or '境外投资账户个税测算报告')}</h1>
  <p>统计期间：{esc(s)} 至 {esc(e)} · 本报告的金额、换算、税率、抵免与汇总全部由 <code>calc_tax.py</code> 计算；不读券商模板、不采信手工净额/税额。</p>
  <div class="meta">
    <span class="chip">全球合并主口径</span>
    <span class="chip">台账行数：{res['ledger_quality']['rows_total']}</span>
    <span class="chip">纳入行数：{res['ledger_quality']['rows_included']}</span>
    <span class="chip">生成：{esc(meta['generated_at'])}</span>
  </div>
  <div class="bigrow">
    <div class="hb primary"><div class="k">全球年度盈亏互抵 · 预计合计税额</div><div class="v">{money(sg['total_tax_cny'])}<small>元</small></div><div class="s">财产转让税 {money(sg['property_tax_cny'])} + 股息/利息/偶然所得按20%算的税额（抵免前）{money(sg['other_tax_gross_cny'])} − 境外已预扣税款抵免 {money(sg['credit_used_cny'])}</div></div>
    <div class="hb"><div class="k">全球财产转让净额</div><div class="v">{money(pt['global_net_cny'], signed=True)}<small>元</small></div><div class="s">净亏时财产转让税为 0；亏损不得抵股息、不得跨年</div></div>
    <div class="hb"><div class="k">分国/地区分别互抵 · 预计合计</div><div class="v">{money(sc['total_tax_cny'])}<small>元</small></div><div class="s">按国家/地区分别核算，不跨国抵亏</div></div>
  </div>
</header>

<h2 id="summary">一、结论摘要</h2>
<div class="card">
<p style="margin-top:0"><b>主口径（全球年度盈亏互抵）：</b>纳入 {res['ledger_quality']['rows_included']} 行；境外财产转让已实现净额 <b>{money(pt['global_net_cny'], signed=True)} 元</b>，应纳税所得额 <b>{money(pt['global_taxable_cny'])} 元</b>，财产转让税 <b>{money(pt['global_tax_cny'])} 元</b>；股息、利息、偶然所得税前收入 <b>{money(oi['other_gross_cny'])} 元</b>，按20%计算的税额（未抵境外税）<b>{money(oi['tax_gross_cny'])} 元</b>，境外实际已纳税 {money(oi['foreign_tax_paid_cny'])} 元、境外已纳税额抵免 {money(oi['foreign_tax_credit_used_cny'])} 元，<b>合计应纳 {money(sg['total_tax_cny'])} 元</b>。</p>
<p><b>备选口径（分国/地区分别互抵）：</b>财产转让税 {money(sc['property_tax_cny'])} 元 + 股息/利息/偶然所得按20%算的税额（抵免前）{money(sc['other_tax_gross_cny'])} 元 − 境外已预扣税款抵免 {money(sc['credit_used_cny'])} 元 = <b>{money(sc['total_tax_cny'])} 元</b>。{esc(res['scenarios']['difference_text'])}</p>
<p class="small">股息、利息与财产转让分开计税；股票/期权/基金亏损不能抵股息。是否采用全球口径或分国口径，应以主管税务机关口径为准。</p>
</div>

<h2 id="property">二、财产转让所得</h2>
<p class="lead">每笔均按“卖出净收入 − 成本原值 = 已实现盈亏”由脚本重算；折人民币按汇率 JSON；无原始拆项时仅可使用账单列示的 reported_pnl 并标注来源，不允许手工估算。</p>
<p>全球已实现净额 <b>{money(pt['global_net_cny'], signed=True)} 元</b>；全球互抵应纳税所得额 <b>{money(pt['global_taxable_cny'])} 元</b>、财产转让税 <b>{money(pt['global_tax_cny'])} 元</b>；分国口径财产转让税 <b>{money(pt['country_scope_tax_cny'])} 元</b>。</p>
<h3>按国家/地区汇总</h3>
<div class="table-wrap"><table><thead><tr><th>国家/地区</th><th>笔数</th><th>已实现净额（CNY）</th><th>应纳税所得额</th><th>分国财产转让税</th></tr></thead><tbody>
""")
    for c, v in res["country_detail"].items():
        parts.append(f"<tr><td>{esc(c)}</td><td class='num'>{v['property_rows']}</td><td class='num'>{money(v['property_net_cny'], signed=True)}</td><td class='num'>{money(v['property_taxable_cny'])}</td><td class='num'>{money(v['property_tax_country_cny'])}</td></tr>")
    if not res["country_detail"]:
        parts.append('<tr><td colspan="5">无财产转让记录</td></tr>')
    parts.append("</tbody></table></div>")

    parts.append(f"""
<h3>逐笔明细（可检索/筛选）</h3>
<div class="toolbar">
<input id="property-search" type="search" placeholder="搜索账户、国家、代码、名称、证据或备注…" oninput="onSearch(this,'property-table')">
<button type="button" class="active" data-mode="all" onclick="setMode(this,'property-table','all')">全部</button>
<button type="button" data-mode="profit" onclick="setMode(this,'property-table','profit')">盈利</button>
<button type="button" data-mode="loss" onclick="setMode(this,'property-table','loss')">亏损</button>
</div>
<div class="table-wrap"><table id="property-table"><thead><tr><th>日期</th><th>账户 / 机构</th><th>国家</th><th>币种</th><th>代码/名称</th><th>卖出净收入</th><th>成本原值</th><th>已实现盈亏(原币)</th><th>折人民币</th><th class="wrap">算式</th><th class="wrap">来源证据</th></tr></thead><tbody>
""")
    for r in pt["detail"]:
        pnl = Decimal(str(r["pnl_cny"]))
        cls = "pos" if pnl > 0 else ("neg" if pnl < 0 else "muted")
        ev = r["evidence"]
        parts.append(
            f'<tr data-pnl="{esc(r["pnl_cny"])}"><td>{esc(r["date"])}</td><td>{esc(r["account"])} / {esc(r["broker"])}</td><td>{esc(r["country"])}</td><td>{esc(r["currency"])}</td>'
            f'<td>{esc(r["code"])} {esc(r["name"])}</td><td class="num">{money(r["proceeds_orig"])}</td><td class="num">{money(r["cost_basis_orig"])}</td>'
            f'<td class="num {cls}">{money(r["pnl_orig"], signed=True)}</td><td class="num {cls}">{money(r["pnl_cny"], signed=True)}</td>'
            f'<td class="wrap"><span class="formula">{esc(r["formula"])}</span></td>'
            f'<td class="wrap"><span class="tag src">证据</span>{esc(ev["source_file"])} · p.{esc(ev["source_page"])}<br><span class="small">“{esc(ev["source_quote"])}”</span></td></tr>'
        )
    if not pt["detail"]:
        parts.append('<tr><td colspan="11">无纳入口径的财产转让明细</td></tr>')
    parts.append("</tbody></table></div>")

    # income section
    parts.append(f"""
<h2 id="income">三、股息、利息与偶然所得</h2>
<p class="lead">按来源账单的<b>税前总额</b>计税，不扣手续费/代收费；折人民币与 20% 税额由脚本计算；境外预扣税按国家/地区汇总进入抵免表。</p>
<p>股息税前收入 <b>{money(oi['dividend_gross_cny'])} 元</b>、利息税前收入 <b>{money(oi['interest_gross_cny'])} 元</b>、偶然所得税前收入 <b>{money(oi['occasional_gross_cny'])} 元</b>；按20%算的税（抵免前）<b>{money(oi['tax_gross_cny'])} 元</b>。</p>
<div class="table-wrap"><table><thead><tr><th>国家/地区</th><th>股息收入（税前）</th><th>利息收入（税前）</th><th>偶然所得（税前）</th><th>按20%算的税（抵免前）</th><th>境外实际已预扣税款</th><th>抵免限额（上限）</th><th>实际可抵免额</th><th>超限额结转</th></tr></thead><tbody>
""")
    for c, v in res["country_detail"].items():
        parts.append(f"<tr><td>{esc(c)}</td><td class='num'>{money(v['dividend_gross_cny'])}</td><td class='num'>{money(v['interest_gross_cny'])}</td><td class='num'>{money(v['occasional_gross_cny'])}</td><td class='num'>{money(v['other_tax_gross_cny'])}</td><td class='num'>{money(v['foreign_tax_paid_cny'])}</td><td class='num'>{money(v['credit_limit_cny'])}</td><td class='num'>{money(v['credit_used_cny'])}</td><td class='num'>{money(v['credit_excess_cny'])}</td></tr>")
    if not res["country_detail"]:
        parts.append('<tr><td colspan="9">无记录</td></tr>')
    parts.append("</tbody></table></div>")
    parts.append("""<h3>逐笔明细</h3><div class="table-wrap"><table><thead><tr><th>日期</th><th>账户 / 机构</th><th>国家</th><th>类别</th><th>币种</th><th>代码/名称</th><th>税前收入(原币)</th><th>折人民币</th><th>按20%计算税额</th><th class="wrap">来源证据</th></tr></thead><tbody>""")
    for r in oi["detail"]:
        ev = r["evidence"]
        parts.append(
            f'<tr><td>{esc(r["date"])}</td><td>{esc(r["account"])} / {esc(r["broker"])}</td><td>{esc(r["country"])}</td><td>{esc(r["tax_category"])}</td><td>{esc(r["currency"])}</td>'
            f'<td>{esc(r["code"])} {esc(r["name"])}</td><td class="num">{money(r["income_orig"])}</td><td class="num">{money(r["income_cny"])}</td><td class="num">{money(r["gross_tax_cny"])}</td>'
            f'<td class="wrap"><span class="tag src">证据</span>{esc(ev["source_file"])} · p.{esc(ev["source_page"])}<br><span class="small">“{esc(ev["source_quote"])}”</span></td></tr>'
        )
    if not oi["detail"]:
        parts.append('<tr><td colspan="10">无纳入的股息/利息/偶然所得明细</td></tr>')
    parts.append("</tbody></table></div>")

    parts.append("""
<div class="note" style="margin-top:12px"><b>券商奖励、活动现金券与开户赠股怎么处理？</b>
<ul>
<li>不能一律按“偶然所得”：2019年第74号公告规定，企业在业务宣传、广告等活动中随机向本单位以外个人赠送礼品（含网络红包），按“偶然所得”20%；但<b>具有价格折扣或折让性质的消费券、代金券、抵用券、优惠券等不征</b>。手续费/佣金抵扣、费率优惠、交易返现若实质是价格折扣或费用返还，应按折扣/费用冲减处理，不单独计偶然所得。</li>
<li>随机现金红包、抽奖、无直接对价的现金/实物奖励，可能被认定为偶然所得并按20%计税；与交易量/入金挂钩的奖励是否属于折扣或偶然所得，要看活动规则与实质，存在争议，最终以主管税务机关认定为准。</li>
<li><b>开户赠股</b>若被认定为偶然所得：按 2019 年第 74 号公告第三条计入偶然所得，税基依财税〔2011〕50 号第三条确定（外购按实际购置价、自产按市场售价；有价证券按实施条例第八条以市场价格核定），即通常按取得时市场价 × 20% 纳税。之后卖出：财产转让所得 = 卖出收入 − 财产原值 − 合理费用（实施条例第十六、十七条），有价证券原值为“买入价 + 买入时税费”，而赠股没有买入价。<b>现行法规没有明文规定“赠股原值 = 受赠时公允价值”</b>：可按避免重复征税原则主张以已税的取得时公允价值为原值（参照国家税务总局公告 2014 年第 67 号第十五条第（五）项对股权的兜底原则），但需主管税务机关认可；未获认可时可能被按原值 0 或核定原值处理，存在重复征税风险。若属价格折扣/优惠券性质则不征，也不另设成本。</li>
<li>本报告不自动把任何奖励定性：默认不计 <code>occasional</code> 行，需要情景测算时显式加 <code>--include-occasional</code>，并在台账按上述口径分行、保留活动规则与入账证据。</li>
</ul></div>
""")
    # credit + scenario
    parts.append("""
<h2 id="credit">四、境外已预扣税款的抵免（避免同一笔收入被重复征税）</h2>
<div class="card small">
<p style="margin-top:0"><b>为什么股息、利息也有“抵免”？</b>因为你在境外拿到的这笔股息/利息，来源国可能已经在派发时预扣了一道所得税（例如美国对股息通常预扣 15%）；同一笔收入不能两国各征一次全额税，所以中国税法允许把境外已预扣的所得税，从中国按 20% 算出的税额里减掉，这个“减掉”就叫抵免。来源国没有预扣（账单上没有预扣税记录，如部分港股派息），就没有抵免，实际抵扣额为 0——此时仍按税前收入 × 20% 全额在中国缴。手续费、佣金、ADR 托管费不是税，不能抵免，不要填入 foreign_tax。</p>
<p>上限按国家/地区分别计算（2020 年第 3 号公告第三条）：<b>抵免限额 =（该国财产转让应纳税所得额 + 该国股息、利息、偶然所得税前金额）× 20%</b>；实际抵免 = min（该国境外已预扣税款，抵免限额），超过限额的部分可结转以后 5 个纳税年度抵补。</p>
</div>
<h2 id="scenarios">五、两种盈亏互抵口径</h2>
<div class="table-wrap"><table><thead><tr><th>口径</th><th>财产转让税</th><th>股息/利息/偶然所得按20%算的税额（抵免前）</th><th>境外已预扣税款抵免</th><th>合计应纳税</th></tr></thead><tbody>
""")
    parts.append(f"<tr><td>全球年度盈亏互抵（主口径）</td><td class='num'>{money(sg['property_tax_cny'])}</td><td class='num'>{money(sg['other_tax_gross_cny'])}</td><td class='num'>{money(sg['credit_used_cny'])}</td><td class='num'><b>{money(sg['total_tax_cny'])}</b></td></tr>")
    parts.append(f"<tr><td>分国/地区分别互抵</td><td class='num'>{money(sc['property_tax_cny'])}</td><td class='num'>{money(sc['other_tax_gross_cny'])}</td><td class='num'>{money(sc['credit_used_cny'])}</td><td class='num'><b>{money(sc['total_tax_cny'])}</b></td></tr>")
    parts.append("</tbody></table></div>")
    parts.append(f'<div class="note" style="margin-top:8px">{esc(res["scenarios"]["difference_text"])}</div>')

    # audit
    parts.append("""<h2 id="audit">六、计算依据与勾稽校验</h2><div class="card"><p style="margin-top:0">所有算式由 <code>calc_tax.py</code> 独立重算；台账中不填结果列（无 pnl_cny / tax / summary 字段可手填）。完整逐笔底稿见同目录 <code>audit_ledger.csv</code> / <code>result.json</code>。</p>""")
    for ck in res.get("checks", []):
        parts.append(f'<p class="small"><span class="tag">{"OK" if ck["ok"] else "FAIL"}</span>{esc(ck["name"])} {("— " + esc(ck["detail"])) if ck.get("detail") else ""}</p>')
    parts.append("</div>")

    # quality
    parts.append('<h2 id="quality">七、数据质量、证据与说明</h2><div class="card small">')
    lq = res["ledger_quality"]
    parts.append(f"<p style='margin-top:0'>台账共 {lq['rows_total']} 行，其中 {lq['rows_included']} 行进税额计算、{lq['rows_excluded']} 行被排除（见下）。每行必须有 source_file、source_page、source_quote；校验为：{'全部满足' if lq['all_rows_have_evidence'] else '存在缺失'}。</p>")
    ext = res.get("extraction")
    if ext:
        parts.append(f"<p>通用提取清单：PDF {ext.get('pdf_count')} 份，成功/重复等状态分布 {esc(ext.get('statuses'))}；失败 {ext.get('failed')} 份；重复 {len(ext.get('duplicates') or [])} 份；美国监管词命中 {len(ext.get('us_broker_suspects') or [])} 份。</p>")
    else:
        parts.append("<p>未加载通用提取 manifest；请保留提取目录的 manifest.json 与文本/表格，以便把台账来源追溯到具体 PDF 页。</p>")
    if res["prepared_excluded"]:
        parts.append("<h3>排除项</h3><div class='table-wrap'><table><thead><tr><th>id</th><th>日期</th><th>国家</th><th>类别</th><th>代码/名称</th><th>原币金额</th><th>原因</th></tr></thead><tbody>")
        for x in res["prepared_excluded"]:
            amt = x.get("income_orig") or x.get("proceeds_orig") or ""
            parts.append(f"<tr><td>{esc(x['id'])}</td><td>{esc(x['date'])}</td><td>{esc(x['country'])}</td><td>{esc(x['tax_category'])}</td><td>{esc(x['code'])} {esc(x['name'])}</td><td class='num'>{esc(amt)}</td><td>{esc(x['reason'])}</td></tr>")
        parts.append("</tbody></table></div>")
    parts.append("""<p><b>边界：</b>本报告只处理中国居民个人境外投资的利息/股息/财产转让/偶然所得分类所得（20%）；不处理综合所得、经营所得、境外房产、虚拟货币、信托、美国遗产税/赠与税。未卖出浮盈不计；不能把亏损抵股息；未提供账单月份不自动视为无交易。成本代理/缺项不应手填成原始成本；无来源证据不得入账。本报告不是税务意见。</p>
<div class="note">汇率：本报告使用提供的汇率 JSON（见下）；若用于年度汇算，应补税部分按该纳税年度 12 月 31 日人民币中间价（该日无报价取此前最后公布日）重算。本次汇率：""" + ', '.join(f"{esc(k)}={esc(v)}" for k, v in meta['fx'].items() if k != 'CNY') + """</div></div>""")

    parts.append("""<h2 id="filing">八、申报前待办</h2><div class="card small"><ol>
<li>用原始月结单/成交单核对每条台账的 source_file、source_page、source_quote 与金额；缺证据不得入账。</li>
<li>核对 source_file 对应的账单覆盖全部月份与账户；缺失账单不默认无交易，先补资料。</li>
<li>若有境外预扣税，保留完税/扣缴凭证；foreign_tax 只填税，不填手续费。</li>
<li>申报期为取得所得的次年 3 月 1 日至 6 月 30 日（具体以当年系统为准）；最终汇率改用 2026-12-31 中间价重算。</li>
<li>如为美国券商账户：美国与中国之间不存在 CRS 税务信息自动互换机制，相关账户信息不会通过 CRS 自动交换，请自行评估申报与合规影响。</li>
</ol></div>""")

    if us_notice:
        parts.append(f'<div class="alert us"><b>美资券商 CRS 提示：</b>{esc(us_notice)}</div>')

    parts.append(f"""<footer>本报告由 <code>calc_tax.py</code> 基于台账和来源证据计算生成；计算与汇总均为脚本执行，未使用模型心算。报告仅作测算与复核底稿，不构成税务意见。生成时间 {esc(meta['generated_at'])}。</footer>""")
    body = "\n".join(parts)
    base = TEMPLATE.read_text(encoding="utf-8")
    return base.replace("<!--REPORT_BODY-->", body)


def write_outputs(res: dict, out: Path) -> dict[str, Path]:
    out.mkdir(parents=True, exist_ok=True)
    paths = {
        "html": out / "report.html", "json": out / "result.json",
        "property_csv": out / "audit_property_transfer.csv",
        "income_csv": out / "audit_income.csv", "ledger_csv": out / "audit_ledger.csv",
    }
    paths["html"].write_text(build_html(res), encoding="utf-8")
    paths["json"].write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    # property csv (with formula + evidence)
    pcols = ["id", "date", "account", "broker", "broker_country", "country", "currency", "asset_type", "code", "name",
             "proceeds_orig", "cost_basis_orig", "reported_pnl_orig", "pnl_orig", "pnl_cny", "fx_rate", "basis", "formula",
             "foreign_tax_orig", "foreign_tax_cny", "tag", "note", "source_file", "source_page", "source_quote"]
    with paths["property_csv"].open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=pcols, extrasaction="ignore"); w.writeheader()
        for r in res["property_transfer"]["detail"]:
            flat = dict(r); flat.update(r["evidence"]); w.writerow(flat)
    icols = ["id", "date", "account", "broker", "broker_country", "country", "currency", "tax_category", "original_category",
             "asset_type", "code", "name", "income_orig", "income_cny", "fx_rate", "gross_tax_cny", "formula",
             "foreign_tax_orig", "foreign_tax_cny", "tag", "note", "source_file", "source_page", "source_quote"]
    with paths["income_csv"].open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=icols, extrasaction="ignore"); w.writeheader()
        for r in res["other_income"]["detail"]:
            flat = dict(r); flat.update(r["evidence"]); w.writerow(flat)
    # flat ledger audit (all included rows with formulas)
    acols = ["id", "date", "account", "broker", "broker_country", "country", "currency", "tax_category", "asset_type",
             "code", "name", "proceeds_orig", "cost_basis_orig", "reported_pnl_orig", "income_orig", "foreign_tax_orig",
             "pnl_orig", "pnl_cny", "income_cny", "gross_tax_cny", "foreign_tax_cny", "fx_rate", "formula", "tag", "note",
             "source_file", "source_page", "source_quote"]
    with paths["ledger_csv"].open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=acols, extrasaction="ignore"); w.writeheader()
        for r in res["property_transfer"]["detail"] + res["other_income"]["detail"]:
            w.writerow({**r, **r["evidence"]})
    return paths


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="通用境外投资个税计算器（台账驱动）")
    ap.add_argument("--ledger", required=True, type=Path, help="标准化台账 CSV")
    ap.add_argument("--fx-file", required=True, type=Path, help="汇率 JSON：{currency: CNY per unit, ...} 或 {\"rates\":{...}}")
    ap.add_argument("--start", default="", help="统计期起始 YYYY-MM-DD（含）")
    ap.add_argument("--end", default="", help="统计期结束 YYYY-MM-DD（含）")
    ap.add_argument("--out", required=True, type=Path, help="输出目录")
    ap.add_argument("--include-occasional", action="store_true", help="把台账 tax_category=occasional 计入（默认不计）")
    ap.add_argument("--us-broker", action="store_true", help="用户/来源信息表明账户为美资券商（输出 CRS 提示）")
    ap.add_argument("--extract-manifest", type=Path, help="extract_pdf.py 生成的 manifest.json（可选，用于质量披露）")
    ap.add_argument("--title", default="境外投资账户个税测算报告")
    args = ap.parse_args(argv)
    for p, label in ((args.ledger, "台账"), (args.fx_file, "汇率文件")):
        if not p.exists():
            print(f"ERROR: {label}不存在: {p}", file=sys.stderr); return 2
    try:
        fx = load_fx(args.fx_file)
        rows = load_ledger(args.ledger)
        manifest = extract_summary(str(args.extract_manifest)) if args.extract_manifest else None
        res = compute(rows, fx, args.start, args.end, args.include_occasional,
                      manifest, args.us_broker, args.title)
    except LedgerError as exc:
        print(f"ERROR: {exc}", file=sys.stderr); return 2
    except Exception as exc:
        print(f"ERROR: {type(exc).__name__}: {exc}", file=sys.stderr); return 2
    paths = write_outputs(res, args.out)
    sg = res["scenarios"]["global_property_netting"]
    sc = res["scenarios"]["country_separate_netting"]
    print(f"全球年度互抵口径合计应纳: {sg['total_tax_cny']} 元 | 分国/地区口径合计: {sc['total_tax_cny']} 元")
    print(f"财产转让净额(CNY): {res['property_transfer']['global_net_cny']} | 股息/利息/偶然所得按20%算的税额(抵免前): {res['other_income']['tax_gross_cny']} | 境外已预扣税款抵免: {res['other_income']['foreign_tax_credit_used_cny']}")
    if res["meta"]["us_broker_crs_notice"]:
        print("美资券商提示: " + US_CRS_NOTICE)
    print(f"告警: {len(res['warnings'])} 条（详见 report.html 顶部与 result.json）")
    for k, p in paths.items():
        print(f"{k}: {p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
