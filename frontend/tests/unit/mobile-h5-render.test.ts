/**
 * 手机端 H5 真实渲染冒烟测试（2026-11-17 转圈根修守护）。
 *
 * 在 jsdom 里加载 vue.global.prod.js + timeliness_h5.js（IIFE 真实执行），
 * stub fetch 序列（ping → empno 免登 → 业务接口），断言 DOM 从 loading 真实
 * 切换到主界面/登录页——守护 mount、Vue.reactive(state) 响应式、免登链路三件套。
 */
import { describe, expect, it, beforeEach } from 'vitest'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'

const ROOT = resolve(process.cwd(), '..')
const vueCode = readFileSync(resolve(ROOT, 'frontend', 'node_modules', 'vue', 'dist', 'vue.global.prod.js'), 'utf-8')
const h5Js = readFileSync(resolve(ROOT, 'static', 'scripts', 'mobile', 'timeliness_h5.js'), 'utf-8')
const h5Html = readFileSync(resolve(ROOT, 'static', 'templates', 'mobile', 'timeliness_h5.html'), 'utf-8')

function appDivFromHtml(html: string): string {
  const m = html.match(/<div id="app"[\s\S]*<\/div>\s*<\/body>/)
  return m ? m[0].replace(/<\/body>[\s\S]*$/, '') : ''
}

type StubRoute = { match: (url: string, init: RequestInit) => boolean; status?: number; body: unknown }

function bootWithFetchStub(routes: StubRoute[]) {
  const calls: { url: string; init: RequestInit }[] = []
  // JSON 响应 stub（形如最小 Response）
  ;(window as any).fetch = ((url: any, init: RequestInit = {}) => {
    const urlText = String(url)
    calls.push({ url: urlText, init })
    const hit = routes.find((r) => r.match(urlText, init))
    const status = hit ? hit.status ?? 200 : 404
    const body = hit ? hit.body : {}
    return Promise.resolve({
      ok: status >= 200 && status < 300,
      status,
      json: async () => body,
    } as any)
  }) as any
  return calls
}

function installEnv(appHtml: string): void {
  document.body.innerHTML = `<div id="app">${appHtml.replace(/^<div id="app"[^>]*>/, '').replace(/<\/div>\s*$/, '')}</div>`
  // 加载 Vue 全局构建（UMD 走 window 分支挂 window.Vue）
  ;(window as any).eval(vueCode)
}

function runH5Script(): void {
  ;(window as any).eval(h5Js)
}

const ROUTES_SUCCESS: StubRoute[] = [
  { match: (u) => u.includes('/ping'), body: { ok: true, service: 'mobile-timeliness' } },
  { match: (u) => u.includes('/login/empno'), body: { access_token: 'his-token-abc', token_type: 'bearer', user: { username: '003966', full_name: '测试医师' }, his_employee: true } },
  { match: (u) => u.includes('/me'), body: { user: { username: '003966', full_name: '测试医师', role: 'his_employee', role_label: '临床员工（HIS 工号直登）', dept_name: '耳鼻喉一科' }, capabilities: { can_approve: false, can_exempt: false, jhemr_write_enabled: false } } },
  { match: (u) => u.includes('/dicts'), body: { departments: [{ code: '040112', name: '耳鼻喉一科' }], monitor_items: [], rules: [] } },
  { match: (u) => u.includes('/overview'), body: { pending_approvals: 2, today_approvals: 1, month_approvals_total: 5, month_approved: 3, month_exempt: 1, month_penalty_amount: 500, in_hosp_overdue: 3, in_hosp_warning: 1, in_hosp_applying: 0, last_scan_at: null, jhemr_write_enabled: false } },
  { match: (u) => u.includes('/events'), body: { total: 1, items: [{ id: 1, event_uid: 'x', rule_code: 'FIRST_COURSE', rule_name: '首次病程', patient_id: 'P1', visit_id: '1', dept_code: '040112', dept_name: '耳鼻喉一科', status: 'OVERDUE', status_label: '已超时未签', remain_text: '已超时 4.2 小时', t0: null, deadline: null, responsible_doctor_id: '', responsible_doctor_name: '' }] } },
  { match: (u) => u.includes('/approvals'), body: { total: 1, items: [{ id: 9, patient_id: 'A1', visit_id: '1', monitor_code: 'JH04.02.002', monitor_label: '首次病程记录', flag: '1', flag_label: '待审批锁定', type: '1', type_label: '草稿审签拦截', apply_user_id: 'u1', apply_user_name: '李医生', apply_reason: '测试', apply_date_time: null, dept_code: '040112', dept_name: '耳鼻喉一科', rule_name: '', penalty_amount: 200, penalty_exempt: false, effective_penalty: 200, approve_channel: null, approve_channel_label: '', apply_user_name2: '' }] } },
  { match: (u) => u.includes('/stats'), body: { summary: { month: '2026-11', total: 4, completed_on_time: 1, completed_late: 0, overdue: 2, warning: 0, pending: 0, on_time_rate: 25, approval_count: 5, approved_unlock_count: 3, exempt_count: 1, penalty_amount_total: 500 }, dept_ranking: [], rule_breakdown: [], doctor_penalties: [] } },
]

const ROUTES_LOGIN_FAIL: StubRoute[] = [
  { match: (u) => u.includes('/ping'), body: { ok: true } },
  { match: (u) => u.includes('/login/empno'), status: 401, body: { detail: 'empno not bound to an active system account' } },
]

async function flushDom(): Promise<void> {
  // 微任务 + 定时器多轮冲刷（启动链全异步）
  for (let i = 0; i < 6; i += 1) {
    await Promise.resolve()
    await new Promise((r) => setTimeout(r, 10))
  }
}

describe('手机端 H5 真实渲染冒烟（转圈根修守护）', () => {
  beforeEach(() => {
    window.localStorage.clear()
    window.history.replaceState(null, '', '/mobile/qc/timeliness?empno=003966')
  })

  it('免登成功：DOM 从 loading 真实切换到主界面（mount + reactive 响应式守护）', async () => {
    installEnv(appDivFromHtml(h5Html))
    const calls = bootWithFetchStub([
      { match: (u, init) => u.endsWith('/me') && !init.headers, status: 403, body: {} },
      ...ROUTES_SUCCESS,
    ])
    runH5Script()

    await flushDom()
    await flushDom()

    const html = document.getElementById('app')?.innerHTML || ''
    expect(html).toContain('待审批锁定')      // KPI 指标带（主界面）
    expect(html).toContain('超时解锁')        // 底部导航
    expect(html).not.toContain('正在连接服务') // loading 已消失
    expect(calls.some(call => call.url.includes('/login/empno'))).toBe(true)
  })

  it('优先使用企微 Cookie，并在 PCCM 与全院间切换', async () => {
    window.history.replaceState(null, '', '/mobile/qc/timeliness')
    window.localStorage.setItem('med_audit_mobile_token', 'stale-session')
    installEnv(appDivFromHtml(h5Html))
    const calls = bootWithFetchStub([
      { match: u => u.endsWith('/dicts'), body: { departments: [{ code: '040112', name: 'PCCM' }], default_dept: '040112', all_hospital: true, monitor_items: [], rules: [] } },
      ...ROUTES_SUCCESS,
    ])
    runH5Script()
    await flushDom()

    for (const path of ['/events?', '/approvals?', '/stats?']) {
      const request = calls.find(call => call.url.includes(path))
      expect(request?.url).toContain('dept=040112')
      expect(request?.init.headers).not.toHaveProperty('Authorization')
    }
    const all = Array.from(document.querySelectorAll('button')).find(button => button.textContent?.trim() === '全院')
    expect(all).toBeDefined()
    all?.click()
    await flushDom()
    expect(calls.filter(call => call.url.includes('/approvals?')).at(-1)?.url).not.toContain('dept=')
  })

  it('免登失败（工号未绑定）：落回手动登录页并显示原因（不白屏不转圈）', async () => {
    installEnv(appDivFromHtml(h5Html))
    bootWithFetchStub(ROUTES_LOGIN_FAIL)
    runH5Script()

    await flushDom()
    await flushDom()

    const html = document.getElementById('app')?.innerHTML || ''
    expect(html).toContain('登录系统')            // 登录视图
    expect(html).toContain('工号免登失败')        // 失败原因
    expect(html).not.toContain('正在连接服务')
  })

  it('源码守卫：state 经 Vue.reactive 包装且 mount 在启动探测之前', () => {
    expect(h5Js).toContain('state = Vue.reactive(state)')
    expect(h5Js.indexOf('Vue.reactive(state)')).toBeLessThan(h5Js.indexOf("APP.mount('#app')"))
    expect(h5Js.indexOf("APP.mount('#app')")).toBeLessThan(h5Js.indexOf('detectBase().then'))
  })

  // ---------- WP-05：企微 H5 零折行样式精修 + AI 质控 Tab ----------

  const h5Css = readFileSync(resolve(ROOT, 'static', 'styles', 'mobile', 'timeliness_h5.css'), 'utf-8')

  it('WP05 CSP 源码守卫：零内联 script、零 on*= 属性、静态资源版本升级 20261203a（068 WP04 同步递增）', () => {
    expect((h5Html.match(/<script(?![^>]*src=)[^>]*>/g) || []).length).toBe(0)
    expect((h5Html.match(/\son[a-z]+\s*=/g) || []).length).toBe(0)
    expect(h5Html).toContain('timeliness_h5.css?v=20261203a')
    expect(h5Html).toContain('timeliness_h5.js?v=20261203a')
    expect(h5Html).toContain('<title>病历质控 · 企业微信端</title>')
  })

  it('WP05 顶栏零折行：新 3 元素结构渲染 + 关键选择器 nowrap', async () => {
    installEnv(appDivFromHtml(h5Html))
    bootWithFetchStub(ROUTES_SUCCESS)
    runH5Script()
    await flushDom()
    const html = document.getElementById('app')?.innerHTML || ''
    expect(html).toContain('topbar-title')
    expect(html).toContain('topbar-menu-btn')
    expect(html).toContain('我的')
    for (const sel of ['.topbar-title', '.pill', '.rc-tag', '.tabbar-item']) {
      const rule = h5Css.split('}').find((block) => block.replace(/\s+/g, ' ').trim().startsWith(sel + ' {'))
      expect(rule, `${sel} 规则应存在`).toBeTruthy()
      expect(rule).toContain('white-space: nowrap')
    }
  })

  it('WP05 角标 99+ 与跨年完整时间渲染', async () => {
    installEnv(appDivFromHtml(h5Html))
    bootWithFetchStub([
      { match: (u) => u.includes('/overview'), body: { pending_approvals: 123, today_approvals: 1, month_approved: 3, month_penalty_amount: 500, in_hosp_overdue: 120, in_hosp_warning: 0, in_hosp_applying: 0, ai_qc_high_pending: 3430, last_scan_at: null } },
      { match: (u) => u.includes('/events'), body: { total: 1, items: [{ id: 1, rule_code: 'FIRST_COURSE', rule_name: '首次病程', patient_id: 'P1', visit_id: '1', dept_name: '耳鼻喉一科', status: 'OVERDUE', status_label: '已超时未签', remain_text: '已超时 3 天 5 小时', t0: '2023-12-06T18:55:00', deadline: '2023-12-07T18:55:00' }] } },
      { match: (u) => u.includes('/approvals'), body: { total: 0, items: [] } },
      { match: (u) => u.includes('/stats'), body: { summary: { on_time_rate: 100, total: 0, completed_on_time: 0, completed_late: 0, overdue: 0, warning: 0, pending: 0, approval_count: 0, approved_unlock_count: 0, exempt_count: 0, penalty_amount_total: 0 }, dept_ranking: [], rule_breakdown: [], doctor_penalties: [] } },
      { match: (u) => u.includes('/dicts'), body: { departments: [{ code: '040112', name: '耳鼻喉一科' }], monitor_items: [], rules: [] } },
      { match: (u) => u.includes('/me'), body: { user: { username: '003966', full_name: '测试医师', role_label: '临床员工', dept_name: '耳鼻喉一科' }, capabilities: {} } },
      { match: (u) => u.includes('/ping'), body: { ok: true, service: 'mobile-timeliness' } },
    ])
    runH5Script()
    await flushDom()
    const html = document.getElementById('app')?.innerHTML || ''
    expect(html).toContain('99+')              // 123 → 99+；120 → 99+；3430 → 99+
    expect(html).not.toContain('>3430<')
    expect(html).toContain('2023-12-06 18:55') // 跨年完整 YYYY-MM-DD HH:MM
  })

  it('WP05 AI 质控 Tab：切换才懒加载 /ai-qc/* 并渲染患者卡片', async () => {
    installEnv(appDivFromHtml(h5Html))
    const calls = bootWithFetchStub([
      { match: (u) => u.includes('/ai-qc/patients?'), body: { total: 1, page: 1, limit: 20, items: [{ patient_id: 'P9', visit_number: '3', patient_name: '测试甲', admission_no: 'A009', dept: '耳鼻喉一科', severity: 'high', severity_label: '高危', latest_push_time: '2026-11-24T09:30:00', overall_conclusion: '【过敏史】病历记录青霉素过敏，但医嘱仍开具头孢类药品，存在用药冲突。', audit_types: [{ code: 'orders_vs_progress_nursing', name: '医嘱与病程及护理核查', severity: 'high' }], issue_count: 1, feedback_status: 'pending', feedback_status_label: '待处理' }] } },
      { match: (u) => u.includes('/ai-qc/summary'), body: { high_patients: 2, medium_patients: 1, low_patients: 0, total_patients: 3, pending_feedback_count: 2, rectified_count: 1, by_audit_type: [] } },
      ...ROUTES_SUCCESS,
    ])
    runH5Script()
    await flushDom()
    // 懒加载：切 Tab 前不请求 /ai-qc/*
    expect(calls.some((c) => c.url.includes('/ai-qc/'))).toBe(false)
    const aiTab = Array.from(document.querySelectorAll('.tabbar-item')).find((b) => b.textContent?.includes('AI质控'))
    expect(aiTab).toBeDefined()
    aiTab?.click()
    await flushDom()
    await flushDom()
    expect(calls.some((c) => c.url.includes('/ai-qc/summary'))).toBe(true)
    expect(calls.some((c) => c.url.includes('/ai-qc/patients?'))).toBe(true)
    const html = document.getElementById('app')?.innerHTML || ''
    expect(html).toContain('高危待处理')
    expect(html).toContain('测试甲')
    expect(html).toContain('医嘱与病程及护理核查')
    expect(html).toContain('查看缺陷详情')
  })

  it('WP05 AI 质控详情抽屉：点击患者卡弹详情，动态双栏证据标题与整改建议', async () => {
    installEnv(appDivFromHtml(h5Html))
    bootWithFetchStub([
      { match: (u) => u.includes('/ai-qc/patients/P9'), body: { patient: { patient_id: 'P9', visit_number: '3', patient_name: '测试甲', admission_no: 'A009', dept: '耳鼻喉一科' }, summary: { high_count: 1, medium_count: 0, low_count: 0, overall_conclusion: '检出 1 项高危缺陷，建议尽快整改。' }, issues: [{ push_log_id: 77, audit_type_code: 'orders_vs_progress_nursing', audit_type_name: '医嘱与病程及护理核查', dimension_code: 'allergy_order_safety', dimension_name: '过敏史与用药医嘱安全', severity: 'high', severity_label: '高危', issue_summary: '【过敏冲突】患者青霉素过敏而医嘱开具头孢，需复核。', recommendation: '请核对过敏史并停用或更换医嘱。', source_a_label: 'HIS 有效医嘱', source_b_label: '护理记录', medical_evidence: ['0.9%氯化钠注射液 100ml 静滴 qd'], nursing_evidence: ['入院记录：青霉素过敏（皮试阳性）'], feedback_status: 'pending', feedback_status_label: '待处理' }], can_feedback: true } },
      { match: (u) => u.includes('/ai-qc/patients?'), body: { total: 1, page: 1, limit: 20, items: [{ patient_id: 'P9', visit_number: '3', patient_name: '测试甲', admission_no: 'A009', dept: '耳鼻喉一科', severity: 'high', severity_label: '高危', latest_push_time: '2026-11-24T09:30:00', overall_conclusion: '结论摘要', audit_types: [{ code: 'orders_vs_progress_nursing', name: '医嘱与病程及护理核查', severity: 'high' }], issue_count: 1, feedback_status: 'pending', feedback_status_label: '待处理' }] } },
      { match: (u) => u.includes('/ai-qc/summary'), body: { high_patients: 1, medium_patients: 0, low_patients: 0, total_patients: 1, pending_feedback_count: 1, rectified_count: 0, by_audit_type: [] } },
      ...ROUTES_SUCCESS,
    ])
    runH5Script()
    await flushDom()
    const aiTab = Array.from(document.querySelectorAll('.tabbar-item')).find((b) => b.textContent?.includes('AI质控'))
    aiTab?.click()
    await flushDom()
    const card = Array.from(document.querySelectorAll('.ai-card')).find((c) => c.textContent?.includes('测试甲'))
    expect(card).toBeDefined()
    card?.click()
    await flushDom()
    await flushDom()
    const html = document.getElementById('app')?.innerHTML || ''
    expect(html).toContain('AI 质控详情')
    expect(html).toContain('HIS 有效医嘱')       // 动态双栏证据标题（目录 source_labels）
    expect(html).toContain('护理记录')
    expect(html).toContain('【过敏冲突】')        // 【标签】高亮渲染
    expect(html).toContain('整改建议')
    expect(html).toContain('确认属实')           // can_feedback 快捷闭环按钮
    expect(html).toContain('已整改')
    expect(html).toContain('误报')
  })

  // ---------- WP-05R P2-6：超时最久排序修正 + AI 质控科室胶囊与搜索 ----------

  it('WP05R 源码守卫：「超时最久」统一 oldest 且 AI 科室抽屉带独立搜索关键字', () => {
    expect(h5Html).toContain("@click=\"setEvtSort('oldest')\"")
    expect(h5Html).toContain("evtFilter.sort === 'oldest'")
    expect(h5Html).not.toContain("setEvtSort('overdue')")
    // AI 质控科室胶囊显示当前已选科室名
    expect(h5Html).toContain('▾ 科室<span v-if="aiDeptName">：{{ aiDeptName }}</span>')
    // AI 科室抽屉独立搜索框（不复用 Tab2 evtDeptSheetKeyword）
    expect(h5Html).toContain('v-model.trim="aiDeptSheetKeyword"')
    expect(h5Js).toContain('aiDeptSheetKeyword: ')
    // filteredAiDeptOptions 改读 aiDeptSheetKeyword（修复前误读 evtDeptSheetKeyword）
    expect(h5Js).toContain("(this.aiDeptSheetKeyword || '').toLowerCase()")
  })

  it('WP05R AI 质控科室抽屉：搜索框过滤 + 选中后胶囊显示科室名并携带 dept 参数', async () => {
    installEnv(appDivFromHtml(h5Html))
    const calls = bootWithFetchStub([
      { match: (u) => u.includes('/ai-qc/patients?'), body: { total: 0, page: 1, limit: 20, items: [] } },
      { match: (u) => u.includes('/ai-qc/summary'), body: { high_patients: 0, medium_patients: 0, low_patients: 0, total_patients: 0, pending_feedback_count: 0, rectified_count: 0, by_audit_type: [] } },
      ...ROUTES_SUCCESS,
    ])
    runH5Script()
    await flushDom()
    const aiTab = Array.from(document.querySelectorAll('.tabbar-item')).find((b) => b.textContent?.includes('AI质控'))
    aiTab?.click()
    await flushDom()
    const deptPill = Array.from(document.querySelectorAll('.ai-filters .pill'))
      .find((b) => b.textContent?.includes('科室'))
    expect(deptPill).toBeDefined()
    deptPill?.click()
    await flushDom()
    // 抽屉渲染搜索框与科室列表
    const search = document.querySelector('.sheet .sheet-search') as HTMLInputElement | null
    expect(search).toBeTruthy()
    let sheetText = document.querySelector('.sheet')?.textContent || ''
    expect(sheetText).toContain('耳鼻喉一科')
    // 输入不匹配关键字 → 列表过滤为空提示
    search!.value = '不存在科室'
    search!.dispatchEvent(new Event('input'))
    await flushDom()
    sheetText = document.querySelector('.sheet')?.textContent || ''
    expect(sheetText).toContain('未找到匹配科室')
    // 清空后选中耳鼻喉一科 → 胶囊显示科室名 + 请求带 dept=040112
    search!.value = ''
    search!.dispatchEvent(new Event('input'))
    await flushDom()
    const item = Array.from(document.querySelectorAll('.sheet .sheet-item'))
      .find((b) => b.textContent?.includes('耳鼻喉一科'))
    item?.click()
    await flushDom()
    await flushDom()
    const updatedPill = Array.from(document.querySelectorAll('.ai-filters .pill'))
      .find((b) => b.textContent?.includes('科室'))
    expect(updatedPill?.textContent).toContain('科室：耳鼻喉一科')
    const aiReq = calls.filter((c) => c.url.includes('/ai-qc/patients?')).at(-1)
    expect(aiReq?.url).toContain('dept=040112')
  })
})
