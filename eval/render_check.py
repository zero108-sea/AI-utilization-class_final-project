"""도식 브라우저 검사 페이지 만들기 (5단계 설계 5.7절 D5-7).

render_check.html 한 파일: 모든 도식 코드를 JSON으로 넣고, 앱과 같은 Mermaid 11.4.1(CDN ESM)로
mermaid.parse()·render()를 돌려 표로 보여 준 뒤 [결과 내려받기]로 render_results.json을 저장하게 한다.
사용자가 그 파일을 결과 폴더에 넣으면 report가 휴리스틱 대신 쓴다.
"""

from __future__ import annotations

import html
import json
from pathlib import Path
from typing import Sequence

from eval.metrics import diagrams_of

MERMAID_VERSION = "11.4.1"  # static/js/reader.js와 같은 버전
MERMAID_URL = f"https://cdn.jsdelivr.net/npm/mermaid@{MERMAID_VERSION}/dist/mermaid.esm.min.mjs"

_TEMPLATE = """<!doctype html>
<html lang="ko">
<head>
<meta charset="utf-8">
<title>도식 렌더링 검사</title>
<style>
 body { font-family: -apple-system, "Apple SD Gothic Neo", sans-serif; margin: 24px; color: #222; }
 table { border-collapse: collapse; width: 100%; font-size: 14px; }
 th, td { border: 1px solid #ccc; padding: 4px 8px; text-align: left; vertical-align: top; }
 .ok { color: #1a7f37; font-weight: 600; } .bad { color: #c0392b; font-weight: 600; }
 #status { margin: 12px 0; } button { font-size: 15px; padding: 6px 14px; }
 #sandbox { position: absolute; left: -10000px; top: 0; width: 800px; }
 code { white-space: pre-wrap; font-size: 12px; }
</style>
</head>
<body>
<h1>도식 렌더링 검사 (Mermaid __VERSION__)</h1>
<p>이 페이지는 평가 자료의 도식을 앱과 같은 Mermaid로 그려 봐요. 다 끝나면 [결과 내려받기]를 눌러
<b>render_results.json</b>을 저장하고 <code>eval/results/__RUN__/</code> 폴더에 넣은 뒤 <code>report</code>를 다시 실행하세요.</p>
<div id="status">검사 준비 중…</div>
<button id="download" disabled>결과 내려받기</button>
<table><thead><tr><th>항목</th><th>도식</th><th>결과</th><th>오류</th></tr></thead><tbody id="rows"></tbody></table>
<div id="sandbox"></div>
<script type="application/json" id="diagram-data">__DATA__</script>
<script type="module">
const data = JSON.parse(document.getElementById("diagram-data").textContent);
const statusEl = document.getElementById("status");
const rows = document.getElementById("rows");
const results = {};
let mermaid;
try {
  mermaid = (await import("__URL__")).default;
  mermaid.initialize({ startOnLoad: false, securityLevel: "strict", theme: "default" });
} catch (e) {
  statusEl.textContent = "Mermaid를 불러오지 못했어요(인터넷 연결 확인). 휴리스틱 판정만 쓰게 돼요.";
  throw e;
}
let n = 0, ok = 0, total = 0;
for (const items of Object.values(data)) total += Object.keys(items).length;
for (const [itemId, diagrams] of Object.entries(data)) {
  results[itemId] = {};
  for (const [name, code] of Object.entries(diagrams)) {
    n += 1;
    let pass = false, err = "";
    try {
      await mermaid.parse(code);
      const sandbox = document.getElementById("sandbox");
      await mermaid.render("d" + n, code, sandbox);
      pass = true;
    } catch (e) {
      err = String((e && e.message) || e).slice(0, 200);
    }
    document.querySelectorAll("#d" + n + ", #dd" + n).forEach((el) => el.remove());
    results[itemId][name] = pass;
    if (pass) ok += 1;
    const tr = document.createElement("tr");
    for (const [text, cls] of [[itemId, ""], [name, ""], [pass ? "성공" : "실패", pass ? "ok" : "bad"], [err, ""]]) {
      const td = document.createElement("td");
      td.textContent = text;
      if (cls) td.className = cls;
      tr.appendChild(td);
    }
    rows.appendChild(tr);
    statusEl.textContent = `검사 중 ${n}/${total}`;
  }
}
statusEl.textContent = `끝: 도식 ${total}개 중 ${ok}개 성공`;
const btn = document.getElementById("download");
btn.disabled = false;
btn.addEventListener("click", () => {
  const blob = new Blob([JSON.stringify(results, null, 2)], { type: "application/json" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = "render_results.json";
  a.click();
});
</script>
</body>
</html>
"""


def collect_diagrams(results: Sequence) -> dict[str, dict[str, str]]:
    """ok 항목의 도식 {item_id: {"mindmap": code, "s1": code}} (도식 없는 항목은 빠짐)."""
    out: dict[str, dict[str, str]] = {}
    for r in results:
        if r.status != "ok" or not r.material:
            continue
        d = diagrams_of(r.material)
        if d:
            out[r.item_id] = d
    return out


def write_render_check(results: Sequence, out_path: Path, run_id: str = "main") -> int:
    """render_check.html을 쓰고 도식 수를 돌려준다."""
    data = collect_diagrams(results)
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    html_text = (_TEMPLATE.replace("__URL__", MERMAID_URL).replace("__VERSION__", MERMAID_VERSION)
                 .replace("__RUN__", html.escape(run_id)).replace("__DATA__", payload))  # 데이터는 마지막에
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(html_text, encoding="utf-8")
    return sum(len(v) for v in data.values())


def load_render_results(path: Path) -> dict | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return None
    return data if isinstance(data, dict) else None
