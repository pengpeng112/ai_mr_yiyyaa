// 统一确定性修正门控（formal_high_gate_v4）——全部 unified 分支共用，唯一实现。
// 维度、受控高危类别、闭环时限、来源规则全部来自后端唯一机器源
// app/services/qc_audit_catalog.json，由 scripts/dify/build_consistency_workflow.py 构建时注入。
// 严禁在 Dify 界面直接修改本节点；改动请编辑 prompts/dify/consistency/code/gate_core.js 后重新构建。
function main({ llmjson, mr_type, patient_id, patient_name, visit_number, mr_txt }) {
  const CATALOG = /*@@GATE_CATALOG@@*/null;
  const CATALOG_VERSION = /*@@CATALOG_VERSION@@*/'';
  const CATALOG_DIGEST = /*@@CATALOG_DIGEST@@*/'';
  const WORKFLOW_VERSION = /*@@WORKFLOW_VERSION@@*/'';
  const GATE_VERSION = 'formal_high_gate_v4';

  const G = (CATALOG && CATALOG.global) || {};
  const HIGH_CONF = Number(G.high_confidence_threshold || 0.8);
  const UNKNOWN_CEIL = Number(G.unknown_confidence_ceiling || 0.59);
  const LOW_CONF = Number(G.low_confidence_threshold || 0.6);
  const HIGH_HOURS = Number(G.high_closure_hours || 24);
  const LOW_WARN_HOURS = Number(G.low_warn_closure_hours || 72);
  const FORBIDDEN_HIGH_DIMS = new Set(G.high_forbidden_dimensions || ['other', 'text_quality']);
  const EMPTY_MARKERS = new Set([
    '', '无', '无记录', '未记录', '未见', '未提及', '未提供', '无资料', '无数据',
    '不详', '未知', 'none', 'null', 'n/a', 'na', 'unknown', '暂无', '未见记录'
  ]);
  const INSUFFICIENT_REASONS = new Set([
    'medical_evidence_missing', 'nursing_evidence_missing', 'identical_dimension_evidence',
    'structured_issue_missing', 'source_missing', 'evidence_a_missing', 'evidence_b_missing',
    'identical_issue_evidence', 'evidence_a_not_in_source', 'evidence_b_not_in_source',
    'summary_hallucinates_negation_not_in_evidence_b'
  ]);
  const JARGON_RE = /\b(?:high_eligible|safety_category|dimension_code|issue_mode|source_a|source_b|alert_level|push_strategy|outcome_bucket|closure_hours|status=(?:pass|warn|fail|unknown))\b/gi;
  const ALLERGY_KW_RE = /(过敏|皮试阳|忌用|禁忌|禁用)/;
  const STRONG_NEG_RE = /(已停|停用|停药|未执行|未行|未吸氧|停氧|未输血|拒绝|禁止|禁用|禁忌|未予|取消|已进食|普食|未监护|未抢救|无输血)/;
  const GENERIC_NOISE_B_RE = /(健康宣教|同意转科|请.{0,8}会诊|向患者.{0,12}讲明|已知晓|留陪人)/;
  const TS_RE = /(\d{4})[-/](\d{1,2})[-/](\d{1,2})[\sT]+(\d{1,2}):(\d{2})/;

  function text(v) { return v == null ? '' : String(v).trim(); }
  function lower(v) { return text(v).toLowerCase(); }
  function norm(v) { return text(v).replace(/[\s:：;；,.，。、（）()【】\[\]"“”'‘’…]+/g, '').toLowerCase(); }
  function normNursing(v) {
    return text(v)
      .replace(/特护/g, '特级护理')
      .replace(/(?:Ⅰ|I|1)\s*级护理/gi, '一级护理')
      .replace(/(?:Ⅱ|II|2)\s*级护理/gi, '二级护理')
      .replace(/(?:Ⅲ|III|3)\s*级护理/gi, '三级护理');
  }
  function extractNursingLevels(v) {
    const s = normNursing(v);
    const out = new Set();
    const matches = s.match(/(?:特级|一级|二级|三级)护理/g) || [];
    for (const m of matches) out.add(m);
    return out;
  }
  function extractTs(v) {
    const m = TS_RE.exec(text(v));
    if (!m) return '';
    return m[1] + m[2].padStart(2, '0') + m[3].padStart(2, '0') + m[4].padStart(2, '0') + m[5].padStart(2, '0');
  }
  function cleanHuman(v, maxLen) {
    let s = text(v).replace(/<[^>]+>/g, ' ').replace(JARGON_RE, '').replace(/\s+/g, ' ').replace(/^[:：;；,.，。\s]+/, '').trim();
    if (maxLen && s.length > maxLen) s = s.slice(0, maxLen) + '…';
    return s;
  }
  function asList(v) {
    if (v == null) return [];
    const arr = Array.isArray(v) ? v : [v];
    const out = [];
    for (const item of arr) { const s = cleanHuman(item, 140); if (s) out.push(s); }
    return out;
  }
  function meaningful(v) {
    return asList(v).some(function (item) { const n = norm(item); return Boolean(n) && !EMPTY_MARKERS.has(n); });
  }
  function number(v) { const n = Number(v); return Number.isFinite(n) ? Math.min(Math.max(n, 0), 1) : 0; }
  function bool(v) { if (typeof v === 'boolean') return v; return ['true', '1', 'yes', 'y', '是'].indexOf(lower(v)) >= 0; }
  function supports(evidence, value) {
    const v = norm(value);
    if (!v || EMPTY_MARKERS.has(v)) return true;
    const e = norm(evidence);
    if (!e) return false;
    if (e.indexOf(v) >= 0) return true;
    const tokens = text(value).split(/[\s,，、；;\/]+/).map(norm).filter(function (x) { return x.length >= 2; });
    return tokens.length > 0 && tokens.every(function (tok) { return e.indexOf(tok) >= 0; });
  }
  const rawSourceText = text(mr_txt);
  const normSourceText = norm(rawSourceText);
  function groundedInSource(evidence, value) {
    if (normSourceText.length < 20) return true;
    const vNorm = norm(value);
    if (vNorm && vNorm.length >= 2 && !EMPTY_MARKERS.has(vNorm)) {
      if (normSourceText.indexOf(vNorm) >= 0) return true;
      const vTokens = text(value).split(/[\s,，、；;\/()（）]+/).map(norm).filter(function (x) { return x.length >= 2; });
      if (vTokens.length > 0 && vTokens.every(function (tok) { return normSourceText.indexOf(tok) >= 0; })) return true;
    }
    const stripped = text(evidence)
      .replace(/\d{4}[-/]\d{1,2}[-/]\d{1,2}[\sT]+\d{1,2}:\d{2}(?::\d{2})?/g, ' ')
      .replace(/\[[^\]]+\]/g, ' ');
    const chunks = stripped.split(/[\s,，。；;：:…\/()（）]+/).map(norm).filter(function (x) { return x.length >= 4; });
    if (chunks.length) {
      return chunks.some(function (c) { return normSourceText.indexOf(c) >= 0; });
    }
    const eNorm = norm(evidence);
    return !eNorm || normSourceText.indexOf(eNorm) >= 0;
  }
  function coreOrderTokens(val) {
    const cleaned = normNursing(val)
      .replace(/\(集采\)|集采|注射液|注射用|片剂|胶囊|颗粒|口服液|氯化钠|葡萄糖|静脉滴注|静滴|静推|口服|肌注|皮下|雾化|频次|剂量|途径|有效执行中|已停嘱|长嘱|临时|单次临时医嘱/g, ' ')
      .replace(/\b(?:qd|bid|tid|qid|q\d+h|st|prn|ivgtt|iv|po|im|ih|ml|mg|g|ug|iu)\b/gi, ' ')
      .replace(/\d+(?:\.\d+)?%?/g, ' ');
    return cleaned.split(/[\s,，。；;：:、()（）\[\]【】\/+-]+/).map(norm).filter(function (x) { return x.length >= 2; });
  }
  function isEquivalentNursingConflict(dim) {
    const dc = lower(dim.dimension_code);
    if (dc !== 'nursing_order_execution_consistency' && dc !== 'nursing_level_consistency') return false;
    const summaryText = text(dim.issue_summary || dim.explanation);
    if (summaryText && summaryText.indexOf('护理') < 0) return false;
    if (/(吸氧|监护|禁食|禁饮食|出入量|血糖|引流|导尿)/.test(summaryText)) return false;
    const issues = (dim.extra && Array.isArray(dim.extra.issues)) ? dim.extra.issues : [];
    const textA = asList(dim.medical_evidence).join(' ') + ' ' + issues.map(function (i) { return text(i && (i.value_a || i.evidence_a)); }).join(' ');
    const textB = asList(dim.nursing_evidence).join(' ') + ' ' + issues.map(function (i) { return text(i && (i.value_b || i.evidence_b)); }).join(' ');
    const lvA = extractNursingLevels(textA);
    const lvB = extractNursingLevels(textB);
    if (lvA.size === 1 && lvB.size === 1) {
      const aOnly = Array.from(lvA)[0];
      const bOnly = Array.from(lvB)[0];
      return aOnly === bOnly;
    }
    return false;
  }
  function extractJson(raw) {
    let s = text(raw).replace(/<think>[\s\S]*?<\/think>/gi, '').replace(/^```(?:json)?\s*/i, '').replace(/\s*```$/i, '').trim();
    const start = s.indexOf('{');
    const end = s.lastIndexOf('}');
    if (start >= 0 && end > start) s = s.slice(start, end + 1);
    return JSON.parse(s);
  }
  function meta(code, extra) {
    return Object.assign({
      workflow_version: WORKFLOW_VERSION, catalog_version: CATALOG_VERSION,
      catalog_digest: CATALOG_DIGEST, gate_version: GATE_VERSION, audit_type_code: code
    }, extra || {});
  }

  // 0. 按 mr_type（含别名）解析审计类型；未知类型失败关闭，绝不猜测。
  const types = (CATALOG && CATALOG.types) || {};
  const aliasMap = (CATALOG && CATALOG.mr_type_index) || {};
  const code = aliasMap[text(mr_type)] || '';
  const spec = types[code];
  if (!spec) {
    return { result: JSON.stringify({
      version: '2.1', status: 'routing_error', error_code: 'unsupported_mr_type',
      message: '统一门控未识别的 mr_type，已失败关闭，未生成质控结论。',
      _meta: meta('', { mr_type: text(mr_type) })
    }) };
  }
  const EXPECTED_DIMS = spec.dimensions;
  const EXPECTED_MAP = new Map(EXPECTED_DIMS.map(function (x) { return [x.code, x.name]; }));
  const ALLOWED_CATEGORIES = new Set(spec.allowed_safety_categories || []);
  const MEDIUM_HOURS = Number(spec.medium_closure_hours || 72);
  const RULES = spec.source_rules || {};

  function makeFallbackDim(dcode, name, reasonText) {
    return {
      dimension_code: dcode, dimension_name: name, status: 'unknown', severity: 'low', confidence: 0.0,
      alert_level: 'gray', closure_hours: 0, push_strategy: 'review_only', outcome_bucket: 'none',
      issue_summary: reasonText || '本次核查未返回该维度结论，请结合病历原文复核',
      medical_evidence: [], nursing_evidence: [], recommendation: '如临床需要请人工核对相关记录',
      reasoning: reasonText || '未返回有效结论', extra: { issues: [], manual_review: [] }
    };
  }

  let obj = null;
  try { obj = extractJson(llmjson); } catch (e) { obj = null; }
  if (!obj || typeof obj !== 'object' || Array.isArray(obj)) {
    return { result: JSON.stringify({
      version: '2.1',
      audit_type: { code: code, name: spec.name },
      patient_summary: { patient_id: text(patient_id), visit_number: text(visit_number), patient_name: text(patient_name), dept: '', query_date: '' },
      audit_summary: {
        has_inconsistency: false, severity: 'low', risk_score: 0, alert_level: 'gray', closure_hours: 0,
        push_strategy: 'review_only', outcome_bucket: 'none',
        overall_conclusion: 'AI 输出格式异常，本次未形成结论，建议人工复核。',
        overall_qc_summary: '模型返回内容未能解析为标准质控结构，系统已按安全策略转为人工复核，未触发高危告警。',
        focus_items: [], reasoning_brief: 'json_parse_failed_in_deterministic_gate'
      },
      dimensions: EXPECTED_DIMS.map(function (d) { return makeFallbackDim(d.code, d.name, '模型输出结构异常，已自动转为人工复核'); }),
      raw_judgement: { consistency_label: '无法判断', reasoning_brief: '模型输出解析失败' },
      _meta: meta(code, { parse_failed: true })
    }) };
  }

  obj.version = '2.1';
  obj.audit_type = { code: code, name: spec.name };
  if (!obj.patient_summary || typeof obj.patient_summary !== 'object' || Array.isArray(obj.patient_summary)) obj.patient_summary = {};
  if (text(patient_id)) obj.patient_summary.patient_id = text(patient_id);
  if (text(patient_name)) obj.patient_summary.patient_name = text(patient_name);
  if (text(visit_number)) obj.patient_summary.visit_number = text(visit_number);

  // 1. 数据源完整性（规则全部来自目录 source_rules，按类型精准判断）
  const srcStatus = (obj.source_status && typeof obj.source_status === 'object') ? obj.source_status : {};
  const groups = Array.isArray(RULES.required_source_groups) ? RULES.required_source_groups : [];
  const optionalSources = new Set((RULES.optional_sources || []).map(lower));
  let coreSourceMissing = groups.some(function (group) {
    return Array.isArray(group) && group.length > 0 && group.every(function (key) { return srcStatus[key] === false; });
  });
  if (!coreSourceMissing && Array.isArray(srcStatus.missing_sources)) {
    coreSourceMissing = srcStatus.missing_sources.some(function (m) { const k = lower(m); return k && !optionalSources.has(k); });
  }
  const softUnknown = {};
  const optDims = RULES.optional_source_dims || {};
  Object.keys(optDims).forEach(function (key) {
    if (srcStatus[key] === false && optDims[key] && optDims[key].dimension) softUnknown[optDims[key].dimension] = optDims[key];
  });

  // 2. 维度完整性对齐（去重 / 裁剪越界 / 补齐漏报）
  const byCode = new Map();
  const ignoredDims = [];
  for (const d of (Array.isArray(obj.dimensions) ? obj.dimensions : [])) {
    if (!d || typeof d !== 'object') continue;
    const dc = text(d.dimension_code);
    if (!EXPECTED_MAP.has(dc)) { if (dc) ignoredDims.push(dc); continue; }
    if (!byCode.has(dc)) byCode.set(dc, d);
  }
  const dims = EXPECTED_DIMS.map(function (s) {
    if (byCode.has(s.code)) { const d = byCode.get(s.code); d.dimension_code = s.code; d.dimension_name = s.name; return d; }
    return makeFallbackDim(s.code, s.name, '本次核查未返回该维度结论，请结合病历原文复核');
  });
  obj.dimensions = dims;
  const seenEventKeys = new Set();
  const seenFactKeys = new Set();

  function evaluateHighGate(dim) {
    const reasons = [];
    const issueReasons = [];
    if (FORBIDDEN_HIGH_DIMS.has(lower(dim.dimension_code))) reasons.push('forbidden_high_dimension');
    if (coreSourceMissing) reasons.push('source_missing');
    if (lower(dim.status) !== 'fail') reasons.push('status_not_fail');
    if (number(dim.confidence) < HIGH_CONF) reasons.push('confidence_below_threshold');
    const medEv = asList(dim.medical_evidence);
    const nurEv = asList(dim.nursing_evidence);
    if (!meaningful(medEv)) reasons.push('medical_evidence_missing');
    if (!meaningful(nurEv)) reasons.push('nursing_evidence_missing');
    if (medEv.length && nurEv.length && norm(medEv.join(' ')) === norm(nurEv.join(' '))) reasons.push('identical_dimension_evidence');
    const issues = (dim.extra && Array.isArray(dim.extra.issues)) ? dim.extra.issues : [];
    if (!issues.length) {
      reasons.push('structured_issue_missing');
      return { passed: false, reasons: reasons, issue_reasons: issueReasons, evidence_missing: true, hallucinated: false, earlier_note_only: false };
    }
    let qualified = false;
    let hasDualEvidenceIssue = false;
    let hallucinated = false;
    let earlierNoteCount = 0;
    let checkedIssueCount = 0;
    const summaryText = text(dim.issue_summary || dim.explanation);

    for (const issue of issues) {
      if (!issue || typeof issue !== 'object') continue;
      checkedIssueCount += 1;
      const cur = [];
      const srcA = lower(issue.source_a);
      const srcB = lower(issue.source_b);
      const evA = cleanHuman(issue.evidence_a, 160);
      const evB = cleanHuman(issue.evidence_b, 160);
      const cat = text(issue.safety_category);
      if (meaningful(evA) && meaningful(evB) && norm(evA) !== norm(evB) && srcA && srcB && srcA !== srcB) hasDualEvidenceIssue = true;
      if (lower(issue.level) !== 'severe') cur.push('level_not_severe');
      if (!bool(issue.high_eligible)) cur.push('high_eligible_false');
      if (lower(issue.issue_mode) !== 'contradiction') cur.push('issue_mode_not_contradiction');
      if (!srcA || !srcB || srcA === srcB) cur.push('sources_invalid');
      if (!meaningful(evA)) cur.push('evidence_a_missing');
      if (!meaningful(evB)) cur.push('evidence_b_missing');
      if (meaningful(evA) && meaningful(evB) && norm(evA) === norm(evB)) cur.push('identical_issue_evidence');
      if (issue.value_a && !supports(evA, issue.value_a)) cur.push('value_a_not_supported');
      if (issue.value_b && !supports(evB, issue.value_b)) cur.push('value_b_not_supported');
      if (issue.time_comparable === false) cur.push('time_not_comparable');
      if (issue.order_stopped_before_note === true) cur.push('stopped_order_not_conflict');
      if (number(issue.confidence == null ? dim.confidence : issue.confidence) < HIGH_CONF) cur.push('issue_confidence_below_threshold');
      if (!ALLOWED_CATEGORIES.has(cat)) cur.push('safety_category_invalid');

      // 原文落地核验（传入 mr_txt 时启用，防止凭空捏造双侧证据）
      if (normSourceText.length >= 20) {
        if (meaningful(evA) && !groundedInSource(evA, issue.value_a)) { cur.push('evidence_a_not_in_source'); hallucinated = true; }
        if (meaningful(evB) && !groundedInSource(evB, issue.value_b)) { cur.push('evidence_b_not_in_source'); hallucinated = true; }
      }

      // 第 7 类医嘱专项反幻觉与临床时序硬门控（拦截 271386/271415 类无关句+捏造停用/未执行）
      if (code === 'orders_vs_progress_nursing') {
        if (cat !== 'allergy_medication') {
          const tsA = extractTs(evA);
          const tsB = extractTs(evB);
          if (tsA && tsB && tsB < tsA) {
            cur.push('note_earlier_than_order');
            earlierNoteCount += 1;
          }
        }
        if (cat === 'allergy_medication') {
          if (meaningful(evB) && !ALLERGY_KW_RE.test(evB)) {
            cur.push('allergy_evidence_b_missing_keyword');
          }
        } else if (meaningful(evB)) {
          const normEvB = norm(normNursing(evB));
          const tokensA = coreOrderTokens(issue.value_a || evA);
          const evBHasEntity = tokensA.some(function (tok) { return normEvB.indexOf(tok) >= 0; });
          const evBHasNeg = STRONG_NEG_RE.test(evB);
          if (!evBHasEntity && !evBHasNeg) {
            cur.push('evidence_b_unrelated_to_order');
            hallucinated = true;
          }
          if (GENERIC_NOISE_B_RE.test(evB) && !evBHasNeg && !evBHasEntity) {
            cur.push('evidence_b_generic_noise');
            hallucinated = true;
          }
          if (STRONG_NEG_RE.test(summaryText) && !evBHasNeg) {
            cur.push('summary_hallucinates_negation_not_in_evidence_b');
            hallucinated = true;
          }
        }
      }

      if (!cur.length) qualified = true; else issueReasons.push(cur);
    }
    if (!qualified) reasons.push('no_qualified_high_issue');
    const allIssueReasons = issueReasons.reduce(function (acc, arr) { return acc.concat(arr); }, []);
    // 仅真缺证据或实锤幻觉才降 unknown；双侧证据真实齐全但未达红色门槛 → 保留中危（防 V5 死代码吞中危回归）。
    const evidenceMissing = reasons.some(function (r) { return INSUFFICIENT_REASONS.has(r); }) ||
      allIssueReasons.some(function (r) { return INSUFFICIENT_REASONS.has(r); }) ||
      !hasDualEvidenceIssue || hallucinated;
    const earlierNoteOnly = !qualified && checkedIssueCount > 0 && earlierNoteCount === checkedIssueCount;
    return {
      passed: reasons.length === 0,
      reasons: reasons,
      issue_reasons: issueReasons,
      evidence_missing: evidenceMissing,
      hallucinated: !qualified && hallucinated,
      earlier_note_only: earlierNoteOnly
    };
  }

  for (const dim of dims) {
    if (!dim.extra || typeof dim.extra !== 'object' || Array.isArray(dim.extra)) dim.extra = {};
    if (!Array.isArray(dim.extra.issues)) dim.extra.issues = [];
    if (!Array.isArray(dim.extra.manual_review)) dim.extra.manual_review = [];
    dim.extra.source_labels = { a: (spec.evidence_labels || {}).a || '', b: (spec.evidence_labels || {}).b || '' };
    dim.medical_evidence = asList(dim.medical_evidence).slice(0, 3);
    dim.nursing_evidence = asList(dim.nursing_evidence).slice(0, 3);
    dim.issue_summary = cleanHuman(dim.issue_summary || dim.explanation, 120);
    dim.recommendation = cleanHuman(dim.recommendation, 100);
    dim.reasoning = cleanHuman(dim.reasoning, 160);
    dim.confidence = number(dim.confidence);

    const soft = softUnknown[dim.dimension_code];
    if (soft) {
      Object.assign(dim, {
        status: 'unknown', severity: 'low', alert_level: 'gray', confidence: 0, closure_hours: 0,
        push_strategy: 'review_only', outcome_bucket: 'none',
        issue_summary: soft.issue_summary || '对应来源暂缺，本维度暂不评价',
        recommendation: soft.recommendation || '待补充来源后再行核对'
      });
      continue;
    }

    // 护理级别罗马数字与中文等价过滤（Ⅱ级护理 == 二级护理，防误报中危）
    if (lower(dim.status) !== 'pass' && lower(dim.status) !== 'unknown' && isEquivalentNursingConflict(dim)) {
      Object.assign(dim, {
        status: 'pass', severity: 'low', alert_level: 'blue', closure_hours: 0,
        push_strategy: 'review_only', outcome_bucket: 'none',
        issue_summary: '未见明显矛盾', recommendation: '无需修改'
      });
      dim.extra.issues = [];
      continue;
    }

    // 跨维度 event_key + (value_a|value_b) 双重去重：同一事实只在首个维度报警
    if (dim.extra.issues.length) {
      const kept = [];
      let dup = false;
      for (const is of dim.extra.issues) {
        if (!is || typeof is !== 'object') continue;
        const ek = norm(is.event_key || '');
        const va = norm(is.value_a || '');
        const vb = norm(is.value_b || '');
        const fk = (va.length >= 2 && vb.length >= 2) ? (va + '|' + vb) : '';
        if ((ek && seenEventKeys.has(ek)) || (fk && seenFactKeys.has(fk))) { dup = true; continue; }
        if (ek) seenEventKeys.add(ek);
        if (fk) seenFactKeys.add(fk);
        kept.push(is);
      }
      dim.extra.issues = kept;
      if (dup && kept.length === 0) {
        Object.assign(dim, { status: 'pass', severity: 'low', alert_level: 'blue',
          issue_summary: '相关问题已在主归属维度提示，此处不重复报警', recommendation: '无需重复处理' });
      }
    }

    let status = lower(dim.status);
    if (['pass', 'warn', 'fail', 'unknown'].indexOf(status) < 0) status = 'unknown';
    let severity = lower(dim.severity);
    if (['low', 'medium', 'high'].indexOf(severity) < 0) severity = 'low';
    let alert = lower(dim.alert_level);
    if (['red', 'yellow', 'blue', 'gray'].indexOf(alert) < 0) alert = status === 'unknown' ? 'gray' : (severity === 'medium' ? 'yellow' : 'blue');

    if (coreSourceMissing && status !== 'unknown') {
      status = 'unknown'; severity = 'low'; alert = 'gray';
      dim.confidence = Math.min(dim.confidence, 0.5);
      if (!dim.issue_summary) dim.issue_summary = '核心对比文书缺失，暂无法核查';
    }

    const exactHighInput = status === 'fail' && severity === 'high' && alert === 'red';
    if (severity === 'high' || alert === 'red') {
      const gate = evaluateHighGate(dim);
      if (gate.passed && !exactHighInput) { gate.passed = false; gate.reasons.push('input_combo_not_fail_high_red_no_upgrade'); }
      dim.extra.high_gate = [{ audit_type_code: code, passed: gate.passed, reasons: gate.reasons, issue_reasons: gate.issue_reasons, gate_version: GATE_VERSION }];
      if (gate.passed) { status = 'fail'; severity = 'high'; alert = 'red'; }
      else if (gate.earlier_note_only) {
        status = 'pass'; severity = 'low'; alert = 'blue';
        dim.issue_summary = '文书记录时间早于医嘱开立时间，不构成冲突';
        dim.recommendation = '无需修改';
      }
      else if (gate.hallucinated) {
        status = 'unknown'; severity = 'low'; alert = 'gray';
        dim.confidence = Math.min(dim.confidence, UNKNOWN_CEIL);
        dim.issue_summary = '模型摘要与原文证据不完全对应，已拦截高危告警并转人工复核';
        dim.recommendation = '请结合原始医嘱与病历原文人工确认';
      }
      else if (gate.evidence_missing) { status = 'unknown'; severity = 'low'; alert = 'gray'; dim.confidence = Math.min(dim.confidence, UNKNOWN_CEIL); }
      else { status = 'warn'; severity = 'medium'; alert = 'yellow'; }
    } else if (status === 'pass') { severity = 'low'; alert = 'blue'; }
    else if (status === 'unknown' || dim.confidence < LOW_CONF) { status = 'unknown'; severity = 'low'; alert = 'gray'; }
    else if (severity === 'medium' || status === 'fail') { status = 'warn'; severity = 'medium'; alert = 'yellow'; }
    else { severity = 'low'; alert = 'blue'; }

    dim.status = status; dim.severity = severity; dim.alert_level = alert;
    if (severity === 'high') { dim.closure_hours = HIGH_HOURS; dim.push_strategy = 'immediate'; dim.outcome_bucket = 'primary'; }
    else if (severity === 'medium') { dim.closure_hours = MEDIUM_HOURS; dim.push_strategy = 'batch'; dim.outcome_bucket = 'secondary'; }
    else if (status === 'pass' || status === 'unknown') { dim.closure_hours = 0; dim.push_strategy = 'review_only'; dim.outcome_bucket = 'none'; }
    else { dim.closure_hours = LOW_WARN_HOURS; dim.push_strategy = 'shift_summary'; dim.outcome_bucket = 'secondary'; }
    if (status === 'pass' && !dim.issue_summary) dim.issue_summary = '未见明显矛盾';
    if (status === 'pass' && !dim.recommendation) dim.recommendation = '无需修改';
  }

  // 3. 总体汇总严格按门控后维度重新收敛（杜绝降级后总结仍写“高危”）
  const highDims = dims.filter(function (d) { return d.severity === 'high'; });
  const medDims = dims.filter(function (d) { return d.severity === 'medium'; });
  const lowWarnDims = dims.filter(function (d) { return d.status === 'warn' && d.severity === 'low'; });
  const unknownDims = dims.filter(function (d) { return d.status === 'unknown'; });
  const hasIssue = highDims.length > 0 || medDims.length > 0 || lowWarnDims.length > 0;
  if (!obj.audit_summary || typeof obj.audit_summary !== 'object' || Array.isArray(obj.audit_summary)) obj.audit_summary = {};
  const summary = obj.audit_summary;
  summary.has_inconsistency = hasIssue;
  summary.severity = highDims.length ? 'high' : (medDims.length ? 'medium' : 'low');
  summary.alert_level = highDims.length ? 'red' : (medDims.length ? 'yellow' : (lowWarnDims.length ? 'blue' : (unknownDims.length === dims.length ? 'gray' : 'blue')));
  summary.risk_score = highDims.length ? 90 : (medDims.length ? 60 : (lowWarnDims.length ? 20 : 0));
  summary.closure_hours = highDims.length ? HIGH_HOURS : (medDims.length ? MEDIUM_HOURS : (lowWarnDims.length ? LOW_WARN_HOURS : 0));
  summary.push_strategy = highDims.length ? 'immediate' : (medDims.length ? 'batch' : (lowWarnDims.length ? 'shift_summary' : 'review_only'));
  summary.outcome_bucket = highDims.length ? 'primary' : ((medDims.length || lowWarnDims.length) ? 'secondary' : 'none');
  const focusList = highDims.concat(medDims).slice(0, 4).map(function (d) {
    return (d.severity === 'high' ? '【高危】' : '【中危】') + d.dimension_name + '：' + (d.issue_summary || '请核对原文');
  });
  summary.focus_items = focusList;
  const total = dims.length;
  const unkNote = unknownDims.length && unknownDims.length < total ? ('（其中 ' + unknownDims.length + ' 个维度因暂无对应文书未评价）') : '';
  if (highDims.length) {
    const medPart = medDims.length ? ('，另有 ' + medDims.length + ' 项中危待关注') : '';
    summary.overall_conclusion = '发现 ' + highDims.length + ' 项高危冲突（' + highDims.map(function (d) { return d.dimension_name; }).join('、') + '）' + medPart + '，需在 ' + HIGH_HOURS + ' 小时内核对整改。';
    summary.overall_qc_summary = '本次完成' + spec.name + '（共 ' + total + ' 个维度），检出 ' + highDims.length + ' 项高危、' + medDims.length + ' 项中危。重点问题：' + focusList.join('；') + '。请管床医师尽快核对原始记录并完成闭环修订。';
  } else if (medDims.length) {
    summary.overall_conclusion = '发现 ' + medDims.length + ' 项中风险不一致（' + medDims.map(function (d) { return d.dimension_name; }).join('、') + '），建议在 ' + MEDIUM_HOURS + ' 小时内核对完善。';
    summary.overall_qc_summary = '本次完成' + spec.name + '（共 ' + total + ' 个维度），未见红色高危冲突，检出 ' + medDims.length + ' 项中风险问题：' + focusList.join('；') + '。请结合临床实际情况核查并补充记录。';
  } else if (lowWarnDims.length) {
    summary.overall_conclusion = '发现 ' + lowWarnDims.length + ' 项轻度规范性提示，无中高危冲突。';
    summary.overall_qc_summary = '本次完成' + spec.name + '（共 ' + total + ' 个维度），存在 ' + lowWarnDims.length + ' 项轻度表述或规范提示，建议日常书写时完善。';
  } else if (unknownDims.length === total) {
    summary.overall_conclusion = '关键对比文书缺失或证据不足，本次未形成一致性结论。';
    summary.overall_qc_summary = '本次' + spec.name + '因关键文书缺失或有效对比信息不足，全部 ' + total + ' 个维度均暂不评价，未触发告警。';
  } else {
    summary.overall_conclusion = '本次核查 ' + total + ' 个维度整体一致，未发现明显矛盾' + unkNote + '。';
    summary.overall_qc_summary = '本次完成' + spec.name + '（共 ' + total + ' 个维度），已核查维度均未发现实质临床矛盾' + unkNote + '，病历记录质量良好。';
  }
  summary.reasoning_brief = cleanHuman(summary.reasoning_brief || summary.overall_conclusion, 180);
  obj.raw_judgement = {
    consistency_label: hasIssue ? (highDims.length ? '不一致' : '部分一致') : (unknownDims.length === total ? '无法判断' : '一致'),
    reasoning_brief: summary.overall_conclusion
  };
  obj._meta = meta(code, ignoredDims.length ? { ignored_dimensions: ignoredDims } : {});
  return { result: JSON.stringify(obj) };
}
