/*
 * S3 자료 읽기 (#/m/{id}, #/m/{id}/p/{pid}) — 본문(2단계). 드래그 질문·더 쉽게는 js/qa.js(3단계),
 * 인용 링크·참고문헌·떠올려 보기 [답 보기]·퀴즈 버튼·문단 이동은 4단계, 퀴즈 화면은 js/quiz.js
 *
 * 흐름
 *  주소 #/m/12 → app.js route() → enter({id: 12}) → GET /api/materials/12
 *   → renderHeader()  S3-1 제목 + 오른쪽 내보내기·[복습하기 (n)]·[퀴즈 풀기], 수준·생성 모델(대체면 이유 툴팁)·만든 날짜
 *   → renderQuizReturn() 풀던 퀴즈가 있으면 "퀴즈로 돌아가기" 줄 (#quiz-return)
 *   → renderBody()    S3-3 시작하기 전에(비유 → 개요 도식) → S3-4 핵심 용어 → S3-5 섹션들 → 용어집
 *                      도식: figureOfIntro()/figureOf() → 새 자료(8단계)는 renderVisual()이 바로 HTML로 그림
 *                      (drawSteps/drawSequence/drawCompare/drawTree/drawCycle, textContent만),
 *                      예전 자료는 makeFigure()로 Mermaid 자리만. 콘솔에 "도식 블록 n/m"
 *   → renderToc()     S3-2 목차(넓은 화면 왼쪽 / 900px 미만 상단 드롭다운) + 읽는 섹션 강조
 *   → renderDiagrams() 예전 자료의 Mermaid 도식만(figure.diagram[data-mermaid]) CDN으로 하나씩 그림.
 *                      Mermaid 도식이 0개면 CDN을 부르지 않음(D8-11). 오류난 도식만 숨김.
 *                      콘솔에 "도식 렌더링 n/m"
 *   → App.qa.attach(d) S3-6 드래그 팝업·S3-8 질문 패널·S3-9 고친 문단 복원 (js/qa.js)
 *  주소 #/m/12/p/s2p1 (S4 [관련 문단 보기]) → 위와 같이 그린 뒤 focusParagraph("s2p1")
 *   → 섹션 펼침 → 화면 가운데로 스크롤 → .is-target 2초 강조 → 도식이 다 그려지면(위치가 밀림) 한 번 더 가운데로
 *   이미 같은 자료를 보고 있으면 app.js 가 다시 그리지 않고 focus(pid)만 부른다.
 *
 * 7단계
 *  제목 옆 ☆ → toggleBookmark() → PUT /api/materials/{id}/bookmark (실패하면 되돌림)
 *  [재구성] → confirmRestructure() → App.confirmModal(사라지는 것·약점 유지·Gemini 한도 안내)
 *    → startRestructure() → App.qa.setLocked(true) + #restructure-status (GET /api/jobs/{job_id}, kind=restructure)
 *    → POST /api/materials/{id}/restructure → 성공: location.replace("#/m/{새 id}") + 토스트
 *                                            → 실패: 같은 자리 오류 상자 + [다시 시도][닫기] (지금 자료는 그대로)
 *
 * 문단 DOM (3단계 드래그·4단계 "관련 문단 보기"의 기준):
 *   <p class="para" data-pid="s1p1">글자 + <a class="cite" target="_blank" rel="noopener noreferrer">[1]</a></p>
 *   문단 안에는 인용 링크(App.renderParaText, js/common.js)만 들어간다. 링크 글자가 "[1]" 이라
 *   문단 textContent 는 원문과 같다 → 3단계 드래그 선택·원문 비교가 그대로 동작.
 *   (3단계 편집줄·비교 상자는 문단 바로 뒤 형제 요소로 qa.js 가 붙인다)
 */
(function () {
  "use strict";

  const App = window.App;
  const { $, make, show } = App;

  // Mermaid: CDN ESM, 정확한 버전 고정 (시연 중 버전이 바뀌어 도식이 깨지지 않게)
  const MERMAID_VERSION = "11.4.1";
  const MERMAID_URL = `https://cdn.jsdelivr.net/npm/mermaid@${MERMAID_VERSION}/dist/mermaid.esm.min.mjs`;

  // 도식 색: 인디고·슬레이트 블루 파스텔 + 진한 글자 (theme "base" 만 themeVariables 를 모두 받음)
  const INK = "#1e293b";
  const LINE = "#64748b";
  const MERMAID_THEME = {
    primaryColor: "#e0e7ff", primaryTextColor: INK, primaryBorderColor: "#a5b4fc",
    secondaryColor: "#e2e8f0", secondaryTextColor: INK, secondaryBorderColor: "#94a3b8",
    tertiaryColor: "#f8fafc", tertiaryTextColor: INK, tertiaryBorderColor: "#cbd5e1",
    background: "#ffffff", textColor: INK, lineColor: LINE, titleColor: INK, edgeLabelBackground: "#f8fafc",
    git0: "#c7d2fe", gitBranchLabel0: INK, // 마인드맵 한가운데(root) 칸과 글자
  };
  // 마인드맵 가지: cScaleN 칸·가지 색, cScaleLabelN 글자, cScaleInvN 테두리 없는 칸의 밑줄
  const BRANCH = ["#c7d2fe", "#bfdbfe", "#cbd5e1", "#ddd6fe", "#bae6fd", "#d5dcf5"];
  for (let i = 0; i < 12; i += 1) {
    MERMAID_THEME[`cScale${i}`] = BRANCH[i % BRANCH.length];
    MERMAID_THEME[`cScaleLabel${i}`] = INK;
    MERMAID_THEME[`cScaleInv${i}`] = "#94a3b8";
  }

  const el = {
    view: $("view-material"),
    loading: $("material-loading"),
    error: $("material-error"),
    errorText: $("material-error-text"),
    btnReload: $("btn-material-reload"),
    wrap: $("material-wrap"),
    header: $("material-header"),
    diagramNotice: $("diagram-notice"),
    tocSelect: $("toc-select"),
    tocList: $("toc-list"),
    body: $("material-body"),
    quizReturn: $("quiz-return"),
    devAttempts: $("dev-attempts"),
    devJson: $("dev-json"),
    btnCopyJson: $("btn-copy-json"),
    copyJsonMsg: $("copy-json-msg"),
    restructure: $("restructure-status"),
  };

  let renderToken = 0;          // 다른 자료로 넘어가면 이전 렌더링(도식)을 멈추는 표시
  let currentId = null;
  let currentDetail = null;
  let observer = null;          // 읽는 섹션 강조용 IntersectionObserver
  let mermaidPromise = null;
  let diagramSeq = 0;
  const diagramCode = new WeakMap(); // <figure> → Mermaid 코드
  let targetTimer = null;       // 문단 강조 2초 타이머
  let restructuring = null;     // 진행 중 재구성 {mid, w}
  let focusWatch = null;        // 문단 이동 뒤 사용자가 직접 스크롤했는지 {pid, moved}
  const TARGET_MS = 2000;

  // ---------------------------------------------------------------------
  // Mermaid 불러오기 (처음 S3를 열 때 한 번)
  // ---------------------------------------------------------------------
  function loadMermaid() {
    if (!mermaidPromise) {
      mermaidPromise = import(MERMAID_URL)
        .then((mod) => {
          const mermaid = mod.default;
          mermaid.initialize({ startOnLoad: false, securityLevel: "strict", theme: "base", themeVariables: MERMAID_THEME });
          return mermaid;
        })
        .catch((e) => {
          mermaidPromise = null; // 다음에 다시 시도할 수 있게
          throw e;
        });
    }
    return mermaidPromise;
  }

  // ---------------------------------------------------------------------
  // S3-1 상단 정보줄
  // ---------------------------------------------------------------------
  function renderHeader(d) {
    const h = el.header;
    h.textContent = "";
    const top = make("div", { className: "header-top" });
    // S3-1 제목 + ☆ 북마크 토글 (7단계 D7-19)
    const titleRow = make("div", { className: "title-row" });
    titleRow.appendChild(make("h1", { text: d.title, attrs: { id: "material-title", tabindex: "-1" } }));
    titleRow.appendChild(makeBookmarkButton(d));
    top.appendChild(titleRow);
    h.appendChild(top);

    const chips = make("div", { className: "meta-chips" });
    chips.appendChild(make("span", { className: "badge", text: App.label("level", d.level) || d.level }));

    const meta = d.llm || {};
    if (meta.fallback) {
      // 대체 모델 뱃지: 이유는 툴팁(마우스 올림·Tab 초점·터치). 핵심 용어 칩과 같은 .term-tip
      const why = App.describeReason(meta.fallback_reason, meta.retries) || "이유가 기록되지 않았어요";
      const wrap = make("span", { className: "term fallback-tip" });
      const badge = make("button", {
        className: "badge badge-warn badge-tip",
        text: `대체 모델: ${meta.model || App.providerName(meta.provider)}`,
        attrs: { type: "button", "aria-describedby": "fallback-why" },
      });
      badge.addEventListener("click", () => badge.focus()); // 터치·Safari 는 버튼을 눌러도 초점이 안 옮겨짐
      badge.addEventListener("keydown", (e) => { if (e.key === "Escape") badge.blur(); });
      wrap.appendChild(badge);
      wrap.appendChild(make("span", {
        className: "term-tip",
        text: `기본 모델(Gemini) 대신 대체 모델 ${meta.model || ""}로 만든 자료예요. 이유: ${why}.`,
        attrs: { id: "fallback-why", role: "tooltip" },
      }));
      chips.appendChild(wrap);
    } else {
      chips.appendChild(make("span", {
        className: "badge badge-ok",
        text: `${App.providerName(meta.provider)} · ${meta.model || "모델 알 수 없음"}`,
      }));
    }
    // S3-1 7단계: 재구성으로 만든 자료
    if (d.restructured_from) {
      chips.appendChild(make("span", {
        className: "badge badge-info",
        text: "재구성한 자료",
        attrs: { title: "질문과 답, 고친 문단을 넣어 다시 짠 자료예요" },
      }));
    }
    // S3-1 5단계: 데모 캐시에서 온 자료 (모델명은 캐시를 만들 때 쓴 모델)
    if (meta.demo_cached === true) {
      chips.appendChild(make("span", { className: "badge badge-demo", text: "데모 캐시에서 불러옴" }));
    }
    chips.appendChild(make("span", {
      className: "badge",
      text: `저장됨 · ${App.shortDate(d.created_at)}`,
      attrs: { title: `만든 날짜 ${App.dateTime(d.created_at)}` },
    }));
    h.appendChild(chips);

    const sub = `주제: ${d.topic}` + (d.scope ? ` · 세부 범위: ${d.scope}` : "");
    h.appendChild(make("p", { className: "hint", text: sub }));

    const end = make("div", { className: "header-end" });
    const actions = make("div", { className: "header-actions" });
    // S3-1 [재구성] (7단계 F5, 내보내기 왼쪽 보조 버튼)
    const btnRe = make("button", {
      className: "btn js-restructure",
      text: "재구성",
      attrs: { type: "button", title: "질문과 답, 고친 문단을 모두 넣어 자료를 새로 짜요" },
    });
    btnRe.addEventListener("click", () => confirmRestructure(d));
    actions.appendChild(btnRe);
    const btnExport = make("button", { className: "btn", text: "내보내기 (Markdown)", attrs: { type: "button" } });
    const exportMsg = make("p", { className: "hint header-msg", attrs: { "aria-live": "polite" } });
    btnExport.addEventListener("click", async () => {
      btnExport.disabled = true;
      exportMsg.textContent = "파일을 만들고 있어요…";
      const err = await App.downloadMarkdown(d.id);
      btnExport.disabled = false;
      exportMsg.textContent = err || "내려받았어요.";
    });
    actions.appendChild(btnExport);
    // S4로 가는 버튼: [퀴즈 풀기] → #/m/{id}/quiz, [복습하기 (n)] → #/m/{id}/review (틀린 문항만, D4-5)
    const quizLink = make("a", {
      className: "btn btn-primary",
      text: "퀴즈 풀기",
      attrs: { href: `#/m/${d.id}/quiz` },
    });
    quizLink.addEventListener("click", () => { App.state.quizSession = null; }); // 새 시도로 시작
    const reviewN = (d.review_indices || []).length;
    if (reviewN > 0) {
      const reviewLink = make("a", {
        className: "btn",
        text: `복습하기 (${reviewN})`,
        attrs: { href: `#/m/${d.id}/review`, title: "지난번에 틀린 문항만 다시 풀어요" },
      });
      reviewLink.addEventListener("click", () => { App.state.quizSession = null; });
      actions.appendChild(reviewLink);
    }
    actions.appendChild(quizLink); // 주 버튼이 오른쪽 끝
    end.appendChild(actions);
    end.appendChild(exportMsg);
    top.appendChild(end);
  }

  // ---------------------------------------------------------------------
  // 7단계 F2 북마크 ☆ (제목 옆)
  // ---------------------------------------------------------------------
  function paintBookmark(btn, on) {
    btn.textContent = "";
    btn.appendChild(make("span", { text: on ? "★" : "☆", attrs: { "aria-hidden": "true" } }));
    btn.appendChild(make("span", { className: "sr-only", text: "북마크" }));
    btn.setAttribute("aria-pressed", String(!!on));
    btn.title = on ? "북마크 빼기" : "북마크하기";
    btn.classList.toggle("is-on", !!on);
  }

  function makeBookmarkButton(d) {
    const btn = make("button", { className: "bookmark-btn", attrs: { type: "button" } });
    paintBookmark(btn, d.bookmarked);
    btn.disabled = !!restructuring;
    btn.addEventListener("click", () => toggleBookmark(d, btn));
    return btn;
  }

  async function toggleBookmark(d, btn) {
    if (btn.disabled || restructuring) return;
    const before = !!d.bookmarked;
    const next = !before;
    d.bookmarked = next;
    paintBookmark(btn, next);
    btn.disabled = true;
    btn.dataset.saving = "1";
    const resp = await App.api("PUT", `/api/materials/${encodeURIComponent(d.id)}/bookmark`, { bookmarked: next });
    delete btn.dataset.saving;
    btn.disabled = !!restructuring;
    if (currentDetail !== d) return;
    if (resp.ok && resp.data) {
      d.bookmarked = !!resp.data.bookmarked;
      paintBookmark(btn, d.bookmarked);
      App.toast(d.bookmarked ? "북마크했어요. 내 자료함에서 \"북마크만 보기\"로 모아 볼 수 있어요." : "북마크를 뺐어요.");
      return;
    }
    d.bookmarked = before;
    paintBookmark(btn, before);
    App.toast(App.errorText(resp, "북마크"));
  }

  // ---------------------------------------------------------------------
  // 7단계 F5 재구성
  // ---------------------------------------------------------------------
  const RESTRUCTURE_STEP = {
    starting: 0, calling: 0, waiting_retry: 0, fallback: 0,
    checking_quiz: 1, saving: 2, done: 2,
  };

  function confirmRestructure(d) {
    if (restructuring || currentDetail !== d) return;
    if (App.qa.isBusy()) {
      App.toast("진행 중인 작업(답 기다리기·편집)이 끝난 뒤에 재구성할 수 있어요.");
      return;
    }
    const nQuiz = (d.quiz_attempts || []).length;
    const nHl = (d.highlights || []).length;
    const nQ = (d.questions || []).length;
    const nEdit = Object.keys(d.edits || {}).length;
    const gone = [`퀴즈 기록 ${nQuiz}회`, `형광펜 ${nHl}개`, `질문 기록 ${nQ}개`];
    gone.push(nEdit > 0 ? `고친 문단 기록 ${nEdit}개` : "고친 문단 기록");
    App.confirmModal({
      title: "이 자료를 재구성할까요?",
      body: "지금 본문(고친 문단 포함), 질문과 답, 직접 고친 내용을 모두 AI에 보내 자료를 새로 짜요.",
      items: [
        "새 자료가 저장되면 지금 자료는 지워져요.",
        `함께 지워지는 것: ${gone.join(", ")}`,
        "내 약점 목록은 그대로 남아요.",
        "북마크는 새 자료로 옮겨요.",
      ],
      note: "Gemini 무료 사용량(하루 20회 중 1회 이상)을 써요. 1~2분쯤 걸릴 수 있어요. 실패하면 지금 자료는 그대로 남아요.",
      confirmText: "재구성하기",
      danger: true,
      onConfirm: () => {
        setTimeout(() => startRestructure(d), 0); // 모달은 바로 닫고 진행 상자로
        return "";
      },
    });
  }

  function paintRestructure(w, ms) {
    const box = el.restructure;
    const s = w.status;
    const running = !s || s.state === "running";
    const step = s && RESTRUCTURE_STEP[s.stage] != null ? RESTRUCTURE_STEP[s.stage] : 0;
    box.textContent = "";
    box.classList.remove("is-error");
    box.appendChild(make("span", { className: "spinner", attrs: { "aria-hidden": "true" } }));
    const main = make("div", { className: "status-main" });
    const ol = make("ol", { className: "steps", attrs: { "aria-label": "재구성 단계" } });
    ["① 다시 짜기", "② 퀴즈 확인", "③ 저장"].forEach((t, i) => {
      const li = make("li", { text: t });
      if (i < step) li.classList.add("is-done");
      if (i === step) {
        li.classList.add("is-current");
        li.setAttribute("aria-current", "step");
      }
      ol.appendChild(li);
    });
    main.appendChild(ol);
    const line = (running && s && App.qa.statusLine(s)) || "재구성을 준비하고 있어요";
    main.appendChild(make("p", { className: "restructure-line", text: line }));
    const meta = make("p", { className: "status-meta" });
    meta.appendChild(make("span", { className: "hint", text: `${Math.floor(ms / 1000)}초 지났어요 · 보통 1~2분 걸려요` }));
    if (s && (s.fallback || s.stage === "fallback")) {
      meta.appendChild(make("span", { className: "badge badge-warn", text: "대체 모델 사용" }));
    }
    main.appendChild(meta);
    main.appendChild(make("p", { className: "hint", text: "끝날 때까지 본문 편집·질문·형광펜은 잠시 막아 둘게요." }));
    box.appendChild(main);
  }

  async function startRestructure(d) {
    if (restructuring || currentDetail !== d || App.qa.isBusy()) return;
    const myToken = renderToken;
    const oldId = d.id;
    App.qa.setLocked(true);
    el.wrap.classList.add("is-restructuring");
    show(el.restructure, true);
    el.restructure.scrollIntoView({ behavior: App.scrollBehavior(), block: "nearest" });
    const jobId = App.qa.newJobId();
    const w = App.qa.watchJob(jobId, 800, (ww, ms) => paintRestructure(ww, ms));
    restructuring = { mid: oldId, w };
    const resp = await App.api("POST", `/api/materials/${encodeURIComponent(oldId)}/restructure`, { job_id: jobId });
    w.stop();
    restructuring = null;
    const here = myToken === renderToken && currentDetail === d;

    if (resp.ok && resp.data && resp.data.id != null) {
      const r = resp.data;
      const qs = App.state.quizSession;
      if (qs && qs.mid === oldId) App.state.quizSession = null; // 원본 퀴즈 세션은 버림
      let msg = "재구성한 새 자료예요. 예전 자료는 지웠어요.";
      if (r.replaced === false) msg = "재구성한 새 자료예요. 예전 자료는 이미 지워져 있었어요.";
      if (r.changed_during) msg += " 재구성하는 동안 생긴 기록은 새 자료로 옮겨지지 않았어요.";
      if (r.llm && r.llm.fallback) msg += ` (대체 모델 ${r.llm.model || App.providerName(r.llm.provider)}로 만들었어요)`;
      if (here) {
        location.replace(`#/m/${r.id}`); // 뒤로 가기가 지운 자료로 가지 않게 (D7-42)
        App.toast(msg);
      } else {
        App.toast(msg, { actionText: "열기", onAction: () => { location.hash = `#/m/${r.id}`; } });
      }
      return;
    }
    if (!here) {
      App.toast("재구성하지 못했어요. 지금 자료는 그대로 있어요.");
      return;
    }
    // 실패: 같은 자리 오류 상자 + [다시 시도][닫기], 원본 그대로
    App.qa.setLocked(false);
    el.wrap.classList.remove("is-restructuring");
    const box = el.restructure;
    box.textContent = "";
    box.classList.add("is-error");
    const inner = make("div", { className: "status-main" });
    inner.appendChild(make("p", { className: "error-title", text: "재구성하지 못했어요." }));
    const info = App.qa.failureInfo(resp, "재구성");
    if (!/그대로/.test(info.message)) info.message += " 지금 자료는 그대로 있어요.";
    const dd = App.errorDetail(resp);
    if (dd && dd.code === "RESTRUCTURE_RUNNING") info.action = "none";
    App.qa.renderFailure(inner, info, () => startRestructure(d), () => {
      show(box, false);
      box.textContent = "";
      box.classList.remove("is-error");
    });
    box.appendChild(inner);
    console.warn("재구성 실패", resp.status, (dd || {}).code || "");
  }

  /** 끝까지 푼 전체 풀기 중 가장 최근 시도 (S5 last_quiz 와 같은 규칙, D4-4) */
  function lastFullQuiz(d) {
    let best = null;
    (d.quiz_attempts || []).forEach((a) => {
      if (a.mode === "full" && a.complete && (!best || a.attempt_no > best.attempt_no)) best = a;
    });
    return best;
  }

  /** 상단 칩: "마지막 퀴즈 3/5", "논문 5편 참고" (renderHeader 뒤에 붙임) */
  function renderHeaderChips(d) {
    const chips = el.header.querySelector(".meta-chips");
    if (!chips) return;
    const last = lastFullQuiz(d);
    if (last) {
      chips.appendChild(make("span", {
        className: "badge",
        text: `마지막 퀴즈 ${last.score}/${last.total}`,
        attrs: { title: `푼 날짜 ${App.dateTime(last.taken_at)}` },
      }));
    }
    const refs = (d.material && d.material.references) || [];
    if (refs.length > 0) chips.appendChild(make("span", { className: "badge", text: `논문 ${refs.length}편 참고` }));
  }

  // ---------------------------------------------------------------------
  // 퀴즈로 돌아가기 줄 (#quiz-return) — S4 메모리 세션이 이 자료 것이고 끝나지 않았을 때
  // ---------------------------------------------------------------------
  function renderQuizReturn(d) {
    const box = el.quizReturn;
    box.textContent = "";
    const s = App.state.quizSession;
    if (!s || s.mid !== d.id || s.finished) {
      show(box, false);
      return;
    }
    const isReview = s.mode === "review";
    const total = s.order.length;
    let text;
    if (s.done) text = isReview ? "복습을 마쳤어요. 결과를 다시 볼 수 있어요." : "퀴즈를 다 풀었어요. 결과를 다시 볼 수 있어요.";
    else text = `${isReview ? "복습하던" : "퀴즈를 풀던"} 중이에요 (${Math.min(s.pos + 1, total)}/${total})`;
    box.appendChild(make("p", { className: "quiz-return-text", text }));
    const go = make("a", {
      className: "btn btn-small btn-primary",
      text: s.done ? "결과로 돌아가기" : "퀴즈로 돌아가기",
      attrs: { href: `#/m/${d.id}/${isReview ? "review" : "quiz"}` },
    });
    const stop = make("button", { className: "btn btn-small", text: "그만 풀기", attrs: { type: "button" } });
    stop.addEventListener("click", () => {
      if (App.state.quizSession === s) s.finished = true;
      show(box, false);
    });
    box.appendChild(go);
    box.appendChild(stop);
    show(box, true);
  }

  // ---------------------------------------------------------------------
  // 도식 자리 <figure class="diagram">
  // ---------------------------------------------------------------------
  function makeFigure(code, attrs, label) {
    const fig = make("figure", { className: "diagram", attrs: Object.assign({ "data-mermaid": "pending" }, attrs) });
    fig.appendChild(make("div", { className: "diagram-canvas", text: "도식을 그리는 중이에요…" }));
    if (label) fig.setAttribute("aria-label", label);
    diagramCode.set(fig, code);
    return fig;
  }

  function hasCode(code) {
    return typeof code === "string" && code.trim() !== "";
  }

  function isObj(v) {
    return v != null && typeof v === "object" && !Array.isArray(v);
  }

  /** 섹션 도식 고르기 (D8-6, 서버 export.section_figure 와 같은 규칙): visual 이 먼저, 없으면 Mermaid */
  function figureOf(section) {
    if (isObj(section.visual)) return { kind: "visual", block: section.visual };
    if (section.visual != null && section.visual !== "") console.warn("도식 블록: 객체가 아니라 그리지 않아요", section.id || "");
    if (hasCode(section.diagram_mermaid)) return { kind: "mermaid", code: section.diagram_mermaid };
    return null;
  }

  /** 시작하기 전에 도식: overview(tree) 가 먼저, 없으면 Mermaid 마인드맵 */
  function figureOfIntro(intro) {
    if (!intro) return null;
    if (isObj(intro.overview)) return { kind: "visual", block: intro.overview };
    if (hasCode(intro.mindmap_mermaid)) return { kind: "mermaid", code: intro.mindmap_mermaid };
    return null;
  }

  // ---------------------------------------------------------------------
  // 8단계 시각화 블록 (LLM 이 JSON 데이터만 주고 화면이 HTML 로 그림)
  //  글자는 모두 make(tag, {text}) = textContent 로만 넣는다 (D8-10, HTML 문자열로 넣지 않음).
  //  모양이 틀리면 draw* 가 예외를 던지고 renderVisual 이 null + console.warn (D8-13).
  // ---------------------------------------------------------------------
  const VISUAL_KIND_LABEL = { steps: "순서", sequence: "주고받는 순서", compare: "비교", tree: "구성", cycle: "되풀이" };
  const ROW_MAX = 4; // steps·cycle: 4칸 이하면 넓은 화면에서 가로 (D8-22)

  function vLabel(v) {
    const t = typeof v === "number" ? String(v) : typeof v === "string" ? v.replace(/\s+/g, " ").trim() : "";
    if (!t) throw new Error("빈 라벨");
    return t;
  }

  function vList(v, min, max, what) {
    if (!Array.isArray(v) || v.length < min) throw new Error(`${what} 개수 부족`);
    return v.slice(0, max);
  }

  /** "클라이언트" → "클라이언트가", "서버" → "서버가", "연결" → "연결이" (화면 읽기 프로그램용 문장) */
  function josa(word, withBatchim, without) {
    const c = word.charCodeAt(word.length - 1);
    if (c >= 0xac00 && c <= 0xd7a3) return word + ((c - 0xac00) % 28 ? withBatchim : without);
    return word + without;
  }

  function stepItem(i, label) {
    const li = make("li", { className: "v-step" });
    li.appendChild(make("span", { className: "v-no", text: String(i + 1), attrs: { "aria-hidden": "true" } }));
    li.appendChild(make("span", { className: "v-label", text: label }));
    return li;
  }

  function drawSteps(b) {
    const items = vList(b.items, 2, 7, "steps 칸").map(vLabel);
    const ol = make("ol", { className: "v-steps" });
    items.forEach((t, i) => ol.appendChild(stepItem(i, t)));
    return { node: ol, count: items.length };
  }

  function drawCycle(b) {
    const items = vList(b.items, 3, 6, "cycle 칸").map(vLabel);
    const frag = document.createDocumentFragment();
    const ol = make("ol", { className: "v-steps v-cycle" });
    items.forEach((t, i) => ol.appendChild(stepItem(i, t)));
    frag.appendChild(ol);
    frag.appendChild(make("p", { className: "v-cycle-back", text: "↻ 다시 1번으로" }));
    return { node: frag, count: items.length };
  }

  function drawSequence(b) {
    if (!Array.isArray(b.actors) || b.actors.length < 2 || b.actors.length > 3) throw new Error("actors 2~3개가 아님");
    const actors = b.actors.map(vLabel);
    const n = actors.length;
    const msgs = vList(b.messages, 1, 8, "messages").map((m) => {
      if (!isObj(m)) throw new Error("메시지 모양");
      const from = m.from != null ? m.from : m.from_;
      const to = m.to;
      if (!Number.isInteger(from) || !Number.isInteger(to) || from < 0 || to < 0 || from >= n || to >= n || from === to) {
        throw new Error("from/to 범위");
      }
      return { from, to, label: vLabel(m.label) };
    });
    const frag = document.createDocumentFragment();
    const head = make("div", { className: "v-seq-actors", attrs: { "aria-hidden": "true" } });
    head.style.setProperty("--n", String(n));
    actors.forEach((a) => head.appendChild(make("span", { className: "v-actor", text: a })));
    frag.appendChild(head);
    const ol = make("ol", { className: `v-seq v-seq-n${n}`, attrs: { "aria-label": `참여자: ${actors.join(", ")}` } });
    ol.style.setProperty("--n", String(n));
    msgs.forEach((m, i) => {
      const lo = Math.min(m.from, m.to);
      const hi = Math.max(m.from, m.to);
      const li = make("li", { className: "v-msg" + (m.from > m.to ? " is-back" : "") });
      li.style.setProperty("--from", String(m.from));
      li.style.setProperty("--to", String(m.to));
      li.style.setProperty("--span", String(hi - lo + 1));
      const lane = make("div", { className: "v-msg-lane" });
      lane.style.gridColumn = `${lo + 1} / ${hi + 2}`;
      const top = make("div", { className: "v-msg-top" });
      top.appendChild(make("span", { className: "v-no", text: String(i + 1), attrs: { "aria-hidden": "true" } }));
      // 좁은 화면 글줄: "클라이언트 → 서버 ·" (넓은 화면에서는 숨기고 화살표 선으로 보여 줌)
      top.appendChild(make("span", { className: "v-who", text: `${actors[m.from]} → ${actors[m.to]} ·`, attrs: { "aria-hidden": "true" } }));
      top.appendChild(make("span", { className: "sr-only", text: `${josa(actors[m.from], "이", "가")} ${actors[m.to]}에게: ` }));
      top.appendChild(make("span", { className: "v-label", text: m.label }));
      lane.appendChild(top);
      lane.appendChild(make("span", { className: "v-arrow", attrs: { "aria-hidden": "true" } }));
      li.appendChild(lane);
      ol.appendChild(li);
    });
    frag.appendChild(ol);
    return { node: frag, count: msgs.length };
  }

  function drawCompare(b) {
    if (!Array.isArray(b.columns) || b.columns.length < 2 || b.columns.length > 3) throw new Error("columns 2~3개가 아님");
    const cols = b.columns.map(vLabel);
    const rows = vList(b.rows, 2, 6, "rows").map((r) => {
      if (!Array.isArray(r) || r.length !== cols.length + 1) throw new Error("행 길이");
      return r.map(vLabel);
    });
    const table = make("table", { className: "v-compare" });
    const thead = make("thead");
    const hr = make("tr");
    hr.appendChild(make("th", { text: "구분", attrs: { scope: "col" } }));
    cols.forEach((c) => hr.appendChild(make("th", { text: c, attrs: { scope: "col" } })));
    thead.appendChild(hr);
    table.appendChild(thead);
    const tbody = make("tbody");
    rows.forEach((r) => {
      const tr = make("tr");
      tr.appendChild(make("th", { text: r[0], attrs: { scope: "row" } }));
      r.slice(1).forEach((v) => tr.appendChild(make("td", { text: v })));
      tbody.appendChild(tr);
    });
    table.appendChild(tbody);
    return { node: table, count: rows.length };
  }

  function drawTree(b) {
    const root = vLabel(b.root);
    const branches = vList(b.children, 2, 6, "tree 가지").map((c) => {
      if (typeof c === "string" || typeof c === "number") return { label: vLabel(c), leaves: [] };
      if (!isObj(c)) throw new Error("가지 모양");
      const kids = c.children == null ? [] : c.children;
      if (!Array.isArray(kids)) throw new Error("잎 모양");
      const leaves = kids.slice(0, 4).map((x) => vLabel(isObj(x) ? x.label : x));
      return { label: vLabel(c.label), leaves };
    });
    const frag = document.createDocumentFragment();
    frag.appendChild(make("div", { className: "v-tree-root", text: root }));
    const ul = make("ul", { className: "v-tree" });
    branches.forEach((br) => {
      const li = make("li", { className: "v-branch" });
      li.appendChild(make("span", { className: "v-label", text: br.label }));
      if (br.leaves.length > 0) {
        const leaves = make("ul", { className: "v-leaves" });
        br.leaves.forEach((t) => leaves.appendChild(make("li", { text: t })));
        li.appendChild(leaves);
      }
      ul.appendChild(li);
    });
    frag.appendChild(ul);
    return { node: frag, count: branches.length };
  }

  const VISUAL_DRAWERS = { steps: drawSteps, sequence: drawSequence, compare: drawCompare, tree: drawTree, cycle: drawCycle };

  /**
   * 시각화 블록 하나 → <figure class="diagram visual visual-{type}"> / 모르는 type·모양 오류면 null (본문은 그대로).
   * attrs: data-after·data-sid 등 figure 에 붙일 속성
   */
  function renderVisual(block, ariaLabel, attrs) {
    const type = isObj(block) && typeof block.type === "string" ? block.type : "";
    const draw = Object.prototype.hasOwnProperty.call(VISUAL_DRAWERS, type) ? VISUAL_DRAWERS[type] : null;
    if (!draw) {
      console.warn("도식 블록: 모르는 type이라 그리지 않아요", type || typeof block);
      return null;
    }
    let out;
    try {
      out = draw(block);
    } catch (e) {
      console.warn("도식 블록: 모양이 틀려 그리지 않아요", type, e && e.message ? e.message : e);
      return null;
    }
    const fig = make("figure", {
      className: `diagram visual visual-${type}`,
      attrs: Object.assign({ "data-visual": type, "aria-label": ariaLabel }, attrs),
    });
    if ((type === "steps" || type === "cycle") && out.count <= ROW_MAX) fig.classList.add("is-row");
    fig.appendChild(make("figcaption", { className: "visual-cap", text: VISUAL_KIND_LABEL[type] }));
    fig.appendChild(out.node);
    return fig;
  }

  /** figureOf()/figureOfIntro() 결과 → figure 또는 null. visual 은 개수를 stats 에 센다. */
  function buildFigure(f, label, attrs, stats) {
    if (!f) return null;
    if (f.kind === "visual") {
      stats.total += 1;
      const fig = renderVisual(f.block, label, attrs);
      if (fig) stats.ok += 1;
      return fig;
    }
    return makeFigure(f.code, attrs, label);
  }

  // ---------------------------------------------------------------------
  // 본문 (S3-3 ~ S3-5, 용어집)
  // ---------------------------------------------------------------------
  function renderBody(d) {
    const m = d.material;
    const edits = d.edits || {};
    const body = el.body;
    body.textContent = "";
    const toc = [];
    const vstats = { total: 0, ok: 0 }; // 8단계 시각화 블록 n/m

    // S3-3 시작하기 전에: 비유 → 개요 도식(overview tree, 예전 자료는 Mermaid 마인드맵)
    const intro = make("section", { className: "block", attrs: { id: "intro" } });
    intro.appendChild(make("h2", { text: "시작하기 전에" }));
    const refs = App.refsMap(m);
    const analogy = make("p", { className: "analogy" });
    App.renderParaText(analogy, m.intro.analogy, refs);
    intro.appendChild(analogy);
    const introF = figureOfIntro(m.intro);
    const introLabel = introF && introF.kind === "visual" ? "전체 구조 개요" : "전체 개념 마인드맵";
    const introFig = buildFigure(introF, introLabel, { "data-sid": "intro" }, vstats);
    if (introFig) intro.appendChild(introFig);
    body.appendChild(intro);
    toc.push({ id: "intro", label: "시작하기 전에" });

    // S3-4 핵심 용어 미리보기 (칩 + 마우스 올림·포커스 시 정의)
    const terms = make("section", { className: "block", attrs: { id: "terms" } });
    terms.appendChild(make("h2", { text: "핵심 용어" }));
    terms.appendChild(make("p", { className: "hint", text: "용어에 마우스를 올리거나 Tab으로 이동하면 뜻이 보여요." }));
    const chipBox = make("div", { className: "term-chips" });
    (m.terms || []).forEach((t, i) => {
      const wrap = make("span", { className: "term" });
      const tipId = `term-tip-${i}`;
      const btn = make("button", {
        className: "term-chip",
        text: t.term,
        attrs: { type: "button", "aria-describedby": tipId },
      });
      const tip = make("span", { className: "term-tip", text: t.definition, attrs: { id: tipId, role: "tooltip" } });
      wrap.appendChild(btn);
      wrap.appendChild(tip);
      chipBox.appendChild(wrap);
    });
    terms.appendChild(chipBox);
    body.appendChild(terms);
    toc.push({ id: "terms", label: "핵심 용어" });

    // S3-5 섹션: 접기/펼치기, 문단 data-pid, 도식은 diagramAnchor 문단 바로 뒤
    (m.sections || []).forEach((s, i) => {
      const label = App.sectionLabel(i + 1, s);
      const sec = make("section", { className: "mat-section", attrs: { id: `sec-${s.id}`, "data-sid": s.id } });
      const det = make("details", { attrs: { open: true } });
      const sum = make("summary");
      sum.appendChild(make("h2", { text: label }));
      det.appendChild(sum);

      const secBody = make("div", { className: "sec-body" });
      const anchor = App.diagramAnchor(s);
      const secF = figureOf(s);
      (s.paragraphs || []).forEach((p) => {
        const para = make("p", { className: "para", attrs: { "data-pid": p.id } });
        App.renderParaText(para, p.text, refs); // 글자 + 인용 [n] 링크 (textContent 는 원문 그대로)
        if (edits[p.id]) para.classList.add("is-edited"); // 3단계: 고쳐 쓴 문단 표시
        secBody.appendChild(para);
        // 도식은 설명 문단 바로 뒤 (qa.js placeSiblings 가 편집 요소를 문단과 도식 사이에 끼움, D8-23)
        if (secF && p.id === anchor) {
          const fig = buildFigure(secF, `${label} 도식`, { "data-after": p.id, "data-sid": s.id }, vstats);
          if (fig) secBody.appendChild(fig);
        }
      });

      // S3-7 떠올려 보기: 답은 [답 보기]를 눌러야 보임(P6). recall_answer 가 없으면(옛 자료) 요약을 힌트로 (D4-1)
      if (s.recall_question) secBody.appendChild(makeRecall(s, refs));
      const summary = make("p", { className: "summary" });
      App.renderParaText(summary, `한 줄 요약: ${s.summary}`, refs);
      secBody.appendChild(summary);

      det.appendChild(secBody);
      sec.appendChild(det);
      body.appendChild(sec);
      toc.push({ id: `sec-${s.id}`, label });
    });

    // 용어집 · 참고문헌
    const refList = m.references || [];
    const glossaryLabel = refList.length > 0 || d.include_papers ? "용어집 · 참고문헌" : "용어집";
    const glossary = make("section", { className: "block", attrs: { id: "glossary" } });
    glossary.appendChild(make("h2", { text: glossaryLabel }));
    const dl = make("dl", { className: "glossary" });
    (m.terms || []).forEach((t) => {
      dl.appendChild(make("dt", { text: t.term }));
      dl.appendChild(make("dd", { text: t.definition }));
    });
    glossary.appendChild(dl);
    renderReferences(glossary, d, refList);
    body.appendChild(glossary);
    toc.push({ id: "glossary", label: glossaryLabel });

    body.dataset.visualsTotal = String(vstats.total);
    body.dataset.visualsOk = String(vstats.ok);
    console.log(`도식 블록 ${vstats.ok}/${vstats.total}`);
    return toc;
  }

  /** S3-7 떠올려 보기 카드: 질문 + [답 보기](aria-expanded) + 숨긴 답. 저장하지 않음. */
  function makeRecall(s, refs) {
    const recall = make("div", { className: "recall", attrs: { "data-sid": s.id } });
    recall.appendChild(make("p", { className: "recall-q", text: `잠깐 떠올려 보기: ${s.recall_question}` }));
    const ansId = `recall-ans-${s.id}`;
    const btn = make("button", {
      className: "btn btn-small recall-btn",
      text: "답 보기",
      attrs: { type: "button", "aria-expanded": "false", "aria-controls": ansId },
    });
    const ans = make("div", { className: "recall-answer", attrs: { id: ansId } });
    ans.hidden = true;
    const answer = (s.recall_answer || "").trim();
    if (answer) {
      const p = make("p");
      App.renderParaText(p, answer, refs);
      ans.appendChild(p);
    } else {
      ans.appendChild(make("p", {
        className: "recall-hint",
        text: `모범 답이 없는 자료예요. 이 섹션 요약을 보고 스스로 확인해 보세요: ${s.summary}`,
      }));
    }
    btn.addEventListener("click", () => {
      const open = ans.hidden;
      ans.hidden = !open;
      btn.setAttribute("aria-expanded", String(open));
      btn.textContent = open ? "답 숨기기" : "답 보기";
    });
    const row = make("div", { className: "recall-actions" });
    row.appendChild(btn);
    row.appendChild(make("span", { className: "hint", text: "먼저 머릿속으로 답해 본 뒤 눌러 보세요." }));
    recall.appendChild(row);
    recall.appendChild(ans);
    return recall;
  }

  /** 본문 문단에서 실제로 쓰인 인용 번호 (지금 보이는 글 기준 — 고쳐 쓴 문단 포함) */
  function citedInBody(material) {
    const used = new Set();
    (material.sections || []).forEach((s) => (s.paragraphs || []).forEach((p) => {
      const re = /\[(\d+)\]/g;
      let m;
      while ((m = re.exec(p.text || "")) !== null) used.add(Number(m[1]));
    }));
    return used;
  }

  function refItem(r) {
    const li = make("li", { attrs: { id: `ref-${r.n}`, value: r.n } });
    if (App.isHttpUrl(r.url)) {
      const a = make("a", {
        text: r.title,
        attrs: { href: r.url, target: "_blank", rel: "noopener noreferrer", title: `${r.title} — 새 탭에서 열려요` },
      });
      a.appendChild(make("span", { className: "ref-newtab", text: "↗", attrs: { "aria-hidden": "true" } }));
      a.appendChild(make("span", { className: "sr-only", text: " (새 탭)" }));
      li.appendChild(a);
    } else {
      li.textContent = r.title;
    }
    return li;
  }

  /** 참고문헌: "본문에서 인용한 논문" / "더 읽어 볼 논문(본문 인용 없음)" 두 묶음. 번호는 li value=n 그대로. */
  function renderReferences(container, d, refList) {
    if (refList.length === 0) {
      if (d.include_papers) {
        container.appendChild(make("h3", { text: "참고문헌" }));
        container.appendChild(make("p", { className: "hint", text: "관련 논문을 찾지 못해 인용 없이 만든 자료예요." }));
      }
      return;
    }
    const used = citedInBody(d.material);
    const cited = refList.filter((r) => used.has(Number(r.n)));
    const more = refList.filter((r) => !used.has(Number(r.n)));
    container.appendChild(make("h3", { text: "참고문헌" }));
    container.appendChild(make("p", {
      className: "hint",
      text: "OpenAlex에서 찾은 논문이에요. 본문의 [번호]를 누르거나 제목을 누르면 새 탭에서 논문 페이지가 열려요.",
    }));
    if (cited.length > 0) {
      container.appendChild(make("h4", { className: "ref-group", text: "본문에서 인용한 논문" }));
      const ol = make("ol", { className: "references" });
      cited.forEach((r) => ol.appendChild(refItem(r)));
      container.appendChild(ol);
    }
    if (more.length > 0) {
      container.appendChild(make("h4", { className: "ref-group", text: "더 읽어 볼 논문(본문 인용 없음)" }));
      const ol = make("ol", { className: "references" });
      more.forEach((r) => ol.appendChild(refItem(r)));
      container.appendChild(ol);
    }
  }

  // ---------------------------------------------------------------------
  // 문단 이동 (S4 "관련 문단 보기" 도착점, 4단계 설계 8.3 ⑤)
  // ---------------------------------------------------------------------
  function paraNode(pid) {
    return el.body.querySelector(`.para[data-pid="${CSS.escape(pid)}"]`);
  }

  /** 그 문단으로 가서 가운데 + 2초 강조. 고친 문단도 data-pid 그대로라 같은 방법. 없으면 토스트. */
  function focusParagraph(pid) {
    const p = paraNode(pid);
    if (!p) {
      App.toast("그 문단을 찾을 수 없어요.");
      return false;
    }
    const det = p.closest("details");
    if (det && !det.open) det.open = true;
    p.scrollIntoView({ behavior: App.scrollBehavior(), block: "center" });
    clearTimeout(targetTimer);
    el.body.querySelectorAll(".para.is-target").forEach((n) => n.classList.remove("is-target"));
    void p.offsetWidth; // 같은 문단을 다시 강조할 때 애니메이션 다시 시작
    p.classList.add("is-target");
    targetTimer = setTimeout(() => p.classList.remove("is-target"), TARGET_MS);
    // 키보드·화면 읽기 프로그램 사용자도 그 문단에서 이어 읽게 초점을 옮긴다 (스크롤은 위에서 함)
    p.setAttribute("tabindex", "-1");
    p.focus({ preventScroll: true });
    p.addEventListener("blur", () => p.removeAttribute("tabindex"), { once: true });
    focusWatch = { pid, moved: false };
    return true;
  }

  /** 문단 이동 뒤 사용자가 직접 스크롤하면, 도식이 늦게 그려져도 다시 끌어오지 않는다. */
  function markUserMoved() {
    if (focusWatch) focusWatch.moved = true;
  }
  ["wheel", "touchmove"].forEach((t) => window.addEventListener(t, markUserMoved, { passive: true }));
  window.addEventListener("keydown", (e) => {
    if (["ArrowUp", "ArrowDown", "PageUp", "PageDown", "Home", "End", " "].includes(e.key)) markUserMoved();
  });

  /** 도식 렌더링이 끝난 뒤(문단 위치가 밀렸을 수 있음) 사용자가 안 움직였으면 한 번 더 가운데로 */
  function recenterAfterDiagrams(token) {
    const w = focusWatch;
    if (!w || w.moved || token !== renderToken) return;
    const p = paraNode(w.pid);
    if (p) p.scrollIntoView({ behavior: "auto", block: "center" });
  }

  // ---------------------------------------------------------------------
  // S3-2 목차
  // ---------------------------------------------------------------------
  function goTo(id) {
    const target = document.getElementById(id);
    if (!target) return;
    const det = target.querySelector(":scope > details");
    if (det && !det.open) det.open = true;
    target.scrollIntoView({ behavior: "smooth", block: "start" });
    const heading = target.querySelector("h2");
    if (heading) {
      heading.setAttribute("tabindex", "-1");
      heading.focus({ preventScroll: true });
    }
  }

  function renderToc(entries) {
    el.tocList.textContent = "";
    el.tocSelect.textContent = "";
    el.tocSelect.appendChild(make("option", { text: "목차로 이동…", attrs: { value: "" } }));
    entries.forEach((t) => {
      const li = make("li");
      const btn = make("button", { className: "toc-link", text: t.label, attrs: { type: "button", "data-target": t.id } });
      btn.addEventListener("click", () => goTo(t.id));
      li.appendChild(btn);
      el.tocList.appendChild(li);
      el.tocSelect.appendChild(make("option", { text: t.label, attrs: { value: t.id } }));
    });
    watchSections(entries);
  }

  /** 스크롤 중 읽는 섹션을 목차에서 강조 (IntersectionObserver). */
  function watchSections(entries) {
    if (observer) observer.disconnect();
    if (!("IntersectionObserver" in window)) return;
    const visible = new Set();
    observer = new IntersectionObserver((records) => {
      records.forEach((r) => {
        if (r.isIntersecting) visible.add(r.target.id);
        else visible.delete(r.target.id);
      });
      // 화면 위쪽에 걸친 것 중 문서 순서상 첫 번째
      const current = entries.find((t) => visible.has(t.id));
      if (!current) return;
      el.tocList.querySelectorAll(".toc-link").forEach((b) => {
        const on = b.dataset.target === current.id;
        b.classList.toggle("is-current", on);
        if (on) b.setAttribute("aria-current", "location");
        else b.removeAttribute("aria-current");
      });
      el.tocSelect.value = current.id;
    }, { rootMargin: "-80px 0px -55% 0px", threshold: 0 });
    entries.forEach((t) => {
      const node = document.getElementById(t.id);
      if (node) observer.observe(node);
    });
  }

  // ---------------------------------------------------------------------
  // Mermaid 도식 그리기 (오류난 도식만 숨기고 본문은 그대로)
  // ---------------------------------------------------------------------
  async function renderDiagrams(token) {
    const root = el.body;
    // 예전 자료의 Mermaid 도식만 (새 시각화 블록은 renderBody 에서 이미 그림, D8-11)
    const figs = Array.from(root.querySelectorAll("figure.diagram[data-mermaid]"));
    const total = figs.length;
    let ok = 0;
    root.dataset.diagramsTotal = String(total);
    root.dataset.diagramsOk = "0";
    show(el.diagramNotice, false);
    if (total === 0) {
      console.log("도식 렌더링 0/0");
      return;
    }

    let mermaid;
    try {
      mermaid = await loadMermaid();
    } catch (e) {
      if (token !== renderToken) return;
      // 오프라인 등으로 CDN 을 못 불러옴 → 도식은 모두 숨기고 글만
      figs.forEach((f) => {
        f.hidden = true;
        f.dataset.mermaid = "error";
      });
      show(el.diagramNotice, true);
      console.warn("Mermaid를 불러오지 못함", e && e.message ? e.message : e);
      console.log(`도식 렌더링 0/${total}`);
      return;
    }

    // Mermaid 는 여러 개를 동시에 그리면 꼬일 수 있어 하나씩 차례로 그린다
    for (const fig of figs) {
      if (token !== renderToken) return;
      const code = diagramCode.get(fig) || "";
      const id = `mmd-${++diagramSeq}`;
      try {
        await mermaid.parse(code);
        const result = await mermaid.render(id, code);
        if (token !== renderToken) return;
        const canvas = fig.querySelector(".diagram-canvas");
        // Mermaid 가 만든 SVG (securityLevel: "strict" → 글자 안 HTML 은 정리됨)
        canvas.innerHTML = result.svg;
        if (typeof result.bindFunctions === "function") result.bindFunctions(canvas);
        fig.dataset.mermaid = "ok";
        ok += 1;
      } catch (e) {
        fig.hidden = true;
        fig.dataset.mermaid = "error";
        console.warn("도식 오류", fig.dataset.sid || "", e && e.message ? e.message : e);
      } finally {
        // 렌더 실패 시 Mermaid 가 body 끝에 남기는 임시 요소(#mmd-n, #dmmd-n) 정리
        [id, "d" + id].forEach((x) => {
          const n = document.getElementById(x);
          if (n && !root.contains(n)) n.remove();
        });
      }
    }
    root.dataset.diagramsOk = String(ok);
    console.log(`도식 렌더링 ${ok}/${total}`);
  }

  // ---------------------------------------------------------------------
  // 개발용 접기 (1단계 JSON 출력을 여기로)
  // ---------------------------------------------------------------------
  function renderDev(d) {
    App.renderAttempts(el.devAttempts, d.llm ? d.llm.attempts : []);
    el.devJson.textContent = JSON.stringify(d.material, null, 2);
    el.copyJsonMsg.textContent = "";
    $("dev-box").open = false;
  }

  // ---------------------------------------------------------------------
  // 화면 열기
  // ---------------------------------------------------------------------
  async function enter(route) {
    const token = ++renderToken;
    currentId = route.id;
    App.qa.detach(); // 이전 자료의 질문 대기·팝업 정리
    stopRestructureWatch();
    show(el.error, false);
    show(el.wrap, false);
    show(el.loading, true);

    const resp = await App.api("GET", `/api/materials/${encodeURIComponent(route.id)}`);
    if (token !== renderToken) return;
    show(el.loading, false);

    if (!resp.ok || !resp.data) {
      const detail = App.errorDetail(resp);
      el.errorText.textContent = resp.status === 404
        ? "자료를 찾을 수 없어요. 삭제됐을 수 있어요."
        : resp.status === 422
          ? "자료 주소가 올바르지 않아요."
          : App.errorText(resp, "자료 불러오기");
      show(el.btnReload, resp.status !== 404 && resp.status !== 422);
      show(el.error, true);
      if (detail) console.warn("자료 불러오기 실패", detail.code);
      return;
    }

    const d = resp.data;
    currentDetail = d;
    document.title = `${d.title} · 에듀핏`;
    renderHeader(d);
    renderHeaderChips(d);
    renderQuizReturn(d);
    renderToc(renderBody(d));
    renderDev(d);
    App.qa.attach(d); // S3-8 질문 패널·S3-9 고친 문단 복원 (js/qa.js)
    show(el.wrap, true);
    focusWatch = null;
    if (route.pid) {
      focusParagraph(route.pid); // S4 [관련 문단 보기]로 들어옴
    } else {
      window.scrollTo(0, 0);
      const title = $("material-title");
      if (title) title.focus({ preventScroll: true });
    }

    renderDiagrams(token).then(() => recenterAfterDiagrams(token));
  }

  /** app.js: 같은 자료를 이미 보고 있는지 (그러면 다시 그리지 않고 focus(pid)만) */
  function isShowing(id) {
    return !!(currentDetail && currentDetail.id === id && !el.wrap.hidden && !el.view.hidden);
  }

  function focus(pid) {
    if (!currentDetail) return;
    renderQuizReturn(currentDetail);
    focusParagraph(pid);
  }

  /** 화면을 떠날 때: 재구성 진행 표시만 멈춘다 (서버 작업은 계속, 끝나면 토스트) */
  function stopRestructureWatch() {
    if (restructuring && restructuring.w) restructuring.w.stop();
    el.wrap.classList.remove("is-restructuring");
    el.restructure.textContent = "";
    el.restructure.classList.remove("is-error");
    show(el.restructure, false);
  }

  function leave() {
    renderToken += 1; // 진행 중인 도식 그리기 멈춤
    stopRestructureWatch();
    App.qa.detach();  // 질문 대기·팝업 정리 (늦게 온 응답은 버림. 서버에는 저장됨)
    clearTimeout(targetTimer);
    focusWatch = null;
    currentDetail = null;
    if (observer) observer.disconnect();
    observer = null;
  }

  // ---------------------------------------------------------------------
  // 이벤트
  // ---------------------------------------------------------------------
  el.tocSelect.addEventListener("change", () => {
    if (el.tocSelect.value) goTo(el.tocSelect.value);
  });
  el.btnReload.addEventListener("click", () => {
    if (currentId != null) enter({ id: currentId });
  });
  el.btnCopyJson.addEventListener("click", () => {
    const text = currentDetail ? JSON.stringify(currentDetail.material, null, 2) : "";
    App.copyText(text, el.copyJsonMsg);
  });
  // 용어 툴팁: Esc 로 닫기
  el.body.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && e.target.classList && e.target.classList.contains("term-chip")) {
      e.target.blur();
    }
  });

  App.views.material = { enter, leave, isShowing, focus };
})();
