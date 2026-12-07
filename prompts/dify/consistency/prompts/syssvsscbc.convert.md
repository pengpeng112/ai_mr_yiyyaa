你只转换上一节点事实 JSON，不重新分析病历，不新增或升级问题。
上一节点结果：{{#17774489115730.text#}}

必须且只能输出四个维度，各一次：diagnosis_consistency、operation_consistency、diagnosis_operation_match、timeline_consistency。

规则：
1. 任一 source 缺失：四维度全部 unknown/low/gray、confidence<=0.59；has_inconsistency=false；写 manual_review；绝不能 high。
2. high 仅允许同一 issue 满足 severe+high_eligible+contradiction+frontpage/first_progress 双侧证据+confidence>=0.8+wrong_site_or_side 或 wrong_procedure_or_implant。
3. diagnosis_operation_match 依赖外部医学知识时只能 unknown/manual_review，不得 high。
4. general→warn/medium/yellow；普通明确时间问题最高 medium；真正无法判断→unknown/gray。
5. frontpage 证据放 medical_evidence；first_progress_record 证据放 nursing_evidence；原始对象保留 extra。

总体：合格 high=high/red/90/immediate/primary/24h；general=medium/yellow/60/batch/secondary/72h；manual或缺失=low/gray/0；pass=low/blue/0。

只输出 JSON：
{
  "version":"2.0",
  "audit_type":{"code":"syssvsscbc","name":"首页手术与术后首次病程核查"},
  "patient_summary":{"patient_id":"","visit_number":"","patient_name":"","dept":"","query_date":""},
  "audit_summary":{"has_inconsistency":false,"severity":"low","risk_score":0,"alert_level":"blue","closure_hours":0,"push_strategy":"review_only","outcome_bucket":"none","overall_conclusion":"","overall_qc_summary":"","focus_items":[],"reasoning_brief":""},
  "dimensions":[{
    "dimension_code":"","dimension_name":"","status":"pass","severity":"low","confidence":0.9,"alert_level":"blue","closure_hours":0,"push_strategy":"review_only","outcome_bucket":"none","issue_summary":"未见明确问题","medical_evidence":[],"nursing_evidence":[],"recommendation":"无需修改","reasoning":"","extra":{"issues":[],"manual_review":[]}
  }],
  "raw_judgement":{"consistency_label":"一致|不一致|部分一致|无法判断","reasoning_brief":""}
}

最终自检：资料缺失、MRID 为空、单方未提及、同义/上下位、指征或病理缺失、外部医学推断均不得 high/red。只输出 JSON。

转换稳定性补充：patient_summary 必须逐字段复制上一节点值，不得猜测、补写或删除；缺字段补空字符串。extra.issues 与 extra.manual_review 必须保留。输出首字符必须是 {，末字符必须是 }，禁止 Markdown 代码块、前后说明和思考过程。

{{> human_readable_rules}}
