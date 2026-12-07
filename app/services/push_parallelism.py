"""Shared parallel worker calculation for push execution paths."""

DEFAULT_DISCHARGE_MAX_WORKERS = 2


def effective_parallel_workers(requested_workers: int, db_type: str) -> tuple[int, str]:
    workers = max(1, int(requested_workers or 1))
    if str(db_type or "").lower() == "sqlite":
        capped = min(workers, 4)
        if capped != workers:
            return capped, "sqlite mode: workers capped to 4 to reduce database lock contention"
    return workers, ""


def effective_scheduler_parallel_workers(
    requested_workers: int,
    db_type: str,
    audit_run_mode: str = "daily_increment",
    discharge_max_workers: int | None = None,
) -> tuple[int, str]:
    """调度器分模式并发限流：出院终末全病历体积大，默认上限 2 防止单卡 GPU 排队超时雪崩。"""
    workers, reason = effective_parallel_workers(requested_workers, db_type)
    if str(audit_run_mode or "").strip() == "discharge_final":
        cap = DEFAULT_DISCHARGE_MAX_WORKERS
        if discharge_max_workers is not None:
            try:
                cap = max(1, int(discharge_max_workers))
            except (TypeError, ValueError):
                cap = DEFAULT_DISCHARGE_MAX_WORKERS
        if workers > cap:
            return cap, f"discharge_final mode: workers capped to {cap} to prevent GPU timeout avalanche"
    return workers, reason
