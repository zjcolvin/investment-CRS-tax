---
name: overseas-investment-tax
slug: tutu-overseas-investment-tax
displayName: 境外投资账户个税测算
display_name: 境外投资账户个税测算
display_name_en: Overseas Investment Tax Calculator
version: "2.0.2"
agent_created: true
description: >
  境外投资账户个税测算：对任意券商/银行的月结单 PDF 采用通用的“文本/表格提取 → 可核验标准化台账 → 脚本计算 → 单文件 HTML 报告”流程，
  不预设任何券商模板或账户提供方。所有盈亏、汇率换算、20% 税额、境外税收抵免、两种盈亏互抵口径与汇总均由脚本执行并保留逐笔来源证据。
  适用于中国居民个人境外投资分类所得的年度/阶段性个税测算、补税复核与股息利息核对；不用于美国税/遗产税、虚拟货币、境外房产、经营所得或税务筹划。
  触发词：境外投资个税、境外账户补税、月结单算税、境外所得汇算、境外股票盈亏互抵、股息利息税、境外投资税务报告、overseas investment tax。
description_en: >
  Generic, broker-agnostic workflow for PRC-resident individual income tax on offshore investment accounts:
  extract text/tables from any statement PDF, build an evidence-backed normalized ledger, compute all P&L,
  FX conversion, 20% tax, foreign tax credits, and annual/global vs country-level netting with scripts only,
  and render a self-contained detailed HTML report. Includes US-broker CRS notice; excludes US estate tax,
  crypto, foreign real estate, business income and tax planning.
---

# 境外投资账户个税测算（通用提取 + 台账驱动）

面向任意券商/银行月结单，不预设、不依赖任何特定券商模板或文件夹命名。固定三段式：

1. **通用提取**：任何 PDF → 文本/表格 + 清单（不解析具体交易、不判断券商）；
2. **来源归集**：从提取文本逐笔抄录为统一台账 CSV（只填来源原始金额与证据，不算结果）；
3. **脚本计算**：所有盈亏、换算、税额、抵免、汇总由 `scripts/calc_tax.py` 计算 → 自包含 HTML + JSON + 审计 CSV。

> 本技能是测算底稿，不是税务意见。任何缺来源、缺成本、缺汇率的记录不得猜；宁可不计入并标为缺口，也不编数。

## 输入与输出

| 阶段 | 输入 | 输出 |
|---|---|---|
| ① 通用提取 `extract_pdf.py` | `<月结单目录>`（任意 PDF，可加密）；密码通过环境变量 `OVERSEAS_TAX_PDF_PASSWORDS` 或外部 `--password-file` 提供；输出目录 | `manifest.json`（每份 PDF 的页数/字符数/加密状态/布尔型 password_matched/状态/失败原因/重复/美国监管词命中；**不记密码明文**）、`text/*.txt`（带 PAGE 标记）、尽力生成 `tables/*__tables.csv` |
| ② 归集台账 | 提取文本 + `assets/ledger_template.csv` | 标准化 `ledger.csv`，每行必须有 `source_file`、`source_page`、`source_quote`，只放来源原始数值 |
| ③ 计算 `calc_tax.py` | `ledger.csv` + `fx.json`（+ 可选 `manifest.json`） | `report.html`（主交付，详尽、自包含、可离线）、`result.json`、`audit_property_transfer.csv`、`audit_income.csv`、`audit_ledger.csv` |

## 必须遵守的硬约束

### 1. 通用提取，不预设券商模板
- 不按机构名、目录名或文件名猜账单归属、市场、国家或字段含义；不要假设月结单是某家券商的版式。
- 只用通用操作：PyMuPDF 逐页提取文本（NFKC 归一）、尽力提取表格、记录页数/字符/加密/失败状态；不自动推断交易、不自动填金额，也不得依据“作者常用券商”预置解析表。
- 文本为空/扫描件：标记 `empty_text`，需要 OCR 或人工录入；不得编造。
- 密码错误：`password_failed`；只接受外部传入的候选密码，不暴力枚举、不把密码写入任何产物。
- 建议同时保留提取目录；台账中 `source_file` 填写相对提取输入的路径，`source_page` 填页码，`source_quote` 抄录足以复核该行金额的原文短句。

### 2. 计算全部由脚本执行，零幻觉
- **禁止**在思考、台账或报告里手算任何盈亏、汇率换算、20% 税额、抵免限额、合计，或凭记忆引用汇率/法规/金额。
- 台账只允许填来源原始量：`proceeds`（卖出净收入）、`cost_basis`（含买入费用的原值）、`income`（股息/利息税前金额）、`foreign_tax`（境外已缴所得税）。台账没有“人民币结果/税额/汇总”列；这些只能由脚本生成。
- 仅当来源账单本身只列出净已实现盈亏而没有拆项时，才可把该来源数字填入 `reported_pnl` 并在 `source_quote` 保留原文；脚本会按 `source_reported_pnl` 标注。不得手工把净盈亏算出来代填。
- 每行必须有 `source_file` + `source_page` + `source_quote`；缺失任何一项，`calc_tax.py` 直接报错退出（码 2）。无原始证据的行不得入账。
- 汇率：`--fx-file` 提供 `{currency: CNY per unit}`（或 `{"rates":{...}}`）；缺任一出现币种即报错，禁止默认按 1 折算。年度汇算的最终申报应使用该纳税年度 12 月 31 日人民币汇率中间价重算。
- 所有结果、公式、勾稽校验（明细合计=汇总、逐行重算一致）写入 `result.json` 与 HTML；HTML 每笔展示算式与来源证据。
- 工具不会把未知成本按 0 计；缺成本又无来源报告值时，这行无法进入台账——先补原始成交单；若确实无原始记录，只能在备注说明缺口，不得编造。

### 3. 美资券商 / CRS 提醒（必须显式输出）
- 触发条件任一：用户说/文件显示为美资券商；台账中 `broker_country=US`；命令行 `--us-broker`；或提取文本命中美国监管词（SIPC/FINRA/U.S. SEC/NYSE Member——此时标“疑似，需确认”）。
- 触发后必须在 **HTML 顶部、`result.json.meta.us_broker_crs_notice`、最终答复** 三处写明：
  > **美国与中国之间不存在 CRS 税务信息自动互换机制，相关账户信息不会通过 CRS 自动交换，请自行评估申报与合规影响。**
- 不得把它误写成“美国账户无需申报”或“一定不被发现”；只陈述 CRS 不存在自动互换，申报义务/合规影响由用户自行评估。
- `broker_country`（券商/账户所在司法辖区）与 `country`（所得来源地）必须分开填；`broker_country` 为 HK 但在美国市场买卖美股，不应被误标为美资券商。

### 4. 券商奖励的定性（工具不自动判定）
- **被认定为偶然所得**：按 20% 计税（《个人所得税法》第三条；企业随机向个人赠送礼品/网络红包，见财政部 税务总局公告 2019 年第 74 号）。2019 年 1 月 1 日后按“偶然所得”项目计算，税基为每次收入额（取得时公允价值）。
- **属于价格折扣/优惠券性质**：具有价格折扣或折让性质的消费券、代金券、抵用券、优惠券等，不征个人所得税（财税〔2011〕50 号）；手续费返还、佣金抵扣、费率优惠、交易返现等实质为费用冲减/折扣的，按冲减成本费用处理，不计偶然所得。
- **开户赠股（认定为偶然所得）**：按 2019 年第 74 号公告第三条，税基依财税〔2011〕50 号第三条（外购按实际购置价、自产按市场售价；有价证券按实施条例第八条以市场价格核定），通常为取得时市场价。之后卖出，财产转让按实施条例第十六条“有价证券原值=买入价+买入时税费”，赠股无买入价：**没有明文规定赠股原值=受赠时公允价值**，只能按避免重复征税原则主张以已税公允价值为原值（参照 67 号公告第十五条（五）兜底），需主管税务机关认可，否则可能原值 0 或核定原值，存在重复征税风险；不得把它写成确定的法定规则。若属价格折扣/优惠券性质则不征、不设成本。
- 同一奖励属于哪一类存在争议，取决于活动规则与实质，最终以主管税务机关认定为准；本工具**不做自动改列**，只在台账中由用户显式选择 `tax_category`，报告同时披露上述两种处理口径。

## 标准工作流

1. **提取**（通用；不解析交易）
   ```bash
   export OVERSEAS_TAX_PDF_PASSWORDS="<候选密码1>,<候选密码2>"    # 或不设，改用 --password-file
   python scripts/extract_pdf.py "<任意月结单目录>" "<提取输出目录>"
   ```
   Windows PowerShell：`$env:OVERSEAS_TAX_PDF_PASSWORDS="<pwd1>,<pwd2>"`。
   查看 `manifest.json`：若有 `password_failed` / `empty_text`，先解决该份文件，不要假定缺失月份无交易；若 `us_broker_indicators` 非空，请向用户确认是否美资券商。

2. **逐笔归集台账**
   ```bash
   cp assets/ledger_template.csv "<工作目录>/ledger.csv"
   ```
   按 `references/通用提取与台账规范.md` 逐笔从提取文本录入。字段与边界：
   - 必填：`id, account, broker, broker_country, country, currency, tax_category, asset_type, date, source_file, source_page, source_quote`
   - `tax_category`：`property_transfer` / `dividend` / `interest` / `occasional` / `excluded`
   - 财产转让：填 `proceeds` 与 `cost_basis`（两条同时存在，脚本算 pnl）；无拆项时只填 `reported_pnl`。`proceeds`/`cost_basis`/`income`/`foreign_tax` 都填原币正数；`currency` 只填原币种。
   - 股息/利息/偶然：填 `income`（**税前金额**，不扣代收股息费/手续费）；`foreign_tax` 只填账单明确列出的境外所得税，ADR fee/佣金/手续费不是税。
   - 未卖出持仓不录入；`foreign_tax` 须有凭证线索；重复 id 禁止。
   - 证据必须能复核：`source_file` 指回提取文件/原始账单、`source_page` 页码、`source_quote` 原文片段；无法复核就存疑，不入账。

3. **脚本计算并复核**
   ```bash
   python scripts/calc_tax.py --ledger "<工作目录>/ledger.csv" --fx-file "<汇率.json>" \
     --start 2026-01-01 --end 2026-11-30 --out "<报告目录>" \
     --extract-manifest "<提取输出目录>/manifest.json"
   ```
   - 可选：`--include-occasional`（把台账中显式标为 `tax_category=occasional` 的行计入）、`--us-broker`。本脚本不自动把券商奖励改列偶然所得，奖励是否属偶然所得由用户/税务机关定性后按相应类别入账。
   - 退出码 0 成功；2 为台账/汇率/证据校验失败；别改脚本输出或手填 JSON。
   - 先看 HTML 顶部“先看这里”和 `checks` 是否全 OK；`audit_*.csv` 可回查每笔原始值、算式、汇率、证据。
   - 最终答复必须包含：主口径与备选口径合计、明细完整性（有没有缺证据/缺文件）、汇率日期、**数据来源为通用提取台账**、产物路径；若为美资券商，必须原样写出上述 CRS 提醒。

## 调用边界

- 仅处理中国居民个人的境外投资**分类所得**（利息/股息/财产转让/偶然，20%）；不处理综合所得、经营所得、境外房产、虚拟货币、信托、美国遗产税/赠与税、税收协定复杂优惠或税务筹划。
- 不自动识别券商、不计税额以外的税种；不对未提供或无法提取的账单做数据填充；不假定“没给账单=无交易”。
- `calc_tax.py` 只做机械计算与展示，不判断奖励是否法律上属于偶然所得、不判断某种成本法是否被税务机关接受、不提供税务意见。
- 扫描件/图片 PDF 当前不做 OCR；缺文本时停止该份并标注，不能用猜测补齐。
- 不依赖任何券商模板；若某份任意券商 PDF 的文本可提取但版式异构，仍按同一通用流程人工/AI归集台账，计算层不需要改。
- “按单个券商账户互抵”无规范依据，不提供该口径；只输出 `global`（全部境外账户年度合并）与 `country`（按国家/地区分别）两种，并在报告中交叉列示。

## 异常处理

| 情况 | 表现 | 处理 |
|---|---|---|
| 没有 PDF / 目录不存在 | extract 退出 2 | 让用户给正确目录；不伪造 |
| 密码错误/未提供 | 该份 `status=password_failed`，extract 退出 1 | 通过环境变量/外部密码文件提供候选；仍失败则标记缺口并请用户提供未加密版/密码；不猜密码 |
| 扫描件/空文本 | `empty_text` | 请用户 OCR/提供文本版，或人工录入并标注，不可猜金额 |
| 查不到提取清单 | calc 正常但报告注明 | 保留 manifest；若脱敏/复制后文件路径不同，按实际路径重填 |
| 台账缺必填/证据字段 | calc 退出 2 | 回到来源补齐；无证据不入账 |
| 缺汇率 | calc 退出 2，指出币种 | 在 FX JSON 补中间价；无汇率不得默认 1 |
| 缺成本 | calc 退出 2（property_transfer 无 proceeds+cost 或 reported_pnl） | 补原始成交单；只有来源账单只列净盈亏才填 reported_pnl 并引原文 |
| reported_pnl 与 proceeds−cost 不一致 | 退出 2 | 回源核对，不允许两头填不同数 |
| 重复 id / 未知类别 / 日期非法 | 退出 2 | 修复台账；同一笔不得重复计入 |
| 偶然所得/赠股 | 默认不计（`occasional` 排除）；开户赠股若认定为偶然所得，按取得时市场价填 `occasional` 行，卖出时把该值作 `cost_basis` 只是“避免重复征税”的主张，无明文，需主管税务机关认可（否则可能原值 0 或核定） | 需要敏感性分析时显式加 `--include-occasional` 并在报告标明；价格折扣/优惠券性质的不征税 |
| 美资券商 | 报告顶部/JSON/终端提示 | 原样输出 CRS 不存在自动互换提醒（见上）；不将其表述为无需申报 |
| 提取文本命中 FINRA/SIPC | manifest 标记 `us_broker_indicators` | 作为“疑似”提示，向用户确认；若是美资券商，触发上述提醒 |

## 资源

- `scripts/extract_pdf.py`：通用 PDF 文本/表格提取 + manifest（无券商模板、不保存密码）。
- `scripts/calc_tax.py`：台账校验、全部数额/税率/抵免/汇总计算、HTML 与审计 CSV。
- `assets/ledger_template.csv`、`assets/fx_example.json`：合成模板与汇率示例（非真实数据）。
- `references/计算口径与法规.md`：税法口径、依据与边界。
- `references/通用提取与台账规范.md`：操作步骤、字段定义、证据规范、异常处理与逐项核对。
- `docs/使用说明.html`：面向人类读者的详细手册；`docs/E2E测试记录.md`：通用流程实测记录。
- 测试：`python -m unittest discover -s tests`；外部真实目录可选：设置 `OVERSEAS_TAX_E2E_DIR` 与 `OVERSEAS_TAX_PDF_PASSWORDS` 后 `python -m unittest tests.test_e2e_optional -v`。

## 交付前自检

- [ ] 运行了 `extract_pdf.py`，manifest 无未解释的 `password_failed` / `empty_text`；`us_broker_indicators` 已向用户确认。
- [ ] 每行台账有 `source_file/page/quote`；没有手填 pnl/CNY/税额/汇总；没有把缺成本按 0 或编造。
- [ ] `calc_tax.py` 退出 0，`checks` 全为 OK；报告含公式、汇率、计算逻辑、双口径、证据与排除项。
- [ ] 汇率日期满足当前测算目的；年度汇算已提醒用 12 月 31 日中间价重算。
- [ ] 美资券商时，三处（HTML 顶部、JSON、最终答复）完整包含指定 CRS 提醒原文。
- [ ] 技能目录无真实账单/密码/账号；输出报告与台账提醒用户本地保管。

## 九、版本记录

- **v2.0.2**（2026-12-18）：更正开户赠股表述——偶然所得税基依财税〔2011〕50 号第三条计价；赠股卖出原值=受赠公允价值没有明文规定，仅为按避免重复征税原则的主张，需主管税务机关认可，并补充受赠房产（财税〔2009〕78 号）与股权（67 号公告）参照；补全实施条例第 8、16、17 条依据。
- **v2.0.1**（2026-12-18）：修正报告的易混淆术语（“其他分类毛税”“抵免”→通俗表述并解释境外已预扣税款抵免的来源与为 0 的情形）；移除奖励自动改列偶然所得开关，改为按用户定性结果在台账显式分类，并补充 2019 年第 74 号公告与财税〔2011〕50 号的奖励定性说明。
- **v2.0.0**（2026-12-18）：通用提取 + 证据台账驱动架构；移除全部券商专用解析器；计算全部脚本化并保留逐笔来源证据与算式；增加偶然所得/赠股情景、美资券商 CRS 提醒及通用提取 E2E。
