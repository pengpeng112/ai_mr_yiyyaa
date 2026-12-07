// 通用 JSON 合法性检测（模板：@@EXPECTED_CODES@@ 由构建脚本按目录维度注入）。
// 输出“符合”/“不符合”，供 if-else 决定直通统一门控还是走轻量修复 LLM。
function main({ llmjson }) {
  const EXPECTED = new Set(/*@@EXPECTED_CODES@@*/[]);
  if (typeof llmjson !== 'string' || !llmjson.trim()) return { result: '不符合' };
  let s = llmjson.trim().replace(/<think>[\s\S]*?<\/think>/gi, '').trim();
  s = s.replace(/^```(?:json)?\s*/i, '').replace(/\s*```$/i, '').trim();
  const start = s.indexOf('{');
  const end = s.lastIndexOf('}');
  if (start < 0 || end <= start) return { result: '不符合' };
  let obj = null;
  try { obj = JSON.parse(s.slice(start, end + 1)); } catch (e) { return { result: '不符合' }; }
  if (!obj || typeof obj !== 'object' || Array.isArray(obj)) return { result: '不符合' };
  if (!Array.isArray(obj.dimensions) || obj.dimensions.length === 0) return { result: '不符合' };
  const validCount = obj.dimensions.filter(function (d) {
    return d && typeof d === 'object' && EXPECTED.has(String(d.dimension_code || '').trim());
  }).length;
  if (validCount < Math.min(EXPECTED.size, 3)) return { result: '不符合' };
  return { result: '符合' };
}
