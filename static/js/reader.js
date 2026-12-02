/*
 * S3 자료 읽기 (#/m/{id}, #/m/{id}/p/{pid}) — 본문(2단계). 드래그 질문·더 쉽게는 js/qa.js(3단계),
 * 인용 링크·참고문헌·떠올려 보기 [답 보기]·퀴즈 버튼·문단 이동은 4단계, 퀴즈 화면은 js/quiz.js
 *
 * 흐름
 *  주소 #/m/12 → app.js route() → enter({id: 12}) → GET /api/materials/12
 *   → renderHeader()  S3-1 제목 + 오른쪽 내보내기·[복습하기 (n)]·[퀴즈 풀기], 수준·생성 모델(대체면 이유 툴팁)·만든 날짜
 *   → renderQuizReturn() 풀던 퀴즈가 있으면 "퀴즈로 돌아가기" 줄 (#quiz-return)
 *   → renderBody()    S3-3 시작하기 전에(비유 → 마인드맵) → S3-4 핵심 용어 → S3-5 섹션들 → 용어집
 *   → renderToc()     S3-2 목차(넓은 화면 왼쪽 / 900px 미만 상단 드롭다운) + 읽는 섹션 강조
 *   → renderDiagrams() Mermaid(CDN, 버전 고정)로 도식을 하나씩 그림. 오류난 도식만 숨김.
 *                      콘솔에 "도식 렌더링 n/m"
 *   → App.qa.attach(d) S3-6 드래그 팝업·S3-8 질문 패널·S3-9 고친 문단 복원 (js/qa.js)
 *  주소 #/m/12/p/s2p1 (S4 [관련 문단 보기]) → 위와 같이 그린 뒤 focusParagraph("s2p1")
 *   → 섹션 펼침 → 화면 가운데로 스크롤 → .is-target 2초 강조 → 도식이 다 그려지면(위치가 밀림) 한 번 더 가운데로
 *   이미 같은 자료를 보고 있으면 app.js 가 다시 그리지 않고 focus(pid)만 부른다.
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
  };

  let renderToken = 0;          // 다른 자료로 넘어가면 이전 렌더링(도식)을 멈추는 표시
  let currentId = null;
  let currentDetail = null;
  let observer = null;          // 읽는 섹션 강조용 IntersectionObserver
  let mermaidPromise = null;
  let diagramSeq = 0;
  const diagramCode = new WeakMap(); // <figure> → Mermaid 코드
  let targetTimer = null;       // 문단 강조 2초 타이머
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
    top.appendChild(make("h1", { text: d.title, attrs: { id: "material-title", tabindex: "-1" } }));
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

  // ---------------------------------------------------------------------
  // 본문 (S3-3 ~ S3-5, 용어집)
  // ---------------------------------------------------------------------
  function renderBody(d) {
    const m = d.material;
    const edits = d.edits || {};
    const body = el.body;
    body.textContent = "";
    const toc = [];

    // S3-3 시작하기 전에: 비유 → 마인드맵
    const intro = make("section", { className: "block", attrs: { id: "intro" } });
    intro.appendChild(make("h2", { text: "시작하기 전에" }));
    const refs = App.refsMap(m);
    const analogy = make("p", { className: "analogy" });
    App.renderParaText(analogy, m.intro.analogy, refs);
    intro.appendChild(analogy);
    if (hasCode(m.intro.mindmap_mermaid)) {
      intro.appendChild(makeFigure(m.intro.mindmap_mermaid, { "data-sid": "intro" }, "전체 개념 마인드맵"));
    }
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
      (s.paragraphs || []).forEach((p) => {
        const para = make("p", { className: "para", attrs: { "data-pid": p.id } });
        App.renderParaText(para, p.text, refs); // 글자 + 인용 [n] 링크 (textContent 는 원문 그대로)
        if (edits[p.id]) para.classList.add("is-edited"); // 3단계: 고쳐 쓴 문단 표시
        secBody.appendChild(para);
        if (hasCode(s.diagram_mermaid) && p.id === anchor) {
          secBody.appendChild(makeFigure(s.diagram_mermaid, { "data-after": p.id, "data-sid": s.id }, `${label} 도식`));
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
    const figs = Array.from(root.querySelectorAll("figure.diagram"));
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

  function leave() {
    renderToken += 1; // 진행 중인 도식 그리기 멈춤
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
