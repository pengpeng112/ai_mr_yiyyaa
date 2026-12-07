# PROMPT-WP05 · 企微手机端 H5 换行样式根治与「AI 质控」第 4 Tab 落地

> **所属总计划**：`docs/ACTIVE/065_DIFY_V6_ORDERS_QC_AND_MOBILE_UPGRADE_PLAN_20261123.md`  
> **前置依赖**：须先完成 `WP-04` 并通读 `AGENTS.md` 与 `开发起步包/prompts-065/PROMPT-00_通用事实基线与勘误_必读.md`。  
> **预计工时**：约 2.5 小时（纯本地手机端 H5 三件套 + 单测 + 全仓终包门禁，零生产操作、零 Git 写操作）。

---

## 一、本包目标与硬性约束

### 目标（直击用户手机端 3 张实拍截图痛点）
1. **彻底根治手机端文字换行、挤压与截断样式问题**：
   - 重构顶栏：消除 `病历时效质/控`、`设置个人密/码`、`退/出` 严重折行，打造 320px–430px 任何手机屏都清爽不折行的原生 App 级顶栏 + 「个人中心」底部抽屉；
   - 全站所有按钮、胶囊、状态徽标、分段开关统一 `white-space: nowrap; flex-shrink: 0`；
   - 优化超时卡片：按天+小时展示（`已超时 3 天 5 小时`）、跨年时间自动显示年份（`2023-12-06 18:55`）、提供「当前在院（默认） / 含已出院未闭环」切换与「最新发生 / 超时最久」排序切换、底部导航红点角标超 99 统一显示 **`99+`**（彻底告别 `3430` 撑爆图标！）。
2. **底部导航升级为 4 Tab，新增「🤖 AI 质控」模块**：
   - 4 Tab：`🔓 超时解锁` | `⏰ 在院预警` | `🤖 AI质控` | `📊 统计通报`；
   - 落地 AI 质控汇总卡（高危待处理/中危待关注/近 7 天核查/已整改）、筛选条（风险等级、质控类型含第 7 类医嘱质控、科室选择、关键词搜索）、患者质控卡片列表、以及点击弹出的**人性化全屏/高抽屉 AI 质控详情**（一句话结论 + 缺陷卡 + 彩色来源双区摘录 + 绿色整改行动建议 + 快捷闭环按钮）。

### 企微 H5 铁律（AGENTS.md §5.5，违反任意一条直接打回！）
1. **严格 CSP**：`timeliness_h5.html` 中**零内联 `<script>`**、**零 `onclick=`/`onchange=` 等 `on*=` 属性**，全部交互逻辑写在 `static/scripts/mobile/timeliness_h5.js` 中；
2. **Vue 3 响应式铁律**：`state = Vue.reactive(state)` 必须**先于** `APP.mount('#app')` 执行（检查 `timeliness_h5.js` 末尾既有写法，保持完全一致，绝不把 `state` 改丢响应式导致永久转圈！）；
3. **缓存破坏**：修改 CSS 与 JS 后，必须在 `timeliness_h5.html` 同步升级 `?v=20261123a` 静态资源版本号！
4. **保住既有单测硬断言（`frontend/tests/unit/mobile-h5-render.test.ts`）**：
   - 登录后主界面必须包含文案 `待审批锁定`、`超时解锁`，loading 提示 `正在连接服务` 消失；
   - Tab 1 筛选栏中按钮文本为精确 `全院`（全院权限用户）仍保留且点击可清空 `filter.dept`；
   - `bootMainData()` 仍带默认科室发起 `/events?`、`/approvals?`、`/stats?`；新 Tab 的 `/ai-qc/*` 接口采用 **按需懒加载（切换到 `ai_qc` Tab 时才请求）**，或在 `overview` 里自然带回 `ai_qc_high_pending`，确保既有 `ROUTES_SUCCESS` 不配 `/ai-qc` mock 也能 100% 绿灯！

### 允许修改的文件白名单
- `static/templates/mobile/timeliness_h5.html`
- `static/styles/mobile/timeliness_h5.css`
- `static/scripts/mobile/timeliness_h5.js`
- 测试：`frontend/tests/unit/mobile-h5-render.test.ts`（保留全部既有测试 + 追加新用例）
- 留痕：`review/065-wp05/{git_status_before.txt, exec-log.md, DELIVERY.md}`、`开发起步包/01_统一修改记录.md`、`开发起步包/02_协作任务板.md`

---

## 二、分步执行指令（极其详尽的 CSS / HTML / JS 落地规格）

### 步骤 1：现场保护与通读三件套
1. 创建 `review/065-wp05`，执行 `git status --short > review/065-wp05/git_status_before.txt`。
2. 完整通读 `static/templates/mobile/timeliness_h5.html`、`static/styles/mobile/timeliness_h5.css`、`static/scripts/mobile/timeliness_h5.js`（全 638 行）与 `frontend/tests/unit/mobile-h5-render.test.ts`。

### 步骤 2：彻底根治手机端样式换行（`timeliness_h5.html` + `timeliness_h5.css`）
1. **顶栏 `.topbar` 重构（零折行核心）**：
   - 将 `<title>` 更新为 `病历质控 · 企业微信端`，顶栏结构改为仅 **3 个紧凑子元素**：
     ```html
     <header class="topbar">
       <span class="topbar-title">病历质控</span>
       <button class="topbar-user-btn" type="button" @click="profileSheet = true">
         <span class="topbar-user-name">{{ me.full_name || '当前用户' }}</span>
         <span class="topbar-user-dept" v-if="me.dept_name || me.role_label">· {{ me.dept_name || me.role_label }}</span>
         <span class="topbar-dot" v-if="caps.password_setup_required" aria-label="待设密码"></span>
       </button>
       <button class="topbar-menu-btn" type="button" @click="profileSheet = true">我的</button>
     </header>
     ```
   - 配套 CSS 强制单行铁律：
     ```css
     .topbar { display: flex; align-items: center; gap: 8px; height: 50px; padding: 0 12px; background: linear-gradient(135deg, var(--primary-dark), var(--primary-light)); color: #fff; position: sticky; top: 0; z-index: 20; }
     .topbar-title { font-size: 16px; font-weight: 700; white-space: nowrap; flex-shrink: 0; letter-spacing: .2px; }
     .topbar-user-btn { flex: 1; min-width: 0; display: flex; align-items: center; justify-content: flex-end; gap: 4px; font-size: 12.5px; color: rgba(255,255,255,.95); padding: 4px 6px; overflow: hidden; }
     .topbar-user-name { white-space: nowrap; flex-shrink: 0; font-weight: 600; }
     .topbar-user-dept { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; opacity: .88; min-width: 0; }
     .topbar-dot { width: 7px; height: 7px; border-radius: 50%; background: #fde047; flex-shrink: 0; }
     .topbar-menu-btn { flex-shrink: 0; white-space: nowrap; font-size: 12.5px; font-weight: 600; color: #fff; border: 1px solid rgba(255,255,255,.55); background: rgba(255,255,255,.12); border-radius: 999px; padding: 5px 11px; min-height: 30px; }
     ```
   - 新增「个人中心」Bottom Sheet（`v-if="profileSheet"`）：清晰展示姓名、工号、角色、当前授权科室范围，并提供大号不换行按钮：**「设置电脑端个人密码」**（当 `caps.password_setup_required` 时高亮提示）和 **「退出登录」**（调用原有 `doLogout`）。
2. **全局防折行与吸顶高度对齐**：
   - `.sticky-filters { top: 50px; }`（与 `.topbar` 精确贴合无缝隙）；
   - `.pill`、`.rc-tag`、`.seg`、`.btn-sync`、`.btn-plain`、`.rc-actions button`、`.month-bar button`、`.tabbar-item` 全部加上 **`white-space: nowrap; flex-shrink: 0;`**；
   - `.month-bar` 改为两行整洁结构（第 1 行：`◀ 上月` | `2026年11月` | `下月 ▶`；第 2 行：全宽优雅科室选择条 `当前科室：全院 ▾`），彻底防止长科室名把月份按钮挤折行！
   - `.kpi b` 使用 `font-size: clamp(16px, 4.6vw, 20px); white-space: nowrap;`（防止 `¥41,600` 或大金额在小屏折行）；
   - `.badge` 改为显示 `fmtBadge(n)`（`> 99` 返回 `'99+'`），加 `min-width: 18px; text-align: center; white-space: nowrap; right: calc(50% - 26px);`；
   - `.rc-top` 中 `.rc-patient` 设 `flex: 1; min-width: 0; font-size: 15.5px; line-height: 1.35;`，右侧 `.rc-tag` 设 `flex-shrink: 0; white-space: nowrap;`，绝不互相挤压。
3. **Tab 2「在院预警」体验修复**：
   - 在 `timeliness_h5.js` 优化 `fmtTime(v)`：自动检测是否当年——若是当年显示 `MM-DD HH:MM`，**跨年（如 2023/2024/2025）自动显示完整 `YYYY-MM-DD HH:MM`**！
   - 在 Tab 2 筛选区新增紧凑切换胶囊：`范围：当前在院 / 已出院未闭环 / 全部`（默认 `in_hospital`）与 `排序：最新发生 / 超时最久`（默认 `recent`），随 `/events` 请求传 `scope` 与 `sort`；
   - 对 `evt.is_stale_long` 的卡片加温和提示徽标 `历史滞留`（灰底深字），让医务人员一眼分辨真正在院紧急超时与历史滞留项。

### 步骤 3：新增第 4 Tab「🤖 AI 质控」（HTML + CSS + JS）
1. **底部导航升级 4 等宽 Tab**：
   - `unlock`（🔓 超时解锁，红点 `fmtBadge(overview.pending_approvals)`）
   - `events`（⏰ 在院预警，红点 `fmtBadge(overview.in_hosp_overdue + overview.in_hosp_warning)`）
   - **`ai_qc`（🤖 AI质控，红点 `fmtBadge(overview.ai_qc_high_pending)`）**
   - `stats`（📊 统计通报）
2. **「AI 质控」Tab 页面（`<section v-show="tab === 'ai_qc'" class="tab-page">`）**：
   - **顶部 4 格精简汇总带**（复用 `.kpi-band` 风格，视觉统一）：
     - `高危待处理`（红色，点击直滤 `severity='high'`）
     - `中危待关注`（橙色，点击直滤 `severity='medium'`）
     - `近7天核查`（点击看全部）
     - `已整改闭环`（绿色）
   - **吸顶筛选条**：
     - 搜索框（`搜患者姓名/住院号/科室`）
     - 状态胶囊行（横向可滑不折行）：`高/中危优先`（`focus` 默认） | `🔴 仅高危`（`high`） | `🟡 仅中危`（`medium`） | `全部`（`all`）
     - 维度下拉胶囊行：`▾ 科室`（打开科室抽屉） | `▾ 质控类型`（打开类型抽屉，含全部 7 类含「医嘱与病程及护理质控」） | `近7天 / 近30天`
   - **患者 AI 质控卡片列表**：
     - 顶部：`患者姓名（住院号/患者ID · 第X次）` + 彩色风险标签（`高危`/`中危`/`低危`）
     - 第二行：`科室` · `涉及质控类型胶囊` · `闭环状态标签`
     - 第三行（高可读核心）：**一句话人话结论**（浅色高亮摘要盒，2 行清晰展示）
     - 底部：`最新核查时间` + `查看缺陷详情 ›`
3. **点击患者卡片弹出「AI 质控详情抽屉」（`.sheet.sheet-tall`）**：
   - 顶部患者信息条（姓名、住院号、科室、风险等级）+ 总体结论摘要框；
   - 逐条缺陷卡片（高危红左边框 / 中危橙左边框）：
     - 维度中文名 + 质控类型标签 + 风险徽标
     - 醒目人话冲突说明（拆分 `【...】` 标签高亮渲染）
     - **上下/双色分区证据对照盒**：
       - 蓝色区：`{{ item.source_a_label || '病历 / 医嘱摘录' }}` + 精简原文
       - 琥珀区：`{{ item.source_b_label || '佐证材料' }}` + 精简原文
       - 单侧无证据自动隐藏，不渲染空框
     - 浅绿色整改建议条：`💡 整改建议：{{ item.recommendation }}`
     - 若 `aiDetail.data.can_feedback` 为真，底部提供 3 个不换行快捷闭环按钮：`确认属实` / `已整改` / `误报`（调 `POST /api/mobile/timeliness/ai-qc/feedback`，成功后 Toast 提示并刷新列表与汇总！）。
4. **缓存版本更新**：将 `timeliness_h5.html` 中的 CSS 与 JS 引用升级为 `?v=20261123a`。

### 步骤 4：单测增强与全仓终包门禁验证
1. 在 `frontend/tests/unit/mobile-h5-render.test.ts` 中**完整保留既有断言**，追加 ≥ 5 个新用例：
   - 校验 HTML 中零内联 `<script>`、零 `on*=` 属性，CSS/JS 版本号已升级；
   - 校验顶栏含 `.topbar-title` + `.topbar-menu-btn` 且 CSS 中 `.topbar-title` / `.pill` / `.rc-tag` / `.tabbar-item` 均含 `white-space: nowrap`；
   - 校验角标格式化函数 `>99` 渲染为 `99+`，跨年日期显示完整 `YYYY-MM-DD HH:MM`；
   - 模拟切换到 `AI质控` Tab，断言请求 `/ai-qc/summary` 和 `/ai-qc/patients` 并渲染患者卡片；
   - 模拟点击患者卡片弹出详情抽屉，断言展示动态双栏证据标题（如 `HIS 有效医嘱`）与整改建议。
2. 跑通前端检查 + 全仓聚合门禁（本包为开发终包，走 L3 完整校验）：
   ```powershell
   cd frontend
   npm run typecheck
   npm run test:unit
   npm run build
   cd ..
   .venv\Scripts\python.exe scripts\check_naming_convention.py
   .venv\Scripts\python.exe scripts\check_documentation_20261002.py
   .venv\Scripts\python.exe scripts\run_gates_20260906.py --full --anchor-file docs/reference/gate_anchors.json
   ```
3. 按 `PROMPT-00` §四 产出 `review/065-wp05/` 留痕与登记。
