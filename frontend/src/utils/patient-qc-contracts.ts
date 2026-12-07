/** 患者质控导出可下发的筛选字段（不含 page/limit/source/log_id 等页面元信息） */
export const PATIENT_QC_EXPORT_FILTER_KEYS = [
  'patient_id',
  'patient_name',
  'admission_no',
  'visit_number',
  'dept',
  'discharge_dept_name',
  'severity',
  'status',
  'date_from',
  'date_to',
  'audit_type_code',
] as const

export type PatientQcExportFilterKey = (typeof PATIENT_QC_EXPORT_FILTER_KEYS)[number]

/**
 * 将当前筛选整理为导出 query 参数：
 * - 不发送空字符串
 * - 不携带 page / limit / source / log_id
 */
export function buildPatientQcExportParams(
  filters: Record<string, unknown>,
): Record<string, string> {
  const params: Record<string, string> = {}
  for (const key of PATIENT_QC_EXPORT_FILTER_KEYS) {
    const raw = filters[key]
    if (raw == null) continue
    const value = String(raw).trim()
    if (!value) continue
    params[key] = value
  }
  return params
}

export function normalizePushLogId(log: Record<string, unknown>): number | null { const value = log.push_log_id ?? log.id; const n = Number(value); return Number.isSafeInteger(n) && n > 0 ? n : null }
export function feedbackInfo(log: Record<string, any>) { const fb = (log.feedback && typeof log.feedback === 'object' ? log.feedback : {}) as Record<string, any>; return { status: String(fb.status || log.feedback_status || 'pending'), feedback_text: String(fb.feedback_text || ''), assigned_to_name: String(fb.assigned_to_name || '') } }
export function canQuickAction(status: string) { return !['rectified', 'closed'].includes(String(status || '').trim().toLowerCase()) }
export function diagnosisValue(patient: Record<string, unknown>) { return String(patient.discharge_main_diagnosis ?? patient.discharge_diagnosis ?? '') }
export function formatEvidence(value: unknown): string { if (value == null || value === '') return ''; if (typeof value === 'string') return value; try { return JSON.stringify(value, null, 2) } catch { return String(value) } }
export function hasEvidence(value: unknown): boolean { if (value == null || value === '') return false; if (Array.isArray(value)) return value.length > 0; if (typeof value === 'object') return Object.keys(value as object).length > 0; return String(value).trim().length > 0 }

// ── 065 WP-03：人话展示辅助（动态双栏标签 / 冲突前缀拆分 / 机器词兜底清理） ──

/** 与后端 app/services/qc_audit_catalog.json 的 evidence_labels 一致的 7 类双栏标题回退表。 */
const AUDIT_EVIDENCE_LABELS: Record<string, { left: string; right: string }> = {
  orders_vs_progress_nursing: { left: 'HIS 有效医嘱', right: '病程 / 护理 / 过敏史' },
  progress_vs_nursing: { left: '病程记录', right: '护理记录' },
  jyjc_vs_bcnursing: { left: '检验检查报告', right: '病程与护理记录' },
  admission_vs_first_progress: { left: '入院记录', right: '首次病程记录' },
  discharge_vs_frontpage: { left: '首次病程记录', right: '出院记录' },
  surgery_chain: { left: '术前小结与手术记录', right: '术后首次病程' },
  syssvsscbc: { left: '病案首页手术信息', right: '术后首次病程记录' },
}

/**
 * 解析问题卡双栏证据标题：优先 V6.1 门控下发的 extra.source_labels（a/b），
 * 其次按 audit_type_code 回退目录映射，缺省回退通用文案（与既有单测硬断言一致）。
 */
export function resolveEvidenceLabels(
  auditTypeCode?: string,
  extra?: Record<string, unknown>,
): { left: string; right: string } {
  const sourceLabels = (extra && typeof extra === 'object' ? extra.source_labels : null) as
    | Record<string, unknown>
    | null
  if (sourceLabels && typeof sourceLabels === 'object') {
    const left = String(sourceLabels.a ?? sourceLabels.left ?? '').trim()
    const right = String(sourceLabels.b ?? sourceLabels.right ?? '').trim()
    if (left && right) return { left, right }
  }
  const mapped = AUDIT_EVIDENCE_LABELS[String(auditTypeCode || '').trim()]
  if (mapped) return { ...mapped }
  return { left: '病历 / 医嘱摘录', right: '佐证材料（护理 / 检验 / 手术）' }
}

/** 模型偶发泄露的英文机器词（与后端 _sanitize_human_display_text 同族词表）。 */
const MACHINE_TERM_RE =
  /(?:high_eligible|safety_category|dimension_code|status\s*=\s*(?:warn|fail|pass|unknown)|alert_level\s*=\s*(?:red|yellow|blue|gray)|push_strategy|outcome_bucket)/gi

/** 清理展示文本中的机器词并压缩空白。 */
export function cleanDisplayText(value: unknown): string {
  const text = String(value ?? '').trim()
  if (!text) return ''
  return text.replace(MACHINE_TERM_RE, ' ').replace(/\s+/g, ' ').trim()
}

/**
 * 拆分问题要点：V6 统一输出以【冲突标签】开头时拆出醒目前缀胶囊 + 清晰正文；
 * 无标签时返回空 tag。正文先经机器词清理。
 */
export function splitIssueHeadline(text?: string): { tag: string; body: string } {
  const cleaned = cleanDisplayText(text)
  if (!cleaned) return { tag: '', body: '' }
  const match = cleaned.match(/^【([^】]{1,40})】\s*(.*)$/s)
  if (match) {
    return { tag: match[1].trim(), body: match[2].trim() }
  }
  return { tag: '', body: cleaned }
}

export interface FocusBulletPoint {
  key: string
  severity: string
  dim: string
  text: string
}

/**
 * 提取「核心问题速览」要点：高危优先、其次中危，最多 maxItems 条。
 * key 供总体结论区点击滚动定位到对应问题卡。
 */
export function buildFocusBulletPoints(
  issues: Array<Record<string, unknown>>,
  maxItems = 3,
): FocusBulletPoint[] {
  const order: Record<string, number> = { high: 0, medium: 1 }
  const candidates = issues
    .filter((issue) => ['high', 'medium'].includes(String(issue.severity || '')))
    .sort(
      (a, b) =>
        (order[String(a.severity)] ?? 9) - (order[String(b.severity)] ?? 9),
    )
  return candidates.slice(0, Math.max(0, maxItems)).map((issue, index) => {
    const severity = String(issue.severity || '')
    const dim = String(issue.dimension_name || issue.dimension || issue.dimension_code || '质控维度')
    const headline = splitIssueHeadline(
      String(issue.issue_summary || issue.explanation || ''),
    )
    const text = headline.body || headline.tag || '（无问题摘要）'
    return {
      key: `${String(issue.push_log_id ?? 'log')}-${String(issue.dimension_code ?? index)}`,
      severity,
      dim,
      text: text.length > 60 ? `${text.slice(0, 60)}…` : text,
    }
  })
}

/** 证据文本是否需要「展开全文/收起」折叠（超过 6 行或 320 字）。 */
export function isLongEvidenceText(value: unknown): boolean {
  const text = String(value ?? '')
  if (!text.trim()) return false
  return text.split('\n').length > 6 || text.length > 320
}

// ── 068 WP04：高危定向复核状态中文化（与 PROMPT-00 §四 / 后端 high_risk_recheck_policy 同口径） ──

/** 8 个复核状态 → 中文标签（PC 与企微 H5 共用同一口径；空值/未知键返回空串，严禁英文键裸露）。 */
export const RECHECK_STATUS_LABELS: Record<string, string> = {
  awaiting_edit: '待修改病历',
  edit_detected: '检测到修改·待复核',
  recheck_queued: '已提交整改·待AI复核',
  recheck_running: 'AI复核中',
  recheck_passed: 'AI复核通过·已结案',
  recheck_still_high: '复核仍高危·需继续整改',
  manual_waived: '质控科人工豁免',
  recheck_failed: '复核异常·待重试',
}

export type RecheckTone = 'success' | 'info' | 'warning' | 'danger'

/** 复核状态 → 语义色：绿=成功态 / 蓝=进行态 / 琥珀=待修改 / 红=警示态；未知返回空串。 */
export function recheckStatusTone(status: unknown): RecheckTone | '' {
  const key = String(status ?? '').trim()
  if (key === 'recheck_passed' || key === 'manual_waived') return 'success'
  if (key === 'recheck_queued' || key === 'recheck_running' || key === 'edit_detected') return 'info'
  if (key === 'awaiting_edit') return 'warning'
  if (key === 'recheck_still_high' || key === 'recheck_failed') return 'danger'
  return ''
}

/** 复核状态中文标签：仅 8 个已知键返回中文，空值/未知键返回空串（防英文枚举裸露）。 */
export function recheckStatusLabel(status: unknown): string {
  const key = String(status ?? '').trim()
  if (!key) return ''
  return RECHECK_STATUS_LABELS[key] || ''
}

/** 复核触发来源中文名（复核记录时间线用；未知返回空串防英文裸露）。 */
export function recheckTriggerLabel(source: unknown): string {
  const map: Record<string, string> = {
    doctor_claim: '医生申请复核',
    emr_edit_poll: '病历修改自动探测',
    manual_admin: '质控科手动触发',
  }
  return map[String(source ?? '').trim()] || ''
}

/** 复核任务状态中文名（QCRecheckJob.status；未知返回空串防英文裸露）。 */
export function recheckJobStatusLabel(status: unknown): string {
  const map: Record<string, string> = {
    pending: '排队中',
    debouncing: '防抖等待中',
    running: '执行中',
    passed: '复核通过',
    still_high: '复核仍高危',
    failed: '执行失败',
    skipped_quota: '超出当日配额',
    skipped_unchanged: '内容未变化·已跳过',
    cancelled: '已取消',
  }
  return map[String(status ?? '').trim()] || ''
}
