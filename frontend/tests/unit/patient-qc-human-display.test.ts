/**
 * 065 WP-03：PC 端 AI 质控展示人性化升级测试。
 * 覆盖：resolveEvidenceLabels 全 7 类映射 + extra.source_labels 覆盖 + 默认回退；
 * splitIssueHeadline 冲突标签拆分与机器词清理；buildFocusBulletPoints 高危优先与截断；
 * PatientQcDetailView.vue 源码契约（行动卡速览 / 动态双栏标题 / 长证据折叠 / 整改条）。
 */
import { describe, expect, it } from 'vitest'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import {
  buildFocusBulletPoints,
  cleanDisplayText,
  isLongEvidenceText,
  resolveEvidenceLabels,
  splitIssueHeadline,
} from '@/utils/patient-qc-contracts'
import detailSource from '@/features/quality/components/PatientQcDetailView.vue?raw'
import qcPageSource from '@/features/quality/PatientQcPage.vue?raw'
import auditTypesPageSource from '@/features/governance/AuditTypesPage.vue?raw'

const detailPath = resolve(process.cwd(), 'src/features/quality/components/PatientQcDetailView.vue')
const detailRaw = readFileSync(detailPath, 'utf-8')

describe('resolveEvidenceLabels：7 类目录映射 + source_labels 覆盖 + 默认回退', () => {
  it('全部 7 类 audit_type_code 返回与 qc_audit_catalog.json evidence_labels 一致的双栏标题', () => {
    expect(resolveEvidenceLabels('orders_vs_progress_nursing')).toEqual({
      left: 'HIS 有效医嘱', right: '病程 / 护理 / 过敏史',
    })
    expect(resolveEvidenceLabels('progress_vs_nursing')).toEqual({ left: '病程记录', right: '护理记录' })
    expect(resolveEvidenceLabels('jyjc_vs_bcnursing')).toEqual({ left: '检验检查报告', right: '病程与护理记录' })
    expect(resolveEvidenceLabels('admission_vs_first_progress')).toEqual({ left: '入院记录', right: '首次病程记录' })
    expect(resolveEvidenceLabels('discharge_vs_frontpage')).toEqual({ left: '首次病程记录', right: '出院记录' })
    expect(resolveEvidenceLabels('surgery_chain')).toEqual({ left: '术前小结与手术记录', right: '术后首次病程' })
    expect(resolveEvidenceLabels('syssvsscbc')).toEqual({ left: '病案首页手术信息', right: '术后首次病程记录' })
  })

  it('extra.source_labels（a/b）优先于目录映射；兼容 left/right 拼写', () => {
    expect(resolveEvidenceLabels('progress_vs_nursing', { source_labels: { a: '医嘱单', b: '执行单' } }))
      .toEqual({ left: '医嘱单', right: '执行单' })
    expect(resolveEvidenceLabels('progress_vs_nursing', { source_labels: { left: '左A', right: '右B' } }))
      .toEqual({ left: '左A', right: '右B' })
    // a/b 缺一侧时回退目录映射
    expect(resolveEvidenceLabels('progress_vs_nursing', { source_labels: { a: '只有左' } }))
      .toEqual({ left: '病程记录', right: '护理记录' })
  })

  it('未知类型与空输入严格回退默认文案（既有单测硬断言字面量）', () => {
    expect(resolveEvidenceLabels('unknown_code')).toEqual({
      left: '病历 / 医嘱摘录', right: '佐证材料（护理 / 检验 / 手术）',
    })
    expect(resolveEvidenceLabels('', undefined)).toEqual({
      left: '病历 / 医嘱摘录', right: '佐证材料（护理 / 检验 / 手术）',
    })
    // 组件源码保留默认回退常量（patient-qc-detail-view.test.ts 硬断言）
    expect(detailRaw).toContain("FALLBACK_EVIDENCE_LEFT = '病历 / 医嘱摘录'")
    expect(detailRaw).toContain("FALLBACK_EVIDENCE_RIGHT = '佐证材料（护理 / 检验 / 手术）'")
  })
})

describe('splitIssueHeadline：冲突标签拆分 + 机器词清理', () => {
  it('【冲突标签】前缀拆为 tag + body', () => {
    const result = splitIssueHeadline('【过敏用药冲突】登记青霉素过敏但仍执行青霉素钠')
    expect(result.tag).toBe('过敏用药冲突')
    expect(result.body).toBe('登记青霉素过敏但仍执行青霉素钠')
  })

  it('无标签文本返回空 tag；机器词被清理且业务内容保留', () => {
    expect(splitIssueHeadline('病程与护理记录描述不一致').tag).toBe('')
    const cleaned = splitIssueHeadline('【护理级别】status=warn high_eligible 病程一级护理，护理记录三级护理')
    expect(cleaned.tag).toBe('护理级别')
    expect(cleaned.body).not.toContain('status=warn')
    expect(cleaned.body).not.toContain('high_eligible')
    expect(cleaned.body).toContain('病程一级护理，护理记录三级护理')
    expect(cleanDisplayText('alert_level=red push_strategy 结论文本')).not.toContain('alert_level')
    expect(cleanDisplayText('')).toBe('')
    expect(cleanDisplayText(null)).toBe('')
  })
})

describe('buildFocusBulletPoints：高危优先排序与截断', () => {
  const issues = [
    { push_log_id: 7, dimension_code: 'timeline', dimension_name: '时间逻辑', severity: 'low', issue_summary: '低危问题' },
    { push_log_id: 8, dimension_code: 'nursing', dimension_name: '护理级别', severity: 'medium', issue_summary: '【护理级别不一致】一级 vs 三级' },
    { push_log_id: 9, dimension_code: 'allergy', dimension_name: '过敏用药', severity: 'high', issue_summary: '【过敏用药冲突】青霉素过敏仍执行' },
    { push_log_id: 10, dimension_code: 'd4', dimension_name: '维度四', severity: 'medium', issue_summary: '中危问题二' },
  ]

  it('高危排首位、仅取高/中危、默认最多 3 条', () => {
    const bullets = buildFocusBulletPoints(issues)
    expect(bullets).toHaveLength(3)
    expect(bullets[0].severity).toBe('high')
    expect(bullets[0].dim).toBe('过敏用药')
    expect(bullets[1].severity).toBe('medium')
    expect(bullets.every((b) => ['high', 'medium'].includes(b.severity))).toBe(true)
  })

  it('maxItems 生效、key 含 push_log_id 与维度码、长文本截断至 60 字', () => {
    expect(buildFocusBulletPoints(issues, 1)).toHaveLength(1)
    const [first] = buildFocusBulletPoints(issues, 1)
    expect(first.key).toBe('9-allergy')
    const longIssue = [{
      push_log_id: 11, dimension_code: 'long', dimension_name: '长文本维度', severity: 'high',
      issue_summary: `【超长】${'很长的冲突描述'.repeat(30)}`,
    }]
    const [longBullet] = buildFocusBulletPoints(longIssue)
    expect(longBullet.text.length).toBeLessThanOrEqual(61)
    expect(longBullet.text.endsWith('…')).toBe(true)
  })

  it('tag-only 文本回退 tag 作为要点内容', () => {
    const [bullet] = buildFocusBulletPoints([{
      push_log_id: 12, dimension_code: 't', dimension_name: '维度', severity: 'high',
      issue_summary: '【只有标签】',
    }])
    expect(bullet.text).toBe('只有标签')
  })
})

describe('isLongEvidenceText：长证据折叠判定', () => {
  it('超过 6 行或 320 字需要折叠；短文本不折叠', () => {
    expect(isLongEvidenceText('09:00 病程：一级护理')).toBe(false)
    expect(isLongEvidenceText(Array.from({ length: 7 }, (_, i) => `第${i}行`).join('\n'))).toBe(true)
    expect(isLongEvidenceText('长'.repeat(321))).toBe(true)
    expect(isLongEvidenceText('')).toBe(false)
  })
})

describe('PatientQcDetailView.vue 源码契约：临床行动卡与高可读问题卡', () => {
  it('区块 2 行动卡：核心问题速览 + 点击定位 + 安心条', () => {
    expect(detailRaw).toContain('focus-bullets')
    expect(detailRaw).toContain('核心问题速览（点击定位）')
    expect(detailRaw).toContain('scrollToIssue')
    expect(detailRaw).toContain('issue-flash')
    expect(detailRaw).toContain('buildFocusBulletPoints(allIssues.value, 3)')
    expect(detailRaw).toContain('isAllClear')
    expect(detailRaw).toContain('本次核查未发现中高危矛盾，整体书写一致')
  })

  it('区块 3 动态双栏标题（evLabels）与冲突胶囊渲染', () => {
    expect(detailRaw).toContain('evLabels(issue).left')
    expect(detailRaw).toContain('evLabels(issue).right')
    expect(detailRaw).toContain('resolveEvidenceLabels')
    expect(detailRaw).toContain('headline(issue).tag')
    expect(detailRaw).toContain('issue-headline-tag')
    // 机器词清理应用于整改建议（cleanDisplayText）
    expect(detailRaw).toContain('cleanDisplayText(issue.recommendation)')
  })

  it('区块 3 长证据折叠（展开全文/收起）与 6 行 clamp', () => {
    expect(detailRaw).toContain("isExpanded(issue, 'medical')")
    expect(detailRaw).toContain('展开全文')
    expect(detailRaw).toContain('ev-clamped')
    expect(detailRaw).toContain('isLongEvidenceText')
  })

  it('WP-05R P1-5 定位修复：scrollToIssue 将 bullet.key 映射为 issue-card-${key} 查找 DOM 并设置 flashKey', () => {
    // bullet.key（`${push_log_id}-${dimension_code}`）无前缀 → 自动补 `issue-card-` 前缀；已带前缀 → 原样
    expect(detailRaw).toContain("key.startsWith('issue-card-') ? key : `issue-card-${key}`")
    expect(detailRaw).toContain('document.getElementById(domId) || document.getElementById(key)')
    // 闪烁 key 与卡片 DOM ID 对齐（修复前 flashKey=bullet.key 与 issueDomKey 恒不匹配，点击无高亮）
    expect(detailRaw).toContain('flashKey.value = domId')
    expect(detailRaw).toContain("if (flashKey.value === domId) flashKey.value = ''")
    // focus 视图未渲染目标卡时自动切「查看全部维度」后重试定位
    expect(detailRaw).toContain("issueMode.value = 'all'")
    expect(detailRaw).toContain('nextTick(() => scrollToIssue(key))')
  })
})

describe('列表页与规则中心：高危行标识 + 第 7 类 builder 中文徽标', () => {
  it('PatientQcPage：高危行红色标识条（row-class-name）', () => {
    expect(qcPageSource).toContain('patientRowClass')
    expect(qcPageSource).toContain('pq-high-row')
    expect(qcPageSource).toContain('Number(row.high_count) > 0')
  })

  it('AuditTypesPage：builder 中文徽标映射含 orders_progress_nursing', () => {
    expect(auditTypesPageSource).toContain('BUILDER_LABELS')
    expect(auditTypesPageSource).toContain('orders_progress_nursing: \'医嘱与病程及护理结构化降噪\'')
    expect(auditTypesPageSource).toContain('builderLabel(row)')
  })
})
