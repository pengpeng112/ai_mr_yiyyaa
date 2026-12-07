# 065 · Dify 工作流 V6、第 7 类医嘱关联质控、展示人性化与手机端全面升级计划

> **建立日期**：2026-11-23  
> **分工边界**：
> - **本轮已完成（架构师 AI 直接交付）**：① 完成 `10.10.8.216`（Oracle `HIS.ORDERS` / `MED_TL_EVENT` / `MED_PUSH_LOG`）与 `10.10.8.177`（Vastbase `jhemr.pats_in_hospital` / `pat_visit`）全量只读取证；② 基于 V5 直接完成并离线全量验证 **[一致性核查正式版V6.yml](../../prompts/一致性核查正式版V6.yml)**（原 V5 已逐字节归档至 [一致性核查正式版V5.yml](../../prompts/一致性核查正式版V5.yml)）；③ 拆分出面向弱执行 AI 的防呆分包任务书 **[`开发起步包/prompts-065/`](../../开发起步包/prompts-065/PROMPT-00_通用事实基线与勘误_必读.md)**（`PROMPT-00` + `PROMPT-WP01` ~ `PROMPT-WP06`）。
> - **交由执行 AI 逐包实施**：`WP-01` ~ `WP-05` 为纯本地开发与测试包（严禁写生产库、严禁 Git 写操作）；`WP-06` 为独立生产灰度发布与只读/审批对账 Runbook（每一步须由用户当次明确授权）。

---

## §1 线上只读实证事实（2026-11-23 现场取证，禁止猜测）

### 1.1 生产 AI 质控现状与 V5 缺陷铁证

1. **生产 `config.json` 实际口径**：
   - 现役 6 类质控全部配置 `workflow_output_key = "hcjg"`（因此 V6 全部 End 节点必须继续双键输出 `hcjg` 与 `aa`）；
   - `config.json` 中已存在 6 个历史未配置占位 `audit_types`（含 `orders_vs_progress`，当前 `builder=null, mr_type=null`）。
2. **近 7 天 `MED_PUSH_LOG` 线上实测分布（证明 V5 Bug 正在吞掉中危/高危）**：
   - `admission_vs_first_progress`（唯一采用 `确定性修正-5` 强引擎的分支）：`high=18`、`medium=724`、`low=1,517`（检出健康）；
   - **`progress_vs_nursing`**：`low=2,484`、**`medium=0`、`high=0`**！
   - 其余 4 类（`discharge_vs_frontpage`、`jyjc_vs_bcnursing`、`surgery_chain`、`syssvsscbc`）近 7 天 **`high` 全为 0**。
   - **根因已定位**：V5 的 `确定性修正-1/2/3/4/6/7` 存在两处致命逻辑缺陷：① 只要 `highGate` 拦截任意 high，必压入 `no_qualified_high_issue` 并将其划入 `insufficient`，导致 `warn/medium/yellow` 降级分支成**死代码**，所有真实中风险冲突被一律打成 `unknown/low/gray`；② `pass` 维度漏分支被错赋 `closure_hours=72 / push_strategy=shift_summary`。加上 `progress_vs_nursing` 提示词写了“或其他直接患者安全风险”，诱导 `Qwen3-30B-A3B-Instruct-2507` 编造非法 `safety_category` 被门控击穿吞掉。

### 1.2 生产 `HIS.ORDERS` 只读实证（第 7 类医嘱质控数据底座）

- **库与权限**：生产 Oracle `10.10.8.216` 的 `HIS.ORDERS`（89 列）、`HIS.ORDER_CLASS_DICT`、`HIS.ORDER_STATUS_DICT` 全部已验证可读；且已自带主键索引 `PK_ORDERS(PATIENT_ID, VISIT_ID, ORDER_NO, ORDER_SUB_NO)` 与时间索引 `IND_1_ORDERS(START_DATE_TIME)`，**无需新建 Oracle 索引或 DDL**。
- **状态字典实证（`HIS.ORDER_STATUS_DICT`）**：
  - 有效状态：**`'2'=执行`、`'3'=停止`、`'6'=医生提交`**（以及 `'1'=新开`、`'7'=医生停止`）；
  - 必须硬排除：**`'4'=作废`、`'5'=医生保存（草稿）`、`'8'=医生作废`**（近 30 天超 8,000 条 `8` 类作废医嘱）。
- **医嘱分类字典与 1 日真实量级实证（`HIS.ORDER_CLASS_DICT` + `ORDER_STATUS IN ('2','3','6')`）**：

| `ORDER_CLASS` | 中文含义 | 1 日有效行数 / 人次 | 临床代表内容（只读聚合） | 医嘱质控采集策略 |
| :--- | :--- | :--- | :--- | :--- |
| **`A`** | 药疗（西药） | 4,482 / 678 | Top 4 为 0.9% 氯化钠溶媒（1,001 条，占 22%）；第 5 为 15% 氯化钾（高警示药） | **剔除纯配药溶媒**；优先保留高警示药、抗菌药（`LIMIT_CLASS`/`SPECIAL_RESISTANCE_FLAG`）、皮试相关（`SKIN_DATE`/`PERFORM_RESULT`）及主要治疗药 |
| **`AA`** | 嘱托药疗 | 55 / 34 | 备血医嘱（悬浮红细胞/血浆）、院外/嘱托口服用药 | **全量保留**（极高价值） |
| **`X`** | 输血执行 | 20 / 10 | 输注悬浮去白红细胞/单采血小板/冰冻血浆（含血型） | **全量保留**（核心高危） |
| **`H`** | 护理医嘱 | 660 / 220 | Ⅰ级护理、Ⅱ级护理、测血压、VTE 评估、测血糖 | **全量保留** |
| **`I`** | 膳食医嘱 | 209 / 179 | 术前禁饮食、禁饮食、低盐低脂饮食 | **保留禁饮食/流质/特殊治疗饮食** |
| **`F`** | 手术/抢救 | 92 / 61 | 心肺复苏术、全麻下具体术式（含左右侧别） | **全量保留** |
| **`E`** | 处置 | 1,020 / 387 | 混有纯收费噪音（注射费/换药费/气压治疗费）与高价值项（氧气吸入/心电监护/抢救） | **关键词白名单保留**（吸氧、监护、抢救、呼吸机、导尿、引流、透析、记出入量），剔除纯收费项 |
| **`Z`** | 其他嘱托 | 535 / 411 | 混有噪音（留陪人/敷料）与高价值项（今日出院、请 XX 科会诊、告病危/病重） | **关键词白名单保留**（病危、病重、会诊、出院、转科、抢救、过敏） |
| `C` / `D` | 化验 / 检查 | 1,371 / 662 | 血常规/CT/心电图等 | **剔除**（已由 `jyjc_vs_bcnursing` 核查，防重复噪音） |
| `B` / `G` | 贴敷 / 局麻费 | 18 / 5 | 止呕贴/局麻费 | **首期剔除** |

### 1.3 手机端「已超时 25,983.1 小时 / 3,429 条已超时未签 / 未登记姓名 / 样式折行」四大真因

线上实测 `MED_TL_EVENT` 当前 `OVERDUE = 3,437` 条（覆盖 1,799 住院次），其中按超时时长分布：`<24h` 仅 160 条、`1–7d` 1,387 条、**`7–30d` 1,811 条**、`30–90d` 14 条、`90–365d` 35 条、**`>365d` 30 条（含 2023-12-06 入院 4 条 = 25,983.1 小时 ≈ 3 年！）**。四大根因全部定位：

1. **根因 1 — 70.7% 的 `OVERDUE` 患者早已出院，因滚出 7 天扫描窗永久僵死**：
   - 1,799 位有 `OVERDUE` 的住院次中，仅 **527 位（29.3%）** 仍在 `177 jhemr.pats_in_hospital` 在院；**1,272 位（70.7%）已不在在院表**（抽样 500 例中 465 例 `pat_visit.discharge_date_time IS NOT NULL`，202 例出院超 7 天）。
   - `scanner.py` 只扫「在院 + 近 7 天出院」，患者出院超 7 天后永久脱离扫描，历史 `OVERDUE` 事件永不闭环，且 `mobile_timeliness.py` 每次按 `now - deadline` 动态累加小时数，导致已出院患者的超时小时数每天越涨越大！
2. **根因 2 — `jhemr.pats_in_hospital` 自身残留历史僵尸/已出院脏行**：
   - `177 pats_in_hospital` 共 1,225 行，含 2023 年 1 例（正是截图里 2023-12-06 无管床医生、`25,983.1h` 那位）、2024 年 2 例（`pat_visit` 已有出院时间！）、2025 年 10 例（3 例已出院、7 例无医生）、2026 年 4 例已出院残留。
   - `jhemr_reader.list_inpatients()` 联查 `pat_visit` 时未加 `AND v.discharge_date_time IS NULL`，且扫描器未识别超长僵尸记录。
3. **根因 3 — 手机端「在院预警」未区分在院/已出院 + 排序把 3 年前僵尸顶在首屏 + 时间截年份**：
   - `/api/mobile/timeliness/events` 未区分是否在院；按 `deadline ASC` 排序把 2023 年僵尸行永久置顶；`fmtTime()` 用 `.slice(5, 16)` 砍掉年份（把 `2023-12-06` 显示成 `12-06`）；超过 48 小时仍以小时显示（`25983.1 小时`）；底栏角标显示 `3430` 撑破图标；历史僵尸患者不在 `V_QYBR` 导致显示「未登记姓名」（未回退 `jhemr.pat_master_index`）。
4. **根因 4 — 手机端顶栏与胶囊样式严重折行**：
   - [timeliness_h5.html](../../static/templates/mobile/timeliness_h5.html) 顶栏将 `病历时效质控` + `姓名（科室）` + `设置个人密码` + `退出` 4 个元素硬塞入 360px 单行，且 [timeliness_h5.css](../../static/styles/mobile/timeliness_h5.css) 未设 `white-space: nowrap; flex-shrink: 0`，导致标题折成 `病历时效质/控`、按钮折成 `设置个人密/码` 和 `退/出`。

### 1.4 `064` WP-10 S7（2026-11-21 → 2026-11-24）3 日线上观察承接项

2026-11-24 完成 `064` 计划 WP-10 S7 全部 7 项生产只读观察验收（详见 [RELEASE_REPORT.md](../../review/064-wp10/RELEASE_REPORT.md)，结论 `PASS WITH FOLLOW-UPS`：双容器 `RestartCount=0`、四道写闸与零外发 `OUTBOX=0`/`DELIVERY_LOG=0` 零漂移、`med-prearchive` 3 日零报错产出 461 份结果/520 缺陷、`timeliness_scan` 760/760 零失败、三索引 `VALID` 且 `/stats/severity` 空闲 `99.6~161 ms`）。同时 S7 暴露出 4 项真实线上运营优化点，已全部吸收纳入本 `065` 计划对应工作包：

| S7 实测发现 | 3 日量化证据（2026-11-21 → 11-24） | 承接工作包 |
| :--- | :--- | :---: |
| **S7-1 空 Webhook 报错刷屏** | `app.notifier` 报 `HTTP 回调 URL 未配置` 达 **392 次**（占全容器 `ERROR` 84% 并产生大量 `Traceback`） | **WP-01**（空 URL 降级静默跳过）+ **WP-06**（核查 `config.json` `notify.channels`） |
| **S7-2 Dify 180s 请求超时** | `qc-node-2/3` 累计 **32 次 180s 超时**（V5 无 `max_tokens`/无重试/4 分支裸送） | **V6 已内置根治** + **WP-06 S1/S4** 跟踪超时下降指标 |
| **S7-3 `ORA-12609` 重试未重建池 & `ORA-24459`** | `11-23 11:44` `progress_vs_nursing` 出院终末遇 `ORA-12609`，15s 后重试未先调 `reset_oracle_pool()` 再次超时；另见 **3 次 `ORA-24459`** 连接池耗尽 | **WP-01**（重试前重建业务池 + 审计 `nursing_record_adapter` 连接释放）+ **WP-02**（新医嘱查询严格分批 ≤50 释放连接） |
| **S7-4 `timeliness_scan` 84.7s 耗时与 965 行 30m 刷写峰值** | 760 轮零失败但均值 **84.7 s**、每 30 分钟仍更新 **965~1,347 行**（并发争用单 worker 致 `/stats/severity` 瞬时达 1.6s），根因为 1,272 位已出院历史 `OVERDUE` 持续刷 `overdue_minutes` | **WP-04**（已出院事件收口并冻结 `overdue_minutes` 零刷写）+ **WP-06 S3**（分批收口存量） |
| **S7-5 预检历史占位行 & Oracle `SYSAUX` 提示** | `MED_PREARCHIVE_RUN` 留有 11-21 16:41 首轮 100 条 `running` 占位行；Oracle `SYSAUX` 剩余 `0.11 GB` | **WP-06 S3-B**（审批后清理占位行）+ 提醒院方 DBA 核查 `SYSAUX` 自动扩展 |

---

## §2 已直接交付成果：Dify 工作流 V6（`prompts/一致性核查正式版V6.yml`）

> **2026-11-24 升级为 V6.1 目录驱动架构**（见 §2.4）：47 节点 / 57 边，`scripts/dify/verify_consistency_workflow.py` 三层验证 PASS（19 个 JS 行为用例 + 14 份 `ai_mrzk` 真实解析/契约样本），`tests/test_dify_consistency_workflow.py` 7/7 PASS。下列 §2.1~2.3 为 V6.0 首版能力，全部保留。

已完成生成与离线全量验证（V6.0 首版：53 节点、52 边，Node.js v22 真实执行全部 JS 节点 9/9 断言通过，7 条分支全部经 `ai_mrzk` `parse_dify_structured_output` 与 `validate_result_contract` 校验通过）：

1. **修复全部 6 项 P0 缺陷**：P0-1 恢复真实中危不再被吞；P0-2 `pass` 维度 `closure_hours=0 / review_only / none`；P0-3 拆离 `医嘱与病程及护理核查`；P0-4 删除坏死二次核查改标准 V6 轻量 JSON 修复；P0-5 修复 `jyjc` 死分支；P0-6 路由兼容历史/规范 `mr_type` 别名。
2. **面向 `Qwen3-30B-A3B-Instruct-2507` 推理优化 + 医生直观可读输出**：全 14 个 LLM 开启 `retry_config`（重试 2 次）与 `max_tokens` 上限；全 7 路补齐前置文本清洗截断与统一 `formal_high_gate_v3`（维数对齐、跨维 `event_key` 去重、`value_a/value_b` 子串闭环、缺源阻断、机器词剥离、人话结论与摘要按最终门控等级自动同步收敛）。
3. **新增独立第 7 分支「医嘱与病程及护理核查」+ 单 LLM 直出 JSON 试点**：`医嘱预处理器` → `单次主分析 LLM 直出 version:2.1 JSON` → `JSON合法性校验` →（合法 95%+ 直出 `确定性修正-8`，仅不合法才走轻量 JSON 修复 LLM），覆盖 6 个固定维度：
   - `allergy_order_safety`（过敏史与用药医嘱安全）
   - `critical_order_documentation`（危重/抢救/输血/手术医嘱与病程）
   - `medication_progress_consistency`（重点用药医嘱与病程计划）
   - `nursing_order_execution_consistency`（护理/监测/膳食医嘱与护理执行）
   - `discharge_medication_consistency`（出院带药与出院记录；在院缺出院记录自动 `unknown`）
   - `order_timeline_consistency`（医嘱与文书时间逻辑）

### 2.4 V6.1 可扩展性、规则维护与标准化架构（2026-11-24）

**V6.0 遗留的 4 个可维护性问题**（审视后确认，直接影响后续扩展到第 8/9 类质控与临床规则日常维护）：

| 问题 | V6.0 现状 | 后果 |
| :--- | :--- | :--- |
| 同一规则多处手抄 | 维度/高危类别/时限散落在 Dify 9 份门控 JS、`result_contract_validator`、`audit_type_contracts`、`dify_schema_parser`、`push_executor`、`config.json.template`、前端标签映射 7 处 | 改一个维度要改 8 处，任一处漏改即契约失效或高危被误降 |
| 门控代码 9 份拷贝 | 每分支/修复路径各一份 ~15 KB JS | V5 的 P0-1/P0-2 正是“6 份拷贝同时错”，修复须逐份同步 |
| 提示词埋在 42 万字节 YAML | 临床人员无法审阅 diff，只能在 Dify 界面改，改完无法回溯 | 规则无版本、无评审、易被界面误改 |
| 无漂移守护 | 改了后端常量或 YAML 均无自动报错 | 线上 V5 曾因 `mr_type`/维度漂移触发 `unsupported_mr_type` 与 `contract_invalid` |

**V6.1 已落地的标准化方案**：

1. **审计类型目录作为唯一机器源**：[`app/services/qc_audit_catalog.json`](../../app/services/qc_audit_catalog.json)（`catalog_version=2026.11.24-v1`，放在 `app/` 下随镜像发布，供后端运行时读取）统一定义 7 类质控的 `mr_type`+别名、维度编码/中文名、受控高危类别、中危闭环时限、来源完整性规则（`required_source_groups`/`optional_sources`/`optional_source_dims`）、双栏来源标签、生命周期（`active`/`pilot`/`retired`）与 Dify 模板类型。
2. **工作流 = 编译产物**：提示词与代码拆为可审阅源文件 [`prompts/dify/consistency/`](../../prompts/dify/consistency/README.md)，由 [`scripts/dify/build_consistency_workflow.py`](../../scripts/dify/build_consistency_workflow.py) 编译成 V6.yml（`--check` 可做漂移比对）。
3. **全分支统一门控**：6 条 unified 分支统一走「JSON 校验 → 合法直通 / 不合法轻量修复」后汇入 **统一结果聚合 → 唯一 `gate_core.js` → 统一输出**；门控规则全部由目录注入（9 份门控拷贝收敛为 1 份）。入院首程保留专用强引擎（目录标记 `gate=admission_cdb`）。顺带修复 V6.0 一处隐患：原门控对所有类型都放过 `discharge` 缺源，导致「出院首程核查」缺出院记录时仍可能出结论，现按目录 `optional_sources` 精确判断。
4. **结果可溯源**：门控输出根节点附 `_meta`（`workflow_version=6.1.0` / `catalog_version` / `catalog_digest` / `gate_version` / `audit_type_code`），并为每个维度写入 `extra.source_labels`，后端与前端直接使用、无需再维护映射。
5. **三方一致性自动守护**：[`tests/test_dify_consistency_workflow.py`](../../tests/test_dify_consistency_workflow.py) 纳入主套 pytest，校验 ① 目录结构唯一性 ② 目录维度 = `EXPECTED_DIMENSIONS` ③ 目录高危类别 = `_HIGH_RISK_SAFETY_CATEGORIES` ④ 目录 mr_type ⊇ `push_executor` 路由 ⑤ V6.yml 与源文件逐字段一致 ⑥ 图完整性与目录覆盖 ⑦ Node.js 实跑 + 后端真实契约。
6. **新增第 N 类质控标准流程**：目录追加条目（`standard_direct_json` 模板）+ 写 1 份分析提示词（+ 可选预处理 JS）→ 构建验证 → 后端按 WP-02 同口径注册（测试自动比对）→ 影子 3–7 天 → `lifecycle` 改 `active`。构建脚本零改动。

**后续演进（不在本轮）**：后端常量改为运行时从目录派生（WP-01 先建 `qc_audit_catalog.py` 读取器并让新增常量读目录，存量常量以测试守护）；规则中心界面后续可只读展示目录（维度/高危类别/时限），实现“临床规则在一处维护、全链路生效”。

---

## §3 交由执行 AI 的 6 个分包路线图（`开发起步包/prompts-065/`）

> **强约束**：执行 AI 开工任何分包前，必须先通读 [`PROMPT-00_通用事实基线与勘误_必读.md`](../../开发起步包/prompts-065/PROMPT-00_通用事实基线与勘误_必读.md)；每包必须在 `review/065-wpNN/` 产出 `git_status_before.txt`、`exec-log.md`、`DELIVERY.md`。

| 工作包 | 任务书文件 | 预估工时 | 核心交付范围 | 风险级别与验证 |
| :--- | :--- | :---: | :--- | :--- |
| **前置必读** | `PROMPT-00_通用事实基线与勘误_必读.md` | — | 真实文件清单、现有单测断言护栏、`HIS.ORDERS` 实证字典、PowerShell 命令规范 | — |
| **WP-01** | `PROMPT-WP01_后端V6契约对齐与权威字段透传.md` | ~3.0h | **新建 `app/services/qc_audit_catalog.py` 目录读取器**，新增常量（来源标签、mr_type 别名）一律读目录；对齐 `audit_type_contracts.py` / `config.json.template` 与目录；修复 `legacy_progress_nursing` 残留映射；透传权威 `patient_id/patient_name/visit_number` 至 Dify；`dify_schema_parser.py` 优先透传门控 `extra.source_labels` 与 `_meta`；**【S7 承接】** `notifier.py` 空 Webhook 止血 + `scheduler.py` `ORA-12609` 重试前 `reset_oracle_pool()` + `nursing_record_adapter` 防连接泄漏 | L2（后端定向 pytest 含 `test_dify_consistency_workflow.py` + `run_gates --quick`） |
| **WP-02** | `PROMPT-WP02_第7类医嘱关联质控后端全链路实现.md` | ~3.0h | 按目录已定义的 `orders_vs_progress_nursing` 条目注册后端（6 维 + 3 受控高危类 + 语义 shadow，`test_dify_consistency_workflow.py` 自动比对目录）；新建 `orders_payload_builder.py`（实证字典降噪/溶媒过滤/长嘱区间化/字数硬控/空重点医嘱跳过，`source_status` 键名与目录 `source_rules` 一致）；接入 `data_source_loader.py` + `scheduler_run_modes.py`（在院/出院双模式）+ 导出与隔离 fixture | L2（定向 pytest + `check_naming_convention` + `--quick`） |
| **WP-03** | `PROMPT-WP03_PC端AI质控展示人性化升级与医嘱双栏适配.md` | ~2.5h | 聚焦优化 `PatientQcDetailView.vue`、`PatientQcPage.vue`、`AuditTypesPage.vue` / 向导：临床行动摘要卡、冲突要点高亮、动态双栏来源标题（**优先读维度 `extra.source_labels`**，兼容既有单测回退文案）、技术细节折叠、第 7 类医嘱向导适配 | L2（`typecheck` + `vitest` + `build` + `--quick`） |
| **WP-04** | `PROMPT-WP04_时效超长超时根因修复与手机端AI质控API.md` | ~2.5h | ① 修复 `jhemr_reader.list_inpatients()` 漏滤已出院 + `scanner.py` 已出院历史 OVERDUE 自动对账收口 + `pat_master_index` 姓名兜底；② 手机端 `/events` & `/overview` 区分真正在院/已出院、友好时长（天/小时）与默认新近排序；③ 在 `/api/mobile/timeliness/ai-qc/*` 新增手机端 AI 质控汇总/列表/详情/轻量反馈 API（复用企微 5 前缀免改 Nginx，严守统一 `data_scope` + `defer` 4 CLOB） | L2（时效+手机端全套 pytest + `--quick`） |
| **WP-05** | `PROMPT-WP05_企微手机端H5换行样式根治与AI质控Tab落地.md` | ~2.5h | ① 彻底重构手机端顶栏（单行防折行 + 「个人中心」抽屉收编设密/退出）与全部胶囊/按钮 `white-space: nowrap`、跨年时间显示、角标 `99+`；② 底部升级 4 Tab（新增 `🤖 AI质控`），落地 AI 质控总览卡、筛选列表、全屏人话详情抽屉与轻量闭环反馈；严格零内联 `<script>` + `Vue.reactive(state)` + 升级 `?v=` | L3（`vitest` 含 `mobile-h5-render.test.ts` + 全仓 `run_gates --full --anchor-file`） |
| **WP-06** | `PROMPT-WP06_生产灰度上线_DifyV6切流与历史时效对账Runbook.md` | 审批制 | 纯生产发布与灰度 Runbook：Dify 导入 V6 影子 30 例抽检 → MD5 预检与镜像备份发布 WP01~05 → 历史已出院僵尸 `MED_TL_EVENT` 只读盘点与审批收口 → `orders_vs_progress_nursing` 影子模式 3–7 天观察 | 逐阶段人工审批（默认严格只读） |

---

## §4 风险控制与不可回退红线

1. **零数据库表结构变更**：`WP-01` ~ `WP-05` 不修改 Oracle/SQLite 既有表结构（`MED_PUSH_LOG`、`AUDIT_DIMENSION_RESULT`、`MED_TL_EVENT` 均复用既有列及 `extra_json`/`source_ref_json`），上线零 DDL 风险。
2. **手机端零 Nginx / 防火墙改动**：手机端新增 AI 质控接口统一挂在 `/api/mobile/timeliness/ai-qc/*`，天然复用 `10.10.8.84:3000` 与外网前置机 `ydbi.sdent.com.cn` 既有代理白名单（[122 企微代理规范](../reference/122_MOBILE_TIMELINESS_WECOM_PROXY_ONBOARDING_20261117.md)）。
3. **四道写闸与高危告警安全**：生产四道时效写闸保持全关；第 7 类医嘱质控上线初期默认 **影子模式（不外发企微告警）**，抽检误报率达标后再由用户批准开告警。
4. **物理隔离与命名红线**：严禁向 `prearchive_service/` 引入 `import app.*`；严禁破坏 `mr_text`/`mr_txt` 命名规范检查（`scripts/check_naming_convention.py`）。
5. **工作流与目录维护红线**：`prompts/一致性核查正式版V6.yml` 是编译产物，执行 AI 严禁修改；任何维度/高危类别/时限/mr_type 变化必须先改 `app/services/qc_audit_catalog.json`（并 bump `catalog_version`）→ 重新构建 → 后端同步 → `tests/test_dify_consistency_workflow.py` 全绿，缺一不可。
