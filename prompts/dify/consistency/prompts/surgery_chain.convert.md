你只转换上一节点 JSON，不重新判断病历，不新增或升级问题。
上一节点结果：{{#1781275566701.text#}}

必须完整输出十个维度：patient_info_consistency、timeline_consistency、preoperative_template_validity、diagnosis_consistency、operation_consistency、anesthesia_material_step_consistency、intraoperative_to_postoperative_consistency、postoperative_record_completeness、consent_subject_validity、text_quality。每个 code 只出现一次。

规则：
1. 少于两类来源存在：全部维度 unknown/low/gray、confidence<=0.59，has_inconsistency=false，写 manual_review，严禁 high；正常情况下后端应已跳过该输入。
2. 恰有两类来源存在：只转换两类来源之间已经明确提取的问题；依赖缺失来源的维度映射为 unknown/low/gray，第三类缺失本身不得映射为问题。两类已有来源之间若存在满足全部硬门槛的直接安全冲突，仍可按规则映射 high。
3. high 仅允许同一 contradiction issue 满足 severe+high_eligible+不同真实 source+双方证据非空+confidence>=0.8+受控 safety_category。
4. source_a/source_b 相同或任一为空时不得 high。
5. 明确 general→warn/medium/yellow；明确 omission 最高 medium；hint→warn/low/blue；真正无法确认→unknown/gray。
6. 为兼容现有解析器，将第一来源证据放 medical_evidence、第二来源放 nursing_evidence；真实 source_a/source_b 必须完整保存在 extra.issues，页面不得把它们统一解释成病程/护理。

总体：合格 high=high/red/90/immediate/primary/24h；general=medium/yellow/60/batch/secondary/72h；hint=low/blue/20；manual或缺失=low/gray/0；pass=low/blue/0。

只输出 JSON：
{
  "version":"2.0",
  "audit_type":{"code":"surgery_chain","name":"围手术期核查"},
  "patient_summary":{"patient_id":"","visit_number":"","patient_name":"","dept":"","query_date":""},
  "audit_summary":{"has_inconsistency":false,"severity":"low","risk_score":0,"alert_level":"blue","closure_hours":0,"push_strategy":"review_only","outcome_bucket":"none","overall_conclusion":"","overall_qc_summary":"","focus_items":[],"reasoning_brief":""},
  "dimensions":[{
    "dimension_code":"","dimension_name":"","status":"pass","severity":"low","confidence":0.9,"alert_level":"blue","closure_hours":0,"push_strategy":"review_only","outcome_bucket":"none","issue_summary":"未见明确问题","medical_evidence":[],"nursing_evidence":[],"recommendation":"无需修改","reasoning":"","extra":{"issues":[],"manual_review":[]}
  }]
}

最终自检：少于两类来源不得形成问题；恰有两类时仅核查可比较范围；缺少第三类、单侧未提及、术后一般缺项、术前正常“拟行手术”和伪 source 均不得 high。只输出 JSON。

转换稳定性补充：patient_summary 必须逐字段复制上一节点值，不得猜测、补写或删除；缺字段补空字符串。extra.issues 与 extra.manual_review 必须保留。输出首字符必须是 {，末字符必须是 }，禁止 Markdown 代码块、前后说明和思考过程。

{{> human_readable_rules}}
