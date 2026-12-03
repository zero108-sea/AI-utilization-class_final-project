"""T-UI1·T-UI2: 정적 파일 검사 (브라우저 없이)."""

from __future__ import annotations

import re
from pathlib import Path

from fastapi.testclient import TestClient

from app import main

STATIC = Path(__file__).resolve().parent.parent / "static"
CALL_RE = re.compile(r"(?<![\w.])(alert|confirm|prompt)\(")


def _strip_comments(src: str) -> str:
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    src = re.sub(r"<!--.*?-->", "", src, flags=re.S)
    return re.sub(r"(?m)(^|[^:])//.*$", r"\1", src)


# T-UI1
def test_no_browser_dialogs():
    files = [p for p in STATIC.rglob("*") if p.suffix in (".js", ".html")]
    assert any(p.name == "qa.js" for p in files)
    bad = []
    for p in files:
        for i, line in enumerate(_strip_comments(p.read_text(encoding="utf-8")).splitlines(), 1):
            if CALL_RE.search(line):
                bad.append(f"{p.relative_to(STATIC)}:{i}: {line.strip()}")
    assert bad == []


# T-UI2
def test_index_has_stage3_elements():
    html = TestClient(main.app).get("/").text
    assert 'id="ask-popup"' in html
    for tag in ("why", "example", "easier", "term"):
        assert html.count(f'data-tag="{tag}"') == 1, tag
    assert 'id="qa-list"' in html and 'id="edit-list"' in html
    assert re.search(r'<script[^>]+src="js/qa\.js"', html)
    assert "학습 스타일" not in html


def test_qa_js_served():
    r = TestClient(main.app).get("/js/qa.js")
    assert r.status_code == 200 and len(r.text) > 100
    for path in ("/ask", "/rewrite", "/revert"):
        assert path in r.text, path


# ---------------------------------------------------------------------------
# 4단계 (설계 9.2절 T-UI1 확장, T-UI3, T-UI4). ui-designer 작업 중이면 흔들릴 수 있음.
# ---------------------------------------------------------------------------
# T-UI1 (확장): quiz.js가 있고 alert/confirm/prompt 호출 없음
def test_ui1_quiz_js_exists_and_no_dialogs():
    p = STATIC / "js" / "quiz.js"
    assert p.is_file(), "static/js/quiz.js 없음"
    src = _strip_comments(p.read_text(encoding="utf-8"))
    assert [ln for ln in src.splitlines() if CALL_RE.search(ln)] == []
    html = TestClient(main.app).get("/").text
    assert re.search(r'<script[^>]+src="js/quiz\.js"', html)


# T-UI3
def test_ui3_index_stage4_elements():
    html = TestClient(main.app).get("/").text
    assert 'id="view-quiz"' in html
    assert 'id="quiz-return"' in html
    m = re.search(r"<input[^>]*id=\"include_papers\"[^>]*>", html)
    assert m and "disabled" not in m.group(0)
    assert "4단계에서 열려요" not in html


# T-UI4
def test_ui4_cite_links_new_tab_noopener():
    srcs = {n: (STATIC / "js" / n).read_text(encoding="utf-8") for n in ("common.js", "reader.js", "qa.js")
            if (STATIC / "js" / n).is_file()}
    joined = "\n".join(_strip_comments(s) for s in srcs.values())
    assert "cite" in joined
    assert re.search(r"""rel\s*[:=]\s*["']noopener noreferrer["']""", joined)
    assert re.search(r"""target\s*[:=]\s*["']_blank["']""", joined)
    # http(s) URL만 링크로 (6.8절)
    assert re.search(r"https\?:", joined)


# ---------------------------------------------------------------------------
# 5단계 (설계 9.2절 T-UI1 확장, T-UI5~T-UI7)
# ---------------------------------------------------------------------------
# T-UI1 (5단계 확장): window.alert( 같은 호출도 금지
def test_ui1_no_window_dialogs():
    files = [STATIC / "app.js", *sorted((STATIC / "js").glob("*.js"))]
    assert len(files) >= 8
    bad = [p.name for p in files if re.search(r"\b(?:window|globalThis|self)\s*\.\s*(?:alert|confirm|prompt)\s*\(",
                                              _strip_comments(p.read_text(encoding="utf-8")))]
    assert bad == []


# T-UI5
def test_ui5_index_stage5_elements():
    html = TestClient(main.app).get("/").text
    badge = re.search(r'<button[^>]*id="demo-badge"[^>]*>', html)
    assert badge and re.search(r"\shidden\b", badge.group(0))
    notice = re.search(r'<div[^>]*id="demo-notice"[^>]*>', html)
    assert notice and re.search(r"\shidden\b", notice.group(0))
    assert re.search(r'<meta name="theme-color" content="#2f5bd3"', html)
    logo = re.search(r'<a class="logo".*?</a>', html, re.S).group(0)
    img = re.search(r"<img[^>]*>", logo).group(0)
    assert "favicon.svg" in img and 'alt=""' in img
    assert re.search(r'<link rel="icon"[^>]*favicon\.svg', html)


# T-UI6 (xml 파서 없이 문자열 검사)
def test_ui6_favicon():
    r = TestClient(main.app).get("/favicon.svg")
    assert r.status_code == 200 and "svg" in r.headers["content-type"]
    svg = r.text
    assert svg.startswith("<svg") and svg.rstrip().endswith("</svg>")
    assert 'viewBox="0 0 32 32"' in svg and "#2f5bd3" in svg and "<text" not in svg


# T-UI7
def test_ui7_demo_js():
    src = {n: _strip_comments((STATIC / n).read_text(encoding="utf-8"))
           for n in ("app.js", "js/common.js", "js/reader.js", "js/create.js")}
    assert re.search(r"""["'`]/api/demo["'`]""", src["app.js"] + src["js/common.js"])
    assert "loadDemo()" in src["app.js"]
    assert "demo_cached" in src["js/reader.js"]
    assert "demo_cache" in src["js/create.js"]


def test_create_js_has_server_miss_message():
    from app import demo
    assert f'"{demo.MSG_MISS}"' in _strip_comments((STATIC / "js" / "create.js").read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# 5단계 퀴즈 검산 화면 (설계 9.2.1절 T-UI8·T-UI9)
# ---------------------------------------------------------------------------
def _js(name: str) -> str:
    return _strip_comments((STATIC / "js" / name).read_text(encoding="utf-8"))


# T-UI8
def test_ui8_quiz_js_check_handling():
    src = _js("quiz.js")
    for word in ("quiz_check", "flagged", "정답 확인 필요", "weakness_skipped", "weakness_saved",
                 "정답이 확실하지 않은 문항이라 약점에는 넣지 않았어요."):
        assert word in src, word
    assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML|document\.write", src)
    assert re.search(r"checkNote\.textContent\s*=", src)
    assert "5문항" not in src  # 문항 수를 박아 두지 않음
    # 검산이 고른 답·뺀 문항 내용은 화면에 쓰지 않음
    assert not re.search(r"\.(?:solved|dropped)\b|[\"'`](?:solved|dropped)[\"'`]", src)


def test_ui8_check_note_hidden_inside_quiz_view():
    html = TestClient(main.app).get("/").text
    assert html.count('id="quiz-check-note"') == 1
    view = re.search(r'<section id="view-quiz".*?</section>', html, re.S).group(0)
    note = re.search(r'<p[^>]*id="quiz-check-note"[^>]*>(.*?)</p>', view, re.S)
    assert note and re.search(r"\shidden\b", note.group(0)) and note.group(1) == ""


def test_ui8_only_quiz_view_shows_check():
    for name in ("reader.js", "library.js"):  # D5-31: S3·S5에는 넣지 않음
        assert "quiz_check" not in _js(name), name


# T-UI9
def test_ui9_create_js_stage():
    table = re.search(r"STEP_OF_STAGE\s*=\s*\{(.*?)\}", _js("create.js"), re.S).group(1)
    assert re.search(r"\bchecking_quiz:\s*1\b", table)
