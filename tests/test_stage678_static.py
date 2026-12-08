"""6~8단계 화면 정적 검사 (브라우저 없이 파일 글자만 본다).

T6-15·T6-16, T7-16·T7-39·T7-40, T8-18~T8-20·T8-26·T8-27, 형광펜 겹침 CSS(띠 레이어 방식).
alert/confirm 금지 전체 검사는 기존 test_static.py::test_no_browser_dialogs 가 맡는다.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parent.parent / "static"


def _read(rel: str) -> str:
    return (STATIC / rel).read_text(encoding="utf-8")


def _strip_comments(src: str) -> str:
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    src = re.sub(r"<!--.*?-->", "", src, flags=re.S)
    return re.sub(r"(?m)(^|[^:\"'`])//.*$", r"\1", src)


def _element(html: str, open_re: str, tag: str) -> str:
    """open_re로 시작하는 요소의 글(같은 태그 중첩을 센다)."""
    m = re.search(open_re, html)
    assert m, open_re
    depth, i = 0, m.start()
    tok = re.compile(rf"<{tag}\b|</{tag}>")
    for t in tok.finditer(html, m.start()):
        depth += 1 if t.group().startswith(f"<{tag}") else -1
        if depth == 0:
            return html[m.start():t.end()]
    raise AssertionError(f"닫는 태그 없음: {open_re}")


def _func(src: str, name: str) -> str:
    """function name(...) { ... } 본문(중괄호 짝 맞춤)."""
    m = re.search(rf"function\s+{name}\s*\(", src)
    assert m, name
    i = src.index("{", m.end())
    depth = 0
    for j in range(i, len(src)):
        if src[j] == "{":
            depth += 1
        elif src[j] == "}":
            depth -= 1
            if depth == 0:
                return src[m.start():j + 1]
    raise AssertionError(name)


def _css_rule(css: str, selector: str) -> str:
    m = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", css)
    assert m, selector
    return m.group(1)


@pytest.fixture(scope="module")
def html():
    return _read("index.html")


# ---------------------------------------------------------------- T6-15
def test_t6_15_level_goal_moved_to_s2(html):
    s1 = _element(html, r'<form id="profile-form"', "form")
    s2 = _element(html, r'<form id="material-form"', "form")
    for ident in ("level-options", "goal-options"):
        assert ident not in s1, ident
        assert f'id="{ident}"' in s2, ident
    assert 'name="level"' not in s1 and 'name="goal"' not in s1
    assert 'id="level-error"' in s2 and 'id="goal-error"' in s2


def test_t6_15_profile_put_body_without_level_goal():
    js = _strip_comments(_read("js/profile.js"))
    body = re.search(r"const body = \{(.*?)\};", _func(js, "saveProfile") if "function saveProfile" in js else js,
                     flags=re.S)
    assert body, "PUT 본문을 찾지 못함"
    keys = set(re.findall(r"^\s*(\w+)\s*:", body.group(1), flags=re.M))
    assert {"role", "major", "preferred_format", "daily_minutes", "age", "gender"} <= keys
    assert "level" not in keys and "goal" not in keys
    assert "/api/profile" in js


def test_t6_15_create_body_has_level_goal():
    js = _strip_comments(_read("js/create.js"))
    f = _func(js, "getFormValues")
    assert re.search(r"\bgoal\s*:", f)
    assert re.search(r"values\.level\s*=", f) or re.search(r"\blevel\s*:", f)


# ---------------------------------------------------------------- T6-16
def test_t6_16_level_required_message():
    js = _read("js/create.js")
    assert "이 주제에서 내 수준을 골라 주세요." in js
    f = _func(_strip_comments(js), "validateLocal")
    assert "values.level" in f and "MSG_LEVEL" in f
    assert not re.search(r"(?<![\w.])(alert|confirm)\(", _strip_comments(js))


# ---------------------------------------------------------------- T7-16
def test_t7_16_library_filters_and_bookmark(html):
    lib = _element(html, r'<section id="view-library"', "section") if 'id="view-library"' in html else html
    assert 'id="bookmark-only"' in lib and 'id="review-only"' in lib
    js = _strip_comments(_read("js/library.js"))
    f = _func(js, "refresh")
    assert re.search(r"\(!review \|\| x\.review_count > 0\)\s*&&\s*\(!bm \|\| x\.bookmarked\)", f)
    # ☆ 버튼은 .card-actions(renderQuizActions가 만든 줄) 맨 앞
    assert 'className: "card-actions"' in _func(js, "renderQuizActions")
    card = _func(js, "renderCard")
    assert re.search(r"const actions = renderQuizActions\(item\);\s*actions\.prepend\(makeBookmarkButton\(", card)
    mk = _func(js, "makeBookmarkButton")
    assert "bookmark-btn" in mk and "/bookmark" in _func(js, "toggleBookmark")
    assert "aria-pressed" in _func(js, "paintBookmark")
    # 화면을 나가면 둘 다 꺼짐
    assert "el.bookmarkOnly.checked = false" in js and "el.reviewOnly.checked = false" in js


# ---------------------------------------------------------------- T7-39
def test_t7_39_s3_elements(html):
    popup = _element(html, r'<div id="ask-popup"', "div")
    assert popup.count('data-tag="highlight"') == 1 and html.count('data-tag="highlight"') == 1
    assert 'id="hl-popup"' in html and 'id="hl-popup-del"' in html
    assert re.search(r'id="hl-popup"[^>]*role="toolbar"', html)
    assert 'id="hl-list"' in html and 'id="hl-count"' in html
    assert re.search(r'id="restructure-status"[^>]*role="status"[^>]*aria-live="polite"', html)


def test_t7_39_s1_age_gender(html):
    s1 = _element(html, r'<form id="profile-form"', "form")
    assert re.search(r'<input id="age"[^>]*type="number"[^>]*min="10"[^>]*max="100"', s1)
    assert 'id="gender-options"' in s1 and 'role="radiogroup"' in s1
    assert 'id="age-error"' in s1


def test_t7_39_restructure_button_and_modal():
    js = _strip_comments(_read("js/reader.js"))
    assert re.search(r'className:\s*"btn js-restructure",\s*text:\s*"재구성"', js)
    f = _func(js, "confirmRestructure")
    assert "App.confirmModal(" in f and "재구성하기" in f and "danger: true" in f
    assert "startRestructure" in f


# ---------------------------------------------------------------- T7-40
def test_t7_40_restructure_location_replace():
    js = _strip_comments(_read("js/reader.js"))
    assert re.search(r"location\.replace\(`#/m/\$\{r\.id\}`\)", js)
    assert "/restructure" in js


# ---------------------------------------------------------------- 형광펜 띠 레이어 CSS
def test_highlight_layer_css():
    css = _read("style.css")
    code = _strip_comments(css)
    assert "::highlight(user-hl)" not in code
    assert "mix-blend-mode" not in code
    assert "user-hl" not in _strip_comments(_read("js/qa.js"))
    assert re.search(r"z-index:\s*-1\s*;", _css_rule(code, ".hl-layer"))
    assert "pointer-events: none" in _css_rule(code, ".hl-layer")
    mb = _css_rule(code, "#material-body")
    assert re.search(r"z-index:\s*0\s*;", mb) and "position: relative" in mb
    bg = re.search(r"background:\s*rgba\(\s*\d+\s*,\s*\d+\s*,\s*\d+\s*,\s*([0-9.]+)\s*\)",
                   _css_rule(code, ".para.is-edited"))
    assert bg, ".para.is-edited 배경이 rgba가 아님"
    assert 0 < float(bg.group(1)) < 1


# ---------------------------------------------------------------- T8-18
VISUAL_FUNCS = ("renderVisual", "drawSteps", "drawSequence", "drawCompare", "drawTree", "drawCycle",
                "figureOf", "figureOfIntro")


def test_t8_18_visual_functions_no_innerhtml():
    js = _strip_comments(_read("js/reader.js"))
    for name in VISUAL_FUNCS:
        body = _func(js, name)
        assert "innerHTML" not in body and "insertAdjacentHTML" not in body and "outerHTML" not in body, name
    drawers = re.search(r"const VISUAL_DRAWERS = \{([^}]*)\}", js).group(1)
    for t, f in (("steps", "drawSteps"), ("sequence", "drawSequence"), ("compare", "drawCompare"),
                 ("tree", "drawTree"), ("cycle", "drawCycle")):
        assert re.search(rf"\b{t}:\s*{f}\b", drawers), t


# ---------------------------------------------------------------- T8-19
def test_t8_19_render_diagrams_selector():
    f = _func(_strip_comments(_read("js/reader.js")), "renderDiagrams")
    sels = re.findall(r'querySelectorAll\("([^"]+)"\)', f)
    assert sels and all(s == "figure.diagram[data-mermaid]" for s in sels)


# ---------------------------------------------------------------- T8-20
def test_t8_20_css_and_draw_details():
    css = _strip_comments(_read("style.css"))
    for sel in (".visual", ".v-step", ".v-compare", ".v-tree-root", ".v-cycle-back", ".is-row"):
        assert re.search(re.escape(sel) + r"[\s,{.:>]", css), sel
    narrow = []
    for m in re.finditer(r"@media \(max-width: 899px\)\s*\{", css):
        depth, i = 1, m.end()
        while depth:
            depth += {"{": 1, "}": -1}.get(css[i], 0)
            i += 1
        narrow.append(css[m.end():i])
    narrow_all = "\n".join(narrow)
    assert re.search(r"\.visual\.is-row \.v-steps\s*\{[^}]*flex-direction:\s*column", narrow_all)
    assert re.search(r"\.v-tree\s*\{[^}]*flex-direction:\s*column", narrow_all)
    js = _strip_comments(_read("js/reader.js"))
    cmp_ = _func(js, "drawCompare")
    assert '"table"' in cmp_ and '"th"' in cmp_ and "scope" in cmp_
    assert "다시 1번으로" in _func(js, "drawCycle")


# ---------------------------------------------------------------- T8-26, T8-27
def test_t8_26_ignore_sel():
    js = _read("js/qa.js")
    sel = re.search(r'const IGNORE_SEL = "([^"]+)"', js).group(1)
    parts = [s.strip() for s in sel.split(",")]
    for s in ("figure.diagram", ".para-tools", ".para-editor"):
        assert s in parts, s


def test_t8_27_place_siblings_puts_figure_last():
    f = _func(_strip_comments(_read("js/qa.js")), "placeSiblings")
    assert "figure.diagram[data-after=" in f
    nodes = re.search(r"const nodes = \[([^\]]*)\]", f).group(1)
    items = [x.strip() for x in nodes.split(",")]
    assert items[-1] == "fig", items
    assert re.search(r"p\.after\(\.\.\.nodes\)", f)
