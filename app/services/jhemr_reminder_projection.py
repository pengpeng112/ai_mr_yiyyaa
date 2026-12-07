# -*- coding: utf-8 -*-
"""068 WP03：无厂商 JHEMR「病历完成」提醒投影通道（177 独立投影表方案，用户决策 D2）。

两大模块（PROMPT-WP03 S2）：
- 模块 A `build_reminder_projection_rows`：纯只读投影快照构建器——复用 ai-reminders
  同一套策略筛选 / 4 CLOB defer / 当前结果过滤 / 高危复跑闭环排除口径，按
  (patient_id, visit_number) 聚合为单行精简字典；零外部连接，SQLite 内存库即可跑通。
- 模块 B `sync_reminder_projection_to_jhemr`：三重门禁受控写回器——标识符白名单 +
  总开关门禁 + 写账号分离门禁 + 科室白名单门禁；默认 `dry_run=True` 零连接演练；
  非 dry_run 仅允许对硬编码白名单表 `jhemr.ai_mrzk_reminder_projection` 执行参数化
  UPSERT / CLOSED 更新（绝不 DELETE、绝不触碰嘉和业务表）。

共享口径 `exclude_closed_by_feedback`：ai-reminders 接口与投影快照共用的闭环排除
判定（高危复核未通过严禁排除，防「点整改即消失」绕过）。
"""
import hashlib
import logging
import re
from datetime import datetime
from typing import Any, Optional

from sqlalchemy.orm import Session, defer as orm_defer

from app.models import PushLog, QCFeedback
from app.schemas import JhemrProjectionConfig
from app.services.current_result_filter import apply_current_result_filter

logger = logging.getLogger(__name__)

# 投影表硬编码白名单（唯一允许写入的目标表；绝不动态拼装写嘉和业务表）
ALLOWED_PROJECTION_SCHEMA = "jhemr"
ALLOWED_PROJECTION_TABLE = "ai_mrzk_reminder_projection"

# 安全标识符白名单（防 SQL 注入式表名/schema）
_IDENTIFIER_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*$")

# 摘要清洗：剥离单引号/双引号/控制符/连续空白（防 FILEVERIFY 显示错乱与 SQL 注入面）
_SUMMARY_SANITIZE_RE = re.compile(r"[\"'\x00-\x1f]+")
_SUMMARY_WHITESPACE_RE = re.compile(r"\s+")

# 处于复核等待态的反馈（投影 recheck_pending_count 口径，PROMPT-WP03 S2 模块 A）
_RECHECK_PENDING_STATUSES = ("recheck_queued", "recheck_running", "edit_detected")

# 已终态闭环（投影/提醒均不再出现的口径）
_TERMINAL_RECHECK_STATUSES = ("recheck_passed", "manual_waived")

# 候选行扫描上限（防全表；正常未闭环高危量级远小于此）
_CANDIDATE_CAP = 1000

# MED_PUSH_LOG 4 个大 CLOB 列（列表/扫描查询严禁整行加载，PROMPT-00 §2.1 红线）
_PUSH_LOG_CLOB_DEFERS = (
    orm_defer(PushLog.ai_result),
    orm_defer(PushLog.request_json),
    orm_defer(PushLog.response_json),
    orm_defer(PushLog.mr_text),
)


def get_jhemr_projection_config(config: Optional[dict] = None) -> JhemrProjectionConfig:
    """加载 177 投影同步配置；配置段缺失/损坏时安全回退默认全关（零破坏性）。"""
    try:
        if config is None:
            from app.config import load_config  # 延迟导入避免循环依赖

            raw = (load_config() or {}).get("jhemr_projection")
        else:
            raw = (config or {}).get("jhemr_projection")
        if not raw:
            return JhemrProjectionConfig()
        return JhemrProjectionConfig(**raw)
    except Exception:
        logger.exception("jhemr_projection 配置解析失败，回退默认关闭")
        return JhemrProjectionConfig()


def _mask_patient_id(patient_id: str) -> str:
    """患者标识脱敏（sha256 前 8 位），用于 dry_run 预览与日志，严禁裸 ID 落盘。"""
    return hashlib.sha256(str(patient_id or "").encode("utf-8", errors="replace")).hexdigest()[:8]


def sanitize_summary_text(text: str, max_chars: int) -> str:
    """摘要清洗：剥离引号/控制符、折叠空白并按 max_chars 截断（防显示错乱）。"""
    cleaned = _SUMMARY_SANITIZE_RE.sub(" ", str(text or ""))
    cleaned = _SUMMARY_WHITESPACE_RE.sub(" ", cleaned).strip()
    if len(cleaned) > max_chars:
        cleaned = cleaned[: max_chars - 1].rstrip() + "…"
    return cleaned


# ══ 高危复跑闭环排除共用口径（ai-reminders 与投影快照同一事实源） ══

def load_feedback_closure_rows(db: Session, log_ids: list[int]) -> dict[int, list[Any]]:
    """批量查询推送行关联反馈的轻量闭环列（status/recheck_required/recheck_status/severity）。"""
    if not log_ids:
        return {}
    rows = (
        db.query(
            QCFeedback.push_log_id,
            QCFeedback.status,
            QCFeedback.recheck_required,
            QCFeedback.recheck_status,
            QCFeedback.severity,
        )
        .filter(QCFeedback.push_log_id.in_(list(log_ids)))
        .order_by(QCFeedback.id.asc())
        .all()
    )
    by_log: dict[int, list[Any]] = {}
    for row in rows:
        if row.push_log_id:
            by_log.setdefault(int(row.push_log_id), []).append(row)
    return by_log


def is_log_closed_by_feedback(feedbacks, *, log_severity: str, recheck_enabled: bool) -> bool:
    """闭环排除判定（PROMPT-WP03 S1）：

    - 任一反馈 closed / manual_waived → 排除（人工终态恒闭环）；
    - 开关关闭或非高危 → 既有口径：任一反馈 rectified 即排除；
    - 开关开启且高危 → 仅任一反馈 rectified 且 recheck_status==recheck_passed 才排除；
      复核未通过（recheck_queued/recheck_running/recheck_still_high/awaiting_edit/
      edit_detected/recheck_failed/空）严禁排除，继续提醒。
    """
    rows = list(feedbacks or [])
    if not rows:
        return False
    for row in rows:
        if str(row.status or "") == "closed" or str(row.recheck_status or "") == "manual_waived":
            return True
    if not recheck_enabled or str(log_severity or "").strip().lower() != "high":
        return any(str(row.status or "") == "rectified" for row in rows)
    return any(
        str(row.status or "") == "rectified"
        and str(row.recheck_status or "") == "recheck_passed"
        for row in rows
    )


def exclude_closed_by_feedback(db: Session, logs: list, *, recheck_enabled: bool) -> list:
    """按闭环口径过滤推送行列表（保持原顺序）。"""
    closure_map = load_feedback_closure_rows(db, [log.id for log in logs])
    kept = [
        log for log in logs
        if not is_log_closed_by_feedback(
            closure_map.get(int(log.id)),
            log_severity=str(log.severity or ""),
            recheck_enabled=recheck_enabled,
        )
    ]
    return kept


# ══ 模块 A：纯只读投影快照构建器 ══

def _collect_active_policies(config: Optional[dict]):
    """收集启用提醒策略的审计类型（fileverify_write / both / pull_api 任一通道）。"""
    from app.services.audit_type_registry import AuditTypeRegistry

    root = config if config is not None else _load_root_config()
    registry = AuditTypeRegistry(config=root)
    policies = []
    for item in registry.list_enabled():
        policy = item.jhemr_reminder_policy
        if policy is None or not bool(policy.enabled):
            continue
        if str(policy.delivery_mode) not in ("fileverify_write", "both", "pull_api"):
            continue
        policies.append((item, policy))
    return policies


def _load_root_config() -> dict:
    from app.config import load_config
    return load_config() or {}


def build_reminder_projection_rows(
    db: Session,
    *,
    config: Optional[dict] = None,
    limit: int = 200,
    now: Optional[datetime] = None,
) -> list[dict]:
    """按 (patient_id, visit_number) 聚合未闭环提醒为投影行（纯只读，零外部连接）。

    - 复用 ai-reminders 同一套筛选：启用策略 + 4 CLOB defer + 当前结果过滤 +
      高危复跑闭环排除（S1 口径）；
    - summary_text 仅拼 `[审计类型中文名] 维度`（严禁携带患者姓名/住院号等 PHI 字段），
      引号/控制符清洗并截断至 max_summary_chars；
    - visit_id 校验为正整数，异常空值跳过。
    """
    cfg = get_jhemr_projection_config(config)
    now = now or datetime.now()
    policies = _collect_active_policies(config)
    if not policies:
        return []

    enabled_codes = sorted({item.code for item, _ in policies})
    all_severities = sorted({
        severity
        for _, policy in policies
        for severity in (policy.severities or ["high"])
    })
    block_codes = {item.code for item, policy in policies if bool(policy.block_submit)}
    type_name_map = {item.code: (item.name or item.code) for item, _ in policies}

    recheck_cfg = get_high_risk_recheck_cfg(config)
    candidates = (
        apply_current_result_filter(
            db.query(PushLog)
            .options(*_PUSH_LOG_CLOB_DEFERS)
            .filter(
                PushLog.status == "success",
                PushLog.audit_type_code.in_(enabled_codes),
                PushLog.severity.in_(all_severities),
            )
        )
        .order_by(PushLog.push_time.desc())
        .limit(_CANDIDATE_CAP)
        .all()
    )
    if not candidates:
        return []

    logs = exclude_closed_by_feedback(
        db, candidates, recheck_enabled=bool(recheck_cfg.enabled)
    )
    if not logs:
        return []

    closure_map = load_feedback_closure_rows(db, [log.id for log in logs])

    # 批量取维度（仅维度名，不取 issue_summary，杜绝 PHI 进摘要）
    from app.models import AuditDimensionResult

    dims_by_log: dict[int, list[str]] = {}
    for dim in (
        db.query(AuditDimensionResult.push_log_id, AuditDimensionResult.dimension)
        .filter(AuditDimensionResult.push_log_id.in_([log.id for log in logs]))
        .all()
    ):
        dims_by_log.setdefault(int(dim.push_log_id), []).append(str(dim.dimension or ""))

    rows_by_case: dict[tuple[str, str], list] = {}
    for log in logs:
        key = (str(log.patient_id or ""), str(log.visit_number or ""))
        rows_by_case.setdefault(key, []).append(log)

    aggregated: list[dict] = []
    for (patient_id, visit_number), case_logs in rows_by_case.items():
        visit_id = _safe_visit_id(visit_number)
        if visit_id is None:
            continue  # visit 非法/空：跳过该病例（严禁写脏行）
        high_count = sum(1 for lg in case_logs if str(lg.severity or "").lower() == "high")
        block_count = sum(1 for lg in case_logs if str(lg.audit_type_code or "") in block_codes)
        recheck_pending_count = 0
        for lg in case_logs:
            for fb in closure_map.get(int(lg.id), []):
                if str(fb.recheck_status or "") in _RECHECK_PENDING_STATUSES:
                    recheck_pending_count += 1
                    break
        summary_parts: list[str] = []
        for lg in sorted(case_logs, key=lambda x: int(x.id or 0)):
            type_name = type_name_map.get(str(lg.audit_type_code or ""), str(lg.audit_type_code or ""))
            dims = [d for d in dims_by_log.get(int(lg.id), []) if d]
            if dims:
                summary_parts.append(f"[{type_name}] " + "、".join(dict.fromkeys(dims)))
            else:
                summary_parts.append(f"[{type_name}] 存在未闭环质控问题")
        status = "PENDING_RECHECK" if recheck_pending_count > 0 else "OPEN"
        dept_code = str(case_logs[0].discharge_dept or case_logs[0].dept or "")
        dept_name = str(case_logs[0].dept or "")
        aggregated.append({
            "patient_id": patient_id,
            "visit_id": visit_id,
            "dept_code": dept_code,
            "dept_name": dept_name,
            "high_count": high_count,
            "block_count": block_count,
            "recheck_pending_count": recheck_pending_count,
            "summary_text": sanitize_summary_text("；".join(summary_parts), cfg.max_summary_chars),
            "status": status,
            "source_max_push_log_id": max(int(lg.id or 0) for lg in case_logs),
            "updated_at": now,
        })
        if len(aggregated) >= max(int(limit or cfg.batch_limit), 1):
            break
    aggregated.sort(key=lambda r: (-int(r["high_count"]), int(r["source_max_push_log_id"])))
    return aggregated


def get_high_risk_recheck_cfg(config: Optional[dict]):
    """复用 WP01 配置加载（闭环排除口径需要 enabled 判定）。"""
    from app.services.high_risk_recheck_policy import get_high_risk_recheck_config
    return get_high_risk_recheck_config(config)


def _safe_visit_id(visit_number: str) -> Optional[int]:
    """visit_id 合法性校验：正整数（含数字字符串）返回 int，其余返回 None。"""
    text = str(visit_number or "").strip()
    if not text or not text.isdigit():
        return None
    value = int(text)
    return value if value > 0 else None


def _collect_closed_case_keys(db: Session, *, config: Optional[dict] = None) -> list[tuple[str, int]]:
    """收集已终态闭环病例 (patient_id, visit_id)（供写回器把投影行落为 CLOSED，绝不 DELETE）。"""
    recheck_cfg = get_high_risk_recheck_cfg(config)
    feedbacks = (
        db.query(QCFeedback.push_log_id)
        .filter(
            QCFeedback.status == "closed",
        )
        .order_by(QCFeedback.id.desc())
        .limit(_CANDIDATE_CAP)
        .all()
    )
    log_ids = [int(row.push_log_id) for row in feedbacks if row.push_log_id]
    keys: list[tuple[str, int]] = []
    if not log_ids:
        return keys
    logs = (
        db.query(PushLog)
        .options(*_PUSH_LOG_CLOB_DEFERS)
        .filter(PushLog.id.in_(log_ids))
        .all()
    )
    seen: set[tuple[str, int]] = set()
    for log in logs:
        visit_id = _safe_visit_id(log.visit_number)
        if visit_id is None:
            continue
        key = (str(log.patient_id or ""), visit_id)
        if key not in seen:
            seen.add(key)
            keys.append(key)
    _ = recheck_cfg  # closed 为人工终态，与复核开关无关；保留口径注释
    return keys


# ══ 模块 B：三重门禁受控写回器 ══

_UPSERT_SQL_TEMPLATE = (
    "INSERT INTO {schema}.{table} "
    "(patient_id, visit_id, dept_code, dept_name, high_count, block_count, "
    "recheck_pending_count, summary_text, status, source_max_push_log_id, updated_at) "
    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
    "ON CONFLICT (patient_id, visit_id) DO UPDATE SET "
    "dept_code = EXCLUDED.dept_code, dept_name = EXCLUDED.dept_name, "
    "high_count = EXCLUDED.high_count, block_count = EXCLUDED.block_count, "
    "recheck_pending_count = EXCLUDED.recheck_pending_count, "
    "summary_text = EXCLUDED.summary_text, status = EXCLUDED.status, "
    "source_max_push_log_id = EXCLUDED.source_max_push_log_id, "
    "updated_at = EXCLUDED.updated_at"
)

_CLOSE_SQL_TEMPLATE = (
    "UPDATE {schema}.{table} SET status = 'CLOSED', high_count = 0, block_count = 0, "
    "recheck_pending_count = 0, updated_at = %s WHERE patient_id = %s AND visit_id = %s"
)


def _validate_target_identifiers(proj_cfg: JhemrProjectionConfig) -> tuple[str, str]:
    """标识白名单硬校验：非法字符/越权表名直接抛 ValueError（含 dry_run）。"""
    schema = str(proj_cfg.target_schema or "").strip()
    table = str(proj_cfg.target_table or "").strip()
    if not _IDENTIFIER_RE.match(schema):
        raise ValueError(f"illegal target_schema identifier: {schema!r}")
    if not _IDENTIFIER_RE.match(table):
        raise ValueError(f"illegal target_table identifier: {table!r}")
    if schema != ALLOWED_PROJECTION_SCHEMA or table != ALLOWED_PROJECTION_TABLE:
        raise ValueError(
            f"target {schema}.{table} is not the whitelisted projection table "
            f"({ALLOWED_PROJECTION_SCHEMA}.{ALLOWED_PROJECTION_TABLE}); "
            "writing any JHEMR business table is forbidden"
        )
    return schema, table


def _format_upsert_sql(schema: str, table: str) -> str:
    return _UPSERT_SQL_TEMPLATE.format(schema=schema, table=table)


def _format_close_sql(schema: str, table: str) -> str:
    return _CLOSE_SQL_TEMPLATE.format(schema=schema, table=table)


def sync_reminder_projection_to_jhemr(
    db: Session,
    *,
    config: Optional[dict] = None,
    dry_run: bool = True,
    connect_fn=None,
    now: Optional[datetime] = None,
) -> dict:
    """三重门禁受控写回器：默认 dry_run 零连接演练；非 dry_run 走门禁 1→2→3。

    门禁 1：`jhemr_projection.enabled` 必须为 True（非 dry_run）；
    门禁 2：`timeliness.jhemr_write.enabled` 必须为 True（写账号分离，严禁复用只读 aizk_user）；
    门禁 3：`pilot_dept_codes` 非空（防意外全院写爆），行级仅同步白名单科室。
    返回统一结构：status = dry_run / ok / blocked / error（含脱敏统计，零裸患者 ID）。
    """
    now = now or datetime.now()
    proj_cfg = get_jhemr_projection_config(config)

    # 标识白名单（任何模式先校验，配置错误早暴露）
    try:
        schema, table = _validate_target_identifiers(proj_cfg)
    except ValueError as exc:
        logger.error("投影同步标识校验失败：%s", exc)
        return {"status": "error", "reason": "illegal_target_identifier", "detail": str(exc)}

    # 构建快照（纯只读）
    rows = build_reminder_projection_rows(db, config=config, limit=proj_cfg.batch_limit, now=now)
    closed_keys = _collect_closed_case_keys(db, config=config)

    # 门禁 3 的行级过滤：白名单非空时仅保留白名单科室（dry_run 同样生效，保证预览=实跑）
    pilot_codes = [str(c or "").strip() for c in (proj_cfg.pilot_dept_codes or []) if str(c or "").strip()]

    def _dept_of(row: dict) -> str:
        return str(row.get("dept_code") or "").strip()

    if pilot_codes:
        rows = [row for row in rows if _dept_of(row) in set(pilot_codes)]

    stats = {
        "row_count": len(rows),
        "closed_case_count": len(closed_keys),
        "dept_distribution": {},
        "high_count_total": sum(int(r["high_count"] or 0) for r in rows),
        "block_count_total": sum(int(r["block_count"] or 0) for r in rows),
        "recheck_pending_total": sum(int(r["recheck_pending_count"] or 0) for r in rows),
    }
    for row in rows:
        dept = _dept_of(row) or "(empty)"
        stats["dept_distribution"][dept] = stats["dept_distribution"].get(dept, 0) + 1

    sample = [
        {
            "patient_sha8": _mask_patient_id(row["patient_id"]),
            "visit_id": row["visit_id"],
            "dept_code": row["dept_code"],
            "high_count": row["high_count"],
            "block_count": row["block_count"],
            "status": row["status"],
            "summary_text": row["summary_text"],
        }
        for row in rows[:5]
    ]

    if dry_run:
        return {
            "status": "dry_run",
            "target": f"{schema}.{table}",
            **stats,
            "sample": sample,
            "upsert_sql": _format_upsert_sql(schema, table),
            "close_sql": _format_close_sql(schema, table),
            "generated_at": now.isoformat(),
        }

    # ── 门禁 1：总开关 ──
    if not bool(proj_cfg.enabled):
        return {"status": "blocked", "reason": "jhemr_projection_disabled"}

    # ── 门禁 2：写账号分离（严禁复用只读 aizk_user）──
    root = config if config is not None else _load_root_config()
    timeliness_cfg = (root or {}).get("timeliness") or {}
    write_cfg = (timeliness_cfg or {}).get("jhemr_write") or {}
    if not (isinstance(write_cfg, dict) and write_cfg.get("enabled") is True):
        return {"status": "blocked", "reason": "jhemr_write_disabled"}

    # ── 门禁 3：科室白名单（防意外全院写爆）──
    if not pilot_codes:
        return {"status": "blocked", "reason": "pilot_dept_codes_empty"}

    # ── 受控执行：硬编码参数化 UPSERT + CLOSED 更新（绝不 DELETE）──
    upsert_sql = _format_upsert_sql(schema, table)
    close_sql = _format_close_sql(schema, table)
    try:
        conn = _open_write_connection(write_cfg, connect_fn)
    except Exception as exc:
        logger.error("投影同步写连接建立失败：%s", exc)
        return {"status": "error", "reason": "connect_failed", "detail": str(exc)[:200]}

    synced = 0
    closed = 0
    try:
        cursor = conn.cursor()
        for row in rows:
            cursor.execute(upsert_sql, (
                str(row["patient_id"] or ""),
                int(row["visit_id"]),
                str(row["dept_code"] or ""),
                str(row["dept_name"] or "")[:120],
                int(row["high_count"] or 0),
                int(row["block_count"] or 0),
                int(row["recheck_pending_count"] or 0),
                str(row["summary_text"] or "")[:300],
                str(row["status"] or "OPEN")[:24],
                int(row["source_max_push_log_id"] or 0),
                now,
            ))
            synced += 1
        for patient_id, visit_id in closed_keys:
            cursor.execute(close_sql, (now, str(patient_id or ""), int(visit_id)))
            closed += 1
        conn.commit()
        logger.info(
            "投影同步完成 target=%s.%s synced=%s closed=%s（写账号分离 + 科室白名单 %s）",
            schema, table, synced, closed, pilot_codes,
        )
        return {
            "status": "ok",
            "target": f"{schema}.{table}",
            "synced": synced,
            "closed": closed,
            **{k: v for k, v in stats.items() if k in ("dept_distribution",)},
        }
    except Exception as exc:
        try:
            conn.rollback()
        except Exception:
            logger.exception("投影同步回滚失败")
        logger.error("投影同步执行失败：%s", exc, exc_info=True)
        return {"status": "error", "reason": "execute_failed", "detail": str(exc)[:200]}
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _open_write_connection(write_cfg: dict, connect_fn=None):
    """写连接：测试注入 connect_fn；生产经 jhemr_writer 同源写账号解析（专用写账号）。"""
    if connect_fn is not None:
        return connect_fn()
    from app.timeliness.jhemr_writer import resolve_jhemr_write

    resolved = resolve_jhemr_write({"timeliness": {"jhemr_write": write_cfg}})
    host = str(resolved.get("host") or "")
    port = int(resolved.get("port") or 5432)
    user = str(resolved.get("user") or "")
    password = str(resolved.get("password") or "")
    database = str(resolved.get("database") or "jhemr")
    import psycopg2  # 生产环境依赖已存在（jhemr_writer 同栈）

    return psycopg2.connect(host=host, port=port, user=user, password=password, dbname=database)
