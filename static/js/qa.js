/*
 * S3 드래그 질문·쉽게 고쳐 쓰기 (3단계 설계 8절) — App.qa = { attach(detail), detach() }
 *
 * 흐름
 *  본문 드래그 → onPointerUp()/onSelectionChange()(250ms 뒤) → checkSelection() → readSelection()
 *    → {text, pid: "s1p2", crosses, range}  (2자 미만·문단과 안 겹치면 팝업 없음)
 *    → showPopup()  #ask-popup [왜?][예를 들면?][더 쉽게][용어 뜻]                    (S3-6)
 *  [왜?]/[예를 들면?]/[용어 뜻] → askQuestion()
 *    → 대기 카드 "생각하는 중… n초" (5초 넘으면 "평소보다 오래 걸리고 있어요")
 *    → 1.5초 뒤부터 GET /api/jobs/{job_id} (대체 모델로 넘어가면 그 문구를 카드에 그대로)
 *    → POST /api/materials/{id}/ask → 답 카드 + 약점 기록 결과                         (S3-8)
 *  [더 쉽게] → rewriteParagraph()
 *    → 문단 흐리게 + 상태줄(재시도·대체 모델 문구), 0.5초 뒤부터 GET /api/jobs/{job_id}
 *    → POST /api/materials/{id}/rewrite → 문단 글 교체(App.renderParaText: 인용 [n] 링크 유지) + 편집줄 [원문 비교][되돌리기] (S3-9)
 *  [원문 비교] → toggleCompare()  서버 호출 없음. 왼쪽은 항상 처음 생성 원문(edits[pid].original_text)
 *  [되돌리기] → App.confirmModal → POST /api/materials/{id}/revert → 문단 = 처음 원문
 *  다시 열기 → reader.js enter() → App.qa.attach(detail) → questions·edits·highlights 로 패널과 편집줄·형광펜 복원
 *
 * 7단계
 *  [형광펜] → highlightSelection() → POST /api/materials/{id}/highlights → setParaHighlights() → paintHighlights()
 *    → drawHlBands() 줄마다 Range.getClientRects() → #material-body 안 .hl-layer 에 띠 div (글자 DOM 은 그대로)
 *  칠한 곳 클릭(선택 없음) → onBodyClick() → caretOffset() → #hl-popup [형광펜 지우기]
 *    → deleteHighlight() → DELETE /api/materials/{id}/highlights/{hid}  (패널 "형광펜 (n)" 목록에서도 지움)
 *  [편집] → startEdit() 제자리 textarea → [저장] saveEdit() → POST /api/materials/{id}/edit → applyEditResult()
 *  용어 뜻 카드 → 본문 문단에 끌어다 놓기(onDrop) 또는 [이 문단에 반영] → applyTerm()
 *    → runParaAI("term") → POST /api/materials/{id}/apply-term (진행 폴링 kind=apply_term) → applyEditResult()
 *  글이 바뀌는 모든 응답(rewrite·apply-term·edit·revert)의 highlights/highlights_removed 로 그 문단 형광펜을 다시 칠함
 *  재구성(reader.js) 중에는 setLocked(true) → 팝업·편집·AI 버튼·형광펜 모두 막음
 *
 * 규칙: AI 요청은 한 번에 하나(D3-15). <p class="para" data-pid> 안에는 글자와 인용 링크 <a class="cite">[n]</a>만 두고
 *       (4단계: 글자 노드가 여러 개일 수 있음 → 위치 계산은 p.textContent + App.textRange()),
 *       편집줄(.edit-bar)·상태줄(.edit-status)·비교 상자(.compare)는 문단 바로 뒤 형제 요소.
 *       서버 글자는 모두 textContent. alert/confirm 대신 화면 안 모달·카드.
 */
(function () {
  "use strict";

  const App = window.App;
  const { $, make, show } = App;

  const ASK_MAX = 300;            // 서버 AskRequest.selected_text 최대 길이
  const SLOW_MS = 5000;           // 이 시간이 지나면 "평소보다 오래 걸리고 있어요"
  const STALL_MS = 30000;         // Groq 10초 + Gemini 20초 + 여유 → "응답이 없어요"
  const ASK_POLL_DELAY = 1500;    // 질문은 대부분 그 전에 끝나므로 1.5초 뒤부터 폴링
  const REWRITE_POLL_DELAY = 500;
  const FLASH_MS = 2000;

  const HL_MAX = 2000;            // 서버 HighlightCreate.text 최대 길이
  const EDIT_MAX = 2000;          // 서버 ManualEditRequest.text 최대 길이

  const TAG_LABEL = { why: "왜?", example: "예를 들면?", term: "용어 뜻" };
  // 편집줄·고친 문단 목록 문구 (paragraph_edits.kind, 7단계 D7-25)
  const KIND_BAR = { easier: "쉽게 고쳐 쓴 문단이에요", term: "용어 뜻을 넣은 문단이에요", manual: "직접 고친 문단이에요" };
  const KIND_LIST = { easier: "더 쉽게 고쳐 씀", term: "용어 뜻을 넣음", manual: "직접 고침" };
  const MSG_NET = "서버와 연결이 끊겼어요. 서버가 켜져 있으면 [다시 시도]를 눌러 주세요.";
  const MSG_EMPTY_HINT = "모르는 문장을 드래그해서 '왜?'를 눌러 보세요. 질문한 개념은 프로필의 약점 목록에 모여요.";

  // 선택이 여기서 시작됐으면 무시 (팝업·패널·편집줄·상태줄·비교 상자·입력창·도식 그림 — 8단계 D8-24)
  const IGNORE_SEL = "#ask-popup, #hl-popup, #qa-panel, .edit-bar, .edit-status, .compare, .para-tools, .para-editor, figure.diagram, input, textarea, select";

  const el = {
    body: $("material-body"),
    popup: $("ask-popup"),
    popupNote: $("ask-popup-note"),
    panel: $("qa-panel"),
    handle: $("qa-handle"),
    handleText: $("qa-handle-text"),
    handleArrow: $("qa-handle-arrow"),
    count: $("qa-count"),
    content: $("qa-content"),
    empty: $("qa-empty"),
    list: $("qa-list"),
    editList: $("edit-list"),
    editEmpty: $("edit-empty"),
    hlPopup: $("hl-popup"),
    hlPopupDel: $("hl-popup-del"),
    hlList: $("hl-list"),
    hlCount: $("hl-count"),
    hlEmpty: $("hl-empty"),
  };
  const popupButtons = Array.from(el.popup.querySelectorAll("button[data-tag]"));
  const hlButton = el.popup.querySelector('button[data-tag="highlight"]');
  const narrowMq = window.matchMedia("(max-width: 899px)");

  let detail = null;        // GET /api/materials/{id} 응답 (reader.js 와 같은 객체)
  let mid = null;
  let token = 0;            // 다른 자료로 가면 늦게 온 응답을 버리는 표시
  let op = null;            // 진행 중 AI 요청 {kind: "ask"|"rewrite", pid, w}
  let selInfo = null;       // 팝업이 가리키는 선택
  let ui = new Map();       // pid → {status, bar, compare} (문단 뒤 형제 요소)
  let pointerDown = false;
  let lastPointerType = "mouse";
  let inPopupPointer = false;
  let selTimer = null;
  let focusTimer = null;
  // 7단계
  let locked = false;       // 재구성 중 (reader.js 가 setLocked)
  let editing = null;       // 직접 편집 중 {pid, box, ta, save, cancel, msg, saving}
  let hls = [];             // 형광펜 목록 (detail.highlights 와 같은 배열)
  let hlSpans = [];         // 화면에서 찾은 위치 [{h, p, s, e}] (JS 글자 위치)
  let hlTarget = null;      // 지우기 팝업이 가리키는 형광펜
  let dragQid = null;       // 끌고 있는 용어 뜻 카드의 질문 id

  // ---------------------------------------------------------------------
  // 작은 도우미
  // ---------------------------------------------------------------------
  function squash(s) {
    return String(s || "").split(/\s+/).join(" ").trim();
  }

  function clip(s, n) {
    const t = squash(s);
    return t.length > n ? t.slice(0, n) + "…" : t;
  }

  /** "s1p2" → "문단 1-2" (문단 id 를 그대로 보여 주지 않음) */
  function paraLabel(pid) {
    const m = /^s(\d+)p(\d+)$/.exec(pid || "");
    return m ? `문단 ${m[1]}-${m[2]}` : "문단";
  }

  function pidOrder(pid) {
    const m = /^s(\d+)p(\d+)$/.exec(pid || "");
    return m ? Number(m[1]) * 10000 + Number(m[2]) : 0;
  }

  const eulReul = App.eulReul; // 받침 있으면 '을', 없으면 '를' (js/common.js)

  function seconds(ms) {
    return `${(ms / 1000).toFixed(1)}초`;
  }

  function paraEl(pid) {
    return el.body.querySelector(`.para[data-pid="${CSS.escape(pid)}"]`);
  }

  function newJobId() {
    if (window.crypto && typeof window.crypto.randomUUID === "function") return window.crypto.randomUUID();
    const hex = () => Math.floor(Math.random() * 0x10000).toString(16).padStart(4, "0");
    return `${hex()}${hex()}-${hex()}-${hex()}-${hex()}-${hex()}${hex()}${hex()}`;
  }

  function active() {
    return detail !== null;
  }

  // CSS Custom Highlight API (DOM 을 바꾸지 않고 글자 일부를 칠함). 없으면 생략.
  const hasHighlight = typeof CSS !== "undefined" && CSS.highlights && typeof window.Highlight === "function";
  function setHighlight(name, range) {
    if (!hasHighlight) return;
    try {
      if (range) {
        const h = new window.Highlight(range);
        h.priority = 1;
        CSS.highlights.set(name, h);
      } else {
        CSS.highlights.delete(name);
      }
    } catch (e) { /* 지원이 불완전한 브라우저 */ }
  }

  function flash(node) {
    node.classList.remove("is-flash");
    void node.offsetWidth; // 애니메이션 다시 시작
    node.classList.add("is-flash");
    setTimeout(() => node.classList.remove("is-flash"), FLASH_MS);
  }

  /**
   * 문단 글 바꾸기 (고쳐 쓰기·되돌리기). textContent = 대신 App.renderParaText 로 인용 [n] 링크를 다시 만든다.
   * detail.material 안 문단 글도 같이 바꿔 둔다 (개발용 JSON 보기와 맞게).
   */
  function setParaText(pid, text) {
    const p = paraEl(pid);
    if (p) App.renderParaText(p, text, App.refsMap(detail && detail.material));
    const secs = (detail && detail.material && detail.material.sections) || [];
    secs.forEach((s) => (s.paragraphs || []).forEach((x) => {
      if (x.id === pid) x.text = text;
    }));
  }

  // ---------------------------------------------------------------------
  // 진행 상태 폴링 (GET /api/jobs/{job_id}, 2단계 진행 상태 재사용, kind=ask|rewrite)
  // ---------------------------------------------------------------------
  function watchJob(jobId, pollDelay, onTick) {
    const w = { id: jobId, t0: performance.now(), status: null, timer: null, ticker: null, active: true };
    const tick = () => {
      if (w.active) onTick(w, performance.now() - w.t0);
    };
    const poll = async () => {
      if (!w.active) return;
      const resp = await App.api("GET", `/api/jobs/${encodeURIComponent(jobId)}`);
      if (!w.active) return;
      if (resp.ok && resp.data) w.status = resp.data;
      tick();
      if (w.status && w.status.state !== "running") return; // 끝났으면 POST 응답을 기다림
      w.timer = setTimeout(poll, 1000);
    };
    w.stop = () => {
      w.active = false;
      clearTimeout(w.timer);
      clearInterval(w.ticker);
    };
    w.ticker = setInterval(tick, 1000);
    w.timer = setTimeout(poll, pollDelay);
    tick();
    return w;
  }

  /** JobStatus → 한 줄. 재시도 대기면 남은 초를 다시 계산(서버 문구는 요청 시점 기준). */
  function statusLine(s) {
    if (!s || !s.message) return "";
    if (s.stage === "waiting_retry" && s.wait_until_ms) {
      const left = Math.max(0, Math.ceil((s.wait_until_ms - Date.now()) / 1000));
      return `${App.providerName(s.provider)}가 혼잡해서 다시 시도 중 (${s.retry_no}/${s.max_retries}) · ${left}초 후`;
    }
    return s.message;
  }

  function isUnusual(s) {
    return !!(s && (s.fallback || s.stage === "fallback" || s.stage === "waiting_retry" || s.attempt > 1));
  }

  // ---------------------------------------------------------------------
  // AI 요청 중 상태 (한 번에 하나)
  // ---------------------------------------------------------------------
  function setOp(o) {
    op = o;
    refreshButtons();
  }

  /** 그 문단을 AI가 고치는 중(더 쉽게·용어 뜻)이거나 직접 편집 중인지 */
  function paraBusy(pid) {
    return !!((op && (op.kind === "rewrite" || op.kind === "term") && op.pid === pid) ||
      (editing && editing.pid === pid));
  }

  /** 버튼 켜기/끄기를 한곳에서: AI 요청(op)·편집(editing)·재구성(locked) 상태에 맞춘다 */
  function refreshButtons() {
    document.querySelectorAll(".js-ai").forEach((b) => { b.disabled = locked || !!op; });
    document.querySelectorAll(".js-revert").forEach((b) => { b.disabled = locked || paraBusy(b.dataset.for); });
    document.querySelectorAll(".js-edit").forEach((b) => {
      b.disabled = locked || !!editing || paraBusy(b.dataset.for);
    });
    document.querySelectorAll(".js-hl-del").forEach((b) => { b.disabled = locked; });
    // reader.js 머리줄: [재구성]은 AI 요청·편집 중에도 막고, ☆ 는 재구성 중에만 막는다
    document.querySelectorAll(".js-restructure").forEach((b) => { b.disabled = locked || !!op || !!editing; });
    document.querySelectorAll("#material-header .bookmark-btn").forEach((b) => {
      if (locked) b.disabled = true;
      else if (b.dataset.saving !== "1") b.disabled = false;
    });
    if (!el.popup.hidden && selInfo) updatePopupState(selInfo);
  }

  // ---------------------------------------------------------------------
  // S3-6 선택 감지 (8.2절)
  // ---------------------------------------------------------------------
  function elementOf(node) {
    if (!node) return null;
    return node.nodeType === 1 ? node : node.parentElement;
  }

  /** range 와 node 내용이 겹치는 부분의 글자. */
  function overlapText(range, node) {
    const r = document.createRange();
    r.selectNodeContents(node);
    if (range.compareBoundaryPoints(Range.START_TO_START, r) > 0) r.setStart(range.startContainer, range.startOffset);
    if (range.compareBoundaryPoints(Range.END_TO_END, r) < 0) r.setEnd(range.endContainer, range.endOffset);
    return r.collapsed ? "" : r.toString();
  }

  /**
   * 지금 선택 → {text, pid, firstText, crosses, range} / 팝업을 띄우지 않을 선택이면 null.
   * 문단(.para)과 글자가 실제로 겹쳐야 한다(제목·요약·회상 질문·도식만 고르면 null).
   * 세 번 클릭처럼 끝이 다음 문단 맨 앞(0번째 글자)에 걸린 경우는 겹친 것으로 치지 않음.
   */
  function readSelection() {
    const sel = window.getSelection();
    if (!sel || sel.rangeCount === 0 || sel.isCollapsed) return null;
    const anchorEl = elementOf(sel.anchorNode);
    if (anchorEl && anchorEl.closest(IGNORE_SEL)) return null;
    const range = sel.getRangeAt(0);
    const text = squash(sel.toString());
    if (text.length < 2) return null;

    const hits = [];
    el.body.querySelectorAll(".para[data-pid]").forEach((p) => {
      if (!range.intersectsNode(p)) return;
      const t = squash(overlapText(range, p));
      if (t) hits.push({ p, text: t });
    });
    if (hits.length === 0) return null;
    return {
      text,
      pid: hits[0].p.dataset.pid,
      firstText: hits[0].text,
      crosses: hits.length > 1,
      range: range.cloneRange(),
    };
  }

  function sameRange(a, b) {
    try {
      return a.compareBoundaryPoints(Range.START_TO_START, b) === 0 &&
        a.compareBoundaryPoints(Range.END_TO_END, b) === 0;
    } catch (e) {
      return false;
    }
  }

  function checkSelection() {
    if (!active()) return;
    if (locked) {
      hidePopup();
      return;
    }
    const info = readSelection();
    if (!info) {
      if (!el.popup.hidden && !el.popup.contains(document.activeElement)) hidePopup();
      return;
    }
    if (!el.popup.hidden && selInfo && sameRange(selInfo.range, info.range)) return; // 이미 떠 있음
    showPopup(info);
  }

  // ---------------------------------------------------------------------
  // S3-6 태그 팝업 (8.3절)
  // ---------------------------------------------------------------------
  function updatePopupState(info) {
    const tooLong = info.text.length > ASK_MAX;
    const busy = paraBusy(info.pid);
    const notes = [];
    if (locked) {
      notes.push("재구성하는 동안에는 쓸 수 없어요.");
    } else if (op) {
      notes.push("앞의 답을 기다리는 중이에요." + (busy ? "" : " 형광펜은 칠할 수 있어요."));
    } else {
      if (tooLong) notes.push("300자까지만 물어볼 수 있어요. 조금 짧게 골라 주세요.");
      if (info.crosses) notes.push("여러 문단을 골랐어요. '더 쉽게'와 '형광펜'은 첫 문단만 해요.");
    }
    popupButtons.forEach((b) => {
      const tag = b.dataset.tag;
      if (tag === "highlight") {
        // 형광펜은 AI 요청이 아니라 op 가 있어도 켜 둔다. 그 문단을 고치는 중·편집 중·재구성 중이면 끔 (D7-13)
        b.disabled = locked || busy || info.firstText.length > HL_MAX;
      } else {
        b.disabled = locked || !!op || (tag !== "easier" && tooLong) || (tag === "easier" && busy);
      }
    });
    el.popupNote.textContent = notes.join(" ");
    show(el.popupNote, notes.length > 0);
  }

  /** 상단 고정 메뉴(좁은 화면이면 붙어 있는 목차 드롭다운까지)의 아래 끝. */
  function topLimit() {
    let limit = 0;
    const bar = document.querySelector(".topbar");
    if (bar) limit = bar.getBoundingClientRect().bottom;
    const toc = document.querySelector(".toc-select-wrap");
    if (toc && toc.offsetParent !== null) {
      const r = toc.getBoundingClientRect();
      if (r.top <= limit + 4) limit = Math.max(limit, r.bottom);
    }
    return limit;
  }

  function positionPopup(range, node) {
    const pop = node || el.popup;
    const rects = Array.from(range.getClientRects()).filter((r) => r.width > 0 && r.height > 0);
    const box = range.getBoundingClientRect();
    const first = rects[0] || box;
    const last = rects[rects.length - 1] || box;
    const w = pop.offsetWidth;
    const h = pop.offsetHeight;
    const gap = 8;
    // 터치면 처음부터 아래(휴대폰 기본 복사 메뉴가 위에 뜸), 위가 메뉴에 가리면 아래
    const below = lastPointerType === "touch" || first.top - h - gap < topLimit();
    const anchor = below ? last : first;
    const top = below ? anchor.bottom + gap : anchor.top - h - gap;
    const center = anchor.left + anchor.width / 2;
    const maxLeft = document.documentElement.clientWidth - w - gap;
    const left = Math.max(gap, Math.min(center - w / 2, maxLeft));
    pop.style.top = `${Math.round(top + window.scrollY)}px`;
    pop.style.left = `${Math.round(left + window.scrollX)}px`;
    pop.dataset.side = below ? "below" : "above";
  }

  function showPopup(info) {
    selInfo = info;
    updatePopupState(info);
    el.popup.style.visibility = "hidden"; // 크기를 재기 위해 먼저 보이게
    show(el.popup, true);
    positionPopup(info.range);
    el.popup.style.visibility = "";
  }

  function hidePopup() {
    show(el.popup, false);
    selInfo = null;
  }

  function onPopupClick(e) {
    const b = e.target.closest("button[data-tag]");
    inPopupPointer = false;
    if (!b || b.disabled) return;
    const info = selInfo;
    hidePopup();
    if (!info || !active() || locked) return;
    if (b.dataset.tag === "highlight") {
      const sel0 = window.getSelection();
      if (sel0) sel0.removeAllRanges();
      highlightSelection(info);
      return;
    }
    if (op) return;
    const sel = window.getSelection();
    if (sel) sel.removeAllRanges();
    if (b.dataset.tag === "easier") {
      rewriteParagraph(info.pid, info.firstText, null);
    } else {
      askQuestion({ pid: info.pid, text: info.text, tag: b.dataset.tag, range: info.range }, null);
    }
  }

  // ---------------------------------------------------------------------
  // S3-8 질문과 답 패널 (8.4절)
  // ---------------------------------------------------------------------
  function setCollapsed(c) {
    el.panel.classList.toggle("is-collapsed", c);
    el.handle.setAttribute("aria-expanded", String(!c));
    el.handleArrow.textContent = c ? "▴ 펼치기" : "▾ 접기";
  }

  function expandSheet() {
    if (narrowMq.matches) setCollapsed(false);
  }

  function updateCounts() {
    const n = (detail && detail.questions) ? detail.questions.length : 0;
    el.count.textContent = String(n);
    el.handleText.textContent = `질문과 답 (${n})`;
    show(el.empty, el.list.children.length === 0);
  }

  // 10단계: 작은 선 아이콘 (고정 모양만, 사용자 글은 넣지 않음 → createElementNS 로 만든다)
  const SVG_NS = "http://www.w3.org/2000/svg";
  const ICON_SHAPES = {
    arrow: [["line", { x1: "5", y1: "12", x2: "19", y2: "12" }], ["polyline", { points: "13 6 19 12 13 18" }]],
    close: [["line", { x1: "6", y1: "6", x2: "18", y2: "18" }], ["line", { x1: "18", y1: "6", x2: "6", y2: "18" }]],
  };

  function svgIcon(name) {
    const svg = document.createElementNS(SVG_NS, "svg");
    const attrs = {
      viewBox: "0 0 24 24", width: "16", height: "16", fill: "none", stroke: "currentColor",
      "stroke-width": "1.75", "stroke-linecap": "round", "stroke-linejoin": "round",
      "aria-hidden": "true", focusable: "false",
    };
    Object.keys(attrs).forEach((k) => svg.setAttribute(k, attrs[k]));
    (ICON_SHAPES[name] || []).forEach(([tag, a]) => {
      const n = document.createElementNS(SVG_NS, tag);
      Object.keys(a).forEach((k) => n.setAttribute(k, a[k]));
      svg.appendChild(n);
    });
    return svg;
  }

  /** 아이콘만 있는 작은 버튼 (28px, 좁은 화면 36px). label 은 aria-label·title 둘 다. */
  function iconButton(name, label, extraClass) {
    const b = make("button", {
      className: "icon-btn" + (extraClass ? ` ${extraClass}` : ""),
      attrs: { type: "button", "aria-label": label, title: label },
    });
    b.appendChild(svgIcon(name));
    return b;
  }

  /** [→] 문단으로 가기 버튼. 카드 접기/펼치기와 분리(stopPropagation). */
  function goButton(pid, text) {
    const b = iconButton("arrow", "문단으로 가기", "icon-go");
    b.addEventListener("click", (e) => {
      e.stopPropagation();
      goToParagraph(pid, text);
    });
    b.addEventListener("keydown", (e) => e.stopPropagation());
    return b;
  }

  /**
   * 카드 머리: [인용 글 · 태그 칩 · 문단 위치] + 오른쪽 끝 [→].
   * toggle 이 true 면 왼쪽 묶음이 접기/펼치기 버튼 역할(role=button, aria-expanded).
   */
  function cardHead(text, tag, pid, toggle) {
    const head = make("div", { className: "qa-card-head" });
    const info = make("div", { className: "qa-card-info" });
    info.appendChild(make("span", { className: "qa-quote", text: `“${clip(text, 40)}”` }));
    info.appendChild(make("span", { className: "qa-tag", text: TAG_LABEL[tag] || tag }));
    info.appendChild(make("span", { className: "qa-where", text: paraLabel(pid) }));
    if (toggle) {
      info.classList.add("qa-card-toggle");
      info.setAttribute("role", "button");
      info.setAttribute("tabindex", "0");
      info.setAttribute("aria-expanded", "true");
    }
    head.appendChild(info);
    head.appendChild(goButton(pid, text));
    return head;
  }

  /** 답 카드 하나 펼치기/접기 (본문·모델 줄·약점 줄·용어 뜻 도구는 .qa-card-body 안) */
  function setCardOpen(li, open) {
    const body = li.querySelector(".qa-card-body");
    const t = li.querySelector(".qa-card-toggle");
    if (!body || !t) return;
    li.classList.toggle("is-collapsed", !open);
    body.hidden = !open;
    t.setAttribute("aria-expanded", String(open));
  }

  /** 아코디언: li 만 펼치고 다른 답 카드는 모두 접는다 (li 가 null 이면 모두 접음) */
  function openOnly(li) {
    el.list.querySelectorAll(".qa-card[data-qid]").forEach((c) => setCardOpen(c, c === li));
  }

  /** 답 카드. extra = {fresh, weakness, status} (방금 받은 답이면 약점 기록 결과를 문장으로) */
  function makeAnswerCard(q, extra) {
    const li = make("li", {
      className: "qa-card",
      attrs: { "data-qid": q.id, "data-pid": q.paragraph_id },
    });
    const bodyId = `qa-body-${q.id}`;
    const head = cardHead(q.selected_text, q.tag, q.paragraph_id, true);
    const toggle = head.querySelector(".qa-card-toggle");
    toggle.setAttribute("aria-controls", bodyId);
    li.appendChild(head);
    const body = make("div", { className: "qa-card-body", attrs: { id: bodyId } });
    body.appendChild(make("p", { className: "qa-answer", text: q.answer }));

    const who = q.llm_provider ? App.providerName(q.llm_provider) : (q.llm_model || "AI");
    const time = q.elapsed_ms != null ? ` · ${seconds(q.elapsed_ms)}` : "";
    const foot = make("div", { className: "qa-foot" }); // 구분선 아래: 모델·시간·약점
    const meta = make("p", {
      className: "qa-meta" + (q.llm_fallback ? " is-fallback" : ""),
      text: q.llm_fallback ? `대체 모델 ${who}로 답했어요${time}` : `${who}${time}`,
      attrs: { title: q.llm_model ? `모델: ${q.llm_model}` : null },
    });
    foot.appendChild(meta);
    body.appendChild(foot);

    const ex = extra || {};
    if (ex.fresh && ex.weakness && ex.status) {
      // 4단계: weakness 는 개념 단위로 묶인 줄(D4-6) → count 는 질문+퀴즈 합계라 출처별 문구를 쓴다
      const c = ex.weakness.concept || q.concept || "";
      let text;
      if (ex.status === "created") text = `약점 목록에 '${c}'${eulReul(c)} 넣었어요`;
      else if (ex.status === "reopened") text = `해결됨이었던 '${c}'${eulReul(c)} 다시 약점에 넣었어요`;
      else text = `'${c}'${eulReul(c)} 또 물어봤어요 (${App.weaknessSourceText(ex.weakness)})`;
      if (ex.weakness.in_prompt) text += " · 다음 자료에 반영돼요";
      foot.appendChild(make("p", { className: "qa-weak is-new", text }));
    } else if (q.concept) {
      foot.appendChild(make("p", { className: "qa-weak", text: `약점: ${q.concept}` }));
    }

    li.appendChild(body);
    if (q.tag === "term") addTermTools(li, body, q);

    // 머리를 누르면 이 카드만 펼침(이미 펼쳐져 있으면 접음). 문단 이동은 오른쪽 [→] 버튼.
    const flip = () => {
      if (li.classList.contains("is-collapsed")) openOnly(li);
      else setCardOpen(li, false);
    };
    toggle.addEventListener("click", flip);
    toggle.addEventListener("keydown", (e) => {
      if (e.target !== toggle) return;
      if (e.key === "Enter" || e.key === " " || e.key === "Spacebar") {
        e.preventDefault();
        flip();
      }
    });
    return li;
  }

  function makePendingCard(q) {
    const li = make("li", {
      className: "qa-card is-pending",
      attrs: { "data-pid": q.pid, "aria-busy": "true" },
    });
    li.appendChild(cardHead(q.text, q.tag, q.pid));
    const row = make("div", { className: "qa-wait-row" });
    row.appendChild(make("span", { className: "spinner spinner-small", attrs: { "aria-hidden": "true" } }));
    row.appendChild(make("p", { className: "qa-wait", text: "생각하는 중… 0초" }));
    li.appendChild(row);
    li.appendChild(make("p", { className: "qa-wait-sub", attrs: { hidden: true } }));
    const stall = make("div", { className: "qa-actions", attrs: { hidden: true } });
    const btn = make("button", { className: "btn btn-small", text: "다시 시도", attrs: { type: "button" } });
    btn.addEventListener("click", () => {
      // 30초 넘게 응답이 없을 때: 앞 요청은 버리고(늦게 오면 그대로 카드 추가) 새로 묻는다
      if (!op || op.card !== li) return;
      op.w.stop();
      setOp(null);
      askQuestion(q, li);
    });
    stall.appendChild(btn);
    li.appendChild(stall);
    return li;
  }

  function paintPending(card, w, ms) {
    const sec = Math.floor(ms / 1000);
    const s = w.status;
    let main;
    if (ms >= STALL_MS) main = `응답이 없어요 · ${sec}초. 조금 더 기다리거나 다시 시도해 주세요.`;
    else if (ms >= SLOW_MS) main = `평소보다 오래 걸리고 있어요 · ${sec}초`;
    else main = `생각하는 중… ${sec}초`;
    card.querySelector(".qa-wait").textContent = main;

    const sub = card.querySelector(".qa-wait-sub");
    const running = s && s.state === "running";
    const line = running && (ms >= SLOW_MS || isUnusual(s)) ? statusLine(s) : "";
    sub.textContent = line;
    show(sub, !!line);
    card.classList.toggle("is-fallback", !!(running && (s.fallback || s.stage === "fallback")));
    show(card.querySelector(".qa-actions"), ms >= STALL_MS);
  }

  /** 실패 응답 → {message, action: retry|library|reload|none, lines[]} */
  function failureInfo(resp, what) {
    if (resp.networkError) return { message: MSG_NET, action: "retry", lines: [] };
    const d = App.errorDetail(resp);
    if (d && d.code === "NOT_FOUND") {
      return { message: "자료를 찾을 수 없어요. 삭제됐을 수 있어요.", action: "library", lines: [] };
    }
    if (d && d.code === "PARAGRAPH_NOT_FOUND") return { message: d.message, action: "reload", lines: [] };
    if (d && (d.code === "QUESTION_NOT_FOUND" || d.code === "QUESTION_NOT_TERM")) {
      return { message: d.message, action: "reload", lines: [] };
    }
    if (resp.status === 422) {
      return { message: "고른 글을 보낼 수 없어요. 2~300자로 다시 골라 주세요.", action: "none", lines: [] };
    }
    let lines = [];
    if (d && d.llm && (d.code === "LLM_UNAVAILABLE" || d.code === "INVALID_OUTPUT")) {
      lines = App.classifyFailures(d.llm).map((f) => `${App.failureTag(f)}: ${App.failureSentence(f)}`);
    }
    return { message: App.errorText(resp, what), action: "retry", lines };
  }

  /** 오류 안내 + 버튼들을 container 에 그린다. onRetry 는 [다시 시도]. */
  function renderFailure(container, info, onRetry, onClose) {
    container.appendChild(make("p", { className: "qa-error", text: info.message }));
    if (info.lines.length > 0) {
      const ul = make("ul", { className: "qa-error-lines" });
      info.lines.forEach((t) => ul.appendChild(make("li", { text: t })));
      container.appendChild(ul);
    }
    const actions = make("div", { className: "qa-actions" });
    if (info.action === "retry") {
      const b = make("button", { className: "btn btn-small js-ai", text: "다시 시도", attrs: { type: "button" } });
      b.disabled = locked || !!op;
      b.addEventListener("click", onRetry);
      actions.appendChild(b);
    } else if (info.action === "library") {
      actions.appendChild(make("a", { className: "btn btn-small", text: "내 자료함으로", attrs: { href: "#/library" } }));
    } else if (info.action === "reload") {
      const b = make("button", { className: "btn btn-small", text: "새로 고침", attrs: { type: "button" } });
      b.addEventListener("click", reloadMaterial);
      actions.appendChild(b);
    }
    const close = make("button", { className: "btn btn-small", text: "닫기", attrs: { type: "button" } });
    close.addEventListener("click", onClose);
    actions.appendChild(close);
    container.appendChild(actions);
  }

  function makeErrorCard(q, resp) {
    const li = make("li", { className: "qa-card is-error", attrs: { "data-pid": q.pid, role: "alert" } });
    li.appendChild(cardHead(q.text, q.tag, q.pid));
    renderFailure(li, failureInfo(resp, "질문"), () => askQuestion(q, li), () => {
      li.remove(); // 저장된 것 없음
      updateCounts();
    });
    return li;
  }

  function reloadMaterial() {
    const id = mid;
    const view = App.views.material;
    if (id == null || !view) return;
    view.leave();
    view.enter({ id });
  }

  /** 질문 보내기. replaceCard 가 있으면 그 카드 자리에서 다시 시도. */
  async function askQuestion(q, replaceCard) {
    if (op || !active()) return;
    const myToken = token;
    const card = makePendingCard(q);
    if (replaceCard && replaceCard.isConnected) replaceCard.replaceWith(card);
    else el.list.prepend(card);
    openOnly(null); // 새 질문을 기다리는 동안 지난 답 카드는 머리만
    updateCounts();
    expandSheet();
    el.content.scrollTop = 0;
    if (q.range) setHighlight("ask-pending", q.range);

    const jobId = newJobId();
    const t0 = performance.now();
    const w = watchJob(jobId, ASK_POLL_DELAY, (ww, ms) => paintPending(card, ww, ms));
    const myOp = { kind: "ask", pid: q.pid, w, card };
    setOp(myOp);

    const resp = await App.api("POST", `/api/materials/${encodeURIComponent(mid)}/ask`, {
      paragraph_id: q.pid,
      selected_text: q.text,
      tag: q.tag,
      job_id: jobId,
    });
    w.stop();
    if (myToken !== token) return; // 그 사이 다른 자료로 감
    const abandoned = op !== myOp;  // 30초 뒤 [다시 시도]로 버린 요청
    if (!abandoned) {
      setOp(null);
      setHighlight("ask-pending", null);
    }
    const ms = Math.round(performance.now() - t0);

    if (resp.ok && resp.data && resp.data.question) {
      const data = resp.data;
      detail.questions.unshift(data.question);
      const done = makeAnswerCard(data.question, {
        fresh: true, weakness: data.weakness, status: data.weakness_status,
      });
      if (card.isConnected) card.replaceWith(done);
      else el.list.prepend(done);
      openOnly(done); // 새 답 카드만 펼침
      updateCounts();
      expandSheet();
      const llm = data.llm || {};
      console.log(`질문 응답 ${ms}ms (서버 ${llm.elapsed_ms != null ? llm.elapsed_ms : "?"}ms, ${llm.provider || "?"}${llm.fallback ? " 대체" : ""})`);
      return;
    }
    if (abandoned) return; // 버린 요청이 실패한 것은 조용히 무시
    console.warn("질문 실패", resp.status, (App.errorDetail(resp) || {}).code || "");
    card.replaceWith(makeErrorCard(q, resp));
    updateCounts();
  }

  /** 카드 → 그 문단으로 스크롤 + 2초 강조 (선택 글이 그대로 있으면 그 부분만 칠함) */
  function goToParagraph(pid, text) {
    const p = paraEl(pid);
    if (!p) {
      App.toast("그 문단을 찾을 수 없어요.");
      return;
    }
    const det = p.closest("details");
    if (det && !det.open) det.open = true;
    if (narrowMq.matches) setCollapsed(true);
    p.scrollIntoView({ behavior: App.scrollBehavior(), block: "center" });
    flash(p);
    // 4단계: 문단 안에 인용 링크가 있으면 글자 노드가 여럿 → textContent 에서 위치를 찾고 App.textRange 로 Range
    const t = squash(text);
    if (t) {
      const idx = p.textContent.indexOf(t);
      const r = idx >= 0 ? App.textRange(p, idx, idx + t.length) : null;
      if (r) {
        setHighlight("qa-focus", r);
        clearTimeout(focusTimer);
        focusTimer = setTimeout(() => setHighlight("qa-focus", null), FLASH_MS);
      }
    }
  }

  // ---------------------------------------------------------------------
  // S3-9 고쳐 쓴 문단: 편집줄·비교 상자·되돌리기 (8.5절)
  // ---------------------------------------------------------------------
  function uiOf(pid) {
    if (!ui.has(pid)) ui.set(pid, { editor: null, tools: null, status: null, bar: null, compare: null });
    return ui.get(pid);
  }

  /**
   * 문단 → (편집 상자) → [편집] → 상태줄 → 편집줄 → 비교 상자 → 그 문단의 도식 순서로 문단 바로 뒤에 둔다.
   * 8단계 D8-23: 도식(figure.diagram[data-after=pid])도 목록 끝에 넣어 한 번에 다시 놓는다.
   * 형제를 넣거나 지운 뒤에는 늘 이 함수를 부른다 (어떤 경로든 순서가 같게).
   */
  function placeSiblings(pid) {
    const p = paraEl(pid);
    if (!p) return;
    const u = uiOf(pid);
    const fig = el.body.querySelector(`figure.diagram[data-after="${CSS.escape(pid)}"]`);
    const nodes = [u.editor, u.tools, u.status, u.bar, u.compare, fig].filter(Boolean);
    if (nodes.length > 0) p.after(...nodes);
  }

  function fallbackWho(llm) {
    return App.providerName((llm && llm.provider) || "groq"); // 고쳐 쓰기는 Gemini 우선 → 대체는 Groq
  }

  function renderEditBar(pid, llm) {
    const state = detail.edits[pid];
    if (!state) return;
    const u = uiOf(pid);
    const bar = u.bar || make("div", { className: "edit-bar", attrs: { "data-for": pid } });
    bar.textContent = "";
    let t = KIND_BAR[state.kind] || KIND_BAR.easier;
    if (state.edit_count > 1) t += ` (${state.edit_count}번 고침)`;
    bar.appendChild(make("span", { className: "edit-bar-text", text: t }));
    if (state.llm_fallback) {
      bar.appendChild(make("span", {
        className: "badge badge-warn badge-small",
        text: `대체 모델 ${fallbackWho(llm)}로 고쳤어요${state.llm_model ? ` · ${state.llm_model}` : ""}`,
      }));
    }
    const cmp = make("button", {
      className: "btn btn-small js-compare",
      text: u.compare ? "비교 닫기" : "원문 비교",
      attrs: { type: "button", "aria-expanded": String(!!u.compare), "aria-controls": `compare-${pid}` },
    });
    cmp.addEventListener("click", () => toggleCompare(pid));
    const rev = make("button", {
      className: "btn btn-small js-revert",
      text: "되돌리기",
      attrs: { type: "button", "data-for": pid },
    });
    rev.disabled = locked || paraBusy(pid);
    rev.addEventListener("click", () => confirmRevert(pid));
    bar.appendChild(cmp);
    bar.appendChild(rev);
    u.bar = bar;
    placeSiblings(pid);
  }

  function fillCompare(box, pid) {
    const state = detail.edits[pid];
    const p = paraEl(pid);
    box.textContent = "";
    const left = make("div", { className: "compare-col" });
    left.appendChild(make("h4", { text: "처음 원문" }));
    left.appendChild(make("p", { text: state ? state.original_text : "" }));
    const right = make("div", { className: "compare-col is-now" });
    right.appendChild(make("h4", { text: "지금 글" }));
    right.appendChild(make("p", { text: p ? p.textContent : "" }));
    box.appendChild(left);
    box.appendChild(right);
  }

  /** 원문 비교 열기/닫기 (서버 호출 없음, 상태 저장 안 함). force: true 열기 / false 닫기 */
  function toggleCompare(pid, force) {
    if (!detail.edits[pid]) return;
    const u = uiOf(pid);
    const open = force != null ? force : !u.compare;
    if (open && !u.compare) {
      u.compare = make("div", {
        className: "compare",
        attrs: { id: `compare-${pid}`, "data-for": pid, role: "group", "aria-label": `${paraLabel(pid)} 처음 원문과 지금 글 비교` },
      });
      fillCompare(u.compare, pid);
      placeSiblings(pid);
    } else if (!open && u.compare) {
      u.compare.remove();
      u.compare = null;
      placeSiblings(pid);
    }
    const btn = u.bar && u.bar.querySelector(".js-compare");
    if (btn) {
      btn.setAttribute("aria-expanded", String(!!u.compare));
      btn.textContent = u.compare ? "비교 닫기" : "원문 비교";
    }
  }

  function makeStatusBox(pid) {
    const box = make("div", { className: "edit-status", attrs: { "data-for": pid, role: "status", "aria-live": "polite" } });
    return box;
  }

  function paintRewrite(box, w, ms, kind) {
    const sec = Math.floor(ms / 1000);
    const s = w.status;
    const running = s && s.state === "running";
    box.textContent = "";
    box.classList.remove("is-error");
    box.classList.toggle("is-fallback", !!(running && (s.fallback || s.stage === "fallback")));
    const row = make("div", { className: "qa-wait-row" });
    row.appendChild(make("span", { className: "spinner spinner-small", attrs: { "aria-hidden": "true" } }));
    row.appendChild(make("p", {
      className: "edit-status-text",
      text: ms >= SLOW_MS * 2 ? `평소보다 오래 걸리고 있어요 · ${sec}초`
        : kind === "term" ? `용어 뜻을 넣는 중… ${sec}초` : `쉽게 고쳐 쓰는 중… ${sec}초`,
    }));
    box.appendChild(row);
    const line = running ? statusLine(s) : "";
    if (line) box.appendChild(make("p", { className: "edit-status-sub", text: line }));
  }

  /** "더 쉽게": 문단 전체를 고쳐 쓴다. statusBox 가 있으면 그 상태줄에서 다시 시도. */
  function rewriteParagraph(pid, selText, statusBox) {
    return runParaAI("rewrite", pid, { selText }, statusBox);
  }

  /** 용어 뜻 답(질문 qid)을 문단 pid 에 넣는다 (7단계 F3). */
  function applyTerm(qid, pid, statusBox) {
    if (!active()) return;
    if (locked) return;
    if (op) {
      App.toast("앞의 요청을 기다리는 중이에요. 끝난 뒤 다시 해 주세요.");
      return;
    }
    if (editing && editing.pid === pid) {
      App.toast("그 문단을 편집하고 있어요. 먼저 저장하거나 취소해 주세요.");
      return;
    }
    return runParaAI("term", pid, { qid }, statusBox);
  }

  /**
   * 문단 하나를 AI로 바꾸는 공통 흐름 ("더 쉽게" kind=rewrite, 용어 뜻 반영 kind=term)
   *  문단 흐리게 + 상태줄 → GET /api/jobs/{job_id} 폴링 → POST → applyEditResult() / 실패면 상태줄에 오류 + [다시 시도]
   */
  async function runParaAI(kind, pid, opts, statusBox) {
    if (op || locked || !active()) return;
    if (editing && editing.pid === pid) return;
    const p = paraEl(pid);
    if (!p) return;
    const myToken = token;
    const u = uiOf(pid);
    const box = statusBox || u.status || makeStatusBox(pid);
    u.status = box;
    placeSiblings(pid);
    p.classList.add("is-rewriting");
    p.setAttribute("aria-busy", "true");
    const det = p.closest("details");
    if (det && !det.open) det.open = true;
    if (kind === "term") p.scrollIntoView({ behavior: App.scrollBehavior(), block: "center" });

    const jobId = newJobId();
    const t0 = performance.now();
    const w = watchJob(jobId, REWRITE_POLL_DELAY, (ww, ms) => paintRewrite(box, ww, ms, kind));
    const myOp = { kind, pid, w };
    setOp(myOp);

    let url;
    let body;
    if (kind === "term") {
      url = `/api/materials/${encodeURIComponent(mid)}/apply-term`;
      body = { question_id: opts.qid, paragraph_id: pid, job_id: jobId };
    } else {
      url = `/api/materials/${encodeURIComponent(mid)}/rewrite`;
      body = { paragraph_id: pid, job_id: jobId };
      const sel = squash(opts.selText).slice(0, ASK_MAX);
      if (sel) body.selected_text = sel;
    }
    const resp = await App.api("POST", url, body);
    w.stop();
    if (myToken !== token) return;
    setOp(null);
    p.classList.remove("is-rewriting");
    p.removeAttribute("aria-busy");
    const ms = Math.round(performance.now() - t0);

    if (resp.ok && resp.data && typeof resp.data.text === "string") {
      const d = resp.data;
      box.remove();
      u.status = null;
      placeSiblings(pid);
      const notes = [];
      if (kind === "term") {
        const q = (detail.questions || []).find((x) => x.id === opts.qid);
        if (q) {
          q.applied_pids = Array.from(new Set([...(q.applied_pids || []), pid]));
          updateAppliedLines();
        }
        notes.push(`${paraLabel(pid)}에 용어 뜻을 넣었어요.`);
      }
      notes.push(...applyEditResult(pid, d, d.llm));
      const llm = d.llm || {};
      console.log(`${kind === "term" ? "용어 뜻 반영" : "고쳐 쓰기"} ${ms}ms (서버 ${llm.elapsed_ms != null ? llm.elapsed_ms : "?"}ms, ${llm.provider || "?"}${llm.fallback ? " 대체" : ""}, 재시도 ${llm.retries || 0})`);
      if (llm.fallback) notes.unshift(`기본 모델이 답하지 않아 대체 모델 ${fallbackWho(llm)}로 ${kind === "term" ? "넣었어요" : "고쳤어요"}.`);
      if (notes.length > 0) App.toast(notes.join(" "));
      return;
    }

    // 실패: 문단 글은 그대로, 상태줄에 오류 + [다시 시도] [닫기]
    console.warn(kind === "term" ? "용어 뜻 반영 실패" : "고쳐 쓰기 실패", resp.status, (App.errorDetail(resp) || {}).code || "");
    box.textContent = "";
    box.classList.remove("is-fallback");
    box.classList.add("is-error");
    const retry = kind === "term"
      ? () => applyTerm(opts.qid, pid, box)
      : () => rewriteParagraph(pid, opts.selText, box);
    renderFailure(box, failureInfo(resp, kind === "term" ? "용어 뜻 반영" : "고쳐 쓰기"), retry, () => {
      box.remove();
      u.status = null;
      placeSiblings(pid);
    });
  }

  /**
   * 고친 글 응답(rewrite·apply-term·edit) 반영: 문단 글·편집줄·비교 상자·목록·형광펜.
   * 돌려주는 값: 토스트에 붙일 문장 목록 (지워진 형광펜 등)
   */
  function applyEditResult(pid, d, llm) {
    const p = paraEl(pid);
    setParaText(pid, d.text);
    if (p) p.classList.add("is-edited");
    if (d.edit) detail.edits[pid] = d.edit;
    renderEditBar(pid, llm);
    const u = uiOf(pid);
    if (u.compare) fillCompare(u.compare, pid);
    renderEditList();
    if (Array.isArray(d.highlights)) setParaHighlights(pid, d.highlights);
    else paintHighlights();
    if (p) flash(p);
    const notes = [];
    if (d.highlights_removed > 0) notes.push(`형광펜 ${d.highlights_removed}개는 글이 바뀌어 지웠어요.`);
    return notes;
  }

  function confirmRevert(pid) {
    App.confirmModal({
      title: "원문으로 되돌릴까요?",
      body: "고친 글은 기록으로만 남고, 처음 원문이 다시 보여요. 이 문단의 형광펜 중 원문에 없는 글은 지워져요.",
      confirmText: "되돌리기",
      onConfirm: async () => {
        const myToken = token;
        const resp = await App.api("POST", `/api/materials/${encodeURIComponent(mid)}/revert`, { paragraph_id: pid });
        if (myToken !== token) return "";
        if (!resp.ok || !resp.data) {
          return resp.networkError
            ? "서버와 연결이 끊겼어요. 서버가 켜져 있으면 [되돌리기]를 다시 눌러 주세요."
            : App.errorText(resp, "되돌리기");
        }
        applyRevert(pid, resp.data);
        return "";
      },
    });
  }

  function applyRevert(pid, data) {
    setParaText(pid, data.text);
    const p = paraEl(pid);
    const u = uiOf(pid);
    [u.bar, u.compare].forEach((n) => { if (n) n.remove(); });
    u.bar = null;
    u.compare = null;
    placeSiblings(pid);
    delete detail.edits[pid];
    renderEditList();
    // 되돌리면 그 문단에 넣었던 용어 뜻 반영도 비활성 → 카드의 "반영함"에서 뺀다
    (detail.questions || []).forEach((q) => {
      if (q.applied_pids) q.applied_pids = q.applied_pids.filter((x) => x !== pid);
    });
    updateAppliedLines();
    if (Array.isArray(data.highlights)) setParaHighlights(pid, data.highlights);
    else paintHighlights();
    if (p) {
      p.classList.remove("is-edited");
      flash(p);
    }
    let msg = "처음 원문으로 되돌렸어요.";
    if (data.highlights_removed > 0) msg += ` 형광펜 ${data.highlights_removed}개는 원문에 없는 글이라 지웠어요.`;
    App.toast(msg);
  }

  /** 패널 아래 '고쳐 쓴 문단' 목록 */
  function renderEditList() {
    el.editList.textContent = "";
    const pids = Object.keys(detail.edits || {}).sort((a, b) => pidOrder(a) - pidOrder(b));
    pids.forEach((pid) => {
      const st = detail.edits[pid];
      const li = make("li", { className: "edit-item", attrs: { "data-pid": pid } });
      let t = `${paraLabel(pid)} · ${KIND_LIST[st.kind] || KIND_LIST.easier} (${st.edit_count}번)`;
      if (st.llm_fallback) t += " (대체 모델 Groq)";
      li.appendChild(make("p", { className: "edit-item-title", text: t }));
      const actions = make("div", { className: "qa-actions" });
      const go = make("button", { className: "btn btn-small", text: "문단으로 가기", attrs: { type: "button" } });
      go.addEventListener("click", () => goToParagraph(pid, ""));
      const cmp = make("button", { className: "btn btn-small", text: "원문 비교", attrs: { type: "button" } });
      cmp.addEventListener("click", () => {
        toggleCompare(pid, true);
        goToParagraph(pid, "");
      });
      const rev = make("button", { className: "btn btn-small js-revert", text: "되돌리기", attrs: { type: "button", "data-for": pid } });
      rev.disabled = locked || paraBusy(pid);
      rev.addEventListener("click", () => confirmRevert(pid));
      actions.appendChild(go);
      actions.appendChild(cmp);
      actions.appendChild(rev);
      li.appendChild(actions);
      el.editList.appendChild(li);
    });
    show(el.editEmpty, pids.length === 0);
  }

  // ---------------------------------------------------------------------
  // 7단계 F1 형광펜 (9단계부터 화면이 띠 div 를 직접 그림, 문단 DOM 은 바꾸지 않음)
  // ---------------------------------------------------------------------
  function sortHls() {
    hls.sort((a, b) => (pidOrder(a.paragraph_id) - pidOrder(b.paragraph_id)) || (a.start - b.start));
  }

  /** 서버 응답의 그 문단 형광펜 목록으로 바꾸고 다시 칠한다 */
  function setParaHighlights(pid, list) {
    const rest = hls.filter((h) => h.paragraph_id !== pid);
    hls.length = 0;
    hls.push(...rest, ...(list || []));
    sortHls();
    paintHighlights();
    renderHlList();
  }

  /**
   * 형광펜 → 문단 textContent 안 JS 위치. 서버 위치(파이썬 글자 단위)가 맞으면 그대로,
   * 아니면(이모지 등으로 어긋남) 같은 글 중 서버 위치에 가장 가까운 곳.
   */
  function resolveHl(h) {
    const p = paraEl(h.paragraph_id);
    if (!p || !h.text) return null;
    const t = p.textContent;
    let s = -1;
    if (t.slice(h.start, h.end) === h.text) {
      s = h.start;
    } else {
      let best = Infinity;
      let i = t.indexOf(h.text);
      while (i >= 0) {
        const dist = Math.abs(i - h.start);
        if (dist < best) {
          best = dist;
          s = i;
        }
        i = t.indexOf(h.text, i + 1);
      }
    }
    return s < 0 ? null : { h, p, s, e: s + h.text.length };
  }

  /**
   * 형광펜 위치(hlSpans)를 다시 찾고 띠를 그린다. 문단 DOM 은 바꾸지 않음.
   * 띠: #material-body 안 맨 끝 <div class="hl-layer"> 에 줄마다 <div class="hl-band"> (drawHlBands)
   */
  function paintHighlights() {
    hlSpans = [];
    hls.forEach((h) => {
      const r = resolveHl(h);
      if (r) hlSpans.push(r);
    });
    drawHlBands();
  }

  // --- 형광펜 띠 그리기 (9단계: CSS Highlight API 대신 화면이 직접 그림) ---
  // 띠 세로 = 그 글꼴의 한글 잉크 높이(canvas measureText) + 위아래 여백 HL_PAD_EM.
  // 기준선(baseline)은 Range 사각형 높이를 글꼴 ascent:descent 비율로 나눠 찾는다 → Chrome·Safari 가
  // 사각형 높이를 조금 다르게 줘도 기준선 비율은 같아서 한글 위아래가 고르게 덮임.
  const HL_PAD_EM = 0.12;        // 한글 잉크 위아래에 더하는 여백 (글자 크기 배)
  const HL_MIN_GAP_EM = 0.45;    // 위아래 줄 띠 사이 최소 간격 (글자 크기 배)
  const HL_SAMPLE = "가각갛힣빛뷁읽값";  // 한글 잉크 위아래 범위를 재는 글자
  let hlLayer = null;
  let hlRaf = 0;
  const hlMetricCache = new Map();
  let hlCanvas = null;

  function ensureHlLayer() {
    if (!el.body) return null;
    if (!hlLayer) {
      hlLayer = document.createElement("div");
      hlLayer.className = "hl-layer";
      hlLayer.setAttribute("aria-hidden", "true");
    }
    if (hlLayer.parentNode !== el.body) el.body.appendChild(hlLayer); // reader.js 가 본문을 다시 만들면 다시 붙임
    return hlLayer;
  }

  /** 문단 글꼴 치수 (px). fa/fd = 글꼴 ascent/descent, ia/id = 한글 잉크 위/아래, lh = 줄 높이 */
  function hlMetrics(p) {
    const cs = getComputedStyle(p);
    const size = parseFloat(cs.fontSize) || 17;
    const font = `${cs.fontStyle} ${cs.fontWeight} ${cs.fontSize} ${cs.fontFamily}`;
    let lh = parseFloat(cs.lineHeight);
    if (!Number.isFinite(lh)) lh = size * 1.2;
    const key = `${font}|${lh}`;
    if (hlMetricCache.has(key)) return hlMetricCache.get(key);
    // 기본값: SF 글꼴 근사치 (canvas 치수를 못 얻을 때)
    let fa = 0.95 * size, fd = 0.24 * size, ia = 0.82 * size, id = 0.08 * size;
    try {
      hlCanvas = hlCanvas || document.createElement("canvas");
      const ctx = hlCanvas.getContext("2d");
      ctx.font = font;
      const m = ctx.measureText(HL_SAMPLE);
      if (m.fontBoundingBoxAscent > 0 && m.fontBoundingBoxDescent >= 0) {
        fa = m.fontBoundingBoxAscent;
        fd = m.fontBoundingBoxDescent;
      }
      if (m.actualBoundingBoxAscent > 0) {
        ia = m.actualBoundingBoxAscent;
        id = Math.max(0, m.actualBoundingBoxDescent || 0);
      }
    } catch (e) { /* 기본값 사용 */ }
    const v = { size, fa, fd, ia, id, lh };
    hlMetricCache.set(key, v);
    return v;
  }

  /** 줄 사각형(가장 큰 글자 상자) → 띠 위·아래 (화면 좌표) */
  function hlBandY(ref, m) {
    const baseline = ref.top + ref.height * (m.fa / (m.fa + m.fd));
    const pad = HL_PAD_EM * m.size;
    let top = baseline - m.ia - pad;
    let bottom = baseline + m.id + pad;
    const maxH = m.lh - HL_MIN_GAP_EM * m.size; // 위아래 줄 띠가 붙지 않게
    if (bottom - top > maxH) {
      const c = (top + bottom) / 2;
      top = c - maxH / 2;
      bottom = c + maxH / 2;
    }
    return { top, bottom };
  }

  /** 다음 화면 그리기 때 한 번만 다시 그림 (창 크기·도식·접기 등 레이아웃 변화) */
  function scheduleHlDraw() {
    if (hlRaf) return;
    hlRaf = requestAnimationFrame(() => {
      hlRaf = 0;
      drawHlBands();
    });
  }

  function drawHlBands() {
    if (hlRaf) {
      cancelAnimationFrame(hlRaf);
      hlRaf = 0;
    }
    const layer = ensureHlLayer();
    if (!layer) return;
    layer.textContent = "";
    if (!active() || hlSpans.length === 0) return;
    const b = el.body.getBoundingClientRect();
    if (b.width === 0 && b.height === 0) return; // 화면이 숨겨짐 → 다시 보일 때 ResizeObserver 가 그림
    const ox = b.left + el.body.clientLeft - el.body.scrollLeft;
    const oy = b.top + el.body.clientTop - el.body.scrollTop;
    // 문단마다 모든 형광펜 사각형을 모아 줄 단위로 합친다 (겹친 형광펜도 한 번만 칠함)
    const byPara = new Map();
    hlSpans.forEach((sp) => {
      if (!sp.p.isConnected) return;
      // 접힌 섹션(<details> 닫힘) 안 문단은 Chrome 이 옛 위치 사각형을 돌려줘서 직접 건너뜀
      if (sp.p.closest("details:not([open])")) return;
      if (typeof sp.p.checkVisibility === "function" && !sp.p.checkVisibility()) return;
      const rg = App.textRange(sp.p, sp.s, sp.e);
      if (!rg) return;
      const list = byPara.get(sp.p) || [];
      Array.from(rg.getClientRects()).forEach((r) => {
        if (r.width >= 1 && r.height >= 1) list.push(r); // 줄 끝 0폭 사각형 제외
      });
      byPara.set(sp.p, list);
    });
    const frag = document.createDocumentFragment();
    byPara.forEach((rects, p) => {
      if (rects.length === 0) return;
      const m = hlMetrics(p);
      rects.sort((x, y) => (x.top + x.bottom) - (y.top + y.bottom) || x.left - y.left);
      const lines = []; // {cy, ref, segs:[[l, r]]}
      rects.forEach((r) => {
        const cy = (r.top + r.bottom) / 2;
        let line = lines.find((L) => Math.abs(L.cy - cy) < m.lh / 2);
        if (!line) {
          line = { cy, ref: r, segs: [] };
          lines.push(line);
        }
        if (r.height > line.ref.height) line.ref = r; // 인용 [n](작은 글자)이 아니라 본문 글자 상자 기준
        line.segs.push([r.left, r.right]);
      });
      lines.forEach((L) => {
        const y = hlBandY(L.ref, m);
        L.segs.sort((x, z) => x[0] - z[0]);
        const merged = [];
        L.segs.forEach((s) => {
          const last = merged[merged.length - 1];
          if (last && s[0] <= last[1] + 1) last[1] = Math.max(last[1], s[1]);
          else merged.push([s[0], s[1]]);
        });
        merged.forEach(([l, r]) => {
          const d = document.createElement("div");
          d.className = "hl-band";
          d.style.left = `${(l - ox).toFixed(2)}px`;
          d.style.top = `${(y.top - oy).toFixed(2)}px`;
          d.style.width = `${(r - l).toFixed(2)}px`;
          d.style.height = `${(y.bottom - y.top).toFixed(2)}px`;
          frag.appendChild(d);
        });
      });
    });
    layer.appendChild(frag);
  }

  // 레이아웃이 바뀌면 다시 그림: 본문 크기(창 크기·접기/펼치기·도식·편집 상자) + 본문 안 요소 추가·삭제 + 글꼴 로딩
  if (typeof ResizeObserver === "function" && el.body) {
    new ResizeObserver(() => { if (active()) scheduleHlDraw(); }).observe(el.body);
  }
  if (typeof MutationObserver === "function" && el.body) {
    new MutationObserver((muts) => {
      if (!active() || hlSpans.length === 0) return;
      // 띠 레이어 자신의 변화는 무시 (무한 반복 방지)
      const onlyLayer = (mu) => hlLayer && (hlLayer.contains(mu.target)
        || (mu.type === "childList" && [...mu.addedNodes, ...mu.removedNodes].every((n) => n === hlLayer)));
      if (muts.every(onlyLayer)) return;
      scheduleHlDraw();
    }).observe(el.body, { childList: true, subtree: true, characterData: true });
  }
  if (el.body) el.body.addEventListener("toggle", () => { if (active()) scheduleHlDraw(); }, true); // <details> 섹션 접기·펼치기
  window.addEventListener("resize", () => { if (active()) scheduleHlDraw(); });
  if (document.fonts) {
    const onFonts = () => {
      hlMetricCache.clear();
      if (active()) scheduleHlDraw();
    };
    if (document.fonts.ready) document.fonts.ready.then(onFonts);
    if (typeof document.fonts.addEventListener === "function") document.fonts.addEventListener("loadingdone", onFonts);
  }

  /** 팝업 [형광펜]: 첫 문단과 겹친 부분만 칠한다 (D7-8) */
  async function highlightSelection(info) {
    if (!active() || locked || paraBusy(info.pid)) return;
    const p = paraEl(info.pid);
    if (!p) return;
    const range = info.range;
    const whole = document.createRange();
    whole.selectNodeContents(p);
    let start = 0;
    if (range.compareBoundaryPoints(Range.START_TO_START, whole) > 0) {
      const pre = document.createRange();
      pre.setStart(p, 0);
      pre.setEnd(range.startContainer, range.startOffset);
      start = pre.toString().length;
    }
    const raw = overlapText(range, p);
    const text = raw.trim();
    if (!text) return;
    start += raw.length - raw.replace(/^\s+/, "").length; // 앞 공백만큼
    if (text.length > HL_MAX) {
      App.toast("형광펜은 2000자까지 칠할 수 있어요. 조금 짧게 골라 주세요.");
      return;
    }
    const myToken = token;
    const resp = await App.api("POST", `/api/materials/${encodeURIComponent(mid)}/highlights`, {
      paragraph_id: info.pid, text, start,
    });
    if (myToken !== token) return;
    if (resp.ok && resp.data && Array.isArray(resp.data.highlights)) {
      setParaHighlights(info.pid, resp.data.highlights);
      return;
    }
    const d = App.errorDetail(resp);
    if (d && d.code === "HIGHLIGHT_STALE") {
      App.toast(d.message, { actionText: "새로 고침", onAction: reloadMaterial });
    } else if (resp.status === 422) {
      App.toast("칠할 글을 다시 골라 주세요.");
    } else {
      App.toast(App.errorText(resp, "형광펜"));
    }
  }

  async function deleteHighlight(h, btn) {
    if (!active() || locked || !h) return;
    if (btn) btn.disabled = true;
    const myToken = token;
    const resp = await App.api("DELETE", `/api/materials/${encodeURIComponent(mid)}/highlights/${encodeURIComponent(h.id)}`);
    if (myToken !== token) return;
    if (resp.ok || resp.status === 404) { // 404 = 이미 지워짐 → 지운 것으로 처리
      const i = hls.findIndex((x) => x.id === h.id);
      if (i >= 0) hls.splice(i, 1);
      paintHighlights();
      renderHlList();
      App.toast(resp.ok ? "형광펜을 지웠어요." : "이미 지워진 형광펜이에요.");
      return;
    }
    if (btn) btn.disabled = false;
    App.toast(App.errorText(resp, "형광펜 지우기"));
  }

  /** 화면 좌표 → 문단 textContent 안 위치 */
  function caretOffset(p, x, y) {
    let node = null;
    let offset = 0;
    if (typeof document.caretPositionFromPoint === "function") {
      const cp = document.caretPositionFromPoint(x, y);
      if (!cp) return null;
      node = cp.offsetNode;
      offset = cp.offset;
    } else if (typeof document.caretRangeFromPoint === "function") {
      const r = document.caretRangeFromPoint(x, y);
      if (!r) return null;
      node = r.startContainer;
      offset = r.startOffset;
    } else {
      return null;
    }
    if (!node || !p.contains(node)) return null;
    const pre = document.createRange();
    pre.setStart(p, 0);
    pre.setEnd(node, offset);
    return pre.toString().length;
  }

  /** 본문 클릭(선택 없음): 칠한 곳이면 [형광펜 지우기] 팝업 */
  function onBodyClick(e) {
    if (!active() || locked || hlSpans.length === 0) return;
    if (e.target.closest("a, button, textarea, select, .para-editor")) return;
    const p = e.target.closest(".para[data-pid]");
    if (!p) return;
    const sel = window.getSelection();
    if (sel && !sel.isCollapsed) return;
    const off = caretOffset(p, e.clientX, e.clientY);
    if (off == null) return;
    const hit = hlSpans.find((x) => x.p === p && off >= x.s && off <= x.e);
    if (!hit) return;
    if (paraBusy(hit.h.paragraph_id)) return;
    showHlPopup(hit);
  }

  function showHlPopup(hit) {
    const r = App.textRange(hit.p, hit.s, hit.e);
    if (!r) return;
    hlTarget = hit.h;
    el.hlPopup.style.visibility = "hidden";
    show(el.hlPopup, true);
    positionPopup(r, el.hlPopup);
    el.hlPopup.style.visibility = "";
    el.hlPopupDel.disabled = locked;
  }

  function hideHlPopup() {
    show(el.hlPopup, false);
    hlTarget = null;
  }

  /** 패널 "형광펜 (n)" 목록: 한 줄 [문단 1-1 · "글…"][→][×] (Q7-3, 10단계 아이콘) */
  function renderHlList() {
    el.hlList.textContent = "";
    hls.forEach((h) => {
      const li = make("li", { className: "edit-item hl-item", attrs: { "data-hid": h.id, "data-pid": h.paragraph_id } });
      const full = `${paraLabel(h.paragraph_id)} · “${squash(h.text)}”`;
      const title = make("p", { className: "edit-item-title hl-item-title", attrs: { title: clip(full, 300) } });
      title.appendChild(document.createTextNode(`${paraLabel(h.paragraph_id)} · `));
      title.appendChild(make("span", { className: "hl-text", text: `“${clip(h.text, 200)}”` }));
      li.appendChild(title);
      const go = goButton(h.paragraph_id, "");
      const del = iconButton("close", "형광펜 지우기", "icon-del js-hl-del");
      del.disabled = locked;
      del.addEventListener("click", () => deleteHighlight(h, del));
      li.appendChild(go);
      li.appendChild(del);
      el.hlList.appendChild(li);
    });
    el.hlCount.textContent = String(hls.length);
    show(el.hlEmpty, hls.length === 0);
  }

  // ---------------------------------------------------------------------
  // 7단계 F4 문단 직접 편집 (제자리 textarea)
  // ---------------------------------------------------------------------
  function makeParaTools(pid) {
    const box = make("div", { className: "para-tools", attrs: { "data-for": pid } });
    const b = make("button", {
      className: "btn-icon js-edit",
      text: "편집",
      attrs: { type: "button", "data-for": pid, "aria-label": `${paraLabel(pid)} 편집` },
    });
    b.disabled = locked || !!editing || paraBusy(pid);
    b.addEventListener("click", () => startEdit(pid));
    box.appendChild(b);
    return box;
  }

  function autoSize(ta) {
    ta.style.height = "auto";
    ta.style.height = `${ta.scrollHeight + 2}px`;
  }

  function startEdit(pid) {
    if (!active() || locked) return;
    if (editing) {
      if (editing.pid !== pid) App.toast("먼저 열린 편집을 저장하거나 취소해 주세요.");
      editing.ta.focus();
      return;
    }
    if (paraBusy(pid)) return;
    const p = paraEl(pid);
    if (!p) return;
    hidePopup();
    hideHlPopup();
    const u = uiOf(pid);
    const label = paraLabel(pid);
    const box = make("div", { className: "para-editor", attrs: { "data-for": pid, role: "group", "aria-label": `${label} 편집` } });
    const ta = make("textarea", { className: "para-editor-input", attrs: { "aria-label": `${label} 글`, rows: "3", spellcheck: "false" } });
    ta.value = p.textContent;
    const foot = make("div", { className: "para-editor-foot" });
    const count = make("span", { className: "para-editor-count", attrs: { "aria-live": "off" } });
    const hint = make("span", { className: "hint para-editor-hint", text: "⌘/Ctrl+Enter 저장 · Esc 취소. 인용 [1]은 글자 그대로 두면 링크로 남아요." });
    const btns = make("div", { className: "para-editor-btns" });
    const cancel = make("button", { className: "btn btn-small", text: "취소", attrs: { type: "button" } });
    const save = make("button", { className: "btn btn-small btn-primary", text: "저장", attrs: { type: "button" } });
    btns.appendChild(cancel);
    btns.appendChild(save);
    foot.appendChild(count);
    foot.appendChild(hint);
    foot.appendChild(btns);
    const msg = make("p", { className: "para-editor-msg", attrs: { role: "status", "aria-live": "polite" } });
    msg.hidden = true;
    box.appendChild(ta);
    box.appendChild(foot);
    box.appendChild(msg);

    const updateCount = () => {
      const n = squash(ta.value).length;
      count.textContent = `${n}/${EDIT_MAX}`;
      count.classList.toggle("is-over", n > EDIT_MAX || n === 0);
    };
    ta.addEventListener("input", () => {
      autoSize(ta);
      updateCount();
      if (!msg.hidden && msg.classList.contains("is-error")) show(msg, false);
    });
    ta.addEventListener("keydown", (e) => {
      if (e.isComposing || e.keyCode === 229) return; // 한글 조합 중
      if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        if (!editing || !editing.saving) closeEdit(true);
      } else if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
        e.preventDefault();
        saveEdit();
      }
    });
    cancel.addEventListener("click", () => closeEdit(true));
    save.addEventListener("click", saveEdit);

    p.hidden = true;
    u.editor = box;
    if (u.tools) show(u.tools, false);
    placeSiblings(pid);
    editing = { pid, box, ta, save, cancel, msg, saving: false };
    refreshButtons();
    updateCount();
    autoSize(ta);
    ta.focus();
  }

  function closeEdit(focusBack) {
    if (!editing) return;
    const { pid, box } = editing;
    const p = paraEl(pid);
    const u = uiOf(pid);
    box.remove();
    u.editor = null;
    if (p) p.hidden = false;
    if (u.tools) show(u.tools, true);
    placeSiblings(pid);
    editing = null;
    refreshButtons();
    if (focusBack && u.tools) {
      const b = u.tools.querySelector(".js-edit");
      if (b) b.focus();
    }
  }

  function editMsg(text, isError) {
    if (!editing) return;
    editing.msg.textContent = text;
    editing.msg.classList.toggle("is-error", !!isError);
    show(editing.msg, !!text);
  }

  async function saveEdit() {
    if (!editing || editing.saving || locked) return;
    const ed = editing;
    const text = squash(ed.ta.value);
    if (!text) {
      editMsg("빈 글은 저장할 수 없어요. 그만두려면 [취소]를 눌러 주세요.", true);
      ed.ta.focus();
      return;
    }
    if (text.length > EDIT_MAX) {
      editMsg(`문단은 ${EDIT_MAX}자까지 쓸 수 있어요. 지금 ${text.length}자예요.`, true);
      ed.ta.focus();
      return;
    }
    const myToken = token;
    ed.saving = true;
    [ed.ta, ed.save, ed.cancel].forEach((n) => { n.disabled = true; });
    editMsg("저장하고 있어요…", false);
    const resp = await App.api("POST", `/api/materials/${encodeURIComponent(mid)}/edit`, { paragraph_id: ed.pid, text });
    if (myToken !== token || editing !== ed) return;
    ed.saving = false;
    [ed.ta, ed.save, ed.cancel].forEach((n) => { n.disabled = false; });

    if (resp.ok && resp.data && typeof resp.data.text === "string") {
      const d = resp.data;
      const pid = ed.pid;
      closeEdit(true);
      if (!d.changed) {
        App.toast("바뀐 내용이 없어서 그대로 뒀어요.");
        return;
      }
      const notes = ["고친 글을 저장했어요."];
      if (d.removed_citations > 0) notes.push(`참고문헌에 없는 인용 번호 ${d.removed_citations}개는 지웠어요.`);
      notes.push(...applyEditResult(pid, d, null));
      App.toast(notes.join(" "));
      return;
    }
    // 실패: 편집 상자를 닫지 않고 쓴 글 유지 (8절)
    let m;
    if (resp.networkError) m = "서버와 연결이 끊겼어요. 서버가 켜져 있으면 [저장]을 다시 눌러 주세요.";
    else if (resp.status === 422) m = `문단은 1~${EDIT_MAX}자로 써 주세요.`;
    else m = App.errorText(resp, "편집 저장");
    editMsg(m, true);
    ed.ta.focus();
  }

  // ---------------------------------------------------------------------
  // 7단계 F3 용어 뜻 카드 → 본문 문단 (끌어다 놓기 + [이 문단에 반영])
  // ---------------------------------------------------------------------
  function paraOptions() {
    const out = [];
    const secs = (detail && detail.material && detail.material.sections) || [];
    secs.forEach((s) => (s.paragraphs || []).forEach((x) => {
      const p = paraEl(x.id);
      out.push({ pid: x.id, text: `${paraLabel(x.id)} · ${clip(p ? p.textContent : x.text, 24)}` });
    }));
    return out;
  }

  function appliedText(q) {
    const list = (q.applied_pids || []).slice().sort((a, b) => pidOrder(a) - pidOrder(b));
    return list.length > 0 ? `${list.map(paraLabel).join(", ")}에 반영함` : "";
  }

  /** 카드의 "문단 1-2에 반영함" 줄을 detail.questions[].applied_pids 에 맞춘다 */
  function updateAppliedLines() {
    el.list.querySelectorAll(".qa-card[data-qid]").forEach((li) => {
      const line = li.querySelector(".qa-applied");
      if (!line) return;
      const q = (detail.questions || []).find((x) => String(x.id) === li.dataset.qid);
      const t = q ? appliedText(q) : "";
      line.textContent = t;
      show(line, !!t);
    });
  }

  /** li = 카드(끌기 대상, 접혀도 끌 수 있음), body = 펼쳤을 때만 보이는 부분 */
  function addTermTools(li, body, q) {
    li.classList.add("is-term");
    li.setAttribute("draggable", "true");
    li.addEventListener("dragstart", (e) => {
      if (locked || op || e.target !== li) {
        if (e.target === li) e.preventDefault();
        return;
      }
      dragQid = q.id;
      e.dataTransfer.effectAllowed = "copy";
      e.dataTransfer.setData("text/plain", q.selected_text || "");
      document.body.classList.add("is-dragging-term");
    });
    li.addEventListener("dragend", () => {
      dragQid = null;
      clearDropTarget();
      document.body.classList.remove("is-dragging-term");
    });

    const applied = make("p", { className: "qa-applied", text: appliedText(q) });
    show(applied, !!appliedText(q));
    body.appendChild(applied);

    const box = make("div", { className: "term-apply" });
    box.appendChild(make("p", { className: "hint term-drag-hint", text: "카드를 본문 문단 위로 끌어다 놓아도 돼요." }));
    const open = make("button", {
      className: "btn btn-small js-ai",
      text: "이 문단에 반영",
      attrs: { type: "button", "aria-expanded": "false" },
    });
    open.disabled = locked || !!op;
    const chooser = make("div", { className: "term-chooser" });
    chooser.hidden = true;
    const selId = `term-target-${q.id}`;
    chooser.appendChild(make("label", { className: "sr-only", text: "용어 뜻을 넣을 문단", attrs: { for: selId } }));
    const select = make("select", { className: "term-select", attrs: { id: selId } });
    const go = make("button", { className: "btn btn-small btn-primary js-ai", text: "반영", attrs: { type: "button" } });
    const cancel = make("button", { className: "btn btn-small", text: "취소", attrs: { type: "button" } });
    chooser.appendChild(select);
    chooser.appendChild(go);
    chooser.appendChild(cancel);

    const close = () => {
      chooser.hidden = true;
      open.hidden = false;
      open.setAttribute("aria-expanded", "false");
    };
    open.addEventListener("click", () => {
      select.textContent = "";
      paraOptions().forEach((o) => {
        const opt = make("option", { text: o.text, attrs: { value: o.pid } });
        if (o.pid === q.paragraph_id) opt.selected = true;
        select.appendChild(opt);
      });
      chooser.hidden = false;
      open.hidden = true;
      open.setAttribute("aria-expanded", "true");
      go.disabled = locked || !!op;
      select.focus();
    });
    cancel.addEventListener("click", () => {
      close();
      open.focus();
    });
    go.addEventListener("click", () => {
      const pid = select.value;
      if (!pid) return;
      close();
      applyTerm(q.id, pid);
    });
    box.appendChild(open);
    box.appendChild(chooser);
    body.appendChild(box);
  }

  let dropTarget = null;
  function setDropTarget(p) {
    if (dropTarget === p) return;
    clearDropTarget();
    dropTarget = p;
    p.classList.add("is-drop-target");
  }
  function clearDropTarget() {
    if (dropTarget) dropTarget.classList.remove("is-drop-target");
    dropTarget = null;
  }

  function dropPara(e) {
    const t = e.target && e.target.nodeType === 1 ? e.target : e.target && e.target.parentElement;
    const p = t ? t.closest(".para[data-pid]") : null;
    return p && !p.hidden ? p : null;
  }

  el.body.addEventListener("dragover", (e) => {
    if (dragQid == null || !active()) return;
    const p = dropPara(e);
    if (!p) {
      clearDropTarget();
      return;
    }
    e.preventDefault();
    e.dataTransfer.dropEffect = "copy";
    setDropTarget(p);
  });
  el.body.addEventListener("dragleave", (e) => {
    if (!e.relatedTarget || !el.body.contains(e.relatedTarget)) clearDropTarget();
  });
  el.body.addEventListener("drop", (e) => {
    if (dragQid == null || !active()) return;
    const p = dropPara(e);
    clearDropTarget();
    if (!p) return;
    e.preventDefault();
    const qid = dragQid;
    dragQid = null;
    applyTerm(qid, p.dataset.pid);
  });

  /** reader.js 재구성 중 잠금 (D7-40·9절 11) */
  function setLocked(on) {
    locked = !!on;
    if (locked) {
      hidePopup();
      hideHlPopup();
    }
    el.body.toggleAttribute("aria-busy", locked);
    el.body.classList.toggle("is-locked", locked);
    refreshButtons();
  }

  // ---------------------------------------------------------------------
  // 열기·닫기 (reader.js 가 부름)
  // ---------------------------------------------------------------------
  /** 자료를 열 때: 저장된 질문 카드·고친 문단 편집줄·목록 복원 */
  function attach(d) {
    detach();
    detail = d;
    mid = d.id;
    d.edits = d.edits || {};
    d.questions = d.questions || [];
    d.highlights = d.highlights || [];
    hls = d.highlights; // 같은 배열 (reader.js 재구성 모달이 개수를 읽음)
    sortHls();
    el.list.textContent = "";
    d.questions.forEach((q) => el.list.appendChild(makeAnswerCard(q, { fresh: false })));
    openOnly(el.list.querySelector(".qa-card[data-qid]")); // 다시 열면 가장 최근 카드 하나만 펼침
    // 7단계: 문단마다 [편집] (문단 바로 뒤 형제)
    el.body.querySelectorAll(".para[data-pid]").forEach((p) => {
      const u = uiOf(p.dataset.pid);
      u.tools = makeParaTools(p.dataset.pid);
      placeSiblings(p.dataset.pid);
    });
    Object.keys(d.edits).forEach((pid) => {
      const p = paraEl(pid);
      if (!p) return;
      p.classList.add("is-edited");
      renderEditBar(pid, null);
    });
    renderEditList();
    paintHighlights();
    renderHlList();
    updateCounts();
    setCollapsed(true); // 좁은 화면은 접힌 하단 시트로 시작 (넓은 화면에는 영향 없음)
    show(el.panel, true);
  }

  function detach() {
    token += 1;
    if (op && op.w) op.w.stop();
    op = null;
    hidePopup();
    clearTimeout(selTimer);
    clearTimeout(focusTimer);
    setHighlight("ask-pending", null);
    setHighlight("qa-focus", null);
    hlSpans = [];
    if (hlLayer) hlLayer.textContent = ""; // 형광펜 띠 지움
    hideHlPopup();
    clearDropTarget();
    locked = false;
    editing = null;
    dragQid = null;
    hls = [];
    hlSpans = [];
    el.body.removeAttribute("aria-busy");
    el.body.classList.remove("is-locked");
    ui = new Map();
    detail = null;
    mid = null;
  }

  // ---------------------------------------------------------------------
  // 이벤트 (한 번만 등록, active() 일 때만 동작)
  // ---------------------------------------------------------------------
  document.addEventListener("pointerdown", (e) => {
    lastPointerType = e.pointerType || "mouse";
    if (el.popup.contains(e.target)) {
      inPopupPointer = true;
      setTimeout(() => { inPopupPointer = false; }, 1000);
      return;
    }
    inPopupPointer = false;
    pointerDown = true;
    if (!el.popup.hidden) hidePopup(); // 팝업 바깥을 누르면 닫힘
    if (!el.hlPopup.hidden && !el.hlPopup.contains(e.target)) hideHlPopup();
  }, true);

  document.addEventListener("pointerup", (e) => {
    if (inPopupPointer || !pointerDown) return;
    pointerDown = false;
    lastPointerType = e.pointerType || lastPointerType;
    if (active()) setTimeout(checkSelection, 0); // 선택이 확정된 뒤 읽음
  }, true);

  // 터치 길게 누르기는 브라우저가 선택을 넘겨받으며 pointercancel 이 옴 → selectionchange 로 처리
  document.addEventListener("pointercancel", () => { pointerDown = false; }, true);

  document.addEventListener("selectionchange", () => {
    if (!active()) return;
    clearTimeout(selTimer);
    const sel = window.getSelection();
    if ((!sel || sel.isCollapsed) && !el.popup.hidden && !inPopupPointer &&
        !el.popup.contains(document.activeElement)) {
      hidePopup(); // 선택이 사라지면 닫힘
      return;
    }
    // 터치 기기의 선택 손잡이 끌기 대응: 250ms 멈추면 읽음 (누르고 있는 동안은 띄우지 않음)
    selTimer = setTimeout(() => { if (!pointerDown) checkSelection(); }, 250);
  });

  // Shift+화살표로 고른 경우
  document.addEventListener("keyup", (e) => {
    if (!active()) return;
    if (e.shiftKey || e.key === "Shift") checkSelection();
  });

  document.addEventListener("keydown", (e) => {
    if (!active() || e.key !== "Escape" || e.defaultPrevented) return;
    if (!$("modal").hidden) return;
    if (!el.popup.hidden) {
      hidePopup();
      return;
    }
    if (!el.hlPopup.hidden) {
      hideHlPopup();
      return;
    }
    if (narrowMq.matches && !el.panel.classList.contains("is-collapsed")) setCollapsed(true);
  });

  window.addEventListener("resize", () => {
    if (!el.popup.hidden) hidePopup();
    if (!el.hlPopup.hidden) hideHlPopup();
  });

  // 팝업 버튼을 눌러도 본문 선택·포커스가 사라지지 않게
  el.popup.addEventListener("mousedown", (e) => e.preventDefault());
  el.popup.addEventListener("click", onPopupClick);

  el.handle.addEventListener("click", () => setCollapsed(!el.panel.classList.contains("is-collapsed")));

  // 7단계 형광펜 지우기 팝업
  el.body.addEventListener("click", onBodyClick);
  el.hlPopup.addEventListener("mousedown", (e) => e.preventDefault());
  el.hlPopupDel.addEventListener("click", () => {
    const h = hlTarget;
    hideHlPopup();
    deleteHighlight(h, null);
  });
  // Highlight API 가 없으면 [형광펜] 버튼을 숨기고 패널 목록만 (D7-11)
  if (!hasHighlight && hlButton) hlButton.hidden = true;

  el.empty.textContent = MSG_EMPTY_HINT;

  App.qa = {
    attach,
    detach,
    // reader.js 재구성(7단계)이 쓰는 도우미
    setLocked,
    isBusy: () => !!op || !!editing,
    watchJob,
    statusLine,
    newJobId,
    failureInfo,
    renderFailure,
  };
})();
