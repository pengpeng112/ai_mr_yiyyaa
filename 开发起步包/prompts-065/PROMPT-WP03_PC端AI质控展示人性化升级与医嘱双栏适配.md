# PROMPT-WP03 · PC 端 AI 质控展示人性化升级与医嘱双栏适配

> **所属总计划**：`docs/ACTIVE/065_DIFY_V6_ORDERS_QC_AND_MOBILE_UPGRADE_PLAN_20261123.md`  
> **前置依赖**：须先完成 `WP-01`、`WP-02`，并通读 `AGENTS.md` 与 `开发起步包/prompts-065/PROMPT-00_通用事实基线与勘误_必读.md`。  
> **预计工时**：约 2.5 小时（聚焦 3 个前端页面 + 1 个纯工具文件 + 单测，零后端破坏、零生产操作、零 Git 写操作）。

---

## 一、本包目标与核心设计原则（面向弱前端 AI 细化指导）

用户明确反馈：**当前 AI 质控返回展现的信息不够直观，需要更符合临床医生/质控员“一眼看懂问题、一眼找到改哪里”的阅读习惯**。

### 核心改造原则
1. **3 秒看懂结论**：总体结论区不再是平淡的一行灰字，升级为 **「临床质控行动卡」** —— 左侧醒目风险徽章（高危/中危/通过数量），右侧提炼出「核心问题速览列表」（最多展示前 3 条高/中危要点，点击可平滑滚动定位到对应问题卡片）。
2. **动态精准双栏证据对照（由 `qc_audit_catalog.json` + V6.1 统一门控 `extra.source_labels` 驱动，彻底告别千篇一律的泛标题）**：
   - Dify V6.1 统一确定性门控（`gate_core.js`）及后端 `WP-01` 解析器已从单一事实源 `app/services/qc_audit_catalog.json` 自动向每个维度 `extra.source_labels` 注入 `{ a, b }` 双栏标签；
   - 在 `PatientQcDetailView.vue` 的每张问题卡片中，优先读取 `issue.extra?.source_labels`（`a`/`b` 或 `left`/`right`），历史旧记录未带 `source_labels` 时按 `issue.audit_type_code` 回退到与 `qc_audit_catalog.json` 一致的 7 类双栏标题：
     - `orders_vs_progress_nursing` → 左 **`HIS 有效医嘱`** / 右 **`病程 / 护理 / 过敏史佐证`**
     - `progress_vs_nursing` → 左 **`病程记录摘录`** / 右 **`护理记录摘录`**
     - `jyjc_vs_bcnursing` → 左 **`检验检查异常结果`** / 右 **`病程 / 护理处置记录`**
     - `admission_vs_first_progress` → 左 **`入院记录摘录`** / 右 **`首次病程摘录`**
     - `discharge_vs_frontpage` → 左 **`首次病程摘录`** / 右 **`出院记录摘录`**
     - `surgery_chain` → 左 **`术前小结与手术记录`** / 右 **`术后首次病程`**
     - `syssvsscbc` → 左 **`病案首页手术信息`** / 右 **`术后首次病程`**
   - **极重要（防止改炸既有单测！）**：默认回退标题**必须保留原字面量** `'病历 / 医嘱摘录'` 与 `'佐证材料（护理 / 检验 / 手术）'`（既有 `frontend/tests/unit/patient-qc-detail-view.test.ts` 第 82-83 行强断言这两个字符串存在！）。今后新增第 8、9 类质控时，Dify 与后端直接从 `qc_audit_catalog.json` 下发 `extra.source_labels`，前端无需再改代码即可自动展示新双栏标题！
3. **冲突要点结构化突出 + 整改行动框醒目化**：
   - 若 `issue_summary` 含 `【...】` 冲突标签（V6 统一输出格式），将 `【...】` 解析渲染为醒目彩色前缀胶囊 + 清晰正文；
   - `整改建议：` 升级为浅绿/浅蓝提示条（带图标或左边框），让临床医生一眼看到具体修改动作；
   - **彻底隐藏机器字段**：卡片主区绝不裸露 `dimension_code`、`confidence=0.85`、`high_eligible`、`formal_high_gate_v3` 等机器词汇；仅在通过/未知维度或折叠小按钮“核查依据”里展示置信度等辅助信息。
4. **规则中心识别第 7 类医嘱质控**：确保 `AuditTypesPage.vue` 与 `AuditTypeWizardDrawer.vue` 正确显示第 7 类「医嘱与病程及护理质控」的中文徽标、6 维预览与 `builder: orders_progress_nursing` 选项，且不破坏 `audit-type-roundtrip.test.ts` 的无损编辑契约！

### 允许修改的文件白名单（不超过 3 个主页面）
- `frontend/src/utils/patient-qc-contracts.ts`（新增人话解析工具：动态双栏标签 `resolveEvidenceLabels`、冲突前缀拆分 `splitIssueHeadline`、机器词兜底清理 `cleanDisplayText`）
- `frontend/src/features/quality/components/PatientQcDetailView.vue`
- `frontend/src/features/quality/PatientQcPage.vue`（列表页结论摘要列优化：去冗长截断、悬停完整提示、识别医嘱质控标签）
- `frontend/src/features/governance/AuditTypesPage.vue` & `frontend/src/features/governance/components/AuditTypeWizardDrawer.vue`（补齐 `orders_progress_nursing` builder 中文选项与提示）
- 测试：`frontend/tests/unit/patient-qc-detail-view.test.ts`（只增不删既有断言）及新增 `frontend/tests/unit/patient-qc-human-display.test.ts`
- 留痕：`review/065-wp03/{git_status_before.txt, exec-log.md, DELIVERY.md}`、`开发起步包/01_统一修改记录.md`、`开发起步包/02_协作任务板.md`

---

## 二、分步执行指令

### 步骤 1：现场保护与既有单测通读
1. 创建 `review/065-wp03`，执行 `git status --short > review/065-wp03/git_status_before.txt`。
2. **开工必读**：完整通读 `frontend/tests/unit/patient-qc-detail-view.test.ts`、`frontend/tests/unit/patient-qc-contracts.test.ts`、`frontend/tests/unit/audit-type-roundtrip.test.ts`、`frontend/src/features/quality/components/PatientQcDetailView.vue`、`frontend/src/utils/patient-qc-contracts.ts`。
3. 记住 `patient-qc-detail-view.test.ts` 保护的全部硬断言（严禁破坏）：
   - `patient-banner`、`banner-name`、`banner-grey`、`cs.sex || '—'`、`ageText`、`banner-id`、`copyIds`、`RiskTag`、`repeat(4, minmax(120px, 1fr))`
   - `HolographyButton`、`打开 360 全息视图`、`openStandalone`、`打印质控单`、`@media print`
   - `issueMode = ref<'focus' | 'all'>('focus')`、`仅看高/中危`、`查看全部维度`
   - `grid-template-columns: 1fr 1fr`、`evidence-single`、`hasEvidence(issue.medical_evidence)`、`病历 / 医嘱摘录`、`佐证材料（护理 / 检验 / 手术）`
   - `issue.issue_summary || issue.explanation`、`整改建议：`、三按钮 `确认属实/已整改/误报`、区块 4 三 Tab 与 `el-collapse` 懒加载。

### 步骤 2：编写纯前端人话展示辅助工具（`frontend/src/utils/patient-qc-contracts.ts`）
追加 3 个纯函数（带完整 TypeScript 类型）：
1. `resolveEvidenceLabels(auditTypeCode?: string, extra?: Record<string, unknown>): { left: string; right: string }`
   - 优先读取 `extra?.source_labels` 的 `{ a, b }`；
   - 其次按上述 7 类映射表返回精准中文双栏名；
   - 缺省严格回退 `{ left: '病历 / 医嘱摘录', right: '佐证材料（护理 / 检验 / 手术）' }`。
2. `splitIssueHeadline(text?: string): { tag: string; body: string }`
   - 清洗残留英文机器词（如 `status=warn`、`high_eligible`）；
   - 若以 `【...】` 开头，拆出 `{ tag: '冲突点', body: '其余清晰正文' }`；否则 `{ tag: '', body: cleaned }`。
3. `buildFocusBulletPoints(issues: Array<Record<string, unknown>>, maxItems = 3): Array<{ key: string; severity: string; dim: string; text: string }>`
   - 提取高危优先、其次中危的前 N 条问题要点，供总体结论区的「核心问题速览」渲染。

### 步骤 3：重构优化 `PatientQcDetailView.vue`（区块 2 & 区块 3）
1. **区块 2（临床行动摘要卡）**：
   - 保留原有 `.conclusion-badges`（累计高危/中危/低危徽章）与 `overallSummary`；
   - 在有高/中危问题时，于摘要下方新增 `.focus-bullets` 清晰条目列表（每条显示风险小圆点 + 维度中文名 + 一句话人话摘要，点击自动 `scrollIntoView` 定位到下方对应 `.issue-card` 并短暂高亮）；
   - 全部通过（高危=0 且中危=0）时，呈现绿色安心条「本次核查未发现中高危矛盾，整体书写一致」。
2. **区块 3（问题卡片高可读重构）**：
   - 卡片头：风险标签 + 维度中文名 + 质控类型胶囊 + 行内一键闭环按钮；
   - 冲突正文：用 `splitIssueHeadline(issue.issue_summary || issue.explanation)` 渲染彩色 `【冲突标签】` + 清晰加粗正文（增大行高 `1.65`，深色易读字体）；
   - 左右双栏证据对比：将左盒标题改为 `{{ evLabels(issue).left }}`，右盒标题改为 `{{ evLabels(issue).right }}`（并在组件 `<script>` 中保留注释/默认回退常量 `'病历 / 医嘱摘录'` 与 `'佐证材料（护理 / 检验 / 手术）'`）；证据文本自动折叠超过 6 行的内容并提供“展开全文/收起”小链接，避免长段文字霸屏；
   - 整改建议条：带明确浅色行动背景盒与左侧强调条，清晰呈现 `整改建议：{{ cleanDisplayText(issue.recommendation) }}`；
   - 保留单侧证据自动全宽（`.evidence-single`）与打印友好样式（`@media print`）。

### 步骤 4：微调 `PatientQcPage.vue` 与 `AuditTypesPage.vue` / `AuditTypeWizardDrawer.vue`
1. `PatientQcPage.vue`：患者汇总列表的“最新结论/主要问题”列使用 `cleanDisplayText` 去除机器词，超过 2 行优雅省略（`-webkit-line-clamp: 2`）且带完整 `tooltip`；高危行左侧增加柔和红色标识条，视觉层次更清晰。
2. `AuditTypeWizardDrawer.vue` / `AuditTypesPage.vue`：在 Builder 下拉选项中新增 `orders_progress_nursing`（「医嘱与病程及护理结构化降噪」），保证透传 `rawExtras` 无损往返测试 100% 通过！

### 步骤 5：单元测试与构建验证
1. 在 `frontend/tests/unit/patient-qc-human-display.test.ts` 编写 ≥ 8 个用例，覆盖：`resolveEvidenceLabels` 全部 7 类 + `extra.source_labels` 覆盖 + 默认回退；`splitIssueHeadline` 拆分与机器词清理；`buildFocusBulletPoints` 高危优先排序与截断；`PatientQcDetailView.vue` 包含冲突标签渲染、要点快速定位与长证据折叠逻辑。
2. 跑通前端全套检查并同步构建产物至 `static/ui-next/`：
   ```powershell
   cd frontend
   npm run typecheck
   npm run test:unit
   npm run build
   cd ..
   .venv\Scripts\python.exe scripts\run_gates_20260906.py --quick
   ```
3. 按 `PROMPT-00` §四 产出 `review/065-wp03/` 留痕与登记。
