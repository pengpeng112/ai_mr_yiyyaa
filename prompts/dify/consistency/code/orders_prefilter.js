function main({ mr_txt }) {
  const MAX_TOTAL = 11000;
  const SOLVENT_RE = /^(0\.9%\s*氯化钠|5%\s*葡萄糖|10%\s*葡萄糖|葡萄糖氯化钠|灭菌注射用水|复方氯化钠|乳酸钠林格)/i;
  const CANCEL_STATUSES = new Set(['4', '5', '8', '作废', '医生保存', '医生作废', '草稿']);

  function clean(s) {
    if (s == null) return '';
    return String(s)
      .replace(/<[^>]+>/g, ' ')
      .replace(/\r\n/g, '\n')
      .replace(/[ \t\u00A0]+/g, ' ')
      .replace(/\n{3,}/g, '\n\n')
      .trim();
  }
  function clip(s, n) {
    const t = clean(s);
    return t.length > n ? (t.slice(0, n) + '…') : t;
  }

  let data = null;
  if (typeof mr_txt === 'object' && mr_txt !== null) {
    data = mr_txt;
  } else if (typeof mr_txt === 'string') {
    const t = mr_txt.trim();
    if (t.startsWith('{') || t.startsWith('[')) {
      try { data = JSON.parse(t); } catch (e) { data = null; }
    }
  }

  if (!data || typeof data !== 'object' || Array.isArray(data)) {
    const plain = clean(mr_txt);
    if (!plain) return { result: '【医嘱与病程及护理核查输入为空】\n【数据源完整性 source_status】\n' + JSON.stringify({ orders_present: false, orders_count: 0, progress_record_present: false, nursing_record_present: false, discharge_present: false, allergy_declared: false }) };
    // 若后端已输出含 [有效医嘱...]/[病程记录]/[护理记录]/[出院记录] 的结构化文本，自动解析并注入标准 source_status JSON 行供 LLM 与 gate_core.js 精确消费
    if (plain.indexOf('【数据源完整性 source_status】') < 0 && plain.indexOf('[有效医嘱') >= 0) {
      const ordersPresent = plain.indexOf('- 无重点临床医嘱') < 0;
      const progressPresent = plain.indexOf('[病程记录]') >= 0 && plain.indexOf('- 无病程记录') < 0;
      const nursingPresent = plain.indexOf('[护理记录]') >= 0 && plain.indexOf('- 无护理记录') < 0;
      const dischargePresent = plain.indexOf('[出院记录]') >= 0 && plain.indexOf('- 无出院记录') < 0;
      const allergyDeclared = plain.indexOf('过敏史摘要:') >= 0;
      const statusBlock = '【数据源完整性 source_status】\n' + JSON.stringify({
        orders_present: ordersPresent,
        progress_record_present: progressPresent,
        nursing_record_present: nursingPresent,
        discharge_present: dischargePresent,
        allergy_declared: allergyDeclared,
      });
      const merged = statusBlock + '\n\n' + plain;
      return { result: merged.length > MAX_TOTAL ? (merged.slice(0, MAX_TOTAL) + '\n…（超长已截断）') : merged };
    }
    return { result: plain.length > MAX_TOTAL ? (plain.slice(0, MAX_TOTAL) + '\n…（超长已截断）') : plain };
  }

  const lines = [];
  const p = data.patient_info || data.patient_summary || {};
  lines.push('【患者基本信息】');
  lines.push([
    p.patient_id ? ('患者ID:' + clean(p.patient_id)) : '',
    p.visit_number ? ('住院次数:' + clean(p.visit_number)) : '',
    p.patient_name ? ('姓名:' + clean(p.patient_name)) : '',
    p.dept ? ('科室:' + clean(p.dept)) : '',
    p.admission_date ? ('入院:' + clean(p.admission_date)) : '',
    p.discharge_date ? ('出院:' + clean(p.discharge_date)) : '',
    p.admission_diagnosis ? ('入院诊断:' + clip(p.admission_diagnosis, 100)) : '',
    p.allergy_history ? ('登记过敏史:' + clip(p.allergy_history, 120)) : '',
    data.audit_date ? ('核查日期:' + clean(data.audit_date)) : '',
    data.audit_run_mode ? ('运行模式:' + clean(data.audit_run_mode)) : '',
  ].filter(Boolean).join(' | ') || '无');

  // 提取医嘱（兼容 orders / key_orders / active_long_orders / temp_orders / discharge_orders）
  let rawOrders = [];
  if (Array.isArray(data.orders)) rawOrders = rawOrders.concat(data.orders);
  if (Array.isArray(data.key_orders)) rawOrders = rawOrders.concat(data.key_orders);
  if (Array.isArray(data.active_long_orders)) rawOrders = rawOrders.concat(data.active_long_orders);
  if (Array.isArray(data.temp_orders)) rawOrders = rawOrders.concat(data.temp_orders);
  if (Array.isArray(data.discharge_orders)) {
    for (const o of data.discharge_orders) {
      if (o && typeof o === 'object') rawOrders.push(Object.assign({ _is_discharge: true }, o));
    }
  }

  const keptOrders = [];
  for (const o of rawOrders) {
    if (!o || typeof o !== 'object') continue;
    const st = clean(o.order_status || o.status || '');
    if (st && CANCEL_STATUSES.has(st)) continue;
    const txt = clean(o.order_text || o.order_content || o.name || '');
    if (!txt) continue;
    const cls = clean(o.order_class || '').toUpperCase();
    // 兜底过滤常规配药溶媒（但保留高警示/皮试/标记重点项）
    if (cls === 'A' && SOLVENT_RE.test(txt) && !o.high_alert && !o.skin_test_result && !o.perform_result) continue;
    keptOrders.push(o);
  }

  const progList = Array.isArray(data.progress_records) ? data.progress_records
    : (Array.isArray(data.medical_documents) ? data.medical_documents : []);
  const nursList = Array.isArray(data.nursing_records) ? data.nursing_records : [];
  const dischargeDocs = Array.isArray(data.discharge_records) ? data.discharge_records
    : (data.discharge_record ? [data.discharge_record] : []);
  const allergyText = clean(data.allergy_summary || p.allergy_history || '');

  lines.push('');
  lines.push('【数据源完整性 source_status】');
  lines.push(JSON.stringify({
    orders_present: keptOrders.length > 0,
    orders_count: keptOrders.length,
    progress_record_present: progList.length > 0,
    nursing_record_present: nursList.length > 0,
    discharge_present: dischargeDocs.length > 0,
    allergy_declared: Boolean(allergyText),
  }));

  lines.push('');
  lines.push('【HIS 有效重点医嘱（已剔除作废/草稿及常规溶媒）】');
  if (!keptOrders.length) {
    lines.push('无重点临床医嘱');
  } else {
    let idx = 0;
    for (const o of keptOrders.slice(0, 80)) {
      idx += 1;
      const isLong = String(o.repeat_indicator ?? '') === '1';
      const isTemp = String(o.repeat_indicator ?? '') === '0';
      const rep = isLong ? '长嘱' : (isTemp ? '临嘱' : (clean(o.order_type) || '医嘱'));
      const clsLabel = clean(o.order_class_label || o.category || o.order_class || '');
      const startT = clean(o.start_time || o.start_date_time || o.enter_date_time || '');
      const stopT = clean(o.stop_time || o.stop_date_time || '');
      let stateTag = '有效执行中';
      if (o._is_discharge || o.is_discharge_med) {
        stateTag = '出院带药';
      } else if (stopT) {
        stateTag = isTemp ? '单次临时医嘱' : '已停嘱';
      }
      const windowStr = (stopT && stopT !== startT) ? (startT + ' ~ ' + stopT) : (startT ? (isTemp ? startT : (startT + ' 起')) : '');
      const dose = [clean(o.dosage), clean(o.dosage_units)].filter(Boolean).join('');
      const meta = [
        rep,
        clsLabel,
        stateTag,
        o.high_alert ? '高警示' : '',
        o.limit_class ? ('抗菌级:' + clean(o.limit_class)) : '',
        clean(o.perform_result) ? ('皮试/结果:' + clean(o.perform_result)) : '',
      ].filter(Boolean).join('/');
      const detail = [
        clean(o.order_text || o.order_content),
        dose,
        clean(o.administration),
        clean(o.frequency),
      ].filter(Boolean).join(' ');
      lines.push(idx + '. [' + meta + '] ' + clip(detail, 120) + (windowStr ? (' | 时间:' + windowStr) : '') + (o.doctor ? (' | 医生:' + clean(o.doctor)) : ''));
    }
  }

  if (allergyText) {
    lines.push('');
    lines.push('【入院/病历过敏史摘录】');
    lines.push(clip(allergyText, 400));
  }

  lines.push('');
  lines.push('【病程记录】');
  if (!progList.length) {
    lines.push('无病程记录');
  } else {
    for (const doc of progList.slice(0, 12)) {
      const title = clean(doc.doc_name || doc.record_name || doc.title || '病程记录');
      const t = clean(doc.event_time || doc.time || doc.create_time || '');
      const author = clean(doc.author || doc.creator || doc.doctor || '');
      const body = clip(doc.content || doc.text || '', 650);
      if (body) lines.push('- [' + [t, title, author].filter(Boolean).join(' | ') + '] ' + body);
    }
  }

  lines.push('');
  lines.push('【护理记录】');
  if (!nursList.length) {
    lines.push('无护理记录');
  } else {
    for (const n of nursList.slice(0, 16)) {
      const t = clean(n.time || n.event_time || '');
      const type = clean(n.type || n.record_name || '护理记录');
      const vitals = n.vitals && typeof n.vitals === 'object'
        ? Object.entries(n.vitals).filter(([, v]) => clean(v)).map(([k, v]) => k + ':' + clean(v)).join(', ')
        : '';
      const obs = clip(n.observation || n.content || '', 300);
      const extras = [
        clean(n.consciousness) ? ('神志:' + clean(n.consciousness)) : '',
        clean(n.oxygen) ? ('氧疗:' + clean(n.oxygen)) : '',
        clean(n.nursing_level) ? ('护理级别:' + clean(n.nursing_level)) : '',
      ].filter(Boolean).join(' ');
      const body = [vitals, extras, obs].filter(Boolean).join('；');
      if (body) lines.push('- [' + [t, type].filter(Boolean).join(' | ') + '] ' + body);
    }
  }

  if (dischargeDocs.length) {
    lines.push('');
    lines.push('【出院记录 / 出院医嘱】');
    for (const d of dischargeDocs.slice(0, 2)) {
      const t = clean(d.event_time || d.time || '');
      const body = clip(d.content || d.text || d, 1200);
      if (body) lines.push('- [' + (t || '出院记录') + '] ' + body);
    }
  }

  let out = lines.join('\n');
  if (out.length > MAX_TOTAL) {
    out = out.slice(0, MAX_TOTAL) + '\n…（超出安全字数上限已截断）';
  }
  return { result: out };
}
