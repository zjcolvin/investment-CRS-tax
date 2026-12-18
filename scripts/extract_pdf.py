#!/usr/bin/env python3
"""通用 PDF 月结单文本/表格提取器（券商无关）。

只做三件事，不做任何证券交易解析、金额推断或税额计算：
1. 递归发现根目录下所有 PDF（跳过隐藏目录与常见非账单目录）；
2. 对加密 PDF 依次尝试外部传入的候选密码（不写死密码、不写日志、不写入 manifest）；
3. 导出逐页文本、尽力导出表格为长表 CSV，并写 manifest.json 供逐笔归集与复核。

密码来源（二选一，不要把密码写进技能包）：
  export OVERSEAS_TAX_PDF_PASSWORDS="<候选密码1>,<候选密码2>"
  python extract_pdf.py <statements_dir> <work_dir> --password-file /path/to/pw.json
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import sys
import unicodedata
from datetime import datetime, timezone
from pathlib import Path

try:
    import pymupdf  # PyMuPDF
except Exception as exc:  # pragma: no cover
    raise SystemExit("需要 PyMuPDF：pip install pymupdf") from exc


US_BROKER_PATTERNS = [
    ("SIPC", re.compile(r"\bSIPC\b", re.I)),
    ("FINRA", re.compile(r"\bFINRA\b", re.I)),
    ("U.S. SEC", re.compile(r"U\.?\s*S\.?\s*Securities\s+and\s+Exchange\s+Commission", re.I)),
    ("SEC", re.compile(r"\bSecurities\s+and\s+Exchange\s+Commission\b", re.I)),
    ("NYSE Member", re.compile(r"\b(?:Member\s+NYSE|NYSE\s+Member)\b", re.I)),
]


def safe_stem(rel: str) -> str:
    s = re.sub(r"[\\/]+", "__", rel)
    s = re.sub(r"[^\w.\-()\u4e00-\u9fff]+", "_", s)
    return s[:180]


def discover_pdfs(root: Path) -> list[Path]:
    """递归但剪枝隐藏目录/依赖目录；不预设任何券商目录名。"""
    out: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(
            d for d in dirnames
            if not d.startswith(".") and d not in {"__pycache__", "node_modules", "templates"}
        )
        for name in sorted(filenames):
            if name.lower().endswith(".pdf"):
                out.append(Path(dirpath) / name)
    return out


def load_passwords(args) -> list[str]:
    vals: list[str] = []
    if args.password_file:
        p = Path(args.password_file)
        if not p.exists():
            raise SystemExit(f"密码文件不存在: {p}")
        raw = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            raw = raw.get("pdf_passwords", [])
        vals = [str(x) for x in raw]
    env = os.environ.get(args.passwords_env, "")
    if env:
        vals = [x.strip() for x in env.split(",") if x.strip()] + vals
    seen, out = set(), []
    for v in vals:
        if v and v not in seen:
            seen.add(v); out.append(v)
    return out


def open_doc(path: Path, passwords: list[str]):
    """返回 (doc, encrypted, password_matched)。不记录实际密码。"""
    doc = pymupdf.open(str(path))
    if not doc.needs_pass:
        return doc, False, None
    for pw in passwords:
        try:
            if doc.authenticate(pw):
                return doc, True, True
        except Exception:
            continue
    doc.close()
    return None, True, False


def extract_one(path: Path, root: Path, out: Path, passwords: list[str], tables: bool) -> dict:
    rel = path.relative_to(root).as_posix()
    entry = {
        "source": rel, "text_file": "", "tables_file": "", "pages": 0, "chars": 0,
        "encrypted": None, "password_matched": None, "status": "ok", "error": "",
        "tables_count": 0, "tables_error": "", "sha256_12": "",
        "us_broker_indicators": [],
    }
    try:
        raw_hash = hashlib.sha256(path.read_bytes()).hexdigest()[:12]
        entry["sha256_12"] = raw_hash
        doc, enc, pm = open_doc(path, passwords)
        entry["encrypted"], entry["password_matched"] = enc, pm
        if doc is None:
            entry["status"] = "password_failed"
            entry["error"] = "候选密码均无法打开（请用外部环境变量/--password-file 提供）"
            return entry
        entry["pages"] = doc.page_count
        page_texts: list[str] = []
        table_rows: list[list] = []
        for i, page in enumerate(doc, start=1):
            try:
                t = page.get_text("text", sort=True) or ""
            except Exception as exc:
                t = ""
                entry["error"] = f"page {i}: {type(exc).__name__}: {exc}"
            t = unicodedata.normalize("NFKC", t)
            page_texts.append(f"\n===== PAGE {i} =====\n\n{t}")
            if tables:
                try:
                    finder = page.find_tables()
                    for ti, tab in enumerate(finder.tables, start=1):
                        try:
                            rows = tab.extract() or []
                        except Exception:
                            rows = []
                        if not rows:
                            continue
                        entry["tables_count"] += 1
                        for ri, row in enumerate(rows, start=1):
                            for ci, cell in enumerate(row, start=1):
                                table_rows.append([
                                    rel, i, ti, ri, ci,
                                    unicodedata.normalize("NFKC", "" if cell is None else str(cell)),
                                ])
                except Exception as exc:
                    entry["tables_error"] = f"page {i}: {type(exc).__name__}: {exc}"
        doc.close()
        text = "".join(page_texts)
        entry["chars"] = len(text)
        stem = safe_stem(rel)
        txt_rel = f"text/{stem}.txt"
        txt_path = out / txt_rel
        txt_path.parent.mkdir(parents=True, exist_ok=True)
        txt_path.write_text(text, encoding="utf-8")
        entry["text_file"] = txt_rel
        if not text.strip():
            entry["status"] = "empty_text"
            entry["error"] = "未提取到文本（可能是扫描件/图片 PDF；需要 OCR 或人工录入，不可猜金额）"
        if tables and table_rows:
            tab_rel = f"tables/{stem}__tables.csv"
            tab_path = out / tab_rel
            tab_path.parent.mkdir(parents=True, exist_ok=True)
            with tab_path.open("w", encoding="utf-8-sig", newline="") as fh:
                w = csv.writer(fh)
                w.writerow(["source", "page", "table_no", "row", "col", "text"])
                w.writerows(table_rows)
            entry["tables_file"] = tab_rel
        # 通用美国券商信号：仅基于公开监管词，不指向具体券商品牌
        hits = []
        for name, pat in US_BROKER_PATTERNS:
            if pat.search(text):
                hits.append(name)
        entry["us_broker_indicators"] = hits
    except Exception as exc:
        entry["status"] = "error"
        entry["error"] = f"{type(exc).__name__}: {exc}"
    return entry


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="通用 PDF 月结单提取（券商无关，不做税务计算）")
    ap.add_argument("input_dir", type=Path, help="包含月结单 PDF 的根目录")
    ap.add_argument("output_dir", type=Path, help="提取结果目录（文本、表格、manifest）")
    ap.add_argument("--password-file", help="外部密码 JSON（列表或 {\"pdf_passwords\":[...]}）")
    ap.add_argument("--passwords-env", default="OVERSEAS_TAX_PDF_PASSWORDS", help="保存逗号分隔候选密码的环境变量名")
    ap.add_argument("--no-tables", action="store_true", help="跳过表格提取（只导出文本，速度更快）")
    args = ap.parse_args(argv)
    root = args.input_dir.expanduser().resolve()
    out = args.output_dir.expanduser().resolve()
    if not root.is_dir():
        print(f"ERROR: 输入目录不存在: {root}", file=sys.stderr); return 2
    files = discover_pdfs(root)
    if not files:
        print(f"ERROR: 目录中未找到 PDF: {root}", file=sys.stderr); return 2
    out.mkdir(parents=True, exist_ok=True)
    (out / "text").mkdir(exist_ok=True)
    passwords = load_passwords(args)
    entries = []
    seen_hash: dict[str, str] = {}
    failed = 0
    for p in files:
        e = extract_one(p, root, out, passwords, tables=not args.no_tables)
        if e.get("sha256_12") in seen_hash and e["status"] == "ok":
            e["status"] = "duplicate"
            e["error"] = f"内容与 {seen_hash[e['sha256_12']]} 相同，已跳过重复提取"
            # duplicate is informative, not counted as failure
        elif e.get("sha256_12"):
            seen_hash.setdefault(e["sha256_12"], e["source"])
        if e["status"] in {"password_failed", "empty_text", "error"}:
            failed += 1
        entries.append(e)
    manifest = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "tool": "extract_pdf.py (generic text/table extractor)",
        "pdf_count": len(files),
        "ok": len(files) - failed,
        "failed": failed,
        "files": entries,
    }
    (out / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({
        "pdf_count": len(files), "ok": len(files) - failed, "failed": failed,
        "us_broker_suspects": [
            {"source": e["source"], "indicators": e["us_broker_indicators"]}
            for e in entries if e.get("us_broker_indicators")
        ],
        "manifest": str(out / "manifest.json"),
    }, ensure_ascii=False, indent=2))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
