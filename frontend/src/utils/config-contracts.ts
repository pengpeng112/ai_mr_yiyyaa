export function omitBlankSecret(body: Record<string, unknown>, key: string): Record<string, unknown> {
  const result = { ...body }
  if (!String(result[key] || '').trim()) delete result[key]
  return result
}

export function parseNotifyConfig(text: string): Record<string, unknown> {
  const value: unknown = JSON.parse(text)
  if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error('通知渠道 config 必须是 JSON 对象')
  return value as Record<string, unknown>
}

export function parseDeptCandidates(value: unknown): string[] {
  if (Array.isArray(value)) return value.map(String).filter(Boolean)
  if (!value || typeof value !== 'object') return []
  const record = value as Record<string, unknown>
  const list = record.departments ?? record.items
  return Array.isArray(list) ? list.map(String).filter(Boolean) : []
}

export function buildDifyTargetPayload(target: Record<string, any>, originalName?: string): Record<string, unknown> {
  if (originalName && originalName !== target.name && target.has_secret && !target.api_key.trim()) {
    throw new Error(`节点“${originalName}”已配置密钥，改名时必须输入新密钥，否则会丢失密钥`)
  }
  const body: Record<string, unknown> = { name: target.name, base_url: target.base_url, timeout_seconds: target.timeout_seconds, weight: target.weight, enabled: target.enabled }
  if (target.api_key.trim()) body.api_key = target.api_key.trim()
  return body
}

export function buildRelayConfigBody(input: { enabled: boolean; base_url: string; endpoint: string; secret_key: string; timeout_seconds: number; severity_levels: string[]; source: string; max_retry: number; retry_backoff_seconds: number; alert_dept_filter: string[] }): Record<string, unknown> {
  const body: Record<string, unknown> = { enabled: input.enabled, endpoint: input.endpoint, timeout_seconds: input.timeout_seconds, severity_levels: input.severity_levels, source: input.source, max_retry: input.max_retry, retry_backoff_seconds: input.retry_backoff_seconds, alert_dept_filter: input.alert_dept_filter }
  if (input.base_url.trim()) body.base_url = input.base_url.trim()
  if (input.secret_key.trim()) body.secret_key = input.secret_key.trim()
  return body
}

// ── 068 WP04：高危复核与 177 投影配置段只读展示（PROMPT-00 §三 事实源；只读面板零写回） ──

/** high_risk_recheck 配置段展示行定义（key 与 config.json.template 一一对应）。 */
export const HIGH_RISK_RECHECK_DISPLAY_FIELDS: Array<{ key: string; label: string; kind: 'switch' | 'number' | 'cron'; default_text: string; remark: string }> = [
  { key: 'enabled', label: '高危定向 AI 复跑总开关', kind: 'switch', default_text: 'false（关闭）', remark: '开启后高危问题「已整改」不再直接结案，须 AI 定向复核通过才自动结案' },
  { key: 'emr_poll_enabled', label: 'EMR 病历修改只读轮询开关', kind: 'switch', default_text: 'false（关闭）', remark: '开启后定时只读扫描 EMR 文书修改时间，自动为未闭环高危入队复核' },
  { key: 'poll_cron', label: 'EMR 修改探测周期', kind: 'cron', default_text: '*/10 * * * *（每 10 分钟）', remark: '5 段 Cron；仅 emr_poll_enabled 开启时生效' },
  { key: 'scan_discharge_window_days', label: '出院后扫描窗口天数', kind: 'number', default_text: '14 天', remark: '仅扫描窗口内的高危推送，防历史陈旧病例反复入队' },
  { key: 'worker_cron', label: '复跑队列消费周期', kind: 'cron', default_text: '*/2 * * * *（每 2 分钟）', remark: '5 段 Cron；仅总开关开启时生效' },
  { key: 'debounce_minutes', label: '病历修改后防抖等待', kind: 'number', default_text: '15 分钟', remark: '探测到修改后静默观察期，避免医生编辑中途触发复跑' },
  { key: 'signed_debounce_minutes', label: '已首签文书缩短防抖', kind: 'number', default_text: '3 分钟', remark: '检测到新签署文书时缩短等待' },
  { key: 'doctor_claim_debounce_minutes', label: '医生申请复核防抖', kind: 'number', default_text: '1 分钟', remark: '医生主动点「申请复核」后的最快执行等待' },
  { key: 'cooldown_minutes', label: '同病例两次复跑冷却', kind: 'number', default_text: '30 分钟', remark: '两次真实 AI 复跑最小间隔；质控科手动触发可绕过' },
  { key: 'max_daily_rechecks_per_case', label: '单病例每日复跑上限', kind: 'number', default_text: '3 次', remark: '超出后当日转人工复核，次日再试' },
  { key: 'max_jobs_per_tick', label: '每轮消费任务上限', kind: 'number', default_text: '10 个', remark: '防止集中编辑打爆 AI 节点（硬上限 50）' },
  { key: 'suppress_ai_push_on_pass', label: '复核通过后抑制后续 AI 推送', kind: 'switch', default_text: 'true（开启）', remark: '复核通过自动结案后不再对同问题重复推送' },
  { key: 'require_content_change_for_doctor_claim', label: '医生申请复核要求病历实质变更', kind: 'switch', default_text: 'true（开启）', remark: '开启后病历内容指纹未变化时零 AI 消耗直接跳过' },
]

/** jhemr_projection 配置段展示行定义（无厂商 177 投影同步；默认关闭）。 */
export const JHEMR_PROJECTION_DISPLAY_FIELDS: Array<{ key: string; label: string; kind: 'switch' | 'number' | 'cron' | 'text' | 'list'; default_text: string; remark: string }> = [
  { key: 'enabled', label: '177 投影表受控同步总开关', kind: 'switch', default_text: 'false（关闭）', remark: '开启后按周期把未闭环提醒 UPSERT 到 177 投影表（三重门禁保护）' },
  { key: 'sync_cron', label: '投影同步周期', kind: 'cron', default_text: '*/5 * * * *（每 5 分钟）', remark: '5 段 Cron；仅总开关开启时注册调度' },
  { key: 'pilot_dept_codes', label: '试点科室编码白名单', kind: 'list', default_text: '[]（空=拦截同步）', remark: '空列表时非演练同步一律被门禁拦截，防意外全院写爆' },
  { key: 'target_schema', label: '投影表 Schema', kind: 'text', default_text: 'jhemr', remark: '固定白名单，严禁改指向嘉和业务表' },
  { key: 'target_table', label: '投影表表名', kind: 'text', default_text: 'ai_mrzk_reminder_projection', remark: '硬编码白名单表；建表与授权 SQL 见 scripts/sql/ 068 脚本包' },
  { key: 'max_summary_chars', label: '弹窗摘要字数上限', kind: 'number', default_text: '150 字', remark: '摘要仅含质控类型与维度名，不含患者隐私' },
  { key: 'batch_limit', label: '单轮同步最大行数', kind: 'number', default_text: '200 行', remark: '每轮 UPSERT 行数上限' },
]

/**
 * 把配置段渲染为只读展示行（纯函数：不修改入参，天然无损往返——面板无保存路径）。
 * 返回 [{ key, label, value_text }]；布尔 → 已开启/已关闭；数组 → 顿号连接或（空）。
 */
export function readonlyConfigDisplayRows(
  section: Record<string, unknown> | undefined,
  fields: Array<{ key: string; label: string }>,
): Array<{ key: string; label: string; value_text: string }> {
  const source = section && typeof section === 'object' ? section : {}
  return fields.map((field) => {
    const raw = source[field.key]
    let valueText: string
    if (typeof raw === 'boolean') valueText = raw ? '已开启' : '已关闭'
    else if (raw === null || raw === undefined || raw === '') valueText = '（未配置，按默认值运行）'
    else if (Array.isArray(raw)) valueText = raw.length ? raw.map((item) => String(item)).join('、') : '（空）'
    else valueText = String(raw)
    return { key: field.key, label: field.label, value_text: valueText }
  })
}
