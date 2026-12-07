# AGENTS.md — Med-Audit（AI 病历质控系统）工作宪章

> 本文件为全仓最高优先级 AI 约束；文档与可执行代码冲突时，以当前代码、配置模板及测试为准。项目概览见 [README_CN.md](README_CN.md)，系统全景与 JHEMR/HIS 接口地图见 [063 总交接](docs/ACTIVE/063_PROJECT_HANDOVER_AND_JHEMR_INTEGRATION_MAP_20261119.md)，文档总索引见 [docs/INDEX.md](docs/INDEX.md)（勿从 `docs/archive/` 检索）。

## 1. 核心原则
- **简体中文交付**：回复、文档、代码注释、日志与 Swagger 摘要使用简体中文；代码、命令、路径、专有名词、原始报错与 HTTP `HTTPException.detail` 保持英文原样。
- **事实驱动，最小充分**：判断必须基于代码、配置、日志或命令结果；只处理当前任务，不扩范围、不重构无关模块、不造冗余封装。
- **精准沟通**：结论先行，只列可核验的依据、改动、验证与真实风险；涉及生产审批、数据整改或跨 AI 交接时，完整列出变更范围、验证命令/退出码、回滚点与 Git 状态。

## 2. 高风险批准边界与安全红线（不可妥协）
常规、低风险任务按「分析 → 执行 → 验证」直接闭环；复杂或高风险任务先给 ≤3 步简明计划。仅当缺失信息会实质改变目标、数据安全、验收标准或授权边界时提问。

以下操作**必须先获当次明确批准**（历史计划或旧 PROMPT 永不构成常设授权）：
1. **生产环境与真实数据库写入**：`10.10.8.84`（容器/代码/配置/重启）、`10.10.8.177`（JHEMR Vastbase）、`10.10.8.216`（Oracle）、`10.10.10.93`（CDMS）默认**严格只读**；任何 `INSERT/UPDATE/DELETE/DDL/GRANT` 或状态变更须先出完整 SQL、影响面与回滚方案；只读探查严禁启动 `app.main` 或调用 `init_db()`。
2. **临床裁决与真实外发**：历史高危降级/改级、真实患者 Dify 批量计费推送、企微/Relay/JHEMR 真实外发。
3. **Git 写操作**：`git commit`、`tag`、`push`、`PR`、`reset`、`clean`、`checkout --`（只读 `status/diff/log/show` 无需批准）。
4. **破坏性或扩范围操作**：删除核心文件、破坏性库/配置变更、引入新第三方依赖、显著扩大任务范围。

**密钥与患者隐私（PHI）红线**：
- 严禁读取、打印或传播明文口令、`SECRET_KEY`、API Key；严禁擅自改写/轮换已加密 Fernet 密文（`*_enc`）或生产 `.env` 的 `SECRET_KEY`。
- 患者姓名、住院号、病历原文、含 PHI 的 Excel/截图严禁进 Git、严禁贴入文档/日志、严禁发给公网模型。

## 3. 多 AI 协作与现场保护
- **改前保护现场**：先执行 `git status --short` 并查 [02_协作任务板.md](开发起步包/02_协作任务板.md)，严禁覆盖、回滚或清理他人未提交改动。
- **改后留痕（服从当次任务范围）**：常规交付修改仓库文件或生产状态后，在 [01_统一修改记录.md](开发起步包/01_统一修改记录.md) 末尾追加一行（append-only，禁改历史行）并更新 `02_协作任务板.md`；**若当次任务明确限定仅改代码/不改文档，则以当次任务范围为准，勿擅改 `01`/`02`**。
- **落位与文档索引**：脚本/SQL/文档落位与用户散文件规范化细则见 [开发起步包/00_AI协作规则.md](开发起步包/00_AI协作规则.md)（与本文件语义一致，冲突以本文件为准）；增删移任意 `docs/**/*.md` 须同步更新 `docs/INDEX.md` 并通过 `python scripts/check_documentation_20261002.py`。

## 4. 常用命令与验证门禁
> 固定使用仓库 `.venv`（Python 3.11）；Windows PowerShell 传 `pytest` 参数须写完整文件名（不展开通配符）。

- **快检与静态守卫**：
  - `python -m compileall app tests scripts`
  - `python scripts/check_naming_convention.py`（Dify `mr_text`/`mr_txt` 命名）
  - `python prearchive_service/check_isolation.py`（预检零 `import app.*` 隔离）
  - `python scripts/check_documentation_20261002.py`（文档与归档校验）
- **单测与前端**：
  - `python -m pytest [tests/test_xxx.py] -q`、`python -m pytest prearchive_service/tests -q`
  - `cd frontend` → `npm run typecheck` / `npm run test:unit` / `npm run build`（同步至 `static/ui-next/`）
- **聚合门禁唯一入口**：`python scripts/run_gates_20260906.py --quick | --full --anchor-file docs/reference/gate_anchors.json`
- **三级验证**：
  - **L1（纯文档）**：`check_documentation_20261002.py` + `run_gates_20260906.py --quick` + `git diff --check`。
  - **L2（单功能/修 Bug）**：相关定向 `pytest`/`vitest` + `run_gates_20260906.py --quick`。
  - **L3（大包收口/发布前）**：`run_gates_20260906.py --full --anchor-file docs/reference/gate_anchors.json`（禁跳项或削弱断言）。
- **阻塞熔断**：连续 3 次同类失败无新证据立即停止，报告阻塞、已试动作与最小下一步；交付前自查 `git diff`。

## 5. 不可机检的运行期与领域守则
> 凡可静态或单测强制的规则（Oracle `.is_(True)`/`FETCH FIRST`/`!= ""` 禁令、`V_QYBR` 经 `oracle_patient_view_compat` 路由、路由顺序与前缀、导出审计、H5 CSP、D8 禁锁、Dify 三端零漂移、预检物理隔离、`rawExtras` 往返、CSRF 头、`logs.py` `PushLog` 当前结果口径）已由 `tests/test_architecture_invariants.py`（G1–G9）与现有门禁脚本自动守护，此处仅保留无法仅靠单测覆盖的运行期与业务判断。

- **应用与迁移**：生产/容器**强制单 worker**（防 APScheduler 重复任务）；无 Alembic 手工迁移，新增 ORM 列须同步 `app/database.py` `_migrate_*` 与 `_verify_required_schema()`（Oracle 新增 `Text`/`CLOB` 列置模型末尾）；后台线程自建 `SessionLocal()` 并 `rollback`/`close`。
- **Oracle / Vastbase 运行期特性**：`MED_PUSH_LOG` 含 4 个大 CLOB（>7 GB），列表/聚合须 `defer()` 未用 CLOB 且禁对 `REQUEST_JSON` 做全表 `dbms_lob.instr`；`V_QYBR` 批量查询须用单列 `患者ID IN (≤50)` + 内存匹配（禁百对 `OR` 导致全扫）；`jhemr.pats_in_hospital` 含已出院残留，查真正在院须联 `pat_visit` 加 `discharge_date_time IS NULL`；Vastbase `cursor.description` 列名须 `.lower()`。
- **Dify 契约**：生产 `config.json` 用 `workflow_output_key="hcjg"`（模板为 `"aa"`）；修改工作流只改 `prompts/dify/consistency/**` 与 `app/services/qc_audit_catalog.json` 再经 `scripts/dify/build_consistency_workflow.py` 编译（禁手改 `V6.yml`）；`PushExecutor` 与 `BulkPushExecutor` 共享语义保持同步。
- **时效 / 预检 / UI 边界**：`timeliness` 写闸默认全关且 `CHIEF_FIRST_ROUND` 禁 `LOCK_EMR`（D8）；`prearchive_service/` 与主服务仅经 BFF HTTP 或只读 JSON 交互；UI-Next 面向医务人员全中文化、配持久可见中文标签、长选项用 `filterable` 下拉、禁裸英文枚举与未折叠大块 JSON；手机端新接口优先挂 `/api/mobile/timeliness/*` 复用 `:3000` 代理。
- **生产容器热更防撕裂**：获批局部热更前须比对本地与容器 `/app/app/` MD5（含 `qc_audit_catalog.json`，排除 CRLF/LF），先打回滚 tag + tar 备份，拷贝后清 `__pycache__` 并 `docker commit` 固化。
