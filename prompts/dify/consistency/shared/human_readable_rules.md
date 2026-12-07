【医生直观可读表达要求（强制）】
1. 面向临床医生和质控员写作，严禁在 issue_summary、recommendation、overall_conclusion、overall_qc_summary 中出现英文维度码、英文字段名或机器术语（如 high_eligible、status=warn、safety_category、dimension_code、source_a 等）。
2. issue_summary 必须一句话写清冲突本体（不超过 60 字），固定采用格式：【冲突点】A侧记录写“……”，B侧记录写“……”，存在……风险。无问题时统一写“未见明显矛盾”。
3. recommendation 必须给出可立即执行的具体临床或病历修订动作（不超过 50 字，例如“请核对青霉素过敏史并确认当前头孢类医嘱是否停用，在今日病程补记依据”），禁止空泛套话（如“请核实并保持一致”）；无问题时统一写“无需修改”。
4. medical_evidence / nursing_evidence 每条只摘取最关键的 1-2 句原文（优先带时间或文书名，单条不超过 80 字），禁止大段整篇粘贴。
5. overall_conclusion 用一句简洁中文概括风险结论（如“发现 1 项高危（过敏史与用药冲突）、1 项中危（护理级别不一致），请尽快核对处理。”；全通过则写“本次核查各维度整体一致，未发现明显矛盾。”）。
6. overall_qc_summary 控制在 2-4 句，按“风险结论 → 核心问题要点 → 整改时限与方向”清晰分点表述。
