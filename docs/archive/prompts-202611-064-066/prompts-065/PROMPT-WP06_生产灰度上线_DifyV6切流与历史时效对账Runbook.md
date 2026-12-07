# PROMPT-WP06 · 生产灰度上线、Dify V6 切流与历史时效对账 Runbook（逐阶段审批执行）

> **所属总计划**：`docs/ACTIVE/065_DIFY_V6_ORDERS_QC_AND_MOBILE_UPGRADE_PLAN_20261123.md`  
> **安全红线**：本 Runbook 涉及生产环境 `10.10.8.84`、Dify 工作流切流及生产应用库 `10.10.8.216` 数据对账。**严禁自动连续执行！每个阶段开始前必须向用户汇报当阶段影响面与回滚点，获用户当次明确批准后方可执行。** 严禁写 `10.10.8.177` JHEMR 与 `10.10.8.216` HIS 业务表；四道时效写闸全程保持关闭。

---

## 阶段 S0：本地交付总验、S7 基线锚定与生产防版本撕裂预检（纯只读）

1. 确认 `WP-01` ~ `WP-05` **及走查修复包 `WP-05R`（含 P0-1 医嘱 SQL 联 `v_qybr`、P0-2 对账目标文书精确匹配等 6 项修复）**全部完成，本地 `run_gates_20260906.py --full --anchor-file docs/reference/gate_anchors.json` 全绿。
2. 明确 2026-11-24 `064` S7 3 日观测前基线（详见 `review/064-wp10/RELEASE_REPORT.md`，作为本轮灰度效果硬对照）：
   - `app.notifier` 空 Webhook 报错：**392 次 / 3 日** → WP-01 上线后应归 **`0`**；
   - Dify 180s 请求超时：**32 次 / 3 日** → V6 上线后显著下降；
   - `progress_vs_nursing` 出院终末 `ORA-12609` 重试失败 & `ORA-24459`：**2 次 / 3 次** → WP-01 重试前重建池后改善；
   - `timeliness_scan` 均值耗时 & 30m 阈值峰值：**84.7 s / 965~1,347 行** → WP-04 + WP-05R + S3 收口后显著回落；
   - 提醒院方 DBA 只读核查 Oracle **`SYSAUX` 表空间（2026-11-24 剩余 0.11 GB）** 自动扩展状态；
   - 核实 Git 提交收编策略（`064` S6 的 6 个 `prearchive_service/` 文件已于 `a787c7d` 入库，本批仅含 `064 S7` + `/learn` + `065 WP-01~WP-05R` 改动，按用户批准分批提交）。
3. 只读比对 `10.10.8.84` `med-audit` 容器 `/app/app/` 与本地 `app/` 的差异清单（**必须同时校验非 `.py` 核心资产 `app/services/qc_audit_catalog.json`，并注意区分 Windows CRLF 与容器 LF 造成的纯换行符 MD5 差异**），确认无意外覆盖或版本撕裂。
4. 核查 `10.10.8.84` 四道写闸状态全关：`jhemr_write.enabled=False`、`insert_monitor_enabled=False`、`notify_mode=LOG_ONLY`、`JHEMR_INTEGRATION_ENABLED=false`（或未设置 `None`）。

---

## 阶段 S1：Dify 工作流 V6 导入与影子对照实测（零影响生产）

1. 在 Dify 平台以**新建应用**方式导入 `prompts/一致性核查正式版V6.yml`（**不要直接覆盖现役 V5 应用**），保留独立 API Key 用于影子验证。
2. 使用 20–30 份脱敏/真实样例在 Dify 调试或单条测试验证 4 项硬指标：
   - **病程与护理**：原有被吞掉的中危案例恢复检出 `warn/medium/yellow`；正常 `pass` 维度 `closure_hours=0, push_strategy="review_only"`；
   - **人话可读性**：`issue_summary`、`recommendation`、`overall_conclusion` 无机器术语且医生 3 秒读懂；
   - **第 7 类医嘱新分支（单 LLM 直出 JSON 试点）**：记录 20–30 例中「1 次 LLM 直接通过 `判断医嘱JSON标准化`」的比例（目标 ≥ 90%）、平均耗时（秒）与人工复核误报率；
   - **双键输出**：确认 `hcjg` 与 `aa` 均有完整合法 JSON。
3. 经用户审批确认 V6 效果达标后，再切换生产 `config.json` 的 Dify 端点/Key（旧 V5 保留为随时可秒切回的回滚应用）。

---

## 阶段 S2：生产镜像备份与发布 WP-01 ~ WP-05 代码（需审批）

1. 备份当前运行容器镜像：
   ```bash
   docker commit med-audit med-audit:backup-pre-065-$(date +%Y%m%d)
   docker save -o /root/med-audit-backup-pre-065-$(date +%Y%m%d).tar med-audit:backup-pre-065-$(date +%Y%m%d)
   cp /opt/med-audit-docker/config/config.json /opt/med-audit-docker/config/backups/config.json.pre-065-$(date +%Y%m%d)
   ```
2. 按 `AGENTS.md` §5.5 Version Skew Guard 同步更新代码（含 `app/` 变更 `.py`、**必带 `app/services/qc_audit_catalog.json`**、`static/ui-next/`、`static/templates/mobile/`、`static/styles/mobile/`、`static/scripts/mobile/`），清理 `/app/app/**/__pycache__/`，重启单 worker 容器并 `docker commit` 固化新镜像 tag。启动后确认日志中无 `审计类型目录文件缺失` 报错。
3. 执行只读冒烟验收：
   - PC 端：打开内涵质控工作台与详情抽屉，确认临床行动卡、动态双栏证据标题与规则中心第 7 类展示正常；
   - 企微手机端（`:3000/mobile/qc/timeliness` & 外网域名）：确认顶栏无任何折行、Tab 2「在院预警」默认按最新发生排序且按“天/小时”展示、底栏角标不超 `99+`、新 Tab「🤖 AI质控」可查本科室质控列表与人话详情。

---

## 阶段 S3：历史已出院僵尸 `MED_TL_EVENT` 只读盘点与分批收口 + 可选预检占位行清理（需单独审批）

1. **S3-A（历史 `MED_TL_EVENT` 收口）**：先运行只读统计脚本：盘点 `MED_TL_EVENT` 中 `STATUS IN ('OVERDUE','WARNING','PENDING')` 且已出院超 7 天（或 2023–2025 僵尸住院）的精确条数与可自动转 `COMPLETED_LATE` / 标记 `patient_discharged=true` 分布，输出报告给用户审核（绝不打印患者姓名/住院号）。获用户明确批准后，触发 `scanner.reconcile_stale_active_events` 分批执行对账收口（每次 ≤ 500 对，仅更新 `MED_TL_EVENT` 与 `MED_TL_EVENT_HISTORY`，绝不碰 `177`/`216` 业务表）。复查手机端 Tab 2「在院预警」总数与 `timeliness_scan` 30 分钟写峰值回落情况。
2. **S3-B（可选审批项 · 清理 `064` S6 首轮遗留 100 条预检占位行）**：只读核验 `MED_PREARCHIVE_RUN WHERE STATUS = 'running' AND STARTED_AT BETWEEN TO_DATE('2026-11-21 16:41:00','YYYY-MM-DD HH24:MI:SS') AND TO_DATE('2026-11-21 16:43:00','YYYY-MM-DD HH24:MI:SS')`（S7 实测精确 100 条），仅在用户当次明确批准删除或置 `failed` 后再执行，**未经批准绝不执行 `DELETE`/`UPDATE`**。
3. **S3-C（检查 `config.json` `notify.channels`）**：只读核对 `channel["config"]["url"]`（及 `webhook_url`，注意不要误查顶层键）是否存在 `enabled: true` 但嵌套 `config.url` 为空的无效 webhook 渠道项，按需在用户确认后关闭，并在 S2 发布后观测确认 392 次 `app.notifier` 报错归零。

---

## 阶段 S4：第 7 类「医嘱与病程及护理质控」影子模式启用（需审批）

1. 在 `config/config.json` 新增 `orders_vs_progress_nursing` 配置项（只读 SQL **必须沿用 `WP-05R` 修正后的 `FROM jhemr.v_qybr a JOIN HIS.ORDERS o ON o.PATIENT_ID = a."患者ID" AND o.VISIT_ID = a."次数"`**，严守输出 `visit_number`、`o.ORDER_STATUS IN ('2','3','6')`、`o.ORDER_CLASS NOT IN ('C','D','B','G')`），**开启影子观察**：
   - `enabled: true`，先仅纳入 `scheduler_daily`（暂不进企微外发告警，或设置 `alert_policy=suppress`），连续跑 3–7 天；
   - 核查跳过率（`empty_key_orders`）、平均 Dify 耗时、`contract_valid=True` 比例及临床人工抽检高/中危准确率。
2. 观察期满且误报率达标后，产出 `review/065-wp06/RELEASE_REPORT.md`，由用户决定是否对第 7 类开启企微高危告警及纳入 `scheduler_discharge`（激活第 5 维出院带药核查）。

---

## 回滚预案（任意阶段异常 3 分钟内可回退）

1. **Dify 回滚**：将 `config.json` 切回保留的原 V5 应用 Key，即刻恢复；
2. **代码/界面回滚**：`docker stop med-audit && docker rm med-audit`，使用 `med-audit:backup-pre-065-YYYYMMDD` 启动容器并还原 `config.json.pre-065-*`；
3. **数据无损性**：`WP-01` ~ `WP-05` 零表结构 DDL 变更，回滚后历史数据 100% 兼容可读。
