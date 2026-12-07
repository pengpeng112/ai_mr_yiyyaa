# 068 · 高危定向 AI 复跑闭环与无厂商 JHEMR「病历完成」提醒实施总计划

> **建立日期**：2026-12-02（Asia/Shanghai）  
> **文档定位**：经用户明确拍板立项的专项设计与分包实施总纲，解决三大落地诉求：① 完整记录并备查路线 A（`177` `FILEVERIFY` 4 条规则）以备后续按需启用；② 在**嘉和厂商已倒闭**前提下，以最小影响面实现医生点击「病历完成」时弹出 AI 高危 + 规则提醒（默认不强制，支持按规则一键切强制）；③ 落地「高危定向 AI 复跑才结案、中低危修改记录即结案」闭环机制。  
> **安全与授权边界**：本文档与 `开发起步包/prompts-068/` 均为设计与本地研发任务包，**不构成**对生产服务器（`10.10.8.84`）、EMR 主库（`10.10.8.177` Vastbase）或应用库（`10.10.8.216` Oracle）的任何写入授权，亦不构成 Git 提交/推送授权。全部生产开关默认关闭（`enabled=false`、`ENABLE=0`），上线须另行获当次明确批准。

## 〇、用户拍板决策记录（2026-12-02）

| 决策编号 | 议题 | 最终拍板结论 | 后续执行约束 |
| :---: | :--- | :--- | :--- |
| **D1** | 路线 A（177 `FILEVERIFY` 原 4 条规则 `20260922AIQC01~04`） | **暂不写入，留档备查** | 冻结包继续保留于 `review/jhemr-fileverify-056/`，后续由用户按需另行批准启用 |
| **D2** | 嘉和厂商倒闭后「病历完成」AI + 规则提醒接入方案 | **正式采纳方案 1（177 独立投影表 + `FILEVERIFY CHECK_TYPE=4`）** | `068` 开发完成并验收后，统一按方案 1 履行 177 建表/规则审批与单科灰度上线；方案 2（`JHMR_PAD_DEV_EVENT` 外挂 DLL）仅留档备忘、不排期 |
| **D3** | 医生修改病历后的 AI 闭环判定机制 | **正式采纳「高危定向 AI 复跑才结案、中低危直闭环」** | 按 `开发起步包/prompts-068/` `WP01 → WP04` 顺序开发并交付回执至 `review/068-wp01~04/` |

---

## 一、路线 A 备忘台账：`177` `FILEVERIFY` 四条既有规则说明（未执行，按需启用）

> **当前状态**：`review/jhemr-fileverify-056/v4_vastbase_candidate.json`（SHA-256 `0cccc27361002aa3ae7b180e69ad002ae81579ef7ebd0a7fb6377d8bb209e84f`）及全校验事务执行器 `review/jhemr-fileverify-056/execute_v4.py` 已冻结就绪；**尚未向 `10.10.8.177:5432/jhemr` 写入任何行**。技术来源见 [056 FILEVERIFY 交接](056_JHEMR_FILEVERIFY_TARGET_DB_CORRECTION_HANDOVER_20260924.md) 与 [053 执行交付报告](../archive/completed-plans-phase3-prearchive-202609/053_052_EXECUTION_DELIVERY_REPORT_20260921.md)。

### 1.1 四条候选规则明细（`jhemr.jhmr_file_cum_fileverify`，`CHECK_TYPE=4`）

医生在嘉和客户端工具栏点击「病历完成」（`btnMRCom`）或「提交病历」（`btnMrCommit`）时，客户端自动读取本表 `CHECK_TYPE=4 AND ENABLE=1 AND HOSPITAL_NO IN ('49557032X','*')` 规则并按患者级参数 `{1}=patient_id`、`{2}=visit_id` 逐条执行 SQL 校验。

| 规则 ID | 名称 | 核心判定逻辑（Vastbase 177） | 默认弹窗提示语（`TIPMESSGE`） | 质控科口径与默认状态 |
| :--- | :--- | :--- | :--- | :--- |
| **`20260922AIQC01`** | **R1 · 存在未首签病历文书** | `jhmr_file_index` 中 `delete_flag=0` 且 `first_mr_sign_date_time IS NULL` 的文书数 > 0 | `【质控提醒】存在未完成签名的病历文书，请在提交病历完成前核查确认。` | 全类别文书均需签名；默认 `ENABLE=0`、`TIP_TYPE=1`（仅提醒不阻断），带 `dept_discharge_from='PILOT-PENDING'` 科室门控 |
| **`20260922AIQC02`** | **R2 · 缺出院记录类文书** | `pat_visit.discharge_date_time IS NOT NULL` 且 `jhmr_file_index` 中不存在 `topic LIKE '%出院记录%' AND topic NOT LIKE '%入出院记录%'` | `【质控提醒】未检出出院记录类文书，提交病历完成前请核查病历完整性。` | 「入出院记录」变体归入院类、不顶替出院记录；死亡病例默认提醒；默认 `ENABLE=0`、`TIP_TYPE=1`，带 `PILOT-PENDING` 门控 |
| **`20260922AIQC03`** | **R3 · 出院超 7 天未完成** | `pat_visit.discharge_date_time IS NOT NULL`、`coalesce(mr_doctor_part_status,0) IN (0,1)` 且 `current_date - discharge_date_time::date > 7` | `【质控提醒】患者出院已超过7天仍未提交病历完成，请及时处理。` | 7 天为质控科制度阈值，已归档/其他终态不纳入；默认 `ENABLE=0`、`TIP_TYPE=1`，带 `PILOT-PENDING` 门控 |
| **`20260922AIQC04`** | **R4 · 手术记录缺失/未关联** | `operation` 表 `operation_type='0'` 且 `jhmr_file_index_vs_operation` 无关联记录 | `【质控提醒】存在手术记录未关联/缺失的手术，请核查手术记录文书。` | **恒停用保留**（`ENABLE=0`），须先统计现网手术关联表覆盖率后再决定是否启用 |

### 1.2 「不强制 ↔ 可改强制」四档切换手册（反编译实证 `CustomEmrFileBusiness.cs:436-840`）

| `TIP_TYPE` 取值 | 嘉和客户端实测行为 | 是否支持 SQL 第 2 列动态明细 | 适用场景 |
| :---: | :--- | :---: | :--- |
| **`1`（默认非强制）** | 宿主 `ShowInformation` 弹窗展示静态 `TIPMESSGE`，点「确定」后**继续完成，不阻断** | 否（仅静态 `TIPMESSGE`） | 规则类温和提醒、首阶段灰度上线 |
| **`2`（推荐软阻断）** | 弹出「是 / 否」确认框；点「是」继续完成（**非强制**），点「否」留原页修改 | **是**（可拼接具体高危内容摘要） | **AI 高危提醒首选**：让医生看到具体问题并自主确认放行或留下来修改 |
| **`3`（确认/取消）** | 弹出「确定 / 取消」框；点「确定」继续，点「取消」阻断 | **是** | 与 `2` 同属软阻断 |
| **`0`（强阻断）** | 弹窗提示并直接**拦截「病历完成」**，同时按设置号 `20240923HPJ001` 写审计日志 | **是** | 经质控科审定的确定性硬门槛或高置信度高危强制项 |

### 1.3 后续按需启用与 1 秒回滚流程
1. **第一批落表（全停用，零临床影响）**：用户明确签署 177 写入批准后，通过 `execute_v4.py` 将 4 行以 `ENABLE=0` 写入 177。
2. **单科灰度启用**：仅将 R1~R3 中 `PILOT-PENDING` 替换为试点科室编码（如选 1~2 个合作科室），并将 `ENABLE` 改为 `1`；观察 ≥3 个工作日（核对客户端 `JHLog` 命中日志与点击耗时，确认零阻断事故）。
3. **强制切换 / 全院放开**：单条规则改强制只需 `UPDATE jhemr.jhmr_file_cum_fileverify SET TIP_TYPE=0 WHERE ID='...'`（或 `TIP_TYPE=2`）；全院放开只需移除 `SETTING_SQL` 中 `dept_discharge_from='...'` 门控。
4. **1 秒紧急回滚**：`UPDATE jhemr.jhmr_file_cum_fileverify SET ENABLE=0 WHERE ID LIKE '20260922AIQC%'`，**下次点击立即生效**，无需重启客户端或数据库；且嘉和内核对规则 SQL 异常为 `fail-open`（静默放行，不卡死临床）。

---

## 二、嘉和厂商倒闭后的最小影响「病历完成」AI + 规则提醒接入方案

由于嘉和厂商已停止维护，无法要求厂商改造客户端代码主动调用 `GET /api/integrations/jhemr/ai-reminders`。基于 `053` 已完成的客户端静态反编译事实，设计两套**零反编译修改原嘉和 DLL**的外部接入路线：

### 2.1 首选方案（方案 1 · 零客户端改造、零 DLL 分发）：**「177 独立投影表 + `FILEVERIFY` 原生 SQL 规则」**

```
[10.10.8.84 med-audit]
  ├─ AI 质控产生高危 / 高危定向复跑结案 / 人工豁免 / 5分钟定时对账
  └─ 受控同步器（默认关闭，走独立写账号 mrzk_timeliness_write + 科室白名单）
         │ 仅幂等 UPSERT 单行摘要（零触碰任何嘉和业务表）
         ▼
[10.10.8.177 Vastbase] jhemr.ai_mrzk_reminder_projection（独立极简投影表）
  ├─ patient_id, visit_id, dept_code, high_count, block_count,
  │  recheck_pending_count, summary_text(≤150字脱敏摘要), status, updated_at
  └─ 客户端账号 jhemr 仅有该表只读 SELECT 权限
         │ 医生点击「病历完成」时嘉和原生执行 CHECK_TYPE=4 SQL
         ▼
[医生端嘉和 EMR 客户端]（零修改、零分发、fail-open）
  ├─ 规则 20261202AIQC05（非强制，默认 TIP_TYPE=2 带具体摘要可点“是”放行；可一键切 TIP_TYPE=1 纯提示）
  └─ 规则 20261202AIQC06（可选强制，TIP_TYPE=0，仅当某类规则开启 block_submit=true 且 block_count>0 时拦截）
```

- **核心优势**：
  1. **零客户端改动、零终端分发**：不用改嘉和任何程序，不用给几百台医生电脑装插件或托盘程序；
  2. **原生支持动态 AI 摘要 + 可切换强制/非强制**：用 `TIP_TYPE=2` 时 SQL 返回第 2 列 `summary_text`，医生直接看到具体高危问题内容，点「是」仍可放行；把 `jhemr_reminder_policy.block_submit` 设为 `true` 即可让 `block_count > 0`，自动命中 `TIP_TYPE=0` 强制阻断行；
  3. **天然 fail-open 安全底线**：即使投影表无数据、网络抖动或规则停用，嘉和客户端自动放行，**绝不阻塞正常医疗业务**；
  4. **右键菜单/批量路径可选补齐**：工具栏「病历完成」（`btnMRCom`）与「提交病历」（`btnMrCommit`）原生走 `FILEVERIFY(4)`；若后续需要覆盖出院列表右键「提交病历完成」与批量提交，复用反编译已证的同链库表设置号 **`20230427QC001`** 或 **`20230915QC001`** 指向同一张投影表即可，依然零客户端改造。
- **已知局限与应对**：
  - `btnMRCom` 在非聚合模式下会调用两次 `returnFinishbyEmrFileConfig`（可能连续弹两次提示，试点期实机核验聚合开关 `20230713QC001=1` 的单次合并效果）。

### 2.2 备选方案（方案 2 · 官方反射外挂 DLL，零篡改原程序）：`JHMR_PAD_DEV_EVENT` + `IJHInPatMedicalPatients`

- **原理**（`053` 反编译实证，`t1_wiring_evidence.md:76`）：嘉和客户端在 `btnFinshedBLL` 完成链内置了官方反射扩展装载表 `JHMR_PAD_DEV_EVENT`，自动调用实现 `IJHInPatMedicalPatients.OnEmrPatientFinishBefore` 的外部 .NET DLL，**同时覆盖工具栏按钮 + 右键菜单 + 批量提交**。
- **做法**：不改动任何原嘉和 DLL，独立编译一个轻量化外部 DLL，在 `OnEmrPatientFinishBefore` 中以 1.5s 超时（fail-open）调用本系统已落地的 `GET /api/integrations/jhemr/ai-reminders`，弹出带问题列表与「强制/放行」控制的自定义 WinForms 对话框。
- **定位**：因需向全院终端分发 1 个新增 DLL，影响面大于方案 1；**作为备选二期保留**，仅在方案 1 无法满足富交互弹窗或右键路径硬需求时启动。

---

## 三、「高危定向 AI 复跑才结案」业务与技术架构

### 3.1 现行缺陷（为什么必须改造）
现行代码中：
1. `GET /api/integrations/jhemr/ai-reminders`（`app/routers/jhemr_integration.py:345-360`）只要发现 `QCFeedback.status in ('rectified', 'closed')` 就直接排除提醒；
2. `POST /api/qc-feedback/{id}/rectify`、`POST /api/patient-qc/feedback/quick-action`、`POST /api/mobile/timeliness/ai-qc/feedback` 均允许医生点击「已整改」后直接将高危问题置为 `rectified`，**无任何病历修改核验或复跑验证**；
3. `app/services/push_skip_policy.py` 的 `rectified_suppressed` 会在 `suppress_ai_push=True` 时阻止后续常规推送，复跑任务必须走受控的 `replace_current=True, allow_rectified=True` 通道。

### 3.2 分级三层闭环规则（严格防误伤、控算力成本）

| 风险等级 | 医生操作 / EMR 修改探测 | 是否触发 AI 重跑 | 结案条件 |
| :--- | :--- | :---: | :--- |
| **中危 / 低危** | 医生提交整改说明（可选附带探测到的 EMR `last_modify_date_time`） | **否**（零算力消耗） | 维持现行逻辑：直接 `status="rectified"` 结案 |
| **高危（`high`）**（`high_risk_recheck.enabled=true` 时生效；默认 `false` 灰度保护） | **路径 1（医生声明整改）**：PC/快捷操作/企微点「已整改」→ 不直接结案，置 `status="acknowledged"`、`recheck_status="recheck_queued"`、`suppress_ai_push=False`，入队定向复跑<br>**路径 2（EMR 修改自动探测，独立开关）**：后台定时只读扫 177 `jhmr_file_index.last_modify_date_time`（≤50 对/批），发现 `last_modify_date_time > original_push_log.push_time` → 标 `recheck_status="edit_detected"` 并按防抖窗口入队 | **是（仅定向重跑该患者 + 该质控类型）** | 1. **内容哈希去噪**：拉最新 `mr_text` 算 SHA-256，与原 `PushLog.mr_text` 一致则标 `skipped_unchanged`（零 Dify 费用，保持未结案）<br>2. **复跑通过**：新 `PushLog` 成功且 `severity != "high"` → 旧 log 标 `superseded_by = new_log.id`，自动置 `status="rectified"`、`recheck_status="recheck_passed"`，提醒自动消除<br>3. **仍为高危**：置 `recheck_status="recheck_still_high"`，保留提醒与最新问题摘要<br>4. **人工误报豁免出口**：质控科/管理员（`approve_feedback` 权限）填写理由直接裁定 `recheck_status="manual_waived"` + `status="closed"`，防 AI 误报卡死临床 |

### 3.3 成本、稳定性与防回归护栏
1. **单患者单类型定向重跑**：绝不重跑该患者其他无关质控类型，也不走全院批量调度。
2. **防抖 + 冷却 + 每日配额**：
   - `debounce_minutes = 15`（EMR 自动探测后静默 15 分钟无新修改再跑；若检测到文书已首签可缩短至 `signed_debounce_minutes = 3`）；
   - `doctor_claim_debounce_minutes = 1`（医生主动点击「我已修改，申请复核」后 1 分钟内尽快复跑）；
   - `cooldown_minutes = 30`（同一 `(patient_id, visit_number, audit_type_code)` 两次真实 Dify 复跑最小间隔 30 分钟）；
   - `max_daily_rechecks_per_case = 3`（单病例单类型每日最多自动复跑 3 次，超额标 `skipped_quota` 转人工复核或次日再试）；
   - `max_jobs_per_tick = 10`（每次调度滴答上限，防止集中编辑打爆 Dify 节点）。
3. **无新大 CLOB & Oracle/SQLite 双兼容**：所有新增列均为标量/短串，内容指纹仅存 64 位 SHA-256；必须同步维护 `app/database.py` 的 `_migrate_*` 与 `_verify_required_schema()`；列表/聚合查询继续 `defer()` `PushLog` 4 个 CLOB。
4. **单 worker 锁与可重入性**：复用 `SchedulerRunLock`（独立锁名 `high_risk_recheck` 与 `jhemr_projection_sync`），绝不干扰 `daily_push` / `discharge_push` / `timeliness_scan`。

---

## 四、068 四包 2~2.5h 分步开发与验收总览（供外派 AI 顺序执行）

> **执行顺序**：必须严格按 **`WP01 → WP02 → WP03 → WP04`** 顺序串行推进；每包开工前先读 `AGENTS.md` 与 `开发起步包/prompts-068/PROMPT-00_068通用事实基线_架构约束与交付红线_必读.md`。

| 工作包 | 提示词文件 | 核心交付范围 | 预计时长 | 固定回执目录 |
| :---: | :--- | :--- | :---: | :--- |
| **00** | `开发起步包/prompts-068/PROMPT-00_068通用事实基线_架构约束与交付红线_必读.md` | 全包通用代码锚点、配置开关、Oracle/SQLite 迁移铁律、受保护资产与交付自检规范 | 必读前置 | — |
| **WP01** | `开发起步包/prompts-068/PROMPT-WP01_高危整改复核数据模型_EMR修改探测与状态机基础层.md` | `QCFeedback` 扩展字段 + `QCRecheckJob` 建模与双库迁移、`high_risk_recheck` 配置契约、统一高危状态机服务、4 处反馈入口接线 + 人工豁免接口、EMR `last_modify_date_time` 只读探测服务与完整单测 | 2 ~ 2.5h | `review/068-wp01/` |
| **WP02** | `开发起步包/prompts-068/PROMPT-WP02_高危定向AI复跑引擎_防抖配额与自动结案流水线.md` | 高危定向复跑执行引擎（`mr_text` 归一化哈希去噪、复用单病例推送 + `superseded_by` 替换、`allow_rectified=True` 绕过、自动结案/仍高危回写、冷却/配额/防抖）、独立调度任务注册与运维手动触发/查询 API、并发与异常单测 | 2 ~ 2.5h | `review/068-wp02/` |
| **WP03** | `开发起步包/prompts-068/PROMPT-WP03_无厂商JHEMR投影表通道_FILEVERIFY脚本包与提醒接口联动.md` | 修复 `GET /api/integrations/jhemr/ai-reminders` 闭环口径、新增 `jhemr_reminder_projection` 只读聚合 + 受控写回器（默认全关 + `dry_run` + 三重门禁）、产出 `scripts/sql/` 下 177 投影表 DDL 与 2 条 `FILEVERIFY` 规则 SQL 包、更新配置模板与全覆盖单测 | 2 ~ 2.5h | `review/068-wp03/` |
| **WP04** | `开发起步包/prompts-068/PROMPT-WP04_PC与企微H5高危复核状态UI_全链路测试与L3门禁终验.md` | PC `PatientQcDetailView.vue` / `FeedbackPage` 与企微 H5 高危复核状态徽标、一键申请 AI 复核、质控科人工豁免弹窗、配置页开关可视化无损往返、前端单测 + 本地 Demo E2E 闭环验证 + 全仓 L3 `--full --anchor-file` 门禁终验 | 2 ~ 2.5h | `review/068-wp04/` |

---

## 五、上线灰度节奏（全部开发收口并经用户逐项审批后）

1. **阶段 S1（应用库升级 + 零外部影响）**：在 `10.10.8.84` 上线 `068` 代码，保持 `high_risk_recheck.enabled=false`、`emr_poll_enabled=false`、`jhemr_projection.enabled=false`，验证零回归。
2. **阶段 S2（内部高危复跑试运行）**：仅开启 `high_risk_recheck.enabled=true`（先用医生点击触发，暂不开 EMR 自动轮询），在 1~2 个试点科室观察 3 天（核查复跑耗时、哈希去噪拦截率、结案率与人工豁免率）。
3. **阶段 S3（EMR 修改自动探测开启）**：开启 `emr_poll_enabled=true`（仅只读 177 `jhmr_file_index`），观察 3 天。
4. **阶段 S4（177 无厂商「病历完成」弹窗灰度）**：用户另行签署 177 写入批准 → 建 `jhemr.ai_mrzk_reminder_projection` 表 → 落入路线 A 原 4 条规则 + AI 投影 2 条规则（均 `ENABLE=0` + `PILOT-PENDING`）→ 开启 `jhemr_projection.enabled=true`（限试点科室）→ 单科实机点击「病历完成」验证弹窗与不阻断 → 逐步放开或按需将高置信度规则切 `TIP_TYPE=0`。
