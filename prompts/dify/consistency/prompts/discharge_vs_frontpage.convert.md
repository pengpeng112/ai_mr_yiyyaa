你只把上一节点事实 JSON 转换为系统 JSON，不重新分析、不新增、不升级。
上一节点结果：{{#1781275846865.text#}}

维度必须完整输出且各出现一次：patient_info_consistency、chief_complaint_consistency、admission_diagnosis_consistency、diagnosis_backfill_validity、new_discharge_diagnosis_evidence、treatment_course_completeness、discharge_advice_consistency、discharge_condition_consistency、text_quality。

规则：
1. 任一文书缺失：全部维度 unknown/low/gray、confidence<=0.59；has_inconsistency=false；缺失写入 extra.manual_review；不得 high。
2. high 仅允许同一 issue 满足 severe+high_eligible+contradiction+双方证据非空+不同 source+confidence>=0.8+受控 safety_category。
3. omission 即使明确也不得 high；明确 omission 映射 warn/medium，无法确认映射 unknown/gray。
4. general→warn/medium/yellow；hint→warn/low/blue；manual_review→unknown/low/gray。
5. first_progress_record 证据放 medical_evidence；discharge_record 证据放 nursing_evidence。
6. 原始 issue/manual review 分别保存在 extra.issues/extra.manual_review。

总体：合格 high=high/red/90/immediate/primary/24h；general=medium/yellow/60/batch/secondary/72h；hint=low/blue/20；manual或缺失=low/gray/0；pass=low/blue/0。

只输出 JSON：
{
  "version":"2.0",
  "audit_type":{"code":"discharge_vs_frontpage","name":"首次病程记录与出院记录核查"},
  "patient_summary":{"patient_id":"","visit_number":"","patient_name":"","dept":"","query_date":""},
  "audit_summary":{"has_inconsistency":false,"severity":"low","risk_score":0,"alert_level":"blue","closure_hours":0,"push_strategy":"review_only","outcome_bucket":"none","overall_conclusion":"","overall_qc_summary":"","focus_items":[],"reasoning_brief":""},
  "dimensions":[{
    "dimension_code":"","dimension_name":"","status":"pass","severity":"low","confidence":0.9,"alert_level":"blue","closure_hours":0,"push_strategy":"review_only","outcome_bucket":"none","issue_summary":"未见明确问题","medical_evidence":[],"nursing_evidence":[],"recommendation":"无需修改","reasoning":"","extra":{"issues":[],"manual_review":[]}
  }]
}

最终自检：文书缺失、单侧未提及、合理诊断演变、一般遗漏和人工复核绝不能输出 high/red。只输出 JSON，无 Markdown。

转换稳定性补充：patient_summary 必须逐字段复制上一节点值，不得猜测、补写或删除；缺字段补空字符串。extra.issues 与 extra.manual_review 必须保留。输出首字符必须是 {，末字符必须是 }，禁止 Markdown 代码块、前后说明和思考过程。

{{> human_readable_rules}}
