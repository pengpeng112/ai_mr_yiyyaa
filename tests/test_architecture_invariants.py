"""可执行架构与数据库兼容性静态守护（替代 AGENTS.md 纯散文规则）。

覆盖以下 9 项机械化可检验不变量（G1–G9）：
- G1: Oracle 兼容——禁止在 app/ 与 prearchive_service/ 中使用 SQLAlchemy `.is_(True)` / `.is_(False)`
- G2: Oracle 兼容——禁止在面向 Oracle 的 SQL 字符串中使用 `FETCH FIRST`
- G3: Oracle 兼容——禁止在 `.filter()` / `.where()` 中使用 SQL 层 `col != ""` 空串比较
- G4: V_QYBR/V_CYBR 失效免疫——所有直接执行 V_QYBR/V_CYBR SQL 的模块必须经 `oracle_patient_view_compat`，且禁查不存在的 `"在院科室*"` / `"床号"` 列
- G5: 路由注册契约——`app/routers/*.py` 禁写 `APIRouter(prefix=...)`，且 `app/main.py` 中 `mobile_timeliness` 必须早于 `mobile_qc` 注册
- G6: 导出审计强制——所有 `export` 路由必须调用 `record_export_audit()`（显式白名单仅含 sidecar 自审代理与审计查询接口）
- G7: 企微 H5 严格 CSP——`static/templates/mobile/timeliness_h5.html` 零内联 `<script>` 与零 `on*=` 属性
- G8: 手工迁移与 schema 自检一致——全新 SQLite `init_db()` 后 `_verify_required_schema()` 零缺表/缺列
- G9: PushLog 当前有效结果口径守护（盲测消融暴露的复发缺陷转化）——`app/routers/logs.py` 所有非白名单集合 GET 路由查询 `PushLog` 时必须套用 `apply_current_result_filter()`
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

from sqlalchemy import create_engine

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / "app"
PREARCHIVE_DIR = ROOT / "prearchive_service"

# 仅面向 Vastbase/PostgreSQL 的模块允许使用标准 SQL 语法，不归 Oracle 方言拦截范围
_NON_ORACLE_SQL_FILES = {
    "app/emr_vastbase_client.py",
    "app/postgresql_client.py",
    "app/timeliness/jhemr_reader.py",
    "app/timeliness/jhemr_writer.py",
}

# G6 导出审计静态检查显式豁免：
# - prearchive_admin.export_coverage: 代理至 sidecar `/api/admin/coverage/export`，由 sidecar 内部写 `_audit(action="coverage_export")`
# - audit.list_export_audit_logs: 读取导出审计日志本身，并非导出操作
_EXPORT_AUDIT_ALLOWLIST = {
    ("app/routers/prearchive_admin.py", "export_coverage"),
    ("app/routers/audit.py", "list_export_audit_logs"),
}


# G9 PushLog 当前有效结果口径显式豁免（非业务汇总/非有效结果集合查询）：
# - get_log_filter_options / get_dept_options: 筛选下拉元选项
# - get_skip_reason_stats: 专查 status == "skipped" 跳过原因分布
_LOGS_CURRENT_FILTER_ALLOWLIST = {
    "get_log_filter_options",
    "get_dept_options",
    "get_skip_reason_stats",
}


def _iter_py_files(base: Path):
    for path in sorted(base.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        yield path


def _iter_non_docstring_string_literals(tree: ast.AST):
    """遍历 AST 中所有非 docstring 字符串字面量。"""
    doc_nodes: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            if (
                node.body
                and isinstance(node.body[0], ast.Expr)
                and isinstance(node.body[0].value, ast.Constant)
                and isinstance(node.body[0].value.value, str)
            ):
                doc_nodes.add(id(node.body[0].value))

    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in doc_nodes:
            yield node


def test_g1_forbid_sqlalchemy_is_bool_for_oracle():
    """G1: Oracle 兼容——禁止 `.is_(True)` / `.is_(False)`，统一使用 `== True` / `== False`。"""
    violations: list[str] = []
    for base in (APP_DIR, PREARCHIVE_DIR / "prearchive"):
        if not base.exists():
            continue
        for py in _iter_py_files(base):
            tree = ast.parse(py.read_text(encoding="utf-8"), filename=str(py))
            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "is_"
                    and len(node.args) == 1
                    and isinstance(node.args[0], ast.Constant)
                    and isinstance(node.args[0].value, bool)
                ):
                    rel = py.relative_to(ROOT).as_posix()
                    violations.append(f"{rel}:{node.lineno} 使用了 .is_({node.args[0].value!r})")
    assert not violations, "发现 Oracle 不兼容的 .is_(True/False) 写法：\n" + "\n".join(violations)


def test_g2_forbid_fetch_first_in_oracle_sql():
    """G2: Oracle 11g 兼容——禁止在 Oracle SQL 字面量中使用 FETCH FIRST。"""
    pattern = re.compile(r"\bFETCH\s+FIRST\b", re.IGNORECASE)
    violations: list[str] = []
    for py in _iter_py_files(APP_DIR):
        rel = py.relative_to(ROOT).as_posix()
        if rel in _NON_ORACLE_SQL_FILES:
            continue
        tree = ast.parse(py.read_text(encoding="utf-8"), filename=str(py))
        for lit in _iter_non_docstring_string_literals(tree):
            if pattern.search(lit.value):
                violations.append(f"{rel}:{lit.lineno} 包含 FETCH FIRST")
    assert not violations, "Oracle SQL 禁止使用 FETCH FIRST（请改用 ROWNUM）：\n" + "\n".join(violations)


def test_g3_forbid_sql_not_equal_empty_string():
    """G3: Oracle 视空串为 NULL——禁止在 SQLAlchemy `.filter()` / `.where()` 内写 `col != ''`。"""
    violations: list[str] = []
    for py in _iter_py_files(APP_DIR):
        rel = py.relative_to(ROOT).as_posix()
        tree = ast.parse(py.read_text(encoding="utf-8"), filename=str(py))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in {"filter", "where"}
            ):
                for arg in node.args:
                    for sub in ast.walk(arg):
                        if (
                            isinstance(sub, ast.Compare)
                            and len(sub.ops) == 1
                            and isinstance(sub.ops[0], ast.NotEq)
                            and len(sub.comparators) == 1
                            and isinstance(sub.comparators[0], ast.Constant)
                            and sub.comparators[0].value == ""
                        ):
                            violations.append(f"{rel}:{sub.lineno} -> {ast.unparse(sub)}")
    assert not violations, "Oracle 禁止 SQL 层 `col != ''`（请改在 Python 侧过滤或用 IS NOT NULL）：\n" + "\n".join(violations)


def test_g4_vqybr_execution_routes_through_compat_and_valid_columns():
    """G4: 所有直接执行 V_QYBR/V_CYBR SQL 的模块必须经 oracle_patient_view_compat，且禁查不存在列名。"""
    view_pat = re.compile(r"\b(?:jhemr\.)?v_(?:qy|cy)br\b", re.IGNORECASE)
    bad_col_pat = re.compile(r'"(?:在院科室[^"]*|床号)"')
    violations: list[str] = []

    for py in _iter_py_files(APP_DIR):
        rel = py.relative_to(ROOT).as_posix()
        if rel == "app/services/oracle_patient_view_compat.py":
            continue
        source = py.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(py))
        has_view_sql_literal = False
        for lit in _iter_non_docstring_string_literals(tree):
            if view_pat.search(lit.value) and re.search(r"\bSELECT\b", lit.value, re.IGNORECASE):
                has_view_sql_literal = True
                if bad_col_pat.search(lit.value):
                    violations.append(f"{rel}:{lit.lineno} V_QYBR/V_CYBR SQL 引用了不存在列名（在院科室*/床号）")

        if not has_view_sql_literal:
            continue

        # 检查是否直接在模块内执行 cursor.execute(...) 且未调用 compat 辅助
        calls_cursor_execute = any(
            isinstance(n, ast.Call)
            and isinstance(n.func, ast.Attribute)
            and n.func.attr == "execute"
            for n in ast.walk(tree)
        )
        uses_compat = any(
            token in source
            for token in ("execute_with_view_compat", "rewrite_view_refs", "oracle_patient_view_compat")
        )
        if calls_cursor_execute and not uses_compat:
            violations.append(f"{rel} 直接执行了 V_QYBR/V_CYBR SQL 但未接入 oracle_patient_view_compat")

    assert not violations, "V_QYBR/V_CYBR 兼容降级守卫失败：\n" + "\n".join(violations)


def test_g5_router_prefix_centralized_and_mobile_order():
    """G5: 路由前缀统一在 app/main.py 注册，且 mobile_timeliness 必须早于 mobile_qc 注册。"""
    prefix_violations: list[str] = []
    for py in _iter_py_files(APP_DIR / "routers"):
        rel = py.relative_to(ROOT).as_posix()
        tree = ast.parse(py.read_text(encoding="utf-8"), filename=str(py))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                func_name = node.func.id if isinstance(node.func, ast.Name) else (
                    node.func.attr if isinstance(node.func, ast.Attribute) else ""
                )
                if func_name == "APIRouter" and any(kw.arg == "prefix" for kw in node.keywords):
                    prefix_violations.append(f"{rel}:{node.lineno} APIRouter 禁止自带 prefix")
    assert not prefix_violations, "路由前缀必须在 app/main.py 集中注册：\n" + "\n".join(prefix_violations)

    main_lines = (APP_DIR / "main.py").read_text(encoding="utf-8").splitlines()
    mt_line = next((i for i, ln in enumerate(main_lines, 1) if "include_router(mobile_timeliness.router" in ln), None)
    mq_line = next((i for i, ln in enumerate(main_lines, 1) if "include_router(mobile_qc.router" in ln), None)
    assert mt_line is not None and mq_line is not None, "app/main.py 缺少 mobile_timeliness 或 mobile_qc 注册"
    assert mt_line < mq_line, (
        f"mobile_timeliness (L{mt_line}) 必须在 mobile_qc (L{mq_line}) 之前注册，防止 /{ '{alert_id:int}' } 截获路由"
    )


def test_g6_export_routes_record_export_audit():
    """G6: 所有新增/既有导出路由必须调用 record_export_audit() 写入导出审计表。"""
    violations: list[str] = []
    for py in _iter_py_files(APP_DIR / "routers"):
        rel = py.relative_to(ROOT).as_posix()
        src = py.read_text(encoding="utf-8")
        lines = src.splitlines()
        tree = ast.parse(src, filename=str(py))
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            route_paths: list[str] = []
            for dec in node.decorator_list:
                if (
                    isinstance(dec, ast.Call)
                    and isinstance(dec.func, ast.Attribute)
                    and dec.func.attr in {"get", "post", "put", "delete", "patch"}
                    and dec.args
                    and isinstance(dec.args[0], ast.Constant)
                    and isinstance(dec.args[0].value, str)
                ):
                    route_paths.append(dec.args[0].value)
            if not any("export" in p.lower() for p in route_paths):
                continue
            if (rel, node.name) in _EXPORT_AUDIT_ALLOWLIST:
                continue
            body_text = "\n".join(lines[node.lineno - 1 : node.end_lineno])
            if "record_export_audit" not in body_text:
                violations.append(f"{rel}:{node.lineno} {node.name} ({route_paths[0]}) 未调用 record_export_audit")
    assert not violations, "以下导出路由缺少 record_export_audit 审计调用：\n" + "\n".join(violations)


def test_g7_mobile_timeliness_h5_strict_csp():
    """G7: 企微手机端 H5 (timeliness_h5.html) 必须严格零内联 <script> 与零 on*= 事件属性。"""
    h5 = ROOT / "static/templates/mobile/timeliness_h5.html"
    assert h5.exists(), "缺少 static/templates/mobile/timeliness_h5.html"
    html = h5.read_text(encoding="utf-8")
    inline_scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>", html, re.IGNORECASE)
    on_handlers = re.findall(r"\son[a-z]+\s*=", html, re.IGNORECASE)
    assert not inline_scripts, f"timeliness_h5.html 存在内联 <script>: {inline_scripts}"
    assert not on_handlers, f"timeliness_h5.html 存在内联 on*= 属性: {on_handlers}"


def test_g4_relay_query_patient_dept_code_falls_back_on_ora04063(monkeypatch):
    """G4 运行时回归：relay_alert_service._query_patient_dept_code 遇 ORA-04063 自动降级基表内联视图。"""
    from app.services import oracle_patient_view_compat as compat
    from app.services import relay_alert_service as ras

    compat.reset_broken_state()
    executed_sqls: list[str] = []

    class FakeCursor:
        def execute(self, sql, params=None):
            executed_sqls.append(sql)
            if "JHEMR.V_QYBR" in sql.upper() and "HIS.PAT_VISIT" not in sql.upper():
                raise RuntimeError('ORA-04063: view "JHEMR.V_QYBR" 有错误')

        def fetchone(self):
            return ("1012",)

        def close(self):
            pass

    class FakeConn:
        def cursor(self):
            return FakeCursor()

        def close(self):
            pass

    monkeypatch.setattr(ras, "_is_oracle_data_source", lambda: True)
    monkeypatch.setattr(ras, "_get_oracle_connection_from_config", lambda: FakeConn())
    try:
        dept_code = ras._query_patient_dept_code("P001", "1")
        assert dept_code == "1012"
        assert len(executed_sqls) == 2
        assert "HIS.PAT_VISIT" in executed_sqls[1].upper()
    finally:
        compat.reset_broken_state()


def test_g8_init_db_satisfies_verify_required_schema(tmp_path, monkeypatch):
    """G8: ORM 模型与 app/database.py 迁移及 _verify_required_schema() 保持闭环一致。"""
    import app.database as db_mod
    import app.models  # noqa: F401
    import app.timeliness.models  # noqa: F401

    db_file = tmp_path / "schema_guard.db"
    test_engine = create_engine(f"sqlite:///{db_file.as_posix()}")
    monkeypatch.setattr(db_mod, "engine", test_engine)
    try:
        db_mod.Base.metadata.create_all(bind=test_engine)
        db_mod._verify_required_schema()
    finally:
        test_engine.dispose()


def test_g9_logs_pushlog_collection_routes_apply_current_result_filter():
    """G9: app/routers/logs.py 所有非白名单集合 GET 路由查询 PushLog 时须套用 apply_current_result_filter()。"""
    logs_py = APP_DIR / "routers" / "logs.py"
    src = logs_py.read_text(encoding="utf-8")
    lines = src.splitlines()
    tree = ast.parse(src, filename=str(logs_py))

    funcs: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] = {
        node.name: node
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }

    def _func_body(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
        return "\n".join(lines[fn.lineno - 1 : fn.end_lineno])

    def _local_callees(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
        called: set[str] = set()
        for n in ast.walk(fn):
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in funcs:
                called.add(n.func.id)
        return called

    def _transitive_bodies(start_name: str) -> str:
        visited: set[str] = set()
        stack = [start_name]
        chunks: list[str] = []
        while stack:
            cur = stack.pop()
            if cur in visited or cur not in funcs:
                continue
            visited.add(cur)
            fn = funcs[cur]
            chunks.append(_func_body(fn))
            stack.extend(_local_callees(fn) - visited)
        return "\n".join(chunks)

    violations: list[str] = []
    for name, fn in funcs.items():
        if name in _LOGS_CURRENT_FILTER_ALLOWLIST:
            continue
        get_paths: list[str] = []
        for dec in fn.decorator_list:
            if (
                isinstance(dec, ast.Call)
                and isinstance(dec.func, ast.Attribute)
                and dec.func.attr == "get"
                and dec.args
                and isinstance(dec.args[0], ast.Constant)
                and isinstance(dec.args[0].value, str)
            ):
                get_paths.append(dec.args[0].value)
        if not get_paths or all("{" in p for p in get_paths):
            continue
        combined = _transitive_bodies(name)
        if "PushLog" in combined and "apply_current_result_filter" not in combined:
            violations.append(f"app/routers/logs.py:{fn.lineno} {name} ({get_paths[0]}) 未调用 apply_current_result_filter()")

    assert not violations, (
        "app/routers/logs.py 集合 GET 路由查询 PushLog 必须套用 apply_current_result_filter() "
        "（防统计已被取代或契约失效的历史行）：\n" + "\n".join(violations)
    )
