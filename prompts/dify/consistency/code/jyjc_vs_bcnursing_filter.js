function safeParse(value) {
  if (value === null || value === undefined) return null;
  if (typeof value === 'object') return value;

  const text = String(value || '').trim();
  if (!text) return null;

  try {
    return JSON.parse(text);
  } catch (e) {
    return null;
  }
}

function cleanText(value) {
  return String(value || '')
    .replace(/\r\n/g, '\n')
    .replace(/\r/g, '\n')
    .replace(/[ \t]+\n/g, '\n')
    .replace(/\n{3,}/g, '\n\n')
    .trim();
}

function asArray(value) {
  return Array.isArray(value) ? value : [];
}

function joinNonEmpty(items, separator) {
  return (items || [])
    .map(function(item) {
      return item === null || item === undefined ? '' : String(item).trim();
    })
    .filter(function(item) {
      return item !== '';
    })
    .join(separator || '\n');
}

function pick(obj, keys) {
  if (!obj || typeof obj !== 'object') return '';

  for (var i = 0; i < keys.length; i += 1) {
    var key = keys[i];
    var value = obj[key];

    if (value !== null && value !== undefined && String(value).trim() !== '') {
      return value;
    }
  }

  return '';
}

function line(label, value) {
  if (value === null || value === undefined || String(value).trim() === '') {
    return '';
  }
  return label + '：' + String(value).trim();
}

function getAuditDate(parsed) {
  return pick(parsed, ['audit_date', 'query_date']) ||
    pick(parsed['核查信息'], ['审核日期', '核查日期']);
}

function getPatient(parsed) {
  return parsed['患者信息'] || parsed.patient_info || parsed.patient_summary || {};
}

function getLabReports(parsed) {
  const structured = parsed['检验检查'] || {};
  if (Array.isArray(structured['检验报告信息'])) return structured['检验报告信息'];

  if (Array.isArray(parsed.abnormal_labs)) return parsed.abnormal_labs;
  if (parsed.abnormal_labs && Array.isArray(parsed.abnormal_labs.items)) return parsed.abnormal_labs.items;
  if (Array.isArray(parsed.labs)) return parsed.labs;

  return [];
}

function getExamReports(parsed) {
  const structured = parsed['检验检查'] || {};
  if (Array.isArray(structured['检查报告'])) return structured['检查报告'];

  if (Array.isArray(parsed.abnormal_exams)) return parsed.abnormal_exams;
  if (parsed.abnormal_exams && Array.isArray(parsed.abnormal_exams.reports)) return parsed.abnormal_exams.reports;
  if (Array.isArray(parsed.exams)) return parsed.exams;

  return [];
}

function getProgressRecords(parsed) {
  if (parsed['病程'] && Array.isArray(parsed['病程']['病程记录'])) {
    return parsed['病程']['病程记录'];
  }

  if (Array.isArray(parsed.progress_context)) return parsed.progress_context;
  if (parsed.progress_context && Array.isArray(parsed.progress_context.records)) return parsed.progress_context.records;
  if (Array.isArray(parsed.progress_records)) return parsed.progress_records;

  return [];
}

function getNursingRecords(parsed) {
  if (parsed['护理'] && Array.isArray(parsed['护理']['护理记录'])) {
    return parsed['护理']['护理记录'];
  }

  if (Array.isArray(parsed.nursing_context)) return parsed.nursing_context;
  if (parsed.nursing_context && Array.isArray(parsed.nursing_context.records)) return parsed.nursing_context.records;
  if (Array.isArray(parsed.nursing_records)) return parsed.nursing_records;

  return [];
}

function formatLabItem(item, idx) {
  const lab = item || {};

  return joinNonEmpty([
    '（检验项目' + (idx + 1) + '）',
    line('检验单号', pick(lab, ['检验单号', 'test_no'])),
    line('检验项目', pick(lab, ['检验项目', 'test_name'])),
    line('报告项目名称', pick(lab, ['报告项目名称', 'report_item_name', 'item_name'])),
    line('检验结果', pick(lab, ['检验结果', 'result'])),
    line('单位', pick(lab, ['单位', 'units'])),
    line('异常标记', pick(lab, ['异常标记', 'abnormal_indicator'])),
    line('参考范围', pick(lab, ['参考范围', 'reference_range', 'print_context'])),
    line('结果时间', pick(lab, ['结果时间', 'result_time']))
  ], '\n');
}

function formatLabReport(report, idx) {
  const lab = report || {};
  const items = asArray(lab['报告项目']);

  if (items.length) {
    return joinNonEmpty([
      '（检验报告' + (idx + 1) + '）',
      line('检验单号', pick(lab, ['检验单号', 'test_no'])),
      line('检验项目', pick(lab, ['检验项目', 'test_name'])),
      line('结果时间', pick(lab, ['结果时间', 'result_time'])),
      items.map(function(item, itemIdx) {
        return joinNonEmpty([
          '  报告项目' + (itemIdx + 1),
          line('  报告项目名称', pick(item, ['报告项目名称', 'report_item_name', 'item_name'])),
          line('  检验结果', pick(item, ['检验结果', 'result'])),
          line('  单位', pick(item, ['单位', 'units'])),
          line('  异常标记', pick(item, ['异常标记', 'abnormal_indicator'])),
          line('  参考范围', pick(item, ['参考范围', 'reference_range', 'print_context'])),
          line('  结果时间', pick(item, ['结果时间', 'result_time']))
        ], '\n');
      }).join('\n')
    ], '\n');
  }

  return formatLabItem(lab, idx);
}

function formatExamReport(item, idx) {
  const exam = item || {};

  return joinNonEmpty([
    '（检查报告' + (idx + 1) + '）',
    line('检查号', pick(exam, ['检查号', 'exam_no'])),
    line('检查类别', pick(exam, ['检查类别', 'exam_class'])),
    line('检查名称', pick(exam, ['检查名称', 'exam_name'])),
    line('报告时间', pick(exam, ['报告时间', 'report_time', 'exam_time', '检查时间'])),
    line('检查所见', pick(exam, ['检查所见', 'description']))
  ], '\n');
}

function formatProgressRecord(item, idx) {
  const record = item || {};

  return joinNonEmpty([
    '（病程记录' + (idx + 1) + '）',
    line('病程时间', pick(record, ['病程时间', 'event_time', 'record_time', '时间'])),
    line('病程名称', pick(record, ['病程名称', 'record_name', 'title', 'name'])),
    line('病程内容', pick(record, ['病程内容', 'content', 'text']))
  ], '\n');
}

function formatNursingRecord(item, idx) {
  const record = item || {};

  return joinNonEmpty([
    '（护理记录' + (idx + 1) + '）',
    line('护理时间', pick(record, ['护理时间', 'event_time', 'record_time', '时间'])),
    line('护理单类型', pick(record, ['护理单类型', 'record_name', 'form_type', 'name'])),
    line('护理内容', pick(record, ['护理内容', 'content', 'text']))
  ], '\n');
}

function formatRules(rules) {
  if (!rules) return '';

  if (Array.isArray(rules)) {
    return joinNonEmpty([
      '【配置核查规则】',
      rules.map(function(rule, idx) {
        return (idx + 1) + '. ' + String(rule || '').trim();
      }).join('\n')
    ], '\n');
  }

  if (typeof rules === 'object') {
    return joinNonEmpty([
      '【配置核查规则】',
      cleanText(JSON.stringify(rules, null, 2))
    ], '\n');
  }

  return joinNonEmpty([
    '【配置核查规则】',
    rules
  ], '\n');
}

function buildLabExamAuditInputText(mr_txt) {
  const parsed = safeParse(mr_txt);

  if (!parsed) {
    return cleanText(mr_txt);
  }

  const patient = getPatient(parsed);
  const labs = getLabReports(parsed);
  const exams = getExamReports(parsed);
  const progressRecords = getProgressRecords(parsed);
  const nursingRecords = getNursingRecords(parsed);
  const auditDate = getAuditDate(parsed);

  const patientSection = joinNonEmpty([
    '【患者基本信息】',
    line('患者ID', pick(patient, ['患者ID', 'patient_id'])),
    line('住院次数', pick(patient, ['住院次数', 'visit_number', '次数'])),
    line('姓名', pick(patient, ['患者姓名', 'patient_name'])),
    line('住院号', pick(patient, ['住院号', 'admission_no'])),
    line('科室', pick(patient, ['科室', 'department', 'dept', '所在科室名称'])),
    line('核查日期', auditDate)
  ]);

  const labSection = joinNonEmpty([
    '【异常检验结果】',
    labs.length ? '' : '未提供异常检验结果',
    ...labs.map(formatLabReport)
  ], '\n\n');

  const examSection = joinNonEmpty([
    '【检查报告】',
    exams.length ? '' : '未提供检查报告',
    ...exams.map(formatExamReport)
  ], '\n\n');

  const progressSection = joinNonEmpty([
    '【病程记录】',
    progressRecords.length ? '' : '未提供病程记录',
    ...progressRecords.map(formatProgressRecord)
  ], '\n\n');

  const nursingSection = joinNonEmpty([
    '【护理记录】',
    nursingRecords.length ? '' : '未提供护理记录',
    ...nursingRecords.map(formatNursingRecord)
  ], '\n\n');

  return cleanText(
    joinNonEmpty([
      line('核查日期', auditDate),
      patientSection,
      labSection,
      examSection,
      progressSection,
      nursingSection,
      formatRules(parsed.rules)
    ], '\n\n')
  );
}

function main(inputs) {
  const inputObj = inputs || {};
  const mr_txt = inputObj.mr_txt || inputObj.mr_text || '';

  return {
    result: buildLabExamAuditInputText(mr_txt)
  };
}
