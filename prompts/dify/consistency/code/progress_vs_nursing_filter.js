function safeParse(input) {
  if (input && typeof input === 'object') return input;
  if (typeof input !== 'string') return null;
  try {
    return JSON.parse(input);
  } catch (e) {
    return null;
  }
}

function cleanText(value) {
  return String(value || '')
    .replace(/\r\n/g, '\n')
    .replace(/\r/g, '\n')
    .replace(/[ \t\u3000]+/g, ' ')
    .replace(/\n{3,}/g, '\n\n')
    .trim();
}

function line(label, value) {
  const v = cleanText(value);
  return v ? `${label}：${v}` : '';
}

function joinNonEmpty(arr, sep = '\n') {
  return arr.filter(Boolean).join(sep);
}

function formatVitals(vitals) {
  const v = vitals || {};
  const items = [
    line('体温', v.temperature),
    line('心率/脉搏', v.heart_rate_pulse),
    line('呼吸', v.respiratory_rate),
    line('血压', v.blood_pressure),
    line('血氧饱和度', v.oxygen_saturation),
    line('血糖', v.blood_glucose),
  ].filter(Boolean);

  return items.length ? `生命体征：${items.join('；')}` : '';
}


function formatAssessment(assessment) {
  const a = assessment || {};
  const items = [
    line('意识', a.consciousness),
    line('皮肤', a.skin_condition),
    line('伤口', a.wound_condition),
    line('管路', a.tube_care),
    line('高风险', a.high_risk),
  ].filter(Boolean);

  return items.length ? `护理评估：${items.join('；')}` : '';
}

function formatSupportiveCare(care) {
  const c = care || {};
  const items = [
    line('鼻导管吸氧', c.oxygen_nasal_cannula),
    line('面罩吸氧', c.oxygen_mask),
    line('入量', c.intake),
    line('出量', c.output),
    line('尿量', c.urine_volume),
  ].filter(Boolean);

  return items.length ? `支持治疗：${items.join('；')}` : '';
}

function buildAuditInputText(mr_txt) {
  const parsed = safeParse(mr_txt);

  // 如果不是 JSON，就直接清洗文本返回
  if (!parsed) {
    return cleanText(mr_txt);
  }

  const patient = parsed.patient_info || {};
  const medicalDocs = Array.isArray(parsed.medical_documents) ? parsed.medical_documents : [];
  const nursingRecords = Array.isArray(parsed.nursing_records) ? parsed.nursing_records : [];

  const patientSection = joinNonEmpty([
    '【患者基本信息】',
    line('患者ID', patient.patient_id),
    line('住院次数', patient.visit_number),
    line('姓名', patient.patient_name),
    line('性别', patient.gender),
    line('出生日期', patient.birth_date),
    line('入院日期', patient.admission_date),
    line('出院日期', patient.discharge_date),
    line('入院诊断', patient.admission_diagnosis),
    line('出院主诊断', patient.discharge_main_diagnosis),
    line('手术', patient.surgery),
    line('入院科室', patient.admission_dept_name || patient.department),
    line('出院科室', patient.discharge_dept_name),
    line('护理级别医嘱', patient.nursing_level_order),
  ]);

  const medicalSection = joinNonEmpty([
    '【病程记录】',
    ...medicalDocs.map((doc, idx) =>
      joinNonEmpty([
        `（病程记录${idx + 1}）`,
        line('时间', doc.document_time),
        line('文书名称', doc.document_name),
        line('签名医生', doc.signed_doctor),
        line('内容', doc.content),
      ], '\n')
    ),
  ], '\n\n');

  const nursingSection = joinNonEmpty([
    '【护理记录】',
    ...nursingRecords.map((rec, idx) =>
      joinNonEmpty([
        `（护理记录${idx + 1}）`,
        line('时间', rec.record_time),
        line('记录类型', rec.record_type),
        line('记录人', rec.recorder),
        line('内容', rec.content),
        formatVitals(rec.vitals),
        formatAssessment(rec.assessment),
        formatSupportiveCare(rec.supportive_care),
      ], '\n')
    ),
  ], '\n\n');

  return cleanText(
    joinNonEmpty([
      line('核查日期', parsed.audit_date),
      line('匹配规则', parsed.match_rule),
      patientSection,
      medicalSection,
      nursingSection,
    ], '\n\n')
  );
}

function main(inputs) {
  const mr_txt = inputs.mr_txt || '';
  const MAX_LEN = 12000;
  let text = buildAuditInputText(mr_txt);
  if (!text) {
    text = '【病程与护理核查】\n文书输入为空（source_missing）';
  } else if (text.length > MAX_LEN) {
    const head = text.slice(0, Math.floor(MAX_LEN * 0.65));
    const tail = text.slice(-Math.floor(MAX_LEN * 0.30));
    text = head + '\n\n...（中间过长内容已按安全上限自动省略）...\n\n' + tail;
  }
  return { result: text };
}
