# 历史文档归档说明

本目录原字节保存已完成或被替代的历史计划、阶段报告、一次性执行 PROMPT、旧设计方案、台账封卷与早期工具草稿，见证 Med-Audit 从 2026-04 至今的完整演进。

## 使用规则

1. 不以归档计划直接指导新开发，也不将历史文档中的旧批准当作当前授权。
2. 追溯系统历史升级全貌，请先读 [124 系统历史升级演进总览](../reference/124_SYSTEM_EVOLUTION_HISTORY.md) 与 [docs/INDEX.md](../INDEX.md)。
3. 编号专项归档目录（`completed-plans-*`）均附 `README.md` 与 `archive-manifest.json`（含原文 SHA-256 与承接文档），由 `scripts/check_documentation_20261002.py` 自动校验完整性。

## 主要归档分组

- **2026-04 ~ 2026-07 早期方案与旧 UI**：`2026-04-06/`、`plans-202606-202607/`、`2026-06-ui/`、`2026-07-dify-prompts/`、`sisyphus-202604/`、`root-cleanup-20260824/`
- **Phase 1（2026-07 ~ 08）底座稳定与多源双调度**：[completed-plans-phase1-202607-202608](completed-plans-phase1-202607-202608/README.md)、[phase1-legacy-004-and-snapshot-202607-202608](phase1-legacy-004-and-snapshot-202607-202608/README.md)
- **Phase 2（2026-08）UI-Next 迁移与演示环境**：[completed-plans-phase2-ui-202608](completed-plans-phase2-ui-202608/README.md)
- **Phase 3（2026-08 ~ 09）归档前预检、规则中心与治理**：[completed-plans-20261002](completed-plans-20261002/README.md)、[completed-plans-phase3-prearchive-202609](completed-plans-phase3-prearchive-202609/README.md)
- **Phase 4（2026-10）偏差审计与测试计划**：[completed-plans-phase4-audit-202610](completed-plans-phase4-audit-202610/README.md)
- **Phase 6（2026-11）全栈重构与 QA 验收计划**：[completed-plans-phase6-202611](completed-plans-phase6-202611/README.md)（`064`、`066`）、[prompts-202611-064-066](prompts-202611-064-066/README.md)（已完成外派提示词包 `prompts-064/065/066`）
- **历史 PROMPT、台账封卷与退役技能**：`governance-20260925/`、`prompts-202610-202611/`、`prompts-202611-064-066/`、`changelog-202606-202610/`、`taskboard-202610-202611/`、`navigation-20260925/`、`retired-skills-20261121/`
- **2026-12-02 任务板历史记录**：[taskboard-20261202](taskboard-20261202/README.md)，含 21 条原始记录。
