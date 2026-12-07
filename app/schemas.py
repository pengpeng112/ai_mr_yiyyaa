"""
Pydantic Schemas —— 驱动 Swagger 文档 & 请求/响应校验
"""
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator, constr
from typing import Any, Dict, Optional, List, Literal
from datetime import datetime, timedelta


# ---- 配置相关 ----
# ---- PostgreSQL 配置 ----
class PostgreSQLConfig(BaseModel):
    host: str = Field("localhost", description="PostgreSQL 主机地址")
    port: int = Field(5432, ge=1, le=65535, description="PostgreSQL 端口")
    database: str = Field("ai_hms_db", description="数据库名称")
    username: str = Field("", description="用户名")
    password: str = Field("", description="密码（传入明文，存储加密）")
    query_sql: str = Field("", description="自定义查询SQL，须包含 {dept_filter} 和 %s 参数（日期在最后一个参数）")
    dept_sql: str = Field("", description="科室查询SQL（留空使用默认SQL）")
    field_mapping: Optional["OracleFieldMapping"] = Field(None, description="字段映射配置")


class PostgreSQLConfigResponse(BaseModel):
    host: str
    port: int
    database: str
    username: str
    password_masked: str = Field("", description="脱敏后的密码")
    query_sql: str = Field("", description="当前查询SQL")
    dept_sql: str = Field("", description="当前科室查询SQL")
    field_mapping: Optional["OracleFieldMapping"] = None


class OracleFieldMapping(BaseModel):
    patient_id: str = Field("患者ID", description="患者ID字段名")
    visit_number: str = Field("次数", description="住院次数字段名")
    patient_name: str = Field("患者姓名", description="患者姓名字段名")
    dept: str = Field("所在科室名称", description="科室字段名")
    admission_no: str = Field("住院号", description="住院号字段名")


class OracleConfig(BaseModel):
    host: constr(min_length=1, max_length=255) = Field("10.255.255.20", description="Oracle 主机地址")
    port: int = Field(1521, ge=1, le=65535, description="Oracle 端口")
    service_name: constr(min_length=1, max_length=64) = Field("orcl", description="Oracle 服务名")
    username: constr(min_length=0, max_length=50) = Field("", description="用户名")
    password: constr(min_length=0, max_length=128) = Field("", description="密码（传入明文，存储加密）")
    instant_client_dir: str = Field("", description="Oracle Instant Client 目录路径（如 C:/oracle/instantclient_21_9）")
    query_sql: str = Field("", description="自定义查询SQL（留空使用默认SQL；支持 {dept_filter}，未提供时系统会在有科室筛选时自动注入）")
    dept_sql: str = Field("", description="科室查询SQL（留空使用默认SQL）")
    field_mapping: Optional[OracleFieldMapping] = Field(None, description="字段映射配置")
    pool_min: int = Field(1, ge=1, le=50, description="Oracle 连接池最小连接数")
    pool_max: int = Field(8, ge=1, le=200, description="Oracle 连接池最大连接数")
    pool_increment: int = Field(1, ge=1, le=20, description="连接池扩容步长")
    pool_timeout_seconds: int = Field(60, ge=10, le=3600, description="连接池空闲连接超时秒数")
    acquire_timeout_seconds: int = Field(15, ge=1, le=300, description="连接池获取连接等待超时秒数")
    pool_fallback_direct: bool = Field(False, description="连接池获取失败时是否回退到直连（默认关闭）")

    @field_validator("pool_max")
    @classmethod
    def validate_pool_max(cls, v, info):
        pool_min = info.data.get("pool_min", 1)
        if v < pool_min:
            raise ValueError("pool_max 不能小于 pool_min")
        return v


class OracleConfigResponse(BaseModel):
    host: str
    port: int
    service_name: str
    username: str
    password_masked: str = Field("", description="脱敏后的密码")
    instant_client_dir: str = Field("", description="Oracle Instant Client 目录路径")
    query_sql: str = Field("", description="当前查询SQL")
    dept_sql: str = Field("", description="当前科室查询SQL")
    field_mapping: Optional[OracleFieldMapping] = None
    pool_min: int = 1
    pool_max: int = 8
    pool_increment: int = 1
    pool_timeout_seconds: int = 60
    acquire_timeout_seconds: int = 15
    pool_fallback_direct: bool = False


class DataSourceConfig(BaseModel):
    type: constr(pattern=r"^(oracle|postgresql|fixture)$") = Field("oracle", description="当前使用的数据源类型")

    @field_validator("type")
    @classmethod
    def fixture_requires_isolated_mode(cls, value):
        if value == "fixture":
            from app.services.isolated_mode import assert_fixture_source_allowed
            assert_fixture_source_allowed()
        return value


class DifyConfig(BaseModel):
    base_url: constr(min_length=1, max_length=255) = Field("http://10.255.255.10/v1", description="Dify API 基础地址")
    api_key: constr(min_length=0, max_length=256) = Field("", description="Dify API Key（传入明文，存储加密）")
    workflow_input_variable: constr(min_length=1, max_length=50) = Field("mr_txt", description="Workflow 主输入变量名（病历文本）")
    workflow_output_key: constr(min_length=1, max_length=50) = Field("aa", description="Workflow 输出变量名")
    user_identifier: constr(min_length=1, max_length=50) = Field("med-audit-system", description="调用者标识")
    timeout_seconds: int = Field(90, ge=1, le=300, description="请求超时秒数")
    extra_inputs: dict = Field(default_factory=dict, description="额外静态参数，随每次请求一并传入 Dify（如 hospital_id、audit_mode 等）")
    full_debug_log: bool = Field(False, description="是否记录完整 Dify 请求/响应日志；默认关闭，仅记录脱敏摘要")


class DifyConfigResponse(BaseModel):
    base_url: str
    api_key_masked: str
    workflow_input_variable: str
    workflow_output_key: str = "aa"
    user_identifier: str
    timeout_seconds: int
    extra_inputs: dict = Field(default_factory=dict)
    full_debug_log: bool = False
    # 节点池只读摘要（密钥不回显；完整节点列表见 GET /dify/targets）
    target_strategy: str = "round_robin"
    circuit_breaker_failures: int = 3
    circuit_breaker_seconds: int = 60
    enabled_target_count: int = 0
    configured_target_count: int = 0


class DeptConfig(BaseModel):
    mode: constr(pattern=r"^(include|exclude)$") = Field("include", description="include=仅推送列表中科室 | exclude=排除列表中科室")
    list: List[constr(min_length=1, max_length=50)] = Field(default_factory=list, description="科室名称列表")

    @field_validator('list')
    @classmethod
    def validate_dept_list(cls, v):
        """验证科室列表"""
        if len(v) > 200:
            raise ValueError("科室列表不能超过200个")
        return v


class SchedulerConfig(BaseModel):
    enabled: bool = Field(True, description="是否启用定时任务")
    cron: constr(min_length=9, max_length=50) = Field("0 6 * * *", description="Cron 表达式")
    schedule_mode: constr(pattern=r"^(cron|every_n_minutes|every_n_hours|daily)$") = Field("daily", description="调度模式")
    daily_time: constr(pattern=r"^\d{2}:\d{2}$") = Field("06:00", description="每日执行时间 HH:MM")
    interval_value: int = Field(10, ge=1, le=1440, description="灵活间隔值")
    interval_unit: constr(pattern=r"^(minutes|hours)$") = Field("minutes", description="灵活间隔单位")
    audit_run_mode: constr(pattern=r"^(daily_increment|discharge_final)$") = Field(
        "daily_increment",
        description="质控运行模式：daily_increment=每日增量，discharge_final=出院终末",
    )
    audit_type_codes: Optional[List[constr(pattern=r"^[a-z][a-z0-9_]{2,63}$")]] = Field(
        None,
        description="定时任务指定审计类型编码集合；为空时使用 default_for_schedule",
    )
    dept_filter: Optional[List[constr(min_length=1, max_length=50)]] = Field(
        None,
        description="定时任务科室筛选；支持科室编码或科室名称，为空时使用全局科室配置",
    )

    @field_validator('cron')
    @classmethod
    def validate_cron(cls, v):
        """验证Cron表达式格式"""
        parts = v.strip().split()
        if len(parts) != 5:
            raise ValueError("Cron表达式必须包含5个部分: 分 时 日 月 周")
        return v

    @field_validator('daily_time')
    @classmethod
    def validate_daily_time(cls, v):
        hour, minute = v.split(":")
        if not (0 <= int(hour) <= 23 and 0 <= int(minute) <= 59):
            raise ValueError("daily_time 必须是有效时间，格式 HH:MM")
        return v

    @field_validator("audit_type_codes")
    @classmethod
    def validate_scheduler_audit_type_codes(cls, v):
        if v is None:
            return v
        values = [str(item or "").strip() for item in v if str(item or "").strip()]
        if len(values) > 20:
            raise ValueError("audit_type_codes cannot exceed 20")
        return list(dict.fromkeys(values))

    @field_validator("dept_filter")
    @classmethod
    def validate_scheduler_dept_filter(cls, v):
        if v is None:
            return v
        values = [str(item or "").strip() for item in v if str(item or "").strip()]
        if len(values) > 200:
            raise ValueError("dept_filter cannot exceed 200")
        return list(dict.fromkeys(values))


class PushSettings(BaseModel):
    interval_ms: int = Field(500, ge=100, le=10000, description="批量推送间隔(ms)")
    max_retry: int = Field(3, ge=0, le=10, description="失败最大重试次数")
    batch_size: int = Field(50, ge=1, le=100, description="每批推送数量")
    parallel_workers: int = Field(4, ge=1, le=32, description="批量推送并发线程数")


class PrivacyMaskingConfig(BaseModel):
    enabled: bool = Field(False, description="是否启用敏感字段脱敏")
    mask_name: bool = Field(True, description="是否脱敏姓名")
    mask_id_card: bool = Field(True, description="是否脱敏身份证号")
    mask_address: bool = Field(True, description="是否脱敏住址")
    mask_phone: bool = Field(True, description="是否脱敏联系电话")


# ---- 通知渠道 ----
class NotifyChannel(BaseModel):
    type: Literal["wechat", "dingtalk", "email", "webhook"] = Field(..., description="通知渠道类型")
    enabled: bool = Field(True)
    config: dict = Field(default_factory=dict, description="渠道配置（如 webhook_url, smtp 等）")


class NotifyConfig(BaseModel):
    channels: List[NotifyChannel] = Field(default_factory=list)


# ---- 前置机推送配置 ----
class PayloadField(BaseModel):
    key: str = Field("", description="输出 JSON 键名")
    source: str = Field("", description="数据源路径，如 patient_info.doctor_name，__static__ 表示静态值")
    static_value: str = Field("", description="source=__static__ 时的固定值")
    enabled: bool = Field(True, description="是否启用")
    label: str = Field("", description="前端显示名称")
    group: str = Field("custom", description="分组：patient/dimension/conclusion/meta/custom")


class RelayAlertConfig(BaseModel):
    enabled: bool = Field(False, description="是否启用前置机推送")
    base_url: str = Field("", description="前置机地址")
    endpoint: str = Field("/qc-record-alert", description="推送接口路径")
    secret_key: str = Field("", description="签名密钥（明文，保存时加密）")
    timeout_seconds: int = Field(10, ge=1, le=120, description="超时秒数")
    severity_levels: List[str] = Field(default_factory=lambda: ["high"], description="推送严重度")
    source: str = Field("病历质控系统", description="来源标识")
    max_retry: int = Field(3, ge=0, le=10, description="最大重试次数")
    retry_backoff_seconds: int = Field(5, ge=1, le=300, description="重试间隔秒数")
    alert_dept_filter: Optional[List[str]] = Field(None, description="告警科室过滤，仅对这些科室发送微信告警；为空则不过滤")
    payload_fields: List[PayloadField] = Field(default_factory=list, description="推送字段配置")


class RelayAlertConfigResponse(BaseModel):
    enabled: bool = Field(False)
    base_url: str = Field("")
    endpoint: str = Field("/qc-record-alert")
    secret_key_masked: str = Field("", description="脱敏后的签名密钥")
    timeout_seconds: int = Field(10)
    severity_levels: List[str] = Field(default_factory=lambda: ["high"])
    source: str = Field("病历质控系统")
    max_retry: int = Field(3)
    retry_backoff_seconds: int = Field(5)
    alert_dept_filter: Optional[List[str]] = Field(None, description="告警科室过滤")
    payload_fields: List[PayloadField] = Field(default_factory=list, description="推送字段配置")
    available_sources: List[dict] = Field(default_factory=list, description="可用数据源列表")


class QuickActionRequest(BaseModel):
    push_log_id: int = Field(..., description="推送日志ID")
    action: constr(pattern=r"^(rectified|pending|other)$") = Field(..., description="操作：rectified/pending/other")
    reason: str = Field("", description="其他原因说明（action=other 时必填）")


# ---- 推送相关 ----


class DifyTargetRequest(BaseModel):
    """Manual push target endpoint config."""
    name: constr(min_length=1, max_length=50) = Field("default", description="Target name")
    base_url: constr(min_length=1, max_length=255) = Field(..., description="Dify base url")
    api_key: constr(min_length=1, max_length=256) = Field(..., description="Dify api key")
    timeout_seconds: int = Field(90, ge=1, le=300, description="Timeout seconds")
    weight: int = Field(1, ge=1, le=100, description="Load balancing weight")
    enabled: bool = Field(True, description="Enable current target")


class DifyTargetSave(BaseModel):
    """持久化保存的 Dify 目标节点（api_key 存明文，服务端加密存储）。"""
    name: constr(min_length=1, max_length=50) = Field("default", description="目标节点名称")
    base_url: constr(min_length=1, max_length=255) = Field(..., description="Dify API 基础地址")
    api_key: constr(min_length=0, max_length=256) = Field("", description="Dify API Key（明文传入，服务端加密存储）")
    timeout_seconds: int = Field(90, ge=1, le=300, description="请求超时秒数")
    weight: int = Field(1, ge=1, le=100, description="负载均衡权重")
    enabled: bool = Field(True, description="是否启用")


class DifyTargetsResponse(BaseModel):
    """Dify 目标节点列表响应（仅返回脱敏密钥和配置状态）。"""
    targets: List[dict] = Field(default_factory=list, description="节点列表，含 api_key_masked 与 has_secret")
    target_strategy: str = Field("round_robin", description="节点分配策略：round_robin | weighted_random")
    circuit_breaker_failures: int = Field(3, ge=1, le=20, description="熔断失败阈值")
    circuit_breaker_seconds: int = Field(60, ge=1, le=3600, description="熔断冷却秒数")
    enabled_count: int = Field(0, description="启用且具备可用密钥的节点数（服务端过滤后）")
    configured_count: int = Field(0, description="配置中声明启用的节点数")


class DifyTargetPoolSave(BaseModel):
    """保存 Dify 节点池：策略 + 熔断 + 节点列表。"""
    targets: List[DifyTargetSave] = Field(default_factory=list, description="节点列表，最多 10 个")
    target_strategy: constr(pattern=r"^(round_robin|weighted_random)$") = Field(
        "round_robin", description="节点分配策略"
    )
    circuit_breaker_failures: int = Field(3, ge=1, le=20, description="熔断失败阈值")
    circuit_breaker_seconds: int = Field(60, ge=1, le=3600, description="熔断冷却秒数")

    @field_validator("targets")
    @classmethod
    def validate_targets_count(cls, v):
        if len(v) > 10:
            raise ValueError("最多只能配置 10 个 Dify 目标节点")
        names = [str(item.name or "").strip() for item in v]
        nonempty = [n for n in names if n]
        if len(nonempty) != len(set(nonempty)):
            raise ValueError("节点名称必须唯一")
        return v


class EmrVastbaseConfig(BaseModel):
    """电子病历海量库配置（请求体）"""

    enabled: bool = Field(False, description="是否启用")
    host: str = Field("", description="海量库主机地址")
    port: int = Field(5432, ge=1, le=65535, description="端口")
    database: str = Field("", description="数据库名称")
    username: str = Field("", description="用户名")
    password: str = Field("", description="密码（传入明文，存储加密）")
    db_schema: str = Field("jhemr", description="Schema 名称")
    view: str = Field("v_blws", description="视图名称")
    patient_id_field: str = Field("patient_id", description="患者 ID 字段名")
    visit_id_field: str = Field("visit_id", description="住院次字段名")
    dept_field: str = Field("dept_name", description="科室字段名")
    content_field: str = Field("progress_message", description="文书内容字段名")
    title_field: str = Field("progress_title_name", description="文书标题字段名")
    type_field: str = Field("progress_type_name", description="文书类型字段名")
    template_field: str = Field("progress_template_name", description="模板名称字段名")
    record_time_field: str = Field("record_time_format", description="记录时间字段名")
    finish_time_field: str = Field("finish_time_format", description="完成时间字段名")
    first_save_time_field: str = Field("first_save_time", description="首次保存时间字段名")
    create_date_field: str = Field("create_date", description="创建日期字段名")
    doctor_field: str = Field("doctor_name", description="医生姓名字段名")
    status_field: str = Field("progress_status", description="文书状态字段名")
    connect_timeout_seconds: int = Field(10, ge=1, le=60, description="连接超时秒数")
    statement_timeout_ms: int = Field(60000, ge=1000, le=600000, description="SQL 执行超时毫秒数")
    max_records: int = Field(50000, ge=100, le=500000, description="单次查询最大记录数")
    use_for_export_progress: bool = Field(True, description="导出汇总病程是否使用海量库")
    use_for_export_discharge: bool = Field(True, description="导出汇总出院记录是否使用海量库")
    fallback_to_oracle: bool = Field(True, description="海量库异常时是否回退 Oracle")


class EmrVastbaseConfigResponse(BaseModel):
    """电子病历海量库配置（响应体）"""

    enabled: bool = Field(False)
    host: str = Field("")
    port: int = Field(5432)
    database: str = Field("")
    username: str = Field("")
    password_masked: str = Field("", description="脱敏后的密码")
    db_schema: str = Field("jhemr")
    view: str = Field("v_blws")
    patient_id_field: str = Field("patient_id")
    visit_id_field: str = Field("visit_id")
    dept_field: str = Field("dept_name")
    content_field: str = Field("progress_message")
    title_field: str = Field("progress_title_name")
    type_field: str = Field("progress_type_name")
    template_field: str = Field("progress_template_name")
    record_time_field: str = Field("record_time_format")
    finish_time_field: str = Field("finish_time_format")
    first_save_time_field: str = Field("first_save_time")
    create_date_field: str = Field("create_date")
    doctor_field: str = Field("doctor_name")
    status_field: str = Field("progress_status")
    connect_timeout_seconds: int = Field(10)
    statement_timeout_ms: int = Field(60000)
    max_records: int = Field(50000)
    use_for_export_progress: bool = Field(True)
    use_for_export_discharge: bool = Field(True)
    fallback_to_oracle: bool = Field(True)


class AuditTypeSource(BaseModel):
    """审计类型数据源配置"""

    type: Literal["sql"] = Field("sql", description="数据源类型")
    backend: Literal["default", "oracle", "postgresql", "emr_vastbase"] = Field("default", description="后端数据源路由：default 使用全局 data_source.type，其余强制指定")
    data_source: Literal["", "default", "oracle", "postgresql", "emr_vastbase"] = Field("", description="兼容旧配置的数据源路由字段；backend=default 时生效")
    document_kind: Literal["", "all", "progress", "first_progress", "discharge", "admission", "surgery"] = Field("", description="海量库文书类型过滤：空字符串时按 source_name 自动推断，其余显式指定")
    load_strategy: Literal["bulk", "fanout"] = Field("bulk", description="加载策略：bulk=一次性查询，fanout=基于已形成的患者 bundle 逐个查询")
    query_sql: str = Field("", description="查询 SQL")
    field_mapping: Dict[str, str] = Field(default_factory=dict, description="字段映射")
    required: bool = Field(True, description="是否必需")
    fanout_params: Dict[str, str] = Field(default_factory=dict, description="fanout 绑定参数模板，如 patient_key={patient_id}_{visit_number}")
    fanout_date_window_days: int = Field(61, ge=1, le=365, description="fanout 日期回溯窗口天数，date_from = query_date - 此值，默认 61 天")
    fanout_max_workers: int = Field(1, ge=1, le=16, description="fanout 查询并发数")
    fanout_max_records_per_bundle: int = Field(0, ge=0, le=10000, description="单个 bundle 最大返回记录数，0 表示不截断")
    fanout_bundle_timeout_seconds: int = Field(0, ge=0, le=300, description="单个 bundle 查询超时秒数，0 表示不设置")
    kind_filter: str = Field("", description="自定义文书过滤 SQL 片段，例如 AND COALESCE(progress_type_name,'') = '出院记录'；为空时按 document_kind/source_name 自动生成")


class AuditTypeDify(BaseModel):
    """审计类型专属 Dify 配置"""

    base_url: str = Field("", description="Dify API 基础地址")
    api_key_enc: Optional[str] = Field(None, description="已加密 API Key")
    api_key: Optional[str] = Field(None, description="明文 API Key，仅写入时使用")
    workflow_input_variable: str = Field("mr_txt", description="Workflow 主输入变量名")
    workflow_output_key: str = Field("aa", description="Workflow 输出变量名")
    user_identifier: str = Field("med-audit-system", description="调用者标识")
    timeout_seconds: int = Field(90, ge=1, le=300, description="请求超时秒数")
    extra_inputs: Dict[str, Any] = Field(default_factory=dict, description="额外静态输入")
    targets: List[Dict[str, Any]] = Field(default_factory=list, description="扩展 Dify 目标节点")


class JhemrReminderPolicy(BaseModel):
    """AI 高危问题推送 JHEMR 提交前提醒策略（WP06，用户拍板 D4）。

    双路支持：pull_api=嘉和客户端提交前调 GET /api/integrations/jhemr/ai-reminders
    拉取未闭环高危 AI 问题（路线 B 主推）；fileverify_write=177 FILEVERIFY 受控
    写入（路线 A，056 v4 启用后消费同一份策略开关）。缺省 enabled=False 安全默认。
    """

    enabled: bool = Field(False, description="是否开启 JHEMR 提交前 AI 提醒（默认关闭）")
    delivery_mode: Literal["pull_api", "fileverify_write", "both"] = Field(
        "pull_api", description="对接通道：pull_api=路线B拉取 / fileverify_write=路线A写入 / both=双路"
    )
    severities: List[Literal["high", "medium", "low"]] = Field(
        default_factory=lambda: ["high"], description="触发风险等级（默认仅高危）"
    )
    trigger_stage: Literal["before_submit", "on_save", "before_discharge"] = Field(
        "before_submit", description="触发阶段"
    )
    block_submit: bool = Field(False, description="是否阻断提交（高危阻断提示，默认仅弹窗允许继续）")
    exclude_reviewed: bool = Field(True, description="是否排除已复核/已整改闭环记录")
    message_template: str = Field(
        "【AI内涵质控提醒】发现{severity}风险（{audit_type_name}）：{summary}",
        description="提醒文案模板，支持 {severity}/{audit_type_name}/{summary} 占位符",
    )

    @field_validator("severities")
    @classmethod
    def validate_severities(cls, v):
        # 空列表回退默认高危；重复项去重保序
        values = v or ["high"]
        seen: List[str] = []
        for item in values:
            if item not in seen:
                seen.append(item)
        return seen


class AuditTypeDisplayColumn(BaseModel):
    """展示规则中的表格列定义"""

    label: str = Field(..., description="列标题")
    path: str = Field(..., description="列 JSONPath")
    renderer: str = Field("", description="可选渲染器")


class AuditTypeDisplayBlock(BaseModel):
    """展示规则块"""

    label: str = Field(..., description="区块标题")
    path: str = Field(..., description="JSONPath")
    type: Literal["text_block", "kv_list", "table", "bool_tag", "severity_badge", "dimension_grid", "raw_json", "tag_list"] = Field(
        "text_block",
        description="渲染器类型",
    )
    columns: List[AuditTypeDisplayColumn] = Field(default_factory=list, description="表格列配置")
    collapsed: bool = Field(False, description="是否默认折叠")


class AuditTypeDisplay(BaseModel):
    """审计类型展示规则"""

    summary_blocks: List[AuditTypeDisplayBlock] = Field(default_factory=list, description="摘要区块")
    detail_blocks: List[AuditTypeDisplayBlock] = Field(default_factory=list, description="详情区块")


class JoinKey(BaseModel):
    """关联键配置"""

    left: str = Field(..., description="左侧数据源字段")
    right: str = Field(..., description="右侧数据源字段")


class JoinRule(BaseModel):
    """数据源关联规则"""

    name: str = Field(..., description="规则名称")
    description: str = Field("", description="规则描述")
    left_source: str = Field(..., description="左侧数据源名称")
    right_source: str = Field(..., description="右侧数据源名称")
    join_keys: List[JoinKey] = Field(..., description="关联键列表")
    join_type: Literal["inner", "left"] = Field("inner", description="关联类型")


class AuditTypeConfig(BaseModel):
    """审计类型配置"""

    code: constr(pattern=r"^[a-z][a-z0-9_]{2,63}$") = Field(..., description="类型编码")
    name: str = Field(..., description="类型名称")
    description: str = Field("", description="类型描述")
    enabled: bool = Field(True, description="是否启用")
    sort_order: int = Field(100, description="排序值")
    default_for_schedule: bool = Field(False, description="是否默认参与调度")
    dimension_codes: List[constr(pattern=r"^[a-z][a-z0-9_]{1,63}$")] = Field(
        default_factory=list,
        description="该审计类型期望的固定维度编码；入院与首次病程核查必须显式配置",
    )
    sources: Dict[str, AuditTypeSource] = Field(default_factory=dict, description="命名数据源")
    group_key: List[str] = Field(default_factory=lambda: ["patient_id", "visit_number"], description="分组键")
    join_rules: List[JoinRule] = Field(default_factory=list, description="数据源关联规则")
    payload: Dict[str, Any] = Field(default_factory=dict, description="Payload 构造配置")
    dify: AuditTypeDify = Field(default_factory=AuditTypeDify, description="Dify 配置")
    response: Dict[str, Any] = Field(default_factory=dict, description="响应解析配置")
    display: AuditTypeDisplay = Field(default_factory=AuditTypeDisplay, description="展示配置")
    jhemr_reminder_policy: JhemrReminderPolicy = Field(
        default_factory=JhemrReminderPolicy,
        description="JHEMR 提交前 AI 提醒策略（WP06；缺省安全默认 enabled=False，旧配置缺失该键自动补全）",
    )

    @field_validator("sources")
    @classmethod
    def validate_sources(cls, v):
        if not v:
            raise ValueError("sources 不能为空")
        return v

    @field_validator("group_key")
    @classmethod
    def validate_group_key(cls, v):
        return v or ["patient_id", "visit_number"]

    @field_validator("dimension_codes")
    @classmethod
    def validate_dimension_codes(cls, v):
        values = [str(code or "").strip() for code in (v or [])]
        if len(values) != len(set(values)):
            raise ValueError("dimension_codes 不能包含重复编码")
        return values

    @model_validator(mode="after")
    def validate_multi_source_contract(self):
        payload = self.payload or {}
        builder = str(payload.get("builder") or "").strip()

        # progress_vs_nursing 双源配置只在显式使用新 builder/flag 时启用；
        # 旧 builder 配置保持原有读取兼容性。
        source_flags = dict(payload.get("source_flags") or {})
        if self.code == "progress_vs_nursing" and (builder == "progress_nursing_multi_source" or source_flags):
            progress_source = str(source_flags.get("progress_source") or "v_bcjl").strip()
            nursing_source = str(source_flags.get("nursing_source") or "legacy").strip()
            if progress_source not in {"v_bcjl", "vastbase_v1"}:
                raise ValueError(f"非法 payload.source_flags.progress_source: {progress_source}")
            if nursing_source not in {"legacy", "oracle_v1"}:
                raise ValueError(f"非法 payload.source_flags.nursing_source: {nursing_source}")
            progress_new = progress_source == "vastbase_v1"
            nursing_new = nursing_source == "oracle_v1"
            builder_new = builder == "progress_nursing_multi_source"
            if progress_new != nursing_new:
                raise ValueError("progress_vs_nursing 双源 flag 必须同时启用，禁止混合来源")
            if builder_new != (progress_new and nursing_new):
                raise ValueError("progress_vs_nursing 新 builder 与双源 flags 必须成对启用")
            if builder_new:
                dual = dict(payload.get("dual_source") or {})
                anchor_sql = str(dual.get("anchor_query_sql") or "").strip()
                if not anchor_sql:
                    raise ValueError("progress_vs_nursing 双源配置缺少 dual_source.anchor_query_sql")
                if ":date_from" not in anchor_sql or ":date_to" not in anchor_sql:
                    raise ValueError("dual_source.anchor_query_sql 必须包含 :date_from 和 :date_to")
                mapping = dict(dual.get("anchor_field_mapping") or {})
                missing_mapping = [key for key in ("patient_id", "visit_number") if not str(mapping.get(key) or "").strip()]
                if missing_mapping:
                    raise ValueError("dual_source.anchor_field_mapping 缺少: " + ", ".join(missing_mapping))

        # Builder 能力约束：避免保存时把文书来源与 payload 构造器错配；
        # 未登记的历史 builder 继续允许读取，保证旧配置兼容。
        builder_sources = {
            "generic_multi_source": set(self.sources.keys()),
            "lab_exam_progress_nursing": {"lab", "exam", "progress", "nursing"},
            "lab_exam_structured_progress_nursing": {"lab", "exam", "progress", "nursing"},
            "frontpage_surgery_first_progress": {"frontpage", "first_progress"},
        }
        expected_sources = builder_sources.get(builder) if self.code in {
            "jyjc_vs_bcnursing",
            "syssvsscbc",
            # 历史 code 仅保留读取兼容；新模板和调度不得再引用。
            "lab_exam_vs_progress_nursing",
            "frontpage_surgery_diagnosis_vs_first_progress",
        } else None
        if expected_sources and builder != "generic_multi_source":
            missing = sorted(expected_sources - set(self.sources.keys()))
            if missing:
                raise ValueError(f"payload.builder={builder} missing sources: {', '.join(missing)}")

        numeric_keys = ("date_window_days", "progress_followup_days", "max_lab_items", "max_exam_reports")
        for key in numeric_keys:
            if key not in payload:
                continue
            value = payload.get(key)
            if not isinstance(value, int) or value < 0:
                raise ValueError(f"payload.{key} must be non-negative integer")
            if key in {"max_lab_items", "max_exam_reports"} and value == 0:
                raise ValueError(f"payload.{key} must be greater than 0")

        if "include_normal_summary" in payload and not isinstance(payload.get("include_normal_summary"), bool):
            raise ValueError("payload.include_normal_summary must be bool")

        if self.code in {"jyjc_vs_bcnursing", "lab_exam_vs_progress_nursing"} and builder in {
            "lab_exam_progress_nursing",
            "lab_exam_structured_progress_nursing",
        }:
            required_sources = {"lab", "exam", "progress", "nursing"}
            missing = sorted(required_sources - set(self.sources.keys()))
            if missing:
                raise ValueError(f"{self.code} missing sources: {', '.join(missing)}")
            allowed_builders = {"lab_exam_progress_nursing", "lab_exam_structured_progress_nursing"}
            if builder not in allowed_builders:
                raise ValueError(
                    f"{self.code} payload.builder must be lab_exam_progress_nursing "
                    "or lab_exam_structured_progress_nursing"
                )
            required_group_keys = {"patient_id", "visit_number"}
            if self.code == "lab_exam_vs_progress_nursing":
                required_group_keys.add("audit_date")
            if not required_group_keys.issubset(set(self.group_key)):
                raise ValueError(
                    f"{self.code} group_key must include " + "/".join(sorted(required_group_keys))
                )

        if self.code in {"syssvsscbc", "frontpage_surgery_diagnosis_vs_first_progress"} and builder == "frontpage_surgery_first_progress":
            required_sources = {"frontpage", "first_progress"}
            missing = sorted(required_sources - set(self.sources.keys()))
            if missing:
                raise ValueError(f"{self.code} missing sources: {', '.join(missing)}")
            if builder != "frontpage_surgery_first_progress":
                raise ValueError(f"{self.code} payload.builder must be frontpage_surgery_first_progress")
            required_group_keys = {"patient_id", "visit_number"}
            if not required_group_keys.issubset(set(self.group_key)):
                raise ValueError(f"{self.code} group_key must include patient_id/visit_number")

        return self


class AuditTypeListResponse(BaseModel):
    items: List[AuditTypeConfig] = Field(default_factory=list, description="审计类型列表")


class AuditTypeCloneRequest(BaseModel):
    new_code: constr(pattern=r"^[a-z][a-z0-9_]{2,63}$") = Field(..., description="新类型编码")
    new_name: str = Field(..., description="新类型名称")


class AuditTypeTestSourceRequest(BaseModel):
    query_date: constr(pattern=r"^\d{4}-\d{2}-\d{2}$", min_length=10, max_length=10) = Field(..., description="测试日期")
    date_dimension: constr(pattern=r"^(query_date|record_create_date|admission_date|inpatient_date|discharge_date)$") = Field(
        "query_date",
        description="日期维度",
    )
    dept_filter: Optional[List[constr(min_length=1, max_length=50)]] = Field(None, description="科室筛选")


class AuditTypeTestDifyRequest(BaseModel):
    mr_txt_sample: str = Field(..., description="Dify 测试文本")


class ManualPushRequest(BaseModel):
    """Manual push request with range/date-dimension and bulk options."""
    query_date: Optional[constr(pattern=r"^\d{4}-\d{2}-\d{2}$", min_length=10, max_length=10)] = None
    date_from: Optional[constr(pattern=r"^\d{4}-\d{2}-\d{2}$", min_length=10, max_length=10)] = None
    date_to: Optional[constr(pattern=r"^\d{4}-\d{2}-\d{2}$", min_length=10, max_length=10)] = None
    date_dimension: constr(pattern=r"^(query_date|record_create_date|admission_date|inpatient_date|discharge_date)$") = "query_date"
    dept_filter: Optional[List[constr(min_length=1, max_length=50)]] = None
    dry_run: bool = False
    async_mode: bool = False
    parallel_workers: int = Field(1, ge=1, le=64, description="Parallel workers for manual push")
    empty_retry_max: int = Field(0, ge=0, le=10, description="Max retries for empty Dify output")
    empty_retry_backoff_ms: int = Field(1000, ge=0, le=60000, description="Backoff milliseconds for empty retry")
    target_strategy: constr(pattern=r"^(round_robin|weighted_random)$") = Field(
        "round_robin",
        description="Target strategy",
    )
    dify_targets: Optional[List[DifyTargetRequest]] = Field(
        None,
        description="Optional multi Dify targets for manual push only",
    )
    audit_type_codes: Optional[List[constr(pattern=r"^[a-z][a-z0-9_]{2,63}$")]] = Field(
        None,
        description="指定的审计类型编码集合；为空时使用默认调度集合",
    )
    parallel_audit_types: bool = Field(False, description="是否并行执行多个审计类型")
    selected_record_keys: Optional[List[constr(min_length=1, max_length=255)]] = Field(
        None,
        description="Optional selected single-record keys from manual preview",
    )
    skip_already_succeeded: bool = Field(
        False,
        description="断点续推：跳过 push_log 中已有成功记录的条目，用于大批量任务中断后继续推送",
    )
    existing_result_policy: constr(pattern=r"^(skip_success|replace_current)$") = Field(
        "skip_success",
        description="skip_success=保持原跳过策略；replace_current=覆盖当前质控结果（新结果 qc_usable 后替代）",
    )
    alert_policy: constr(pattern=r"^(default|suppress|new_high_only)$") = Field(
        "default",
        description="覆盖重跑时的告警策略；replace_current 默认建议 suppress",
    )
    allow_rectified: bool = Field(
        False,
        description="是否允许纳入 suppress_ai_push 已整改患者（默认禁止）",
    )
    page: Optional[int] = Field(None, ge=1, description="Query preview page number")
    page_size: Optional[int] = Field(None, ge=1, le=500, description="Query preview page size")

    @field_validator('query_date', 'date_from', 'date_to')
    @classmethod
    def validate_date_format(cls, v):
        if v is None:
            return v
        try:
            d = datetime.strptime(v, "%Y-%m-%d")
        except ValueError:
            raise ValueError("date must be yyyy-mm-dd")
        now = datetime.now()
        if d.date() > now.date():
            raise ValueError("date cannot be in the future")
        if d.date() < (now - timedelta(days=365)).date():
            raise ValueError("date cannot be older than 365 days")
        return v

    @field_validator('date_to')
    @classmethod
    def validate_date_order(cls, v, info):
        if not v:
            return v
        date_from = info.data.get('date_from')
        if date_from and v < date_from:
            raise ValueError("date_to must be >= date_from")
        return v

    @field_validator('dept_filter')
    @classmethod
    def validate_dept_filter(cls, v):
        if v is not None and len(v) > 100:
            raise ValueError("dept_filter cannot exceed 100")
        return v

    @field_validator('dify_targets')
    @classmethod
    def validate_dify_targets(cls, v):
        if v is None:
            return v
        if len(v) > 10:
            raise ValueError("dify_targets cannot exceed 10")
        if not any(bool(t.enabled) for t in v):
            raise ValueError("at least one enabled target is required")
        return v

    @field_validator('selected_record_keys')
    @classmethod
    def validate_selected_record_keys(cls, v):
        if v is None:
            return v
        if len(v) > 5000:
            raise ValueError("selected_record_keys cannot exceed 5000")
        return v

    @field_validator("audit_type_codes")
    @classmethod
    def validate_audit_type_codes(cls, v):
        if v is None:
            return v
        values = [str(item or "").strip() for item in v if str(item or "").strip()]
        if len(values) > 20:
            raise ValueError("audit_type_codes cannot exceed 20")
        return list(dict.fromkeys(values))


class HistoricalRerunPreviewRequest(BaseModel):
    """历史重新核查预检请求（只读，不调 Dify）。"""
    query_date: Optional[constr(pattern=r"^\d{4}-\d{2}-\d{2}$", min_length=10, max_length=10)] = None
    date_from: Optional[constr(pattern=r"^\d{4}-\d{2}-\d{2}$", min_length=10, max_length=10)] = None
    date_to: Optional[constr(pattern=r"^\d{4}-\d{2}-\d{2}$", min_length=10, max_length=10)] = None
    date_dimension: constr(pattern=r"^(query_date|record_create_date|admission_date|inpatient_date|discharge_date)$") = "query_date"
    audit_type_codes: Optional[List[constr(pattern=r"^[a-z][a-z0-9_]{2,63}$")]] = None
    dept_filter: Optional[List[constr(min_length=1, max_length=50)]] = None
    audit_run_mode: constr(pattern=r"^(daily_increment|discharge_final)$") = "daily_increment"
    shard_limit: int = Field(100, ge=1, le=1000)

    @field_validator("date_to")
    @classmethod
    def validate_date_order(cls, v, info):
        if not v:
            return v
        date_from = info.data.get("date_from")
        if date_from and v < date_from:
            raise ValueError("date_to must be >= date_from")
        return v

    def resolved_range(self) -> tuple[str, str]:
        if self.date_from and self.date_to:
            return self.date_from, self.date_to
        if self.query_date:
            return self.query_date, self.query_date
        raise ValueError("query_date or date_from/date_to required")


class HistoricalRerunBatchCreateRequest(BaseModel):
    """确认候选哈希后创建历史重跑批次。"""
    query_date: Optional[constr(pattern=r"^\d{4}-\d{2}-\d{2}$", min_length=10, max_length=10)] = None
    date_from: Optional[constr(pattern=r"^\d{4}-\d{2}-\d{2}$", min_length=10, max_length=10)] = None
    date_to: Optional[constr(pattern=r"^\d{4}-\d{2}-\d{2}$", min_length=10, max_length=10)] = None
    date_dimension: constr(pattern=r"^(query_date|record_create_date|admission_date|inpatient_date|discharge_date)$") = "query_date"
    audit_type_codes: Optional[List[constr(pattern=r"^[a-z][a-z0-9_]{2,63}$")]] = None
    dept_filter: Optional[List[constr(min_length=1, max_length=50)]] = None
    audit_run_mode: constr(pattern=r"^(daily_increment|discharge_final)$") = "daily_increment"
    confirm_candidate_hash: constr(min_length=16, max_length=128)
    reaudit_reason: constr(min_length=2, max_length=500)
    alert_policy: constr(pattern=r"^(suppress|new_high_only)$") = "suppress"
    include_rectified: bool = False
    auto_start: bool = True

    def resolved_range(self) -> tuple[str, str]:
        if self.date_from and self.date_to:
            return self.date_from, self.date_to
        if self.query_date:
            return self.query_date, self.query_date
        raise ValueError("query_date or date_from/date_to required")


class RetryRequest(BaseModel):
    log_ids: List[int] = Field(..., description="需要重推的日志 ID 列表")

    @field_validator('log_ids')
    @classmethod
    def validate_log_ids(cls, v):
        """验证日志ID列表"""
        if not v:
            raise ValueError("日志ID列表不能为空")
        if len(v) > 50:
            raise ValueError("单次重推的日志数量不能超过50条")
        if any(log_id <= 0 for log_id in v):
            raise ValueError("日志ID必须为正整数")
        return v


class PushProgress(BaseModel):
    task_id: str
    status: str  # running | completed | failed | cancelled
    total: int = 0
    processed: int = 0
    success: int = 0
    failed: int = 0
    skipped: int = 0
    cancelled: bool = False


# ---- 日志查询 ----
class PushLogQuery(BaseModel):
    page: int = Field(1, ge=1, description="页码")
    limit: int = Field(20, ge=1, le=200, description="每页数量")
    status: Optional[constr(pattern=r"^(success|failed|skipped|pending)$")] = Field(None, description="状态筛选")
    dept: Optional[constr(max_length=50)] = Field(None, description="科室筛选")
    date_from: Optional[constr(pattern=r"^\d{4}-\d{2}-\d{2}$")] = Field(None, description="开始日期")
    date_to: Optional[constr(pattern=r"^\d{4}-\d{2}-\d{2}$")] = Field(None, description="结束日期")
    patient_id: Optional[constr(max_length=50)] = Field(None, description="患者ID")
    audit_type_code: Optional[constr(max_length=64)] = Field(None, description="核查类型编码")
    reviewed_flag: Optional[int] = Field(None, ge=0, le=1, description="人工复核标记：0未复核/1已复核")
    manual_override: Optional[int] = Field(None, ge=0, le=1, description="手动覆盖标记：0否/1是")
    skip_reason: Optional[constr(max_length=200)] = Field(None, description="跳过原因")

    @field_validator('date_to')
    @classmethod
    def validate_date_range(cls, v, info):
        """验证日期范围"""
        date_from = info.data.get('date_from')
        if v and date_from:
            try:
                if datetime.strptime(v, "%Y-%m-%d") < datetime.strptime(date_from, "%Y-%m-%d"):
                    raise ValueError("结束日期不能早于开始日期")
            except ValueError:
                pass
        return v


class PushLogItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    push_time: datetime
    trigger_type: str
    query_date: str
    patient_id: str
    patient_name: Optional[str] = ""
    dept: Optional[str] = ""
    admission_dept_name: Optional[str] = ""
    discharge_dept_name: Optional[str] = ""
    audit_type_code: Optional[str] = ""
    audit_type_name: Optional[str] = ""
    status: str
    inconsistency: int
    severity: Optional[str] = ""
    risk_score: int = 0
    elapsed_ms: int
    retry_count: int
    pushed_flag: int = 0
    reviewed_flag: int = 0
    reviewed_at: Optional[datetime] = None
    reviewed_by: Optional[str] = ""
    manual_override: int = 0
    skip_reason: Optional[str] = ""
    skip_reason_label: Optional[str] = ""
    audit_run_mode: Optional[str] = ""
    superseded_by: Optional[int] = None
    superseded_at: Optional[datetime] = None
    error_msg: Optional[str] = ""
    failure_reason: Optional[str] = ""
    alert_level: Optional[str] = ""
    # 003-A 派生展示：不改写历史 status，仅附加分层语义
    parse_status: Optional[str] = ""
    transport_success: bool = False
    qc_usable: bool = False
    qc_display_status: Optional[str] = ""
    qc_display_label: Optional[str] = ""

    @field_validator(
        'trigger_type',
        'query_date',
        'patient_id',
        'patient_name',
        'dept',
        'admission_dept_name',
        'discharge_dept_name',
        'audit_type_code',
        'audit_type_name',
        'status',
        'severity',
        'reviewed_by',
        'skip_reason',
        'skip_reason_label',
        'audit_run_mode',
        'error_msg',
        'failure_reason',
        'alert_level',
        'parse_status',
        'qc_display_status',
        'qc_display_label',
        mode='before'
    )
    @classmethod
    def normalize_nullable_text_fields(cls, v):
        """统一将 None 归一化为空字符串，避免日志历史数据触发校验错误。"""
        return "" if v is None else str(v)

class PushLogDetail(PushLogItem):
    workflow_run_id: Optional[str] = ""
    task_id: Optional[str] = ""
    ai_result: Optional[str] = ""
    mr_text: Optional[str] = ""
    request_json: Optional[str] = ""
    response_json: Optional[str] = ""
    parse_status: Optional[str] = ""
    parse_error: Optional[str] = ""
    ai_version: Optional[str] = "1.0"
    audit_type_display: Optional[AuditTypeDisplay] = None
    stored_audit: Optional[Dict[str, Any]] = None
    audit_result: Optional[Dict[str, Any]] = None
    raw_debug: Optional[Dict[str, Any]] = None

class PaginatedLogs(BaseModel):
    total: int
    page: int
    limit: int
    items: List[PushLogItem]


# ---- 统计 ----
class StatsSummary(BaseModel):
    total_pushes: int
    success_count: int
    failed_count: int
    success_rate: float
    inconsistency_count: int
    inconsistency_rate: float
    # 035/RP3 指标元数据块：generated_at/date_from/date_to/timezone/filters/semantics
    meta: dict | None = None


class DailyTrend(BaseModel):
    date: str
    total: int
    success: int
    failed: int
    inconsistency: int


class DeptDistribution(BaseModel):
    dept: str
    total: int
    inconsistency: int


class SeverityDistribution(BaseModel):
    severity: str
    count: int


# ---- 健康检查 ----
class ComponentHealth(BaseModel):
    status: str  # up | down
    latency_ms: Optional[int] = None
    message: Optional[str] = None


class HealthResponse(BaseModel):
    status: str  # healthy | degraded | unhealthy
    timestamp: datetime
    components: dict


class PublicHealthResponse(BaseModel):
    """匿名健康摘要，不包含组件错误、连接或配置详情。"""

    status: str
    timestamp: datetime


# ---- 审计报告 ----
class AuditDimensionItem(BaseModel):
    dimension: str
    dimension_code: str = ""
    status: str = ""        # ✅ ❌ ⚠️ ❓
    severity: str = ""
    confidence: float = 0
    medical_content: str = ""
    nursing_content: str = ""
    explanation: str = ""
    issue_summary: str = ""
    recommendation: str = ""
    alert_level: str = ""           # red | yellow | blue | gray
    closure_hours: int = 0
    push_strategy: str = ""         # immediate | batch | shift_summary | review_only
    outcome_bucket: str = ""        # primary | secondary | none
    extra_json: str = "{}"
    medical_evidence: List[Any] = Field(default_factory=list)
    nursing_evidence: List[Any] = Field(default_factory=list)
    extra: Dict[str, Any] = Field(default_factory=dict)


class AuditReportResponse(BaseModel):
    log_id: int
    patient_id: str
    patient_name: str
    admission_no: str = ""
    dept: str
    query_date: str
    push_time: datetime
    dimensions: List[AuditDimensionItem] = Field(default_factory=list)
    overall_conclusion: str = ""
    overall_qc_summary: str = ""
    focus_items: List[str] = Field(default_factory=list)
    status: str
    alert_level: str = ""
    severity: str = ""


class DimensionStatsItem(BaseModel):
    dimension: str
    total: int = 0
    pass_count: int = 0       # ✅
    fail_count: int = 0       # ❌
    warn_count: int = 0       # ⚠️
    unknown_count: int = 0    # ❓
    pass_rate: float = 0.0


# ---- 通用 ----
class MessageResponse(BaseModel):
    message: str
    success: bool = True
    data: Optional[dict] = None


# ============ RBAC 认证与授权 ============

class LoginRequest(BaseModel):
    username: constr(min_length=1, max_length=50) = Field(..., description="用户名")
    password: constr(min_length=1, max_length=128) = Field(..., description="密码")


class TimelinessAccessSettings(BaseModel):
    scope: Literal["home", "selected", "all"]
    department_codes: list[str] = Field(default_factory=list, max_length=500)
    default_view: Literal["home", "all"] = "home"

    @model_validator(mode="after")
    def validate_selection(self):
        self.department_codes = sorted({code.strip() for code in self.department_codes if code.strip()})
        if (self.scope == "selected") != bool(self.department_codes):
            raise ValueError("指定科室模式必须选择科室，其他模式不接受科室列表")
        return self


class UserInfo(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    username: str
    full_name: str
    email: str
    dept_id: Optional[int] = None
    dept_name: Optional[str] = None
    role: Optional[str] = None
    permissions: List[str] = Field(default_factory=list)
    is_active: bool = True
    directory_pending: bool = False
    timeliness_access: TimelinessAccessSettings | None = None
    # WP02（064 D5）：统一数据范围只读展示（批量计算，禁止 N+1）
    effective_scope: dict | None = None

    @field_validator("email", mode="before")
    @classmethod
    def normalize_email(cls, value):
        # Oracle 将空字符串读作 NULL，访问用户目录时统一显示为空。
        return value.strip() if isinstance(value, str) else "" if value is None else value

class LoginResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserInfo


class PermissionInfo(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    description: str
    module: str

class RoleMenuInfo(BaseModel):
    id: str
    label: str = ""
    icon: str = ""
    path: str = ""
    group: str = ""
    order: int = 999
    route_name: str = ""
    target: Optional[dict] = None
    hidden: bool = False
    dev_only: bool = False


class RoleDepartmentInfo(BaseModel):
    id: int
    name: str
    code: str = ""
    manager_id: Optional[int] = None


class RoleInfo(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    description: str
    permissions: List[PermissionInfo] = Field(default_factory=list)
    menus: List[RoleMenuInfo] = Field(default_factory=list)
    departments: List[RoleDepartmentInfo] = Field(default_factory=list)
    timeliness_access: TimelinessAccessSettings | None = None


class RoleTimelinessAccessRequest(BaseModel):
    timeliness_access: TimelinessAccessSettings | None

class DepartmentInfo(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    code: str = ""
    manager_id: Optional[int] = None

    @field_validator('code', mode='before')
    @classmethod
    def normalize_code(cls, v):
        return "" if v is None else str(v)

class UserCreateRequest(BaseModel):
    username: constr(min_length=1, max_length=50) = Field(..., description="用户名")
    password: constr(min_length=6, max_length=128) = Field(..., description="密码（至少6位）")
    full_name: constr(min_length=1, max_length=100) = Field(..., description="姓名")
    email: Optional[str] = Field(None, description="邮箱")
    dept_id: Optional[int] = Field(None, description="科室ID")
    role_id: Optional[int] = Field(None, description="角色ID")
    timeliness_access: TimelinessAccessSettings | None = None


class UserUpdateRequest(BaseModel):
    full_name: Optional[str] = Field(None, description="姓名")
    email: Optional[str] = Field(None, description="邮箱")
    dept_id: Optional[int] = Field(None, description="科室ID")
    role_id: Optional[int] = Field(None, description="角色ID")
    is_active: Optional[bool] = Field(None, description="是否激活")
    timeliness_access: TimelinessAccessSettings | None = None


class ChangePasswordRequest(BaseModel):
    old_password: constr(min_length=0, max_length=128) = Field("", description="旧密码；管理员重置他人时可留空")
    new_password: constr(min_length=6, max_length=128) = Field(..., description="新密码（至少6位）")


class UserListResponse(BaseModel):
    total: int
    page: int
    limit: int
    items: List[UserInfo]


# ---- WP02（064 D5）：全院级 RBAC 批量与一次性保存 ----


class EffectiveScopeInfo(BaseModel):
    scope: Literal["all", "home", "selected"]
    source: str
    label: str
    dept_count: int


class UserDataScopePayload(BaseModel):
    mode: Literal["inherit_role", "all", "home", "selected"]
    department_codes: List[str] = Field(default_factory=list)


class UserBatchUpdateRequest(BaseModel):
    user_ids: List[int] = Field(..., min_length=1)  # 上限 200 由业务层护栏返回 400
    role_id: Optional[int] = None
    is_active: Optional[bool] = None
    data_scope: UserDataScopePayload | None = None


class RoleAccessBundleRequest(BaseModel):
    menu_ids: List[str] = Field(default_factory=list)
    permission_ids: List[int] = Field(default_factory=list)
    data_scope: TimelinessAccessSettings | None = None


class DepartmentPagedItem(BaseModel):
    id: int
    code: str = ""
    name: str
    user_count: int = 0


class DepartmentPagedResponse(BaseModel):
    total: int
    page: int
    limit: int
    items: List[DepartmentPagedItem]


# ============ 质控反馈 ============

class QCFeedbackCreateRequest(BaseModel):
    push_log_id: int = Field(..., description="关联的推送日志ID")
    dept_id: Optional[int] = Field(None, description="兼容字段：服务端按 PushLog 科室归属决定")
    severity: Optional[constr(pattern=r"^(high|medium|low)$")] = Field(None, description="兼容字段：服务端按 PushLog 严重度决定")
    feedback_text: str = Field(..., description="反馈内容")
    assigned_to: Optional[int] = Field(None, description="管理员可指定；普通用户请求将被忽略")


class QCFeedbackUpdateRequest(BaseModel):
    status: Optional[constr(pattern=r"^(pending|acknowledged|rectified|closed)$")] = Field(None, description="状态")
    assigned_to: Optional[int] = Field(None, description="分配给谁")
    feedback_text: Optional[str] = Field(None, description="反馈内容")


class QCFeedbackRectifyRequest(BaseModel):
    rectification_text: str = Field(..., description="整改说明")


class HighRiskRecheckConfig(BaseModel):
    """068 WP01：高危整改定向 AI 复跑配置（默认全关，关闭时 100% 保持既有行为）。

    事实源：`PROMPT-00 §三` 统一配置 Schema；缺失配置段时由
    `app.services.high_risk_recheck_policy.get_high_risk_recheck_config` 安全回退本默认值。
    """
    enabled: bool = Field(False, description="高危定向复核总开关（默认关闭）")
    emr_poll_enabled: bool = Field(False, description="EMR 病历修改只读轮询开关（默认关闭）")
    poll_cron: constr(min_length=9, max_length=50) = Field("*/10 * * * *", description="EMR 修改探测 Cron")
    worker_cron: constr(min_length=9, max_length=50) = Field("*/2 * * * *", description="复跑队列消费 Cron")
    scan_discharge_window_days: int = Field(14, ge=1, le=90, description="出院后扫描窗口天数")
    debounce_minutes: int = Field(15, ge=0, le=1440, description="EMR 修改后防抖等待分钟数")
    signed_debounce_minutes: int = Field(3, ge=0, le=1440, description="已出现新首签文书时的缩短防抖分钟数")
    doctor_claim_debounce_minutes: int = Field(1, ge=0, le=1440, description="医生主动声明整改时的防抖分钟数")
    cooldown_minutes: int = Field(30, ge=0, le=1440, description="同病例两次复跑间冷却分钟数")
    max_daily_rechecks_per_case: int = Field(3, ge=1, le=20, description="单病例每日复跑上限")
    max_jobs_per_tick: int = Field(10, ge=1, le=200, description="每轮复跑消费最大任务数")
    suppress_ai_push_on_pass: bool = Field(True, description="复核通过（高危解除）后自动结案并抑制后续 AI 推送")
    require_content_change_for_doctor_claim: bool = Field(True, description="医生主动声明是否要求内容指纹变化才复跑")

    @field_validator('poll_cron', 'worker_cron')
    @classmethod
    def validate_cron(cls, v):
        """验证 Cron 表达式为 5 段格式（与 SchedulerConfig 同口径）。"""
        parts = v.strip().split()
        if len(parts) != 5:
            raise ValueError("Cron表达式必须包含5个部分: 分 时 日 月 周")
        return v


class QCFeedbackWaiveRequest(BaseModel):
    """068 WP01：质控科人工豁免高危反馈（误报裁定）请求体。"""
    reason: str = Field(..., min_length=4, max_length=500, description="质控科人工豁免/误报裁定理由")


class JhemrProjectionConfig(BaseModel):
    """068 WP03：无厂商 JHEMR 提醒投影表同步配置（默认全关，关闭时零同步零连接）。

    事实源：`PROMPT-00 §三` 统一配置 Schema。`target_schema/target_table` 受标识符
    白名单与硬编码表名双重校验（`jhemr_reminder_projection` 服务内），绝不动态写入
    嘉和任何业务表。
    """
    enabled: bool = Field(False, description="177 提醒投影表受控同步总开关（默认关闭）")
    sync_cron: constr(min_length=9, max_length=50) = Field("*/5 * * * *", description="投影同步 Cron")
    pilot_dept_codes: list[str] = Field(default_factory=list, description="试点科室编码白名单（空=拦截全院同步）")
    target_schema: str = Field("jhemr", description="投影表 schema（仅允许安全标识符）")
    target_table: str = Field("ai_mrzk_reminder_projection", description="投影表表名（硬编码白名单）")
    max_summary_chars: int = Field(150, ge=20, le=300, description="摘要列最大字符数（DDL 300 字符余量）")
    batch_limit: int = Field(200, ge=1, le=1000, description="单轮同步最大行数")

    @field_validator('sync_cron')
    @classmethod
    def validate_cron(cls, v):
        """验证 Cron 表达式为 5 段格式（与 SchedulerConfig 同口径）。"""
        parts = v.strip().split()
        if len(parts) != 5:
            raise ValueError("Cron表达式必须包含5个部分: 分 时 日 月 周")
        return v


class QCFeedbackHistoryItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    old_status: str
    new_status: str
    changed_by: int
    change_reason: str
    changed_at: datetime

class QCFeedbackItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    push_log_id: int
    dept_id: int
    severity: str
    status: str
    assigned_to: Optional[int] = None
    feedback_text: str
    is_viewed: bool = False
    viewed_at: Optional[datetime] = None
    view_count: int = 0
    rectification_clicked: bool = False
    rectification_clicked_at: Optional[datetime] = None
    suppress_ai_push: bool = False
    rectification_text: str = ""
    rectification_date: Optional[datetime] = None
    created_by: int
    created_at: datetime
    updated_at: datetime
    # ==== 068 WP01：高危整改复核状态机展示字段（带安全默认值，不破坏旧调用方）====
    recheck_required: bool = False
    recheck_status: str = ""
    recheck_status_label: str = ""
    source_edit_detected_at: Optional[datetime] = None
    recheck_push_log_id: Optional[int] = None
    recheck_attempts: int = 0
    last_recheck_at: Optional[datetime] = None

    @field_validator('rectification_text', mode='before')
    @classmethod
    def normalize_rectification_text(cls, v):
        return "" if v is None else str(v)

    @field_validator('recheck_status', 'recheck_status_label', mode='before')
    @classmethod
    def normalize_recheck_status(cls, v):
        """历史行 NULL 兜底为空串（Oracle 空串即 NULL）。"""
        return "" if v is None else str(v)

class QCFeedbackDetail(QCFeedbackItem):
    history: List[QCFeedbackHistoryItem] = Field(default_factory=list)


class QCFeedbackListResponse(BaseModel):
    total: int
    page: int
    limit: int
    items: List[QCFeedbackItem]
    stats: Optional[dict] = None  # 统计信息


class QCFeedbackStats(BaseModel):
    total: int = 0
    high: int = 0
    medium: int = 0
    low: int = 0
    viewed: int = 0
    rectification_clicked: int = 0
    suppressed: int = 0
    pending: int = 0
    acknowledged: int = 0
    rectified: int = 0
    closed: int = 0


class QCFeedbackConfirmRequest(BaseModel):
    action: constr(pattern=r"^(acknowledged|closed)$") = Field("acknowledged", description="确认动作：acknowledged=确认待跟进，closed=确认无问题并关闭")
    review_comment: str = Field("", description="科室反馈/确认说明")


class QCFeedbackBulkDeleteRequest(BaseModel):
    log_ids: List[int] = Field(..., min_length=1, max_length=1000, description="待从质控反馈中心删除的日志ID")


class QCFeedbackCaseItem(BaseModel):
    log_id: int
    feedback_id: Optional[int] = None
    dept_id: Optional[int] = None
    dept_name: str = ""
    audit_type_code: str = ""
    audit_type_name: str = ""
    patient_id: str
    patient_name: str = ""
    admission_no: str = ""
    query_date: str
    push_time: datetime
    severity: str = ""
    risk_score: int = 0
    overall_conclusion: str = ""
    overall_qc_summary: str = ""
    alert_level: str = ""
    closure_hours: int = 0
    push_strategy: str = ""
    outcome_bucket: str = ""
    issue_count: int = 0
    focus_items: List[str] = Field(default_factory=list)
    feedback_status: str = "pending"
    feedback_text: str = ""
    reviewed_by: Optional[str] = ""
    reviewed_at: Optional[datetime] = None
    admission_date: str = ""
    discharge_date: str = ""
    admission_diagnosis: str = ""
    is_discharged: str = ""
    admission_dept_name: str = ""
    discharge_dept_name: str = ""
    discharge_main_diagnosis: str = ""
    surgery: str = ""
    id_card: str = ""
    address: str = ""
    phone: str = ""


class QCFeedbackCaseDetail(QCFeedbackCaseItem):
    dimensions: List[AuditDimensionItem] = Field(default_factory=list)
    feedback: Optional[QCFeedbackDetail] = None
    mr_text: Optional[str] = ""          # 推送的原始病历文书与护理记录
    medical_documents_text: Optional[str] = ""
    nursing_records_text: Optional[str] = ""


class QCFeedbackCaseListResponse(BaseModel):
    total: int
    page: int
    limit: int
    items: List[QCFeedbackCaseItem]
    stats: Optional[dict] = None


# ---- 导出审计日志 ----
class ExportAuditLogItem(BaseModel):
    """导出审计日志条目"""
    model_config = ConfigDict(from_attributes=True)

    id: int
    export_time: datetime
    user_id: int
    username: str
    export_type: str
    export_format: str
    filter_criteria: str = ""
    record_count: int = 0
    ip_address: str = ""
    user_agent: str = ""
    status: str
    error_msg: str = ""

class ExportAuditLogListResponse(BaseModel):
    """导出审计日志列表响应"""
    total: int
    page: int
    limit: int
    items: List[ExportAuditLogItem]
