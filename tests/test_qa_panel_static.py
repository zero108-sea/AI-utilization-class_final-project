"""S3 질문 패널 10단계 변경 검사 (질문과 답 아코디언, 형광펜 목록 한 줄, 선 아이콘 버튼).

대부분 파일 글자만 보는 정적 검사. node 가 있으면 qa.js 의 아이콘·아코디언 함수만 잘라
가짜 DOM 위에서 실제로 돌려 본다(jsdom 없음, 서버·DB·외부 호출 없음).
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parent.parent / "static"
QA_JS = STATIC / "js" / "qa.js"
CSS = STATIC / "style.css"


def _strip_comments(src: str) -> str:
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    return re.sub(r"(?m)(^|[^:\"'`])//.*$", r"\1", src)


def _qa() -> str:
    return _strip_comments(QA_JS.read_text(encoding="utf-8"))


def _css() -> str:
    return re.sub(r"/\*.*?\*/", "", CSS.read_text(encoding="utf-8"), flags=re.S)


def _block(src: str, start: int) -> str:
    """start 이후 첫 '{' 부터 짝이 맞는 '}' 까지."""
    i = src.index("{", start)
    depth = 0
    for j in range(i, len(src)):
        if src[j] == "{":
            depth += 1
        elif src[j] == "}":
            depth -= 1
            if depth == 0:
                return src[start:j + 1]
    raise AssertionError("중괄호 짝 없음")


def _func(src: str, name: str) -> str:
    m = re.search(rf"function\s+{name}\s*\(", src)
    assert m, f"함수 없음: {name}"
    return _block(src, m.start())


def _css_rules(css: str, selector_re: str) -> list[str]:
    """선택자 목록에 selector_re 가 들어간 규칙 본문들 (미디어쿼리 안쪽 포함)."""
    out = []
    for m in re.finditer(r"([^{}]+)\{([^{}]*)\}", css):
        sels = [s.strip() for s in m.group(1).split(",")]
        if any(re.fullmatch(selector_re, s) for s in sels):
            out.append(m.group(2))
    return out


def _media_body(css: str, cond_re: str) -> list[str]:
    bodies = []
    for m in re.finditer(r"@media\s*([^{]+)\{", css):
        if re.search(cond_re, m.group(1)):
            bodies.append(_block(css, m.start())[len(m.group(0)) - 1:])
    return bodies


def _decl(body: str, prop: str) -> str | None:
    m = re.search(rf"(?:^|[;\s{{]){re.escape(prop)}\s*:\s*([^;]+)", body)
    return m.group(1).strip() if m else None


# ---------------------------------------------------------------------------
# 1. 아코디언
# ---------------------------------------------------------------------------
def test_accordion_functions_exist():
    src = _qa()
    for name in ("cardHead", "setCardOpen", "openOnly", "makeAnswerCard", "goButton", "iconButton", "svgIcon"):
        _func(src, name)


def test_set_card_open_toggles_class_hidden_and_aria():
    body = _func(_qa(), "setCardOpen")
    assert ".qa-card-body" in body and ".qa-card-toggle" in body
    assert re.search(r"classList\.toggle\(\s*[\"']is-collapsed[\"']\s*,\s*!open", body)
    assert re.search(r"\.hidden\s*=\s*!open", body)
    assert re.search(r"setAttribute\(\s*[\"']aria-expanded[\"']\s*,\s*String\(open\)", body)


def test_open_only_opens_one_and_closes_rest():
    body = _func(_qa(), "openOnly")
    # 답 카드(data-qid) 전체를 돌며 자기 자신만 펼침
    assert re.search(r"querySelectorAll\(\s*[\"']\.qa-card\[data-qid\][\"']", body)
    assert re.search(r"setCardOpen\(\s*(\w+)\s*,\s*\1\s*===\s*li\s*\)", body)


def test_card_head_toggle_has_role_tabindex_aria():
    body = _func(_qa(), "cardHead")
    assert "qa-card-info" in body
    assert re.search(r"classList\.add\(\s*[\"']qa-card-toggle[\"']", body)
    assert re.search(r"setAttribute\(\s*[\"']role[\"']\s*,\s*[\"']button[\"']", body)
    assert re.search(r"setAttribute\(\s*[\"']tabindex[\"']\s*,\s*[\"']0[\"']", body)
    assert re.search(r"setAttribute\(\s*[\"']aria-expanded[\"']", body)
    # 머리 오른쪽 [→] 버튼
    assert "goButton(" in body
    # 인용·태그·문단 위치가 머리(접혀도 보이는 부분)에 있다
    for cls in ("qa-quote", "qa-tag", "qa-where"):
        assert cls in body


def test_answer_card_body_aria_controls_and_keys():
    body = _func(_qa(), "makeAnswerCard")
    assert re.search(r"cardHead\([^)]*,\s*true\s*\)", body)
    assert re.search(r"setAttribute\(\s*[\"']aria-controls[\"']\s*,\s*bodyId", body)
    assert re.search(r"[\"']qa-card-body[\"'][^}]*id:\s*bodyId", body)
    # 답 글은 body 안
    assert re.search(r"body\.appendChild\([^;]*qa-answer", body)
    # 클릭·키보드 둘 다로 접기/펼치기
    assert re.search(r"toggle\.addEventListener\(\s*[\"']click[\"']", body)
    assert re.search(r"toggle\.addEventListener\(\s*[\"']keydown[\"']", body)
    assert '"Enter"' in body or "'Enter'" in body
    assert re.search(r"[\"'] [\"']", body), "Space 키 처리 없음"
    assert "preventDefault" in body  # Space 로 스크롤되지 않게
    # 접힌 카드면 이 카드만 펼침, 아니면 접음
    assert "openOnly(li)" in body
    assert re.search(r"setCardOpen\(\s*li\s*,\s*false\s*\)", body)


def test_attach_opens_only_first_answer_card():
    body = _func(_qa(), "attach")
    m = re.search(r"openOnly\(([^;]*)\)\s*;", body)
    assert m, "attach 가 openOnly 를 부르지 않음"
    assert ".qa-card[data-qid]" in m.group(1) and "querySelector(" in m.group(1)
    # 카드를 다 붙인 뒤에 부른다
    assert body.index("makeAnswerCard") < body.index("openOnly(")


def test_ask_question_collapses_then_opens_new_card():
    body = _func(_qa(), "askQuestion")
    i_null = body.find("openOnly(null)")
    assert i_null >= 0
    m = re.search(r"const\s+(\w+)\s*=\s*makeAnswerCard\(", body)
    assert m
    done = m.group(1)
    i_done = body.find(f"openOnly({done})")
    assert i_done > m.start(), "새 답 카드를 만든 뒤 openOnly(새 카드) 해야 함"
    # 요청 보내기 전에 모두 접는다
    assert i_null < body.index("App.api(")


def test_go_button_stops_propagation_then_goes():
    body = _func(_qa(), "goButton")
    assert re.search(r"iconButton\(\s*[\"']arrow[\"']", body)
    click = re.search(r"addEventListener\(\s*[\"']click[\"']", body)
    assert click
    rest = body[click.end():]
    assert rest.index("stopPropagation") < rest.index("goToParagraph(")
    # 키보드(Enter/Space)도 머리 토글로 새지 않게
    assert re.search(r"addEventListener\(\s*[\"']keydown[\"'][^;]*stopPropagation", body)


def test_term_card_draggable_on_li():
    body = _func(_qa(), "addTermTools")
    assert re.search(r"li\.setAttribute\(\s*[\"']draggable[\"']\s*,\s*[\"']true[\"']", body)
    assert re.search(r"li\.addEventListener\(\s*[\"']dragstart[\"']", body)
    assert not re.search(r"body\.setAttribute\(\s*[\"']draggable", body)


def test_accordion_css():
    css = _css()
    assert _css_rules(css, r"\.qa-card\.is-collapsed"), "접힌 카드 스타일 없음"
    tog = _css_rules(css, r"\.qa-card-toggle")
    assert tog and any(_decl(b, "cursor") == "pointer" for b in tog)
    assert _css_rules(css, r"\.qa-card-toggle:focus-visible"), "키보드 초점 표시 없음"
    info = _css_rules(css, r"\.qa-card-info")
    assert any(_decl(b, "min-width") == "0" for b in info)


# ---------------------------------------------------------------------------
# 2. 형광펜 목록
# ---------------------------------------------------------------------------
def test_hl_list_row_structure():
    body = _func(_qa(), "renderHlList")
    assert re.search(r"make\(\s*[\"']li[\"'][^)]*hl-item", body)
    assert re.search(r"make\(\s*[\"']p[\"'][^)]*hl-item-title[^)]*title:", body), "제목 툴팁(title) 없음"
    assert "goButton(" in body
    m = re.search(r"iconButton\(\s*[\"']close[\"']\s*,\s*[\"']([^\"']+)[\"']\s*,\s*[\"']([^\"']+)[\"']", body)
    assert m
    assert "지우" in m.group(1)
    assert {"icon-del", "js-hl-del"} <= set(m.group(2).split())
    assert "deleteHighlight(" in body
    # 순서: 제목 → [→] → [×]
    assert body.index("appendChild(title)") < body.index("appendChild(go)") < body.index("appendChild(del)")


def test_hl_list_css_single_line_ellipsis():
    css = _css()
    item = _css_rules(css, r"\.hl-item")
    assert any(_decl(b, "display") == "flex" for b in item)
    title = _css_rules(css, r"\.hl-item-title")
    assert title
    t = " ".join(title)
    assert _decl(t, "white-space") == "nowrap"
    assert _decl(t, "text-overflow") == "ellipsis"
    assert _decl(t, "overflow") == "hidden"
    assert _decl(t, "min-width") == "0"


# ---------------------------------------------------------------------------
# 3. 아이콘
# ---------------------------------------------------------------------------
def test_svg_icon_built_with_namespace_and_line_style():
    src = _qa()
    body = _func(src, "svgIcon")
    assert "createElementNS" in body
    assert "http://www.w3.org/2000/svg" in src
    for k, v in (("stroke", "currentColor"), ("stroke-width", "1.75"),
                 ("stroke-linecap", "round"), ("stroke-linejoin", "round"),
                 ("aria-hidden", "true")):
        assert re.search(rf"[\"']?{re.escape(k)}[\"']?\s*:\s*[\"']{re.escape(v)}[\"']", body), k
    m = re.search(r"ICON_SHAPES\s*=\s*\{", src)
    assert m
    shapes = _block(src, m.start())
    assert re.search(r"\barrow\s*:", shapes) and re.search(r"\bclose\s*:", shapes)


def test_icon_button_has_label_and_title():
    body = _func(_qa(), "iconButton")
    assert re.search(r"[\"']icon-btn", body)
    assert re.search(r"[\"']aria-label[\"']\s*:\s*label", body)
    assert re.search(r"\btitle\s*:\s*label", body)
    assert re.search(r"type\s*:\s*[\"']button[\"']", body)
    assert "svgIcon(" in body


def test_icon_css_sizes_and_colors():
    css = _css()
    base = [b for b in _css_rules(css, r"\.icon-btn") if _decl(b, "width")]
    assert base
    assert any(_decl(b, "width") == "28px" and _decl(b, "height") == "28px" for b in base)

    narrow = _media_body(css, r"max-width:\s*899px")
    assert any(
        any(_decl(b, "width") == "36px" and _decl(b, "height") == "36px"
            for b in _css_rules(mb, r"\.icon-btn"))
        for mb in narrow
    ), "900px 미만 36px 규칙 없음"

    hover = _css_rules(css, r"\.icon-btn:hover(:not\(:disabled\))?") + _css_rules(css, r"\.icon-btn:focus-visible")
    assert any(_decl(b, "color") == "var(--primary)" and _decl(b, "background") == "var(--primary-soft)" for b in hover)

    dele = _css_rules(css, r"\.icon-btn\.icon-del:hover(:not\(:disabled\))?") + _css_rules(css, r"\.icon-btn\.icon-del:focus-visible")
    assert any(_decl(b, "color") == "var(--err-ink)" and _decl(b, "background") == "var(--err-bg)" for b in dele)

    for var in ("--primary", "--primary-soft", "--err-ink", "--err-bg"):
        assert re.search(rf"{re.escape(var)}\s*:", css), var


_EMOJI_RE = re.compile(
    "[\U0001F000-\U0001FAFF☀-➿⬀-⯿️←-⇿✕✖❌]"
)


def test_no_emoji_or_arrow_glyphs_in_qa_js():
    """버튼 라벨이 이모지·화살표 글자가 아니라 SVG 아이콘이어야 한다 (주석 제외)."""
    bad = [ln.strip() for ln in _qa().splitlines() if _EMOJI_RE.search(ln)]
    assert bad == []


def test_no_inner_html_or_dialogs_in_qa_js():
    src = _qa()
    assert not re.search(r"\b(innerHTML|outerHTML|insertAdjacentHTML)\b", src)
    assert not re.search(r"(?<![\w.])(window\.)?(alert|confirm|prompt)\s*\(", src)


# ---------------------------------------------------------------------------
# node 로 실제 실행 (가짜 DOM, 선택)
# ---------------------------------------------------------------------------
_FAKE_DOM = r"""
class N {
  constructor(tag, ns) { this.tagName = tag; this.ns = ns || null; this.attrs = {}; this.children = [];
    this.cls = new Set(); this.hidden = false; this.listeners = {}; this.textContent = ""; this.parent = null; this.disabled = false;
    const self = this;
    this.classList = { add: (...c) => c.forEach(x => self.cls.add(x)), remove: (...c) => c.forEach(x => self.cls.delete(x)),
      contains: (c) => self.cls.has(c),
      toggle: (c, on) => { const v = on === undefined ? !self.cls.has(c) : !!on; v ? self.cls.add(c) : self.cls.delete(c); return v; } };
  }
  set className(v) { this.cls = new Set(String(v).split(/\s+/).filter(Boolean)); }
  get className() { return [...this.cls].join(" "); }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; }
  appendChild(c) { c.parent = this; this.children.push(c); return c; }
  addEventListener(t, f) { (this.listeners[t] = this.listeners[t] || []).push(f); }
  fire(t, ev) { ev = Object.assign({ target: this, stopped: false, prevented: false,
      stopPropagation() { this.stopped = true; }, preventDefault() { this.prevented = true; } }, ev || {});
    let n = this; while (n) { (n.listeners[t] || []).forEach(f => f(ev)); if (ev.stopped) break; n = n.parent; } return ev; }
  all() { return this.children.flatMap(c => [c, ...c.all()]); }
  matches(sel) { const m = sel.match(/^\.([\w-]+)(\[([\w-]+)\])?$/); if (!m) throw new Error("sel " + sel);
    return this.cls.has(m[1]) && (!m[3] || m[3] in this.attrs); }
  querySelectorAll(sel) { return this.all().filter(n => n.matches(sel)); }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
}
const document = { createElement: (t) => new N(t), createElementNS: (ns, t) => new N(t, ns), createTextNode: (t) => new N("#text") };
function make(tag, opts) { const n = document.createElement(tag); if (opts) { if (opts.className) n.className = opts.className;
  if (opts.text != null) n.textContent = opts.text; if (opts.attrs) for (const [k, v] of Object.entries(opts.attrs)) {
  if (v === false || v == null) continue; n.setAttribute(k, v === true ? "" : String(v)); } } return n; }
const clip = (s) => s; const paraLabel = (p) => "문단 " + p; const TAG_LABEL = { why: "왜?" };
const went = []; function goToParagraph(pid, text) { went.push(pid); }
const el = { list: new N("ul") };
"""

_SCENARIO = r"""
const out = {};
const b = iconButton("close", "형광펜 지우기", "icon-del js-hl-del");
const svg = b.children[0];
out.btn = { tag: b.tagName, cls: b.className, label: b.getAttribute("aria-label"), title: b.getAttribute("title"),
  type: b.getAttribute("type"), svgNs: svg.ns, svgTag: svg.tagName, stroke: svg.getAttribute("stroke"),
  sw: svg.getAttribute("stroke-width"), hidden: svg.getAttribute("aria-hidden"), shapes: svg.children.length };

function card(id) {
  const li = make("li", { className: "qa-card", attrs: { "data-qid": id } });
  const head = cardHead("글" + id, "why", "s1p" + id, true);
  const t = head.querySelector(".qa-card-toggle");
  t.setAttribute("aria-controls", "qa-body-" + id);
  li.appendChild(head);
  li.appendChild(make("div", { className: "qa-card-body", attrs: { id: "qa-body-" + id } }));
  t.addEventListener("click", () => openOnly(li));
  el.list.appendChild(li);
  return li;
}
const a = card(1), c = card(2), d = card(3);
el.list.appendChild(make("li", { className: "qa-card is-pending" }));  // data-qid 없는 대기 카드
const state = () => [a, c, d].map(li => ({
  collapsed: li.classList.contains("is-collapsed"),
  hidden: li.querySelector(".qa-card-body").hidden,
  exp: li.querySelector(".qa-card-toggle").getAttribute("aria-expanded"),
}));
openOnly(a); out.afterA = state();
openOnly(null); out.afterNull = state();
const t = a.querySelector(".qa-card-toggle");
out.toggle = { role: t.getAttribute("role"), tabindex: t.getAttribute("tabindex"), controls: t.getAttribute("aria-controls") };
// [→] 누르면 문단 이동만, 머리 클릭(펼침)으로 번지지 않음
const go = c.querySelector(".icon-go");
const ev = go.fire("click");
out.go = { stopped: ev.stopped, went: went.slice(), state: state() };
c.querySelector(".qa-card-toggle").fire("click");
out.afterHeadClick = state();
console.log(JSON.stringify(out));
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="node 없음")
def test_node_icons_and_accordion_behaviour(tmp_path):
    src = QA_JS.read_text(encoding="utf-8")
    parts = []
    m = re.search(r"const\s+SVG_NS\s*=[^;]+;", src)
    assert m
    parts.append(m.group(0))
    m = re.search(r"const\s+ICON_SHAPES\s*=", src)
    parts.append(_block(src, m.start()) + ";")
    for name in ("svgIcon", "iconButton", "goButton", "cardHead", "setCardOpen", "openOnly"):
        parts.append(_func(src, name))
    script = tmp_path / "run.js"
    script.write_text(_FAKE_DOM + "\n".join(parts) + _SCENARIO, encoding="utf-8")
    r = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout.strip().splitlines()[-1])

    btn = out["btn"]
    assert btn["tag"] == "button" and btn["type"] == "button"
    assert set(btn["cls"].split()) == {"icon-btn", "icon-del", "js-hl-del"}
    assert btn["label"] == btn["title"] == "형광펜 지우기"
    assert btn["svgNs"] == "http://www.w3.org/2000/svg" and btn["svgTag"] == "svg"
    assert btn["stroke"] == "currentColor" and btn["sw"] == "1.75" and btn["hidden"] == "true"
    assert btn["shapes"] >= 2

    open_ = {"collapsed": False, "hidden": False, "exp": "true"}
    shut = {"collapsed": True, "hidden": True, "exp": "false"}
    assert out["afterA"] == [open_, shut, shut]
    assert out["afterNull"] == [shut, shut, shut]
    assert out["toggle"] == {"role": "button", "tabindex": "0", "controls": "qa-body-1"}
    assert out["go"]["stopped"] is True
    assert out["go"]["went"] == ["s1p2"]
    assert out["go"]["state"] == [shut, shut, shut], "[→] 클릭이 카드 펼침으로 번짐"
    assert out["afterHeadClick"] == [shut, open_, shut]
