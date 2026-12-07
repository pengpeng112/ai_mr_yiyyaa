// 通用前置清洗与长度保护（模板：@@BRANCH_LABEL@@ / @@MAX_CHARS@@ 由构建脚本按目录注入）。
function main({ mr_txt }) {
  const MAX_LEN = /*@@MAX_CHARS@@*/11000;
  const LABEL = /*@@BRANCH_LABEL@@*/'';
  function clean(s) {
    if (s == null) return '';
    return String(s)
      .replace(/<[^>]+>/g, ' ')
      .replace(/\r\n/g, '\n')
      .replace(/[ \t\u00A0]+/g, ' ')
      .replace(/\n{3,}/g, '\n\n')
      .trim();
  }
  let raw = clean(mr_txt);
  if (!raw) return { result: '【' + LABEL + '】\n文书输入为空（source_missing）' };
  if (raw.length > MAX_LEN) {
    const head = raw.slice(0, Math.floor(MAX_LEN * 0.65));
    const tail = raw.slice(-Math.floor(MAX_LEN * 0.30));
    raw = head + '\n\n...（中间过长内容已按安全上限自动省略，共截断 ' + (raw.length - head.length - tail.length) + ' 字）...\n\n' + tail;
  }
  return { result: raw };
}
