# 境外投资账户个税测算（通用提取 + 台账驱动）

把**任意券商/银行**的月结单 PDF 转成一份可复核的中文 HTML 个税测算报告。流程固定为：

**通用 PDF 提取（不预设券商模板） → 有来源证据的标准化台账 → 纯脚本计算 → 自包含 HTML + JSON/CSV**

## 流程

```bash
pip install -r requirements.txt

# 1) 通用提取（任何 PDF 均可；密码只从环境变量或外部文件来）
export OVERSEAS_TAX_PDF_PASSWORDS="<候选密码1>,<候选密码2>"
python scripts/extract_pdf.py "<月结单目录>" "<提取输出目录>"

# 2) 按 references/通用提取与台账规范.md 逐笔归集
cp assets/ledger_template.csv ledger.csv
#    编辑 ledger.csv：只填来源原始金额 + source_file/source_page/source_quote 证据，不填结果列。

# 3) 计算并生成 HTML
python scripts/calc_tax.py --ledger ledger.csv --fx-file assets/fx_example.json \
  --start 2026-01-01 --end 2026-11-30 --out report_dir \
  --extract-manifest "<提取输出目录>/manifest.json"
```

主交付：`report_dir/report.html`（自包含、可打印、每笔带算式与来源证据）；同时有 `result.json` 与 3 个审计 CSV。

## 三条硬约束

1. **不预设券商**：提取脚本只做通用文本/表格提取，不按机构名/目录名/模板猜字段；任意券商都通过同一台账层接入。
2. **全部计算由脚本完成**：台账只放来源原始量（proceeds/cost_basis/income/foreign_tax，或来源列示的 reported_pnl），盈亏、汇率换算、20% 税额、抵免、汇总只能由 `calc_tax.py` 生成；每行必须有 source_file/source_page/source_quote。
3. **美资券商 CRS 提示**：若信息显示为美资券商（`broker_country=US`、`--us-broker`、提取文本命中 FINRA/SIPC 等需确认），报告顶部、JSON 和答复中明确给出：“美国与中国之间不存在 CRS 税务信息自动互换机制，相关账户信息不会通过 CRS 自动交换，请自行评估申报与合规影响。”

完整说明见 `docs/使用说明.html`；口径与字段见 `references/`。技能目录不含任何真实账单、密码、账号或个人信息；输出报告/台账请自行保管。
