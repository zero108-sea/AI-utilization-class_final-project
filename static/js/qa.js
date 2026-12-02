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
 *  다시 열기 → reader.js enter() → App.qa.attach(detail) → questions·edits 로 패널과 편집줄 복원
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

  const TAG_LABEL = { why: "왜?", example: "예를 들면?", term: "용어 뜻" };
  const MSG_NET = "서버와 연결이 끊겼어요. 서버가 켜져 있으면 [다시 시도]를 눌러 주세요.";
  const MSG_EMPTY_HINT = "모르는 문장을 드래그해서 '왜?'를 눌러 보세요. 질문한 개념은 프로필의 약점 목록에 모여요.";

  // 선택이 여기서 시작됐으면 무시 (팝업·패널·편집줄·상태줄·비교 상자·입력창)
  const IGNORE_SEL = "#ask-popup, #qa-panel, .edit-bar, .edit-status, .compare, input, textarea, select";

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
  };
  const popupButtons = Array.from(el.popup.querySelectorAll("button[data-tag]"));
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
      if (range) CSS.highlights.set(name, new window.Highlight(range));
      else CSS.highlights.delete(name);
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
    document.querySelectorAll(".js-ai").forEach((b) => { b.disabled = !!op; });
    document.querySelectorAll(".js-revert").forEach((b) => {
      b.disabled = !!(op && op.kind === "rewrite" && op.pid === b.dataset.for);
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
    const notes = [];
    if (op) {
      notes.push("앞의 답을 기다리는 중이에요.");
    } else {
      if (tooLong) notes.push("300자까지만 물어볼 수 있어요. 조금 짧게 골라 주세요.");
      if (info.crosses) notes.push("여러 문단을 골랐어요. '더 쉽게'는 첫 문단만 고쳐요.");
    }
    popupButtons.forEach((b) => {
      b.disabled = !!op || (b.dataset.tag !== "easier" && tooLong);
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

  function positionPopup(range) {
    const rects = Array.from(range.getClientRects()).filter((r) => r.width > 0 && r.height > 0);
    const box = range.getBoundingClientRect();
    const first = rects[0] || box;
    const last = rects[rects.length - 1] || box;
    const w = el.popup.offsetWidth;
    const h = el.popup.offsetHeight;
    const gap = 8;
    // 터치면 처음부터 아래(휴대폰 기본 복사 메뉴가 위에 뜸), 위가 메뉴에 가리면 아래
    const below = lastPointerType === "touch" || first.top - h - gap < topLimit();
    const anchor = below ? last : first;
    const top = below ? anchor.bottom + gap : anchor.top - h - gap;
    const center = anchor.left + anchor.width / 2;
    const maxLeft = document.documentElement.clientWidth - w - gap;
    const left = Math.max(gap, Math.min(center - w / 2, maxLeft));
    el.popup.style.top = `${Math.round(top + window.scrollY)}px`;
    el.popup.style.left = `${Math.round(left + window.scrollX)}px`;
    el.popup.dataset.side = below ? "below" : "above";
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
    if (!info || op || !active()) return;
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

  function cardHead(text, tag, pid) {
    const head = make("p", { className: "qa-card-head" });
    head.appendChild(make("span", { className: "qa-quote", text: `“${clip(text, 40)}”` }));
    head.appendChild(make("span", { className: "qa-tag", text: TAG_LABEL[tag] || tag }));
    head.appendChild(make("span", { className: "qa-where", text: paraLabel(pid) }));
    return head;
  }

  /** 답 카드. extra = {fresh, weakness, status} (방금 받은 답이면 약점 기록 결과를 문장으로) */
  function makeAnswerCard(q, extra) {
    const li = make("li", {
      className: "qa-card",
      attrs: { "data-qid": q.id, "data-pid": q.paragraph_id, tabindex: "0", title: "누르면 원래 문장으로 가요" },
    });
    li.appendChild(cardHead(q.selected_text, q.tag, q.paragraph_id));
    li.appendChild(make("p", { className: "qa-answer", text: q.answer }));

    const who = q.llm_provider ? App.providerName(q.llm_provider) : (q.llm_model || "AI");
    const time = q.elapsed_ms != null ? ` · ${seconds(q.elapsed_ms)}` : "";
    const foot = make("div", { className: "qa-foot" }); // 구분선 아래: 모델·시간·약점
    const meta = make("p", {
      className: "qa-meta" + (q.llm_fallback ? " is-fallback" : ""),
      text: q.llm_fallback ? `대체 모델 ${who}로 답했어요${time}` : `${who}${time}`,
      attrs: { title: q.llm_model ? `모델: ${q.llm_model}` : null },
    });
    foot.appendChild(meta);
    li.appendChild(foot);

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

    const go = () => goToParagraph(q.paragraph_id, q.selected_text);
    li.addEventListener("click", go);
    li.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        go();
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
      b.disabled = !!op;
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
    if (!ui.has(pid)) ui.set(pid, { status: null, bar: null, compare: null });
    return ui.get(pid);
  }

  /** 문단 → 상태줄 → 편집줄 → 비교 상자 순서로 문단 바로 뒤에 둔다 (도식은 그 뒤). */
  function placeSiblings(pid) {
    const p = paraEl(pid);
    if (!p) return;
    const u = uiOf(pid);
    const nodes = [u.status, u.bar, u.compare].filter(Boolean);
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
    let t = "쉽게 고쳐 쓴 문단이에요";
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
    rev.disabled = !!(op && op.kind === "rewrite" && op.pid === pid);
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

  function paintRewrite(box, w, ms) {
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
      text: ms >= SLOW_MS * 2 ? `평소보다 오래 걸리고 있어요 · ${sec}초` : `쉽게 고쳐 쓰는 중… ${sec}초`,
    }));
    box.appendChild(row);
    const line = running ? statusLine(s) : "";
    if (line) box.appendChild(make("p", { className: "edit-status-sub", text: line }));
  }

  /** "더 쉽게": 문단 전체를 고쳐 쓴다. statusBox 가 있으면 그 상태줄에서 다시 시도. */
  async function rewriteParagraph(pid, selText, statusBox) {
    if (op || !active()) return;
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

    const jobId = newJobId();
    const t0 = performance.now();
    const w = watchJob(jobId, REWRITE_POLL_DELAY, (ww, ms) => paintRewrite(box, ww, ms));
    const myOp = { kind: "rewrite", pid, w };
    setOp(myOp);

    const body = { paragraph_id: pid, job_id: jobId };
    const sel = squash(selText).slice(0, ASK_MAX);
    if (sel) body.selected_text = sel;
    const resp = await App.api("POST", `/api/materials/${encodeURIComponent(mid)}/rewrite`, body);
    w.stop();
    if (myToken !== token) return;
    setOp(null);
    p.classList.remove("is-rewriting");
    p.removeAttribute("aria-busy");
    const ms = Math.round(performance.now() - t0);

    if (resp.ok && resp.data && typeof resp.data.text === "string") {
      const d = resp.data;
      setParaText(pid, d.text);
      p.classList.add("is-edited");
      detail.edits[pid] = d.edit;
      box.remove();
      u.status = null;
      renderEditBar(pid, d.llm);
      if (u.compare) fillCompare(u.compare, pid);
      renderEditList();
      flash(p);
      const llm = d.llm || {};
      console.log(`고쳐 쓰기 ${ms}ms (서버 ${llm.elapsed_ms != null ? llm.elapsed_ms : "?"}ms, ${llm.provider || "?"}${llm.fallback ? " 대체" : ""}, 재시도 ${llm.retries || 0})`);
      if (llm.fallback) App.toast(`기본 모델이 답하지 않아 대체 모델 ${fallbackWho(llm)}로 고쳤어요.`);
      return;
    }

    // 실패: 문단 글은 그대로, 상태줄에 오류 + [다시 시도] [닫기]
    console.warn("고쳐 쓰기 실패", resp.status, (App.errorDetail(resp) || {}).code || "");
    box.textContent = "";
    box.classList.remove("is-fallback");
    box.classList.add("is-error");
    renderFailure(box, failureInfo(resp, "고쳐 쓰기"), () => rewriteParagraph(pid, selText, box), () => {
      box.remove();
      u.status = null;
    });
  }

  function confirmRevert(pid) {
    App.confirmModal({
      title: "원문으로 되돌릴까요?",
      body: "쉽게 고친 글은 기록으로만 남고, 처음 원문이 다시 보여요.",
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
        applyRevert(pid, resp.data.text);
        return "";
      },
    });
  }

  function applyRevert(pid, text) {
    setParaText(pid, text);
    const p = paraEl(pid);
    const u = uiOf(pid);
    [u.bar, u.compare].forEach((n) => { if (n) n.remove(); });
    u.bar = null;
    u.compare = null;
    delete detail.edits[pid];
    renderEditList();
    if (p) {
      p.classList.remove("is-edited");
      flash(p);
    }
    App.toast("처음 원문으로 되돌렸어요.");
  }

  /** 패널 아래 '고쳐 쓴 문단' 목록 */
  function renderEditList() {
    el.editList.textContent = "";
    const pids = Object.keys(detail.edits || {}).sort((a, b) => pidOrder(a) - pidOrder(b));
    pids.forEach((pid) => {
      const st = detail.edits[pid];
      const li = make("li", { className: "edit-item", attrs: { "data-pid": pid } });
      let t = `${paraLabel(pid)} · 더 쉽게 고쳐 씀 (${st.edit_count}번)`;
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
      rev.disabled = !!(op && op.kind === "rewrite" && op.pid === pid);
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
  // 열기·닫기 (reader.js 가 부름)
  // ---------------------------------------------------------------------
  /** 자료를 열 때: 저장된 질문 카드·고친 문단 편집줄·목록 복원 */
  function attach(d) {
    detach();
    detail = d;
    mid = d.id;
    d.edits = d.edits || {};
    d.questions = d.questions || [];
    el.list.textContent = "";
    d.questions.forEach((q) => el.list.appendChild(makeAnswerCard(q, { fresh: false })));
    Object.keys(d.edits).forEach((pid) => {
      const p = paraEl(pid);
      if (!p) return;
      p.classList.add("is-edited");
      renderEditBar(pid, null);
    });
    renderEditList();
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
    if (narrowMq.matches && !el.panel.classList.contains("is-collapsed")) setCollapsed(true);
  });

  window.addEventListener("resize", () => { if (!el.popup.hidden) hidePopup(); });

  // 팝업 버튼을 눌러도 본문 선택·포커스가 사라지지 않게
  el.popup.addEventListener("mousedown", (e) => e.preventDefault());
  el.popup.addEventListener("click", onPopupClick);

  el.handle.addEventListener("click", () => setCollapsed(!el.panel.classList.contains("is-collapsed")));

  el.empty.textContent = MSG_EMPTY_HINT;

  App.qa = { attach, detach };
})();
