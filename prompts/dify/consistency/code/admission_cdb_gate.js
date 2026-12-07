function main({ llmjson, patient_id, patient_name, visit_number }) {
  const raw = String(llmjson == null ? '' : llmjson);
  let s = raw.trim();
  if (s.startsWith('```')) {
    s = s.replace(/^```[a-zA-Z0-9_-]*\s*\r?\n?/, '').replace(/\r?\n?```\s*$/, '').trim();
  }
  const begin = s.indexOf('{');
  const end = s.lastIndexOf('}');
  if (begin < 0 || end <= begin) return { result: raw };

  let obj = null;
  try { obj = JSON.parse(s.slice(begin, end + 1)); } catch (err) { return { result: raw }; }
  if (!obj || typeof obj !== 'object' || Array.isArray(obj)) return { result: raw };

  const DIMENSIONS = [
    'chief_complaint', 'history_of_present_illness', 'past_history',
    'physical_examination', 'auxiliary_examination', 'initial_diagnosis',
    'diagnosis_consistency', 'treatment_plan', 'timeline_consistency', 'text_quality'
  ];
  const DIMENSION_SET = new Set(DIMENSIONS);
  const SAFETY_CATEGORIES = new Set([
    'patient_identity', 'allergy_medication', 'wrong_site_or_side', 'critical_diagnosis_basis'
  ]);
  const CDB_IMPACT_TYPES = new Set([
    'acute_time_window', 'contraindication_or_medication', 'critical_diagnosis_direction',
    'urgent_procedure_decision', 'life_support_decision'
  ]);
  const IDENTITY_FIELDS = new Set(['patient_id', 'patient_name', 'multiple_identity_fields']);

  function text(value) { return String(value == null ? '' : value).trim(); }
  function lower(value) { return text(value).toLowerCase(); }
  function norm(value) {
    return lower(value).replace(/[\s,，.。:：;；'"“”‘’()（）\[\]【】<>《》/_-]+/g, '');
  }
  function bool(value) {
    return value === true || value === 1 || ['true', '1', 'yes', '是'].indexOf(lower(value)) >= 0;
  }
  function number(value) {
    const n = Number(value);
    return Number.isFinite(n) ? n : 0;
  }
  function supports(evidence, value) {
    const e = norm(evidence);
    const v = norm(value);
    return !!e && !!v && e.indexOf(v) >= 0;
  }
  function hasOppositeSides(valueA, valueB) {
    const a = norm(valueA);
    const b = norm(valueB);
    return (a.indexOf('左') >= 0 && b.indexOf('右') >= 0) ||
      (a.indexOf('右') >= 0 && b.indexOf('左') >= 0) ||
      (a.indexOf('left') >= 0 && b.indexOf('right') >= 0) ||
      (a.indexOf('right') >= 0 && b.indexOf('left') >= 0);
  }
  function canonicalSafetyCategory(issue) {
    const category = lower(issue.safety_category);
    // 只纠正模型把明确左右侧冲突误标为 CDB 的情况；要求两个值均由各自原文直接支持。
    if (category === 'critical_diagnosis_basis' &&
        hasOppositeSides(issue.value_a, issue.value_b) &&
        supports(issue.evidence_a, issue.value_a) &&
        supports(issue.evidence_b, issue.value_b)) {
      issue.safety_category_original = text(issue.safety_category);
      issue.safety_category = 'wrong_site_or_side';
      return 'wrong_site_or_side';
    }
    return category;
  }
  function canonicalEventKey(issue) {
    return [norm(issue.fact_key), norm(issue.value_a), norm(issue.value_b), norm(issue.time_a), norm(issue.time_b)].join('|');
  }
  function promoteDirectWrongSideCandidate(issue) {
    // 此处不由模型语义升级：仅把已经具备双方逐字证据的明确左右侧冲突
    // 规范成可由 High Gate 复验的候选。CDB、遗漏、证据/时间不足一律不进入。
    const category = canonicalSafetyCategory(issue);
    const sourceOk = lower(issue.source_a) === 'admission_record' && lower(issue.source_b) === 'first_progress_record';
    const contradiction = lower(issue.issue_mode) === 'contradiction' && lower(issue.relation) === 'contradiction';
    const valuesOk = text(issue.fact_key) && text(issue.value_a) && text(issue.value_b) &&
      norm(issue.value_a) !== norm(issue.value_b) && hasOppositeSides(issue.value_a, issue.value_b);
    const evidenceOk = text(issue.evidence_a) && text(issue.evidence_b) &&
      norm(issue.evidence_a) !== norm(issue.evidence_b) &&
      supports(issue.evidence_a, issue.value_a) && supports(issue.evidence_b, issue.value_b);
    const temporalOk = bool(issue.time_comparable) && number(issue.confidence) >= 0.8;
    if (category !== 'wrong_site_or_side' || !sourceOk || !contradiction || !valuesOk || !evidenceOk || !temporalOk) return false;

    issue.level = 'severe';
    issue.high_eligible = true;
    issue.direct_patient_safety_impact = true;
    issue.deterministic_wrong_site_candidate = {
      rule_version: 'direct_wrong_site_candidate_v1',
      fact_evidence_closed: true
    };
    return true;
  }
  function highGate(issue) {
    const reasons = [];
    const factKey = lower(issue.fact_key);
    const valueA = text(issue.value_a);
    const valueB = text(issue.value_b);
    const evidenceA = text(issue.evidence_a);
    const evidenceB = text(issue.evidence_b);
    const category = canonicalSafetyCategory(issue);

    if (lower(issue.level) !== 'severe') reasons.push('level_not_severe');
    if (!bool(issue.high_eligible)) reasons.push('high_eligible_false');
    if (lower(issue.issue_mode) !== 'contradiction') reasons.push('issue_mode_not_contradiction');
    if (lower(issue.relation) !== 'contradiction') reasons.push('relation_not_contradiction');
    if (lower(issue.source_a) !== 'admission_record') reasons.push('source_a_invalid');
    if (lower(issue.source_b) !== 'first_progress_record') reasons.push('source_b_invalid');
    if (!factKey) reasons.push('fact_key_missing');
    if (!valueA) reasons.push('value_a_missing');
    if (!valueB) reasons.push('value_b_missing');
    if (!evidenceA) reasons.push('evidence_a_missing');
    if (!evidenceB) reasons.push('evidence_b_missing');
    if (norm(valueA) && norm(valueA) === norm(valueB)) reasons.push('values_not_conflicting');
    if (norm(evidenceA) && norm(evidenceA) === norm(evidenceB)) reasons.push('identical_evidence');
    if (!supports(evidenceA, valueA)) reasons.push('evidence_a_does_not_support_value_a');
    if (!supports(evidenceB, valueB)) reasons.push('evidence_b_does_not_support_value_b');
    if (!bool(issue.time_comparable)) reasons.push('time_not_comparable');
    if (number(issue.confidence) < 0.8) reasons.push('confidence_below_0_8');
    if (!bool(issue.direct_patient_safety_impact)) reasons.push('direct_patient_safety_impact_not_confirmed');
    if (!SAFETY_CATEGORIES.has(category)) reasons.push('safety_category_invalid');

    if (category === 'patient_identity' && !IDENTITY_FIELDS.has(lower(issue.identity_conflict_field))) {
      reasons.push('patient_identity_scope_too_weak');
    }
    if (category === 'allergy_medication' && factKey.indexOf('allergy') < 0 && factKey.indexOf('medication') < 0 && factKey.indexOf('drug') < 0) {
      reasons.push('allergy_fact_key_mismatch');
    }
    if (category === 'wrong_site_or_side') {
      const sideFact = factKey.indexOf('side') >= 0 || factKey.indexOf('site') >= 0 || factKey.indexOf('location') >= 0;
      const sideValues = hasOppositeSides(valueA, valueB);
      // 解剖事实键不一定含 side/site；双方逐字“左/右”值且证据闭环时可直接证明侧别冲突。
      if ((!sideFact && !sideValues) || !sideValues) reasons.push('site_or_side_not_directly_proven');
    }
    if (category === 'critical_diagnosis_basis') {
      reasons.push('cdb_shadow_requires_clinical_confirmation');
      if (!bool(issue.clinical_confirmation_required)) reasons.push('cdb_clinical_confirmation_flag_missing');
      if (bool(issue.immediate_clinical_safety_impact) && !CDB_IMPACT_TYPES.has(lower(issue.clinical_impact_type))) reasons.push('cdb_impact_type_invalid');
    }
    return { passed: reasons.length === 0, reasons: reasons };
  }

  // 患者标识只接受工作流输入直传；不让模型猜测覆盖。
  const pid = text(patient_id);
  const pname = text(patient_name);
  const visit = text(visit_number);
  if (!obj.patient_summary || typeof obj.patient_summary !== 'object' || Array.isArray(obj.patient_summary)) obj.patient_summary = {};
  if (pid) obj.patient_summary.patient_id = pid;
  if (pname) obj.patient_summary.patient_name = pname;
  if (visit) obj.patient_summary.visit_number = visit;

  const sourceStatus = obj.source_status && typeof obj.source_status === 'object' ? obj.source_status : {};
  const missing = Array.isArray(sourceStatus.missing_sources) ? sourceStatus.missing_sources : [];
  const sourcesMissing = sourceStatus.admission_record_present !== true || sourceStatus.first_progress_record_present !== true || missing.length > 0;

  const incoming = Array.isArray(obj.dimensions) ? obj.dimensions : [];
  const byCode = {};
  for (const dim of incoming) {
    if (!dim || typeof dim !== 'object') continue;
    const code = lower(dim.dimension_code);
    if (DIMENSION_SET.has(code) && !byCode[code]) byCode[code] = dim;
  }

  const seenEvents = new Set();
  const dims = [];
  for (const code of DIMENSIONS) {
    const dim = byCode[code] || { dimension_code: code, dimension_name: code };
    dim.dimension_code = code;
    const inputHigh = lower(dim.status) === 'fail' && lower(dim.severity) === 'high' && lower(dim.alert_level) === 'red';
    if (!dim.extra || typeof dim.extra !== 'object' || Array.isArray(dim.extra)) dim.extra = {};
    const inputIssues = Array.isArray(dim.extra.issues) ? dim.extra.issues : [];
    const keptIssues = [];
    const gateReports = [];
    const duplicateReports = [];
    let hasDeterministicWrongSideCandidate = false;

    for (const issue of inputIssues) {
      if (!issue || typeof issue !== 'object' || Array.isArray(issue)) continue;
      const primary = lower(issue.primary_dimension_code || issue.dimension_code);
      if (primary && primary !== code) {
        duplicateReports.push({ reason: 'non_primary_dimension_copy_removed', event_key: text(issue.event_key), primary_dimension_code: primary });
        continue;
      }
      const key = canonicalEventKey(issue);
      if (key && seenEvents.has(key)) {
        duplicateReports.push({ reason: 'duplicate_event_removed', event_key: text(issue.event_key), fact_key: text(issue.fact_key) });
        continue;
      }
      if (key) seenEvents.add(key);

      const deterministicWrongSideCandidate = promoteDirectWrongSideCandidate(issue);
      if (deterministicWrongSideCandidate) hasDeterministicWrongSideCandidate = true;

      if (lower(issue.level) === 'severe' || bool(issue.high_eligible)) {
        const gate = highGate(issue);
        if (sourcesMissing) {
          gate.passed = false;
          gate.reasons.push('required_source_status_missing_or_invalid');
        }
        if (gate.passed && !inputHigh && !deterministicWrongSideCandidate) {
          gate.passed = false;
          gate.reasons.push('input_combo_not_fail_high_red_no_upgrade');
        }
        gateReports.push({
          issue_id: text(issue.issue_id), event_key: text(issue.event_key), fact_key: text(issue.fact_key),
          passed: gate.passed, reasons: gate.reasons, gate_version: 'admission_fact_gate_v2',
          candidate_origin: deterministicWrongSideCandidate ? 'direct_wrong_site_candidate_v1' : 'llm_candidate'
        });
        if (!gate.passed) {
          issue.high_eligible = false;
          issue.level = 'general';
          issue.high_gate_rejected = gate.reasons;
        }
      }
      keptIssues.push(issue);
    }

    dim.extra.issues = keptIssues;
    dim.extra.high_gate = gateReports;
    if (duplicateReports.length) dim.extra.duplicate_issues_removed = duplicateReports;

    const highIssues = keptIssues.filter(function (issue) {
      if (lower(issue.level) !== 'severe' || !bool(issue.high_eligible)) return false;
      return highGate(issue).passed;
    });
    const generalIssues = keptIssues.filter(function (issue) { return lower(issue.level) === 'general'; });
    const hintIssues = keptIssues.filter(function (issue) { return lower(issue.level) === 'hint'; });
    const manual = Array.isArray(dim.extra.manual_review) ? dim.extra.manual_review : [];

    if (sourcesMissing) {
      dim.status = 'unknown'; dim.severity = 'low'; dim.alert_level = 'gray';
      dim.confidence = Math.min(number(dim.confidence), 0.59);
    } else if ((inputHigh || hasDeterministicWrongSideCandidate) && highIssues.length) {
      dim.status = 'fail'; dim.severity = 'high'; dim.alert_level = 'red';
      dim.confidence = Math.max(number(dim.confidence), number(highIssues[0].confidence));
    } else if (highIssues.length || generalIssues.length) {
      dim.status = 'warn'; dim.severity = 'medium'; dim.alert_level = 'yellow';
    } else if (hintIssues.length) {
      dim.status = 'warn'; dim.severity = 'low'; dim.alert_level = 'blue';
    } else if (manual.length) {
      dim.status = 'unknown'; dim.severity = 'low'; dim.alert_level = 'gray';
      dim.confidence = Math.min(number(dim.confidence), 0.59);
    } else {
      dim.status = 'pass'; dim.severity = 'low'; dim.alert_level = 'blue';
    }

    if (dim.severity === 'high') {
      dim.closure_hours = 24; dim.push_strategy = 'immediate'; dim.outcome_bucket = 'primary';
    } else if (dim.severity === 'medium') {
      dim.closure_hours = 72; dim.push_strategy = 'batch'; dim.outcome_bucket = 'secondary';
    } else {
      dim.closure_hours = 0; dim.push_strategy = 'review_only'; dim.outcome_bucket = 'none';
    }
    dims.push(dim);
  }
  obj.dimensions = dims;

  const anyHigh = dims.some(function (d) { return d.severity === 'high'; });
  const anyMedium = dims.some(function (d) { return d.severity === 'medium'; });
  const anyWarnLow = dims.some(function (d) { return d.status === 'warn' && d.severity === 'low'; });
  const anyUnknown = dims.some(function (d) { return d.status === 'unknown'; });
  const hasIssue = dims.some(function (d) { return d.status === 'fail' || d.status === 'warn'; });
  if (!obj.audit_summary || typeof obj.audit_summary !== 'object' || Array.isArray(obj.audit_summary)) obj.audit_summary = {};
  const summary = obj.audit_summary;
  summary.has_inconsistency = hasIssue;
  summary.severity = anyHigh ? 'high' : (anyMedium ? 'medium' : 'low');
  summary.alert_level = anyHigh ? 'red' : (anyMedium ? 'yellow' : (anyWarnLow ? 'blue' : (anyUnknown ? 'gray' : 'blue')));
  summary.risk_score = anyHigh ? 90 : (anyMedium ? 60 : (anyWarnLow ? 20 : 0));
  summary.closure_hours = anyHigh ? 24 : (anyMedium ? 72 : 0);
  summary.push_strategy = anyHigh ? 'immediate' : (anyMedium ? 'batch' : 'review_only');
  summary.outcome_bucket = anyHigh ? 'primary' : (anyMedium ? 'secondary' : 'none');
  obj.version = '2.1';
  return { result: JSON.stringify(obj) };
}
