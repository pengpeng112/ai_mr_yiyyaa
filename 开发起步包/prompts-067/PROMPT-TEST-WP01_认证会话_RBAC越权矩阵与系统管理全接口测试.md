# PROMPT-TEST-WP01 · 认证会话、RBAC 越权矩阵与系统管理全接口深度测试（预计 2~2.5 小时）

> **开工前置**：先完整阅读 `AGENTS.md` 与 `开发起步包/prompts-067/PROMPT-00_通用测试红线_环境基线与回执规范_必读.md`。严守**纯测试、零改源码、零生产写入、零 PHI、零 Git 写**六大红线！  
> **固定回执落位（必须精确匹配）**：
> - `review/067-test-wp01/RECEIPT.md`
> - `review/067-test-wp01/TEST_MATRIX_RESULTS.md`
> - `review/067-test-wp01/EXEC_LOG.md`

---

## 一、本包测试范围（45 条主应用接口 + 6 个系统/认证页面）

- **全量覆盖路由（45 条，须在 `TEST_MATRIX_RESULTS.md` 逐条列出实测记录）**：
  1. `app/routers/users.py`（`/api/users`，10 条）：登录、登出、`/me`、修改密码、用户列表/创建/更新/删除、批量更新、个人权限/数据范围；
  2. `app/routers/roles.py`（`/api/roles`，13 条）：角色列表/详情/创建/更新/删除、菜单授权、科室范围、`access-bundle` 一体化读写；
  3. `app/routers/permissions.py`（`/api/permissions`，5 条）：权限目录与校验接口；
  4. `app/routers/departments.py`（`/api/departments`，6 条）：数组版科室列表、`/paged` 分页搜索、科室 CRUD/同步；
  5. `app/routers/menu.py`（`/api`，2 条）：当前用户菜单树与菜单元数据；
  6. `app/routers/demo.py`（9 条）：Demo 信息、重置、种子/状态接口（同时测试**非 DEMO 模式下是否安全关闭/404/403**！）；
  7. `app/main.py` 页面入口（`/`、`/ui-next`、`/index.html` 等重定向与 CSP/安全响应头校验）。
- **覆盖前端页面（6 页 + 外壳导航）**：`LoginPage.vue`、`AccessPage.vue`（1,278 行重点深测）、`ForbiddenPage.vue`、`MenuErrorPage.vue`、`NotFoundPage.vue`、`ServerErrorPage.vue`、`AppShell.vue`、`AppSidebar.vue`。

---

## 二、分阶段防呆执行步骤（W0 → W5，严格按序执行）

### W0 · 环境与基线冻结（15 分钟）
1. 创建目录 `review/067-test-wp01/tmp_scripts/`，初始化 `EXEC_LOG.md`。
2. 跑 `PROMPT-00` §二的 10 文件 SHA-256 命令与 `git status --short`，原样粘贴进 `EXEC_LOG.md`。
3. 用 Python 脚本提取 `users.py`、`roles.py`、`permissions.py`、`departments.py`、`menu.py`、`demo.py` 的全部 45 条 `METHOD + 路径 + 函数名`，生成空白核对表写入 `TEST_MATRIX_RESULTS.md`（确保后续 45/45 逐条实测，无一遗漏）。
4. 运行相关既有自动化单测建立基线（记录命令、通过数、耗时、退出码）：
   ```powershell
   .venv\Scripts\python.exe -m pytest tests/test_rbac.py tests/test_auth_security.py tests/test_security_middleware.py tests/test_data_scope.py -q
   ```
   （若某测试文件名与实际略有差异，先用 `Get-ChildItem tests -Filter "*auth*","*rbac*","*role*","*user*","*perm*","*dept*","*scope*","*security*"` 列出真实文件名并全量跑一遍！）

### W1 · 本地隔离 Demo 起服 + 5 角色身份夹具构建（20 分钟）
1. 清理旧端口 → `demo_env.py create` → 启动 `18080` 隔离 Demo，探活 `GET http://127.0.0.1:18080/api/health` 返回 200。
2. 在 Demo 隔离库中通过管理员 `demo_admin`（`Demo-12Dept!2026`）API 准备 5 类测试身份（仅限本地 Demo，不碰生产）：
   - **身份 A（admin）**：`demo_admin`；
   - **身份 B（本科室临床医生）**：role=`clinician`，绑定单个科室（如 `听觉植入科`），`scope=home`；
   - **身份 C（指定多科室管理员）**：role=`dept_manager`，配置 `scope=selected` 绑定 2 个指定科室；
   - **身份 D（全院/本科室只读查看员）**：role=`timeliness_reader`（核查其只读边界）；
   - **身份 E（无科室归属普通用户）**：`dept_id=None` 且无个人/角色覆盖，验证 `data_scope.py` **绝不放大成全院**（必须返回安全空集！）；
   - **身份 F（匿名未登录）**：无 Token 无 Cookie。

### W2 · 全量 45 接口正/负/边界/安全矩阵实测（40 分钟）
编写独立脚本 `review/067-test-wp01/tmp_scripts/wp01_api_matrix.py` 对 `http://127.0.0.1:18080` 逐条实测全部 45 条接口，每条至少测 **正向 200 + 匿名 401/403 + 低权限越权 403 + 非法参数 400/422**：
1. **Cookie-CSRF 专项**：
   - 登录获取 Cookie，不带 `Authorization` 且不带 `X-Requested-With` 发 POST/PUT/DELETE（如更新角色/用户/部门），必须返回 **403** 且带 `Missing CSRF header`；
   - 带 `X-Requested-With: XMLHttpRequest` 后正常放行；
   - 核验 `/api/users/login` 在携带过期 Cookie 且无 `X-Requested-With` 时被豁免允许重新登录。
2. **数据范围 `data_scope.py` 边界深测（含 Codex 预警点）**：
   - 测身份 E（无科室归属）查询科室/患者/菜单，验证绝不返回全院数据；
   - **专项复现检查**：测个人 `timeliness_access_json` 损坏（非法 JSON 字符串）叠加角色默认 `scope=all` 时，`resolve_user_data_scope` 是否按未配置回落到更宽的角色范围（参考 `app/services/data_scope.py:48-55`），如实记录行为与风险定级！
3. **撤权实时性与会话失效测试**：
   - 身份 C 持有有效 JWT 后，管理员立刻修改其角色/撤权/禁用账号 → 用旧 Token 立即重调接口，核验是否立即拦截 401/403（而非依赖缓存继续放行！）。
4. **登录暴力限流与错误响应规范**：
   - 连续输错密码，验证限流是否触发、错误信息是否泄露用户名是否存在、响应格式是否为标准 `code/message`；
   - 核验所有非 200 响应是否符合规范（记录 `HTTPException` `code/message` vs FastAPI 默认 422 `detail` 数组的不一致现象）。
5. **非 DEMO 模式下 `demo.py` 9 条接口隔离检查**：
   - 用 FastAPI `TestClient`（不设 `DEMO_MODE`）调用全部 `/api/demo/*` 接口，确认 100% 返回 403/404（绝不可在生产环境暴露重置/造数接口！）。

### W3 · `AccessPage.vue` 与认证页面真实浏览器 Playwright 深度测试 + 黄金三原则审计（40 分钟）
编写 Playwright 脚本 `review/067-test-wp01/tmp_scripts/wp01_browser_golden3.mjs`（或在 `frontend` 目录调用已有 playwright 运行，不修改仓库原 spec！），在 `1366×768` 与 `1920×1080` 下实测：
1. **登录与错误页**：
   - 登录页密码显隐、回车提交、错误密码提示、登录后自动跳转；
   - 直接访问无权菜单路由 → 正确落入 `ForbiddenPage.vue`；访问不存在 hash 路径 → `NotFoundPage.vue`；确认零 `console.error` / `pageerror`。
2. **`AccessPage.vue` 三 Tab 全功能实测（用户管理 / 角色授权 / 科室目录）**：
   - 用户管理搜索、筛选、翻页、单条编辑、**批量勾选修改科室/角色**；
   - **专项复现 1（批量部分失败）**：通过 Playwright `page.route` 拦截批量请求，让第 1 批返回 200、第 2 批返回 500，观察页面展示什么、点击重试是否重发全量而非仅失败项（对照 `AccessPage.vue:704`）；
   - **专项复现 2（角色快速切换错序回包）**：拦截 `GET /api/roles/{id}/access-bundle`，让角色 A 延迟 1500ms 返回、角色 B 立即返回；快速先点角色 A 再点角色 B，等待 2 秒后检查页面当前表单是否被角色 A 的迟到回包覆盖（对照 `AccessPage.vue:985`！若复现则截屏并定 P1！）；
   - **科室目录分页搜索**：确认无平铺 600+ 复选框，使用分页/远程筛选。
3. **黄金三原则专项检查（逐项实测并截屏留证）**：
   - **原则① 用户控制与自由**：在 `AccessPage.vue` 角色权限页修改多个勾选但**不点保存**，直接点击左侧栏切到其他菜单——记录是否弹出「未保存修改」确认框（实证 `onBeforeRouteLeave` 缺失情况）；测试面包屑点击能否返回上级；测试 `AppShell.vue` 折叠侧栏与窄屏抽屉菜单。
   - **原则② 减轻记忆负担**：检查所有输入框是否有持久可见中文标签（而非仅靠 placeholder）、有效范围列 `effective_scope` 是否清晰展示“来自个人覆盖还是角色默认”。
   - **原则③ 保持界面一致性**：核查按钮危险色（删除须弹确认）、空态/加载态/错误重试态是否统一、是否泄露英文角色名/枚举键（如 `timeliness_reader`/`legacy_role_dept`）。

### W4 · 后端并发与幂等压力测试（15 分钟）
用 Python 多线程脚本对 Demo `18080` 执行轻量并发测试（不破坏数据）：
1. 10 并发同时读 `/api/menu` + `/api/users/me` + `/api/departments/paged`，统计 P50/P95 响应时间与错误率（要求 0 个 500）；
2. 2 并发同时修改同一角色 `access-bundle`，验证事务完整性（无 SQLite lock crash / 500）并记录最终落库一致性。

### W5 · 清理、自检与三件套回执收尾（20 分钟）
1. 停止 Demo 服务并执行 `clean_demo_ports_20260906.py`，确认 `18080` 无监听、`data/demo` 已清。
2. 复查 10 个受保护文件 SHA-256（10/10 一致）与 `git status --short`（零业务源码改动）。
3. 补齐并自检 `review/067-test-wp01/{RECEIPT.md, TEST_MATRIX_RESULTS.md, EXEC_LOG.md}`，运行 `PROMPT-00` §五 PHI/密钥扫描确认 `0` 泄露。
