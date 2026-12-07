/**
 * 068 WP04：高危定向复核状态 UI 测试。
 * 覆盖（PROMPT-WP04 S4.2）：
 * 1. 全部 8 个 recheck_status 均有准确中文标签、零英文键回退（未知键/空值返回空串）；
 * 2. 语义色映射（成功绿 / 进行蓝 / 待修改琥珀 / 警示红）；
 * 3. 权限显隐契约：普通医生无豁免按钮、admin/approve_feedback 可见（组件源码守卫 +
 *    canWaive 逻辑口径）；豁免理由 <4 字被 inputPattern 拦截（源码守卫）；
 * 4. 配置只读面板：high_risk_recheck / jhemr_projection 展示字段与 config.json.template
 *    键集合完全一致（无损：面板纯只读、无保存路径、输入对象零变异）；
 * 5. H5 整改分流提示契约（aiFeedback rectified + recheck_queued 中文 Toast 与即时徽标）。
 */
import { describe, expect, it } from 'vitest'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import {
  RECHECK_STATUS_LABELS,
  recheckJobStatusLabel,
  recheckStatusLabel,
  recheckStatusTone,
  recheckTriggerLabel,
} from '@/utils/patient-qc-contracts'
import {
  HIGH_RISK_RECHECK_DISPLAY_FIELDS,
  JHEMR_PROJECTION_DISPLAY_FIELDS,
  readonlyConfigDisplayRows,
} from '@/utils/config-contracts'
import detailSource from '@/features/quality/components/PatientQcDetailView.vue?raw'
import feedbackPageSource from '@/features/closure/FeedbackPage.vue?raw'
import configPageSource from '@/features/governance/ConfigPage.vue?raw'

const ROOT = resolve(process.cwd(), '..')
const TEMPLATE_PATH = resolve(ROOT, 'config', 'config.json.template')
const h5JsSource = readFileSync(resolve(ROOT, 'static', 'scripts', 'mobile', 'timeliness_h5.js'), 'utf-8')

describe('recheckStatusLabel：8 状态中文标签与零英文键回退', () => {
  it('全部 8 个 recheck_status 与 PROMPT-00 §四中文契约一字不差', () => {
    expect(Object.keys(RECHECK_STATUS_LABELS).sort()).toEqual([
      'awaiting_edit', 'edit_detected', 'manual_waived', 'recheck_failed', 'recheck_passed',
      'recheck_queued', 'recheck_running', 'recheck_still_high',
    ].sort())
    expect(recheckStatusLabel('awaiting_edit')).toBe('待修改病历')
    expect(recheckStatusLabel('edit_detected')).toBe('检测到修改·待复核')
    expect(recheckStatusLabel('recheck_queued')).toBe('已提交整改·待AI复核')
    expect(recheckStatusLabel('recheck_running')).toBe('AI复核中')
    expect(recheckStatusLabel('recheck_passed')).toBe('AI复核通过·已结案')
    expect(recheckStatusLabel('recheck_still_high')).toBe('复核仍高危·需继续整改')
    expect(recheckStatusLabel('manual_waived')).toBe('质控科人工豁免')
    expect(recheckStatusLabel('recheck_failed')).toBe('复核异常·待重试')
  })

  it('空值与未知键返回空串（严禁英文枚举键裸露）', () => {
    expect(recheckStatusLabel('')).toBe('')
    expect(recheckStatusLabel(null)).toBe('')
    expect(recheckStatusLabel(undefined)).toBe('')
    expect(recheckStatusLabel('some_unknown_key')).toBe('')
    // 后端兜底「原样返回未知键」的值到前端后也不会泄漏英文
    expect(recheckStatusLabel('recheck_queued ')).toBe('已提交整改·待AI复核')
  })
})

describe('recheckStatusTone：语义色映射', () => {
  it('成功绿 / 进行蓝 / 待修改琥珀 / 警示红；未知返回空串', () => {
    expect(recheckStatusTone('recheck_passed')).toBe('success')
    expect(recheckStatusTone('manual_waived')).toBe('success')
    expect(recheckStatusTone('recheck_queued')).toBe('info')
    expect(recheckStatusTone('recheck_running')).toBe('info')
    expect(recheckStatusTone('edit_detected')).toBe('info')
    expect(recheckStatusTone('awaiting_edit')).toBe('warning')
    expect(recheckStatusTone('recheck_still_high')).toBe('danger')
    expect(recheckStatusTone('recheck_failed')).toBe('danger')
    expect(recheckStatusTone('unknown')).toBe('')
    expect(recheckStatusTone('')).toBe('')
  })
})

describe('复核记录时间线中文化', () => {
  it('触发来源与任务状态全中文，未知键返回空串', () => {
    expect(recheckTriggerLabel('doctor_claim')).toBe('医生申请复核')
    expect(recheckTriggerLabel('emr_edit_poll')).toBe('病历修改自动探测')
    expect(recheckTriggerLabel('manual_admin')).toBe('质控科手动触发')
    expect(recheckTriggerLabel('other')).toBe('')
    expect(recheckJobStatusLabel('pending')).toBe('排队中')
    expect(recheckJobStatusLabel('debouncing')).toBe('防抖等待中')
    expect(recheckJobStatusLabel('passed')).toBe('复核通过')
    expect(recheckJobStatusLabel('still_high')).toBe('复核仍高危')
    expect(recheckJobStatusLabel('skipped_unchanged')).toBe('内容未变化·已跳过')
    expect(recheckJobStatusLabel('skipped_quota')).toBe('超出当日配额')
    expect(recheckJobStatusLabel('whatever')).toBe('')
  })
})

describe('豁免权限显隐与理由校验契约（源码守卫）', () => {
  it('豁免按钮仅 admin / approve_feedback 可见（两个页面一致）', () => {
    for (const source of [detailSource, feedbackPageSource]) {
      expect(source).toContain("role === 'admin'")
      expect(source).toContain("includes('approve_feedback')")
      expect(source).toContain('v-if="canWaiveRecheck"')
    }
  })

  it('豁免理由 <4 字被拦截（inputPattern /\\S{4,} + 中文错误提示）', () => {
    for (const source of [detailSource, feedbackPageSource]) {
      expect(source).toContain('inputPattern: /\\S{4,}/')
      expect(source).toContain('豁免理由至少 4 个字')
      expect(source).toContain('质控科人工豁免')
    }
  })

  it('申请立即复核走 /recheck-now 且带防连点 loading；复核记录走 /recheck-jobs', () => {
    expect(detailSource).toContain('/recheck-now')
    expect(detailSource).toContain('/recheck-jobs')
    expect(detailSource).toContain('recheckBusy')
    expect(feedbackPageSource).toContain('/recheck-now')
    expect(feedbackPageSource).toContain('/recheck-jobs')
  })

  it('高危问题提交整改后按 recheck_queued 区分中文提示（067 教训防「随便点已整改即消失」误解）', () => {
    expect(detailSource).toContain('整改说明已提交，高危问题已进入 AI 定向复核队列（复核通过后自动结案）')
    expect(detailSource).toContain('整改已登记')
  })
})

describe('配置只读面板：与 config.json.template 键集合无损对齐', () => {
  it('high_risk_recheck 展示字段与模板键一一对应（不多不少）', () => {
    const template = JSON.parse(readFileSync(TEMPLATE_PATH, 'utf-8')) as Record<string, Record<string, unknown>>
    const templateKeys = Object.keys(template.high_risk_recheck || {}).sort()
    const displayKeys = HIGH_RISK_RECHECK_DISPLAY_FIELDS.map((f) => f.key).sort()
    expect(displayKeys).toEqual(templateKeys)
  })

  it('jhemr_projection 展示字段与模板键一一对应（不多不少）', () => {
    const template = JSON.parse(readFileSync(TEMPLATE_PATH, 'utf-8')) as Record<string, Record<string, unknown>>
    const templateKeys = Object.keys(template.jhemr_projection || {}).sort()
    const displayKeys = JHEMR_PROJECTION_DISPLAY_FIELDS.map((f) => f.key).sort()
    expect(displayKeys).toEqual(templateKeys)
  })

  it('readonlyConfigDisplayRows 纯函数零变异（输入对象深比较不变 → 无损往返）', () => {
    const section = {
      enabled: false,
      sync_cron: '*/5 * * * *',
      pilot_dept_codes: ['XNK', 'HNK'],
      max_summary_chars: 150,
      target_table: 'ai_mrzk_reminder_projection',
    }
    const snapshot = JSON.stringify(section)
    const rows = readonlyConfigDisplayRows(section, JHEMR_PROJECTION_DISPLAY_FIELDS)
    expect(JSON.stringify(section)).toBe(snapshot) // 输入未被修改
    const byKey = Object.fromEntries(rows.map((r) => [r.key, r.value_text]))
    expect(byKey.enabled).toBe('已关闭')
    expect(byKey.pilot_dept_codes).toBe('XNK、HNK')
    expect(byKey.max_summary_chars).toBe('150')
    expect(byKey.batch_limit).toBe('（未配置，按默认值运行）')
  })

  it('配置页为纯只读面板：无保存按钮、无写回端点', () => {
    expect(configPageSource).toContain('高危复核与提醒')
    expect(configPageSource).toContain('只读说明')
    // 该页签不得出现任何保存动作（零写回 → 天然无损往返）
    const paneStart = configPageSource.indexOf('name="high_risk_recheck"')
    const paneEnd = configPageSource.indexOf('</el-tabs>', paneStart)
    const pane = configPageSource.slice(paneStart, paneEnd)
    expect(pane).not.toContain('saveSection')
    expect(pane).not.toContain('apiPost')
  })
})

describe('企微 H5 整改分流提示契约（源码守卫，严格 CSP 兼容）', () => {
  it('rectified + recheck_queued 时中文 Toast 与即时徽标；非复核路径保持原提示', () => {
    expect(h5JsSource).toContain('已提交整改，高危问题待 AI 复核通过后结案')
    expect(h5JsSource).toContain('aiRecheckNotes')
    expect(h5JsSource).toContain("action === 'rectified' && r.recheck_queued")
    expect(h5JsSource).toContain("r.recheck_status_label || '已提交整改·待AI复核'")
  })
})
