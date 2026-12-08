/*
 * S2 자료 만들기 (#/new)
 *
 * 흐름
 *  화면 열기            → enter() → GET /api/profile → renderChoice(last_choice, labels) (수준·목적 칩 미리 선택)
 *                          + renderProfileLine() (#profile-line: 신분 · 전공 + 약점 뱃지)
 *     6단계: 수준(level, 필수)·목적(goal, 기본 general)은 S1이 아니라 여기서 주제마다 고름(설계 D6-10).
 *     last_choice.level 이 null(자료 0개)이면 수준은 아무것도 고르지 않은 상태 → 사용자가 골라야 함
 *  [프롬프트 펼쳐보기]  → previewPrompt() → POST /api/prompt/preview → renderPrompt() + renderPapersLine()
 *     "관련 논문"이 켜져 있으면 서버가 실제로 OpenAlex 검색(30분 캐시, D4-10) → 처음엔 2~10초 걸릴 수 있음
 *     펼쳐 둔 상태에서 폼을 고치면 400ms(논문 켬: 1000ms) 뒤 schedulePreview() 가 자동으로 다시 불러옴
 *  [자료 만들기]        → createMaterial()
 *     jobId = crypto.randomUUID()
 *     ├ POST /api/materials {topic, scope, length, include_papers, level, goal, job_id}  (끝날 때까지 기다림)
 *     └ 0.5초 뒤부터 1초마다 GET /api/jobs/{jobId} → paintProgress() 진행 문구
 *        단계: ① 논문 찾기(searching_papers, papers_note "논문 5편 찾음") ② 본문 생성 ③ 저장
 *     성공 → location.hash = "#/m/{id}" (S3)
 *     실패 → showError() (원인별 제목 + 모델별 줄 + [다시 시도]), 입력값 유지
 *  409 PROFILE_REQUIRED → App.requireProfile() → S1
 *
 *  데모 모드(5단계, App.demo 가 있을 때만)
 *   App.loadDemo() → renderDemo() → #demo-notice 안내 + 주제 칩 → 누르면 fillFromDemo() 가 폼을 채움
 *   미리보기 응답 demo → renderPreviewDemo() / 생성 중 stage "demo_cache" → paintProgress()
 */
(function () {
  "use strict";

  const App = window.App;
  const { $, make, show } = App;

  const el = {
    view: $("view-new"),
    needProfile: $("create-need-profile"),
    loadError: $("create-load-error"),
    loadErrorText: $("create-load-error-text"),
    btnReload: $("btn-create-reload"),
    form: $("material-form"),
    topic: $("topic"),
    scope: $("scope"),
    profileLine: $("profile-line"),
    btnPreview: $("btn-preview"),
    btnCreate: $("btn-create"),
    previewNote: $("preview-note"),
    previewPapers: $("preview-papers"),
    includePapers: $("include_papers"),
    stepPapersNote: $("step-papers-note"),
    stepGenerateNote: $("step-generate-note"),
    demoNotice: $("demo-notice"),
    demoNoticeText: $("demo-notice-text"),
    demoChips: $("demo-chips"),
    demoChipMsg: $("demo-chip-msg"),
    previewDemo: $("preview-demo"),
    statusDemo: $("status-demo"),
    promptBox: $("prompt-box"),
    promptBlocks: $("prompt-blocks"),
    promptText: $("prompt-text"),
    btnCopyPrompt: $("btn-copy-prompt"),
    copyPromptMsg: $("copy-prompt-msg"),
    status: $("status"),
    steps: $("progress-steps"),
    statusText: $("status-text"),
    statusElapsed: $("status-elapsed"),
    statusFallback: $("status-fallback"),
    statusSub: $("status-sub"),
    error: $("error"),
    errorMessage: $("error-message"),
    errorHint: $("error-hint"),
    errorLines: $("error-lines"),
    errorRetryNote: $("error-retry-note"),
    errorRawBox: $("error-raw-box"),
    errorRaw: $("error-raw"),
    errorAttemptsBox: $("error-attempts-box"),
    errorAttempts: $("error-attempts"),
    btnRetry: $("btn-retry"),
    btnErrorProfile: $("btn-error-profile"),
  };

  const FIELD_ERRORS = {
    topic: $("topic-error"),
    scope: $("scope-error"),
    level: $("level-error"),
    goal: $("goal-error"),
    length: $("length-error"),
  };

  // 6단계: 수준·목적 칩 (S1에서 옮겨 옴, 설계 D6-10)
  const CHOICE_GROUPS = ["level", "goal"];
  const DEFAULT_GOAL = "general";
  const MSG_LEVEL = "이 주제에서 내 수준을 골라 주세요.";
  const MSG_GOAL = "목적을 다시 골라 주세요.";
  let choiceLabels = {}; // GET /api/profile 의 labels (level·goal 한국어 이름)

  const DEFAULT_SUB =
    "보통 20~40초 걸려요. Gemini가 혼잡하면 2초·4초·8초 간격으로 최대 3번 다시 시도하고, " +
    "그래도 안 되면 대체 모델(Groq)로 만들어요. 무슨 일이 일어나는지 여기에 그대로 보여 드려요.";
  const PAPERS_SUB = "논문을 포함하면 먼저 OpenAlex에서 관련 논문을 찾아요. ";
  const DEMO_SUB = "미리 만든 자료라 AI와 논문 검색을 부르지 않아요. 2초쯤 걸려요.";
  // 진행 상태(GET /api/jobs)에는 demo 가 없어서, 캐시에 없는 주제일 때 서버 demo.MSG_MISS 와 같은 글을 쓴다
  const MSG_DEMO_MISS = "캐시에 없는 주제라 평소처럼 AI가 만들어요.";
  const MSG_LOST =
    "서버와 연결이 끊겨 생성이 중단됐어요. 서버가 다시 켜졌다면 [다시 시도]를 눌러 주세요.";

  let busy = false;        // 생성·미리보기 요청 대기 중이면 true (버튼 잠금)
  let lastAction = null;   // [다시 시도]가 다시 부를 함수
  let lastPrompt = "";     // 복사용 프롬프트 전문
  let job = null;          // 진행 중 작업 { id, startedAt, status, notFound, netFail, timer, ticker, active }
  let previewTimer = null; // 자동 갱신 400ms 대기
  let previewSeq = 0;      // 늦게 온 미리보기 응답 무시용
  let programmaticOpen = false; // 코드가 펼친 것인지(사용자가 누른 것이 아님)

  // ---------------------------------------------------------------------
  // 폼 값·검증
  // ---------------------------------------------------------------------
  function checkedValue(name) {
    const c = el.form.querySelector(`input[name="${name}"]:checked`);
    return c ? c.value : "";
  }

  function getFormValues() {
    const values = {
      topic: el.topic.value.trim(),
      scope: el.scope.value.trim(),
      length: checkedValue("length") || "normal",
      include_papers: !!el.includePapers.checked, // 4단계: 기본 켬(D4-11)
      goal: checkedValue("goal") || DEFAULT_GOAL, // 6단계: 선택, 기본 교양
    };
    // 6단계: 수준은 필수. 안 골랐으면 아예 보내지 않음(validateLocal 이 먼저 막음)
    const level = checkedValue("level");
    if (level) values.level = level;
    return values;
  }

  // ---------------------------------------------------------------------
  // S2-1 수준·목적 칩 (6단계)
  // ---------------------------------------------------------------------
  /** labels[group] 의 코드마다 라디오 칩. checked 가 빈 값이면 아무것도 고르지 않음. */
  function renderChoiceRadios(group, checked) {
    const box = $(`${group}-options`);
    box.textContent = "";
    const table = choiceLabels[group] || {};
    Object.entries(table).forEach(([code, text]) => {
      const lab = make("label", { className: "chip" });
      const input = make("input", { attrs: { type: "radio", name: group, value: code } });
      if (code === checked) input.checked = true;
      if (busy) input.disabled = true;
      lab.appendChild(input);
      lab.appendChild(document.createTextNode(" " + text));
      box.appendChild(lab);
    });
  }

  /**
   * GET /api/profile 의 last_choice 로 미리 선택.
   * 이 화면에서 이미 골라 둔 값이 있으면(주제 칸처럼) 그대로 둔다.
   */
  function renderChoice(lastChoice, labels) {
    choiceLabels = labels || {};
    const last = lastChoice || {};
    const level = checkedValue("level") || last.level || "";
    const goal = checkedValue("goal") || last.goal || DEFAULT_GOAL;
    renderChoiceRadios("level", level);
    renderChoiceRadios("goal", goal);
  }

  function clearFieldErrors() {
    for (const [name, node] of Object.entries(FIELD_ERRORS)) {
      node.textContent = "";
      node.hidden = true;
      const input = $(name);
      if (input) input.removeAttribute("aria-invalid");
    }
  }

  function setFieldError(name, message) {
    const node = FIELD_ERRORS[name];
    if (!node) return false;
    node.textContent = message;
    node.hidden = false;
    const input = $(name);
    if (input) input.setAttribute("aria-invalid", "true");
    return true;
  }

  /** 요청 보내기 전에 화면에서 먼저 확인 (서버 422와 같은 기준) */
  function validateLocal(values) {
    clearFieldErrors();
    if (!values.topic) {
      setFieldError("topic", "주제를 입력해 주세요.");
      el.topic.focus();
      return false;
    }
    if (values.topic.length > 100) {
      setFieldError("topic", "주제는 100자까지 쓸 수 있어요.");
      el.topic.focus();
      return false;
    }
    if (values.scope.length > 300) {
      setFieldError("scope", "세부 범위는 300자까지 쓸 수 있어요.");
      el.scope.focus();
      return false;
    }
    if (!values.level) {
      setFieldError("level", MSG_LEVEL);
      const first = el.form.querySelector('input[name="level"]');
      if (first) first.focus();
      return false;
    }
    return true;
  }

  function messageFor422(field, type) {
    if (field === "topic") {
      if (type === "string_too_long") return "주제는 100자까지 쓸 수 있어요.";
      return "주제를 입력해 주세요.";
    }
    if (field === "scope") return "세부 범위는 300자까지 쓸 수 있어요.";
    if (field === "length") return "분량을 다시 골라 주세요.";
    if (field === "level") return MSG_LEVEL;
    if (field === "goal") return MSG_GOAL;
    return "입력값을 확인해 주세요.";
  }

  function setBusy(on) {
    busy = on;
    el.btnPreview.disabled = on;
    el.btnCreate.disabled = on;
    el.btnRetry.disabled = on;
    el.demoChips.querySelectorAll("button").forEach((b) => { b.disabled = on; });
    // 6단계: 생성 중에는 수준·목적 칩도 잠금 (요청 본문과 화면 값이 어긋나지 않게)
    CHOICE_GROUPS.forEach((g) => {
      el.form.querySelectorAll(`input[name="${g}"]`).forEach((r) => { r.disabled = on; });
    });
    el.btnCreate.textContent = on ? "만드는 중…" : "자료 만들기";
    el.form.setAttribute("aria-busy", on ? "true" : "false");
  }

  // ---------------------------------------------------------------------
  // S2-1 프로필 요약 줄
  // ---------------------------------------------------------------------
  function renderProfileLine(data) {
    const p = data.profile;
    el.profileLine.textContent = "";
    // 6단계: 수준·목적은 위 칩에서 고르므로 요약에서 뺌 → "학생 · 컴퓨터공학과 3학년"
    const parts = [App.label("role", p.role), p.major];
    // 왼쪽: 요약 + 약점 뱃지(0개면 없음) / 오른쪽: 프로필 수정
    const summary = make("span", { className: "profile-summary" });
    summary.appendChild(make("span", { text: parts.join(" · ") }));
    const n = (data.weaknesses || []).filter((w) => w.in_prompt).length;
    if (n > 0) {
      summary.appendChild(make("span", { className: "badge badge-small badge-weak", text: `약점 ${n}개 반영` }));
    }
    el.profileLine.appendChild(summary);
    const edit = make("a", { className: "profile-edit", text: "프로필 수정", attrs: { href: "#/profile" } });
    edit.appendChild(make("span", { text: " >", attrs: { "aria-hidden": "true" } }));
    el.profileLine.appendChild(edit);
  }

  // ---------------------------------------------------------------------
  // S2 데모 안내 + 주제 칩 (5단계 D5-15). 데모 모드가 꺼져 있으면 아무것도 하지 않음
  // ---------------------------------------------------------------------
  function renderDemo() {
    const on = !!App.demo && !el.form.hidden; // 프로필이 없어 폼이 안 보이면 칩도 숨김
    show(el.demoNotice, on);
    if (!on) return;
    el.demoNoticeText.textContent = App.demo.message || "";
    el.demoChips.textContent = "";
    App.demoTopics().forEach((t) => {
      const b = make("button", { className: "chip demo-chip", attrs: { type: "button", disabled: busy } });
      b.appendChild(make("span", { text: t.scope ? `${t.topic} (${t.scope})` : t.topic }));
      b.appendChild(make("span", { className: "demo-chip-meta", text: App.demoTopicMeta(t) }));
      b.addEventListener("click", () => fillFromDemo(t));
      el.demoChips.appendChild(b);
    });
    updateTimeHint();
  }

  /**
   * 칩 → 폼 4칸(주제·세부 범위·분량·관련 논문)을 캐시와 똑같은 값으로 채움.
   * 6단계: 캐시 수준이 하나뿐이면 수준 칩도 그 값으로 고름. 여러 개면 사용자가 고른 수준을 그대로 둠.
   */
  function fillFromDemo(t) {
    if (busy) return;
    el.topic.value = t.topic;
    el.scope.value = t.scope;
    el.form.querySelectorAll('input[name="length"]').forEach((r) => { r.checked = r.value === t.length; });
    el.includePapers.checked = t.include_papers;
    if (t.levels.length === 1) {
      const code = Object.keys(choiceLabels.level || {}).find((c) => choiceLabels.level[c] === t.levels[0]);
      if (code) el.form.querySelectorAll('input[name="level"]').forEach((r) => { r.checked = r.value === code; });
    }
    clearFieldErrors();
    hideError();
    updateTimeHint();
    schedulePreview();
    let msg = `'${t.topic}'로 칸을 채웠어요. [자료 만들기]를 누르면 미리 만든 자료를 불러와요.`;
    if (t.levels.length > 1) msg += " 수준이 여러 개면 위에서 고른 수준과 같은 자료를 골라요.";
    el.demoChipMsg.textContent = msg;
    show(el.demoChipMsg, true);
  }

  /** 지금 폼 값이 캐시 주제와 같은지 (예상 시간·기다림 문구용. 실제 판단은 서버가 함) */
  function matchesDemo(v) {
    return !!App.demo && App.demoTopics().some((t) =>
      t.topic === v.topic && t.scope === v.scope && t.length === v.length && t.include_papers === v.include_papers &&
      !!v.level && t.levels.includes((choiceLabels.level || {})[v.level] || v.level));
  }

  /** 미리보기 응답의 demo(DemoHit 또는 null) → 한 줄 */
  function renderPreviewDemo(demo) {
    el.previewDemo.textContent = (demo && demo.message) || "";
    el.previewDemo.classList.toggle("is-miss", !!demo && !demo.hit);
    show(el.previewDemo, !!(demo && demo.message));
  }

  // ---------------------------------------------------------------------
  // S2-5 오류 상자
  // ---------------------------------------------------------------------
  function hideError() {
    show(el.error, false);
    show(el.errorRawBox, false);
    show(el.errorAttemptsBox, false);
    show(el.btnErrorProfile, false);
    el.errorRaw.textContent = "";
    el.errorAttempts.textContent = "";
    el.errorLines.textContent = "";
    show(el.errorLines, false);
    show(el.errorRetryNote, false);
  }

  /** 모델별 실패 이유를 <ul>에 한 줄씩. 설정 문제 줄을 먼저. */
  function renderFailureLines(failures) {
    el.errorLines.textContent = "";
    const sorted = failures.slice().sort((a, b) =>
      (a.group === "config" ? 0 : 1) - (b.group === "config" ? 0 : 1));
    sorted.forEach((f) => {
      const li = make("li", { className: f.group === "config" ? "is-config" : "" });
      li.appendChild(make("span", { className: "tag", text: App.failureTag(f) + ": " }));
      li.appendChild(document.createTextNode(App.failureSentence(f)));
      el.errorLines.appendChild(li);
    });
    show(el.errorLines, sorted.length > 0);
  }

  function showError(opts) {
    el.errorMessage.textContent = opts.message;
    el.errorHint.textContent = opts.hint || "";
    show(el.errorHint, !!opts.hint);
    if (opts.raw) {
      el.errorRaw.textContent = opts.raw;
      show(el.errorRawBox, true);
    }
    if (opts.llm) {
      App.renderAttempts(el.errorAttempts, opts.llm.attempts);
      show(el.errorAttemptsBox, true);
    }
    renderFailureLines(opts.failures || []);
    // 설정 문제면 '다시 시도'는 덜 강조하고 효과가 없다는 안내를 붙인다.
    el.btnRetry.classList.toggle("btn-primary", !!opts.retry && opts.retryStrong !== false);
    el.errorRetryNote.textContent = opts.retryNote || "";
    show(el.errorRetryNote, !!opts.retry && !!opts.retryNote);
    show(el.btnRetry, !!opts.retry);
    show(el.btnErrorProfile, !!opts.profileLink);
    show(el.error, true);
    el.error.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }

  /** 응답 실패를 종류별 문구로 보여 준다. what: "프롬프트 조립" | "자료 만들기" */
  function handleFailure(resp, what) {
    if (resp.networkError) {
      showError({
        message: what === "자료 만들기" ? MSG_LOST : App.MSG_SERVER_DOWN,
        hint: "입력한 내용은 그대로 남아 있어요.",
        retry: true,
      });
      return;
    }

    const detail = App.errorDetail(resp);

    if (resp.status === 409 && detail && detail.code === "PROFILE_REQUIRED") {
      App.requireProfile(detail.message);
      return;
    }

    // 422: 입력값 검증 실패 (FastAPI 기본 형식: detail = [{loc, msg, type}, ...])
    if (resp.status === 422) {
      let placed = false;
      const list = resp.data && Array.isArray(resp.data.detail) ? resp.data.detail : [];
      list.forEach((d) => {
        const field = Array.isArray(d.loc) ? d.loc[d.loc.length - 1] : null;
        placed = setFieldError(field, messageFor422(field, d.type)) || placed;
      });
      showError({
        message: "입력값을 다시 확인해 주세요.",
        hint: placed ? "빨간 글씨로 표시한 칸을 고친 뒤 다시 눌러 주세요." : "서버가 요청 형식을 받아들이지 않았어요.",
        retry: false,
      });
      return;
    }

    // 503 LLM_UNAVAILABLE / 502 INVALID_OUTPUT: 원인별 제목 + 모델별 줄
    if (detail && (detail.code === "LLM_UNAVAILABLE" || detail.code === "INVALID_OUTPUT")) {
      const llmMeta = detail.llm || null;
      const failures = App.classifyFailures(llmMeta);
      const info = App.describeLlmFailure(
        detail.code, failures, detail.cause || null,
        detail.code === "LLM_UNAVAILABLE" ? detail.message : ""
      );
      showError({
        message: info.title,
        hint: info.body,
        failures,
        llm: llmMeta,
        raw: detail.code === "INVALID_OUTPUT" ? detail.raw_output || "(원문이 비어 있어요)" : null,
        retry: true,
        retryStrong: info.retryStrong,
        retryNote: info.retryNote,
      });
      return;
    }

    // 그 밖의 서버 오류 (JOB_CONFLICT, SAVE_FAILED 등): 서버 문구 그대로
    if (detail && detail.message) {
      showError({ message: detail.message, llm: detail.llm || null, retry: true });
      return;
    }

    showError({
      message: `${what} 중 예상하지 못한 오류가 났어요 (HTTP ${resp.status}).`,
      hint: "서버 콘솔 로그를 확인해 주세요.",
      retry: true,
    });
  }

  // ---------------------------------------------------------------------
  // S2-2 프롬프트 펼쳐보기
  // ---------------------------------------------------------------------
  async function previewPrompt() {
    if (busy) return;
    const values = getFormValues();
    if (!validateLocal(values)) return;

    lastAction = previewPrompt;
    hideError();
    setBusy(true);
    el.previewNote.textContent = matchesDemo(values)
      ? "미리 만든 자료의 프롬프트를 불러오고 있어요…"
      : values.include_papers
      ? "프롬프트를 조립하고 있어요. 관련 논문을 찾는 중이라 몇 초 걸려요… (본문은 만들지 않아요)"
      : "프롬프트를 조립하고 있어요… AI는 부르지 않아요.";
    show(el.previewNote, true);
    const seq = ++previewSeq;
    const resp = await App.api("POST", "/api/prompt/preview", values);
    setBusy(false);
    if (seq !== previewSeq) return;

    if (resp.ok && resp.data) {
      renderPrompt(resp.data);
      if (!el.promptBox.open) {
        programmaticOpen = true; // 아래 toggle 이벤트가 또 불러오지 않게
        el.promptBox.open = true;
      }
      syncPreviewButton();
    } else {
      show(el.previewNote, false);
      handleFailure(resp, "프롬프트 조립");
    }
  }

  /** 펼쳐 둔 상태에서 폼이 바뀌면 조용히 다시 불러온다(버튼은 잠그지 않음). */
  async function refreshPreviewSilently() {
    previewTimer = null;
    if (busy || !isPromptOpen()) return;
    const values = getFormValues();
    if (!values.topic) {
      el.previewNote.textContent = "주제를 입력하면 프롬프트를 다시 보여 드려요.";
      show(el.previewNote, true);
      return;
    }
    if (values.topic.length > 100 || values.scope.length > 300) return;
    if (!values.level) {
      el.previewNote.textContent = "이 주제에서 내 수준을 고르면 프롬프트를 다시 보여 드려요.";
      show(el.previewNote, true);
      return;
    }
    const seq = ++previewSeq;
    el.previewNote.textContent = matchesDemo(values)
      ? "미리 만든 자료의 프롬프트를 불러오고 있어요…"
      : values.include_papers
      ? "바뀐 내용으로 프롬프트를 다시 조립하고 있어요. 논문을 찾느라 몇 초 걸릴 수 있어요…"
      : "바뀐 내용으로 프롬프트를 다시 조립하고 있어요…";
    show(el.previewNote, true);
    const resp = await App.api("POST", "/api/prompt/preview", values);
    if (seq !== previewSeq) return; // 더 새 요청이 있었음
    if (resp.ok && resp.data) {
      renderPrompt(resp.data);
      return;
    }
    const detail = App.errorDetail(resp);
    if (resp.status === 409 && detail && detail.code === "PROFILE_REQUIRED") {
      App.requireProfile(detail.message);
      return;
    }
    el.previewNote.textContent = "프롬프트를 다시 불러오지 못했어요. " + App.errorText(resp, "프롬프트 조립");
  }

  function isPromptOpen() {
    return !el.promptBox.hidden && el.promptBox.open;
  }

  /** 버튼 글자·꺾쇠 방향을 펼침 상태에 맞춘다. */
  function syncPreviewButton() {
    const open = isPromptOpen();
    el.btnPreview.textContent = open ? "프롬프트 접기" : "프롬프트 펼쳐보기";
    el.btnPreview.setAttribute("aria-expanded", String(open));
  }

  /** 펼쳐 둔 프롬프트와 안내 줄을 모두 접는다. 오고 있던 응답은 버린다(previewSeq). */
  function closePrompt() {
    previewSeq++;
    if (previewTimer) clearTimeout(previewTimer);
    previewTimer = null;
    programmaticOpen = false;
    el.promptBox.open = false;
    [el.promptBox, el.previewNote, el.previewDemo, el.previewPapers].forEach((n) => show(n, false));
    syncPreviewButton();
  }

  /** [프롬프트 펼쳐보기] / [프롬프트 접기] */
  function togglePrompt() {
    if (isPromptOpen()) closePrompt();
    else previewPrompt();
  }

  function schedulePreview() {
    if (!isPromptOpen()) {
      // 접어 둔 미리보기는 다시 불러오지 않으므로, 예전 주제의 데모 안내("캐시에 없는 주제…")를 치운다
      if (App.demo) {
        show(el.previewDemo, false);
        show(el.previewNote, false);
      }
      return;
    }
    if (previewTimer) clearTimeout(previewTimer);
    // 논문을 켜면 미리보기마다 검색하므로 자동 갱신을 1초로 늦춰 검색 횟수를 줄인다
    previewTimer = setTimeout(refreshPreviewSilently, el.includePapers.checked ? 1000 : 400);
  }

  function renderPrompt(data) {
    lastPrompt = data.prompt || "";
    el.promptText.textContent = lastPrompt;
    el.promptBlocks.textContent = "";
    (data.blocks || []).forEach((b) => {
      const d = make("details", { className: "prompt-block", attrs: { "data-key": b.key, open: true } });
      d.appendChild(make("summary", { text: b.title }));
      d.appendChild(make("pre", { text: b.text }));
      el.promptBlocks.appendChild(d);
    });
    let note = "이 글이 AI에 한 글자도 바뀌지 않고 그대로 보내져요. 펼쳐 두면 폼을 고칠 때마다 바로 바뀌어요.";
    if (data.papers) note += " 논문 검색 결과가 바뀌면 프롬프트도 바뀌어요.";
    const demoHit = !!(data.demo && data.demo.hit);
    if (demoHit) note = "이 자료를 미리 만들 때 AI에 보낸 글이에요. [자료 만들기]를 눌러도 AI를 새로 부르지 않아요.";
    el.previewNote.textContent = note;
    show(el.previewNote, true);
    renderPreviewDemo(data.demo || null);
    renderPapersLine(data.papers || null, demoHit);
    show(el.promptBox, true);
    el.copyPromptMsg.textContent = "";
  }

  /** 미리보기 응답의 papers(PaperSearchInfo) → 한 줄. 논문을 껐으면(null) 숨김. */
  function renderPapersLine(info, demoHit) {
    const line = el.previewPapers;
    line.textContent = "";
    line.classList.remove("is-warn");
    if (!info) {
      show(line, false);
      return;
    }
    let text = info.message || "";
    if (info.status === "ok") {
      if (info.cached && !demoHit) text += " · 조금 전에 찾은 결과를 다시 썼어요";
    } else if (demoHit) {
      line.classList.add("is-warn"); // 데모 캐시: 다시 찾지 않으므로 서버 문구만
    } else if (info.status === "failed") {
      text += " 논문 없이 조립했어요. [자료 만들기] 때 한 번 더 찾아봐요.";
      line.classList.add("is-warn");
    } else {
      line.classList.add("is-warn"); // empty: 초록 있는 논문 0편 → 인용 없이
    }
    line.textContent = text;
    show(line, !!text);
  }

  // ---------------------------------------------------------------------
  // S2-3 자료 만들기 + S2-4 진행 상태
  // ---------------------------------------------------------------------
  /** job_id: 서버 형식 ^[A-Za-z0-9-]{8,64}$ */
  function newJobId() {
    if (window.crypto && typeof window.crypto.randomUUID === "function") return window.crypto.randomUUID();
    const hex = () => Math.floor(Math.random() * 0x10000).toString(16).padStart(4, "0");
    return `${hex()}${hex()}-${hex()}-${hex()}-${hex()}-${hex()}${hex()}${hex()}`;
  }

  async function createMaterial() {
    if (busy) return;
    const values = getFormValues();
    if (!validateLocal(values)) return;

    lastAction = createMaterial;
    hideError();
    setBusy(true);
    const jobId = newJobId();
    startProgress(jobId, values.include_papers);
    const thisJob = job;

    const resp = await App.api("POST", "/api/materials", Object.assign({}, values, { job_id: jobId }));

    stopProgress();
    setBusy(false);

    if (resp.ok && resp.data && resp.data.id != null) {
      finished(resp.data, thisJob.missShown);
    } else {
      handleFailure(resp, "자료 만들기");
    }
  }

  function finished(data, missShown) {
    const target = `#/m/${data.id}`;
    // 논문 검색이 실패했어도 자료는 만들어짐 → 그 이유만 짧게 알림 (S3에도 "인용 없이 만든 자료" 문구)
    const pinfo = data.papers;
    const notes = [];
    // 데모 모드면 캐시를 썼는지 알림. "캐시에 없는 주제"는 진행 표시에서 이미 보여 줬으면 되풀이하지 않음
    if (data.demo && data.demo.message && (data.demo.hit || !missShown)) notes.push(data.demo.message);
    if (pinfo && pinfo.status === "failed" && !(data.demo && data.demo.hit)) notes.push(pinfo.message);
    if (notes.length && !el.view.hidden) App.toast(notes.join(" "));
    // 기다리는 동안 다른 메뉴로 갔으면 억지로 옮기지 않고 알림만
    if (!el.view.hidden) {
      location.hash = target;
    } else {
      App.toast(`'${data.title || "새 자료"}'를 다 만들었어요.`, {
        actionText: "열기",
        onAction: () => { location.hash = target; },
      });
    }
  }

  function startProgress(jobId, includePapers) {
    job = {
      id: jobId,
      includePapers: !!includePapers,
      startedAt: Date.now(),
      status: null,
      notFound: 0,
      netFail: 0,
      demoHit: false,   // stage "demo_cache" 를 본 적이 있음
      missShown: false, // "캐시에 없는 주제" 안내를 보여 줌
      timer: null,
      ticker: null,
      active: true,
    };
    show(el.status, true);
    paintProgress();
    job.ticker = setInterval(paintProgress, 1000);   // 경과 초·재시도 남은 초 다시 그리기
    // 0.5초 뒤부터 폴링. 데모 캐시는 1~2초 만에 끝나므로 데모 모드면 더 일찍
    job.timer = setTimeout(pollJob, App.demo ? 150 : 500);
  }

  function stopProgress() {
    if (!job) return;
    job.active = false;
    clearTimeout(job.timer);
    clearInterval(job.ticker);
    job = null;
    show(el.status, false);
  }

  /** GET /api/jobs/{id} 한 번. 끝나면 1초 뒤 다시. */
  async function pollJob() {
    const j = job;
    if (!j || !j.active) return;
    const resp = await App.api("GET", `/api/jobs/${encodeURIComponent(j.id)}`);
    if (j !== job || !j.active) return;

    if (resp.ok && resp.data) {
      j.status = resp.data;
      if (resp.data.stage === "demo_cache") j.demoHit = true;
      j.notFound = 0;
      j.netFail = 0;
    } else if (resp.status === 404) {
      // POST 가 아직 작업을 등록하기 전일 수 있으므로 처음 3초 동안의 404 는 무시 (설계 5.3)
      if (Date.now() - j.startedAt >= 3000) j.notFound += 1;
    } else if (resp.networkError) {
      j.netFail += 1;
    }
    paintProgress();
    // 서버가 done/failed 를 알려 주면 폴링은 멈추고 POST 응답을 기다린다
    if (j.status && j.status.state !== "running") return;
    j.timer = setTimeout(pollJob, j.demoHit ? 300 : 1000);
  }

  // ① 논문 찾기 ② 본문 생성 ③ 저장 (starting 은 논문을 켰으면 0, 껐으면 1)
  const STEP_OF_STAGE = {
    searching_papers: 0, demo_cache: 1, calling: 1, waiting_retry: 1, fallback: 1,
    checking_quiz: 1, // 본문을 받은 뒤 퀴즈 정답 검산. 단계 칸은 ② 그대로, 문구는 서버 message
    saving: 2, done: 3, failed: -1,
  };

  function stepOf(s, includePapers) {
    if (!s || s.stage === "starting") return includePapers ? 0 : 1;
    const v = STEP_OF_STAGE[s.stage];
    return v == null ? 1 : v;
  }

  function paintProgress() {
    const j = job;
    if (!j) return;
    const s = j.status;
    const now = Date.now();
    const elapsed = Math.max(0, Math.round((now - j.startedAt) / 1000));

    let msg = s && s.message ? s.message : "생성을 준비하고 있어요";
    // 재시도 대기 중이면 "· 4초 후" 부분만 남은 초로 바꿔 1초마다 줄여 보여 준다
    if (s && s.stage === "waiting_retry" && s.wait_until_ms) {
      const remain = Math.max(0, Math.ceil((s.wait_until_ms - now) / 1000));
      msg = msg.replace(/·\s*[\d.]+초 후\s*$/, `· ${remain}초 후`);
    }
    el.statusText.textContent = msg;
    el.statusElapsed.textContent = `${elapsed}초 지났어요`;
    show(el.statusFallback, !!(s && s.fallback));
    el.status.classList.toggle("is-fallback", !!(s && s.fallback));

    // 데모 모드인데 캐시가 아닌 단계(논문 찾기·AI 호출)로 갔으면 캐시에 없는 주제
    if (App.demo && !j.demoHit && s && ["searching_papers", "calling", "waiting_retry", "fallback"].includes(s.stage)) {
      j.missShown = true;
    }
    el.statusDemo.textContent = j.missShown ? MSG_DEMO_MISS : "";
    show(el.statusDemo, j.missShown);

    const lost = j.notFound >= 3 || j.netFail >= 3;
    el.statusSub.textContent = lost ? MSG_LOST
      : j.demoHit ? DEMO_SUB
      : (j.includePapers ? PAPERS_SUB : "") + DEFAULT_SUB;
    el.statusSub.classList.toggle("is-warn", lost);

    // 단계 표시: ① 논문 찾기 ② 본문 생성 ③ 저장
    const cur = stepOf(s, j.includePapers);
    el.steps.querySelectorAll("li").forEach((li, i) => {
      li.classList.toggle("is-done", cur > i);
      li.classList.toggle("is-current", cur === i);
      if (cur === i) li.setAttribute("aria-current", "step");
      else li.removeAttribute("aria-current");
    });
    // ① 옆 작은 글: 껐으면 "건너뜀", 끝났으면 "논문 5편 찾음" / "못 찾음(인용 없이)"
    let pnote = "";
    let pwarn = false;
    if (!j.includePapers) pnote = " · 건너뜀";
    else if (j.demoHit) pnote = s && s.papers_note ? ` · ${s.papers_note}` : ""; // "논문 5편 (데모 캐시)"
    else if (s && s.papers_status === "ok") pnote = ` · ${s.papers_note || "논문 찾음"}`;
    else if (s && s.papers_status) {
      pnote = " · 못 찾음(인용 없이)";
      pwarn = true;
    }
    el.stepPapersNote.textContent = pnote;
    el.stepPapersNote.classList.toggle("is-warn", pwarn);
    el.stepGenerateNote.textContent = j.demoHit ? " · 데모 캐시" : "";
  }

  // ---------------------------------------------------------------------
  // 복사 (실패해도 alert 없이 옆에 문구)
  // ---------------------------------------------------------------------
  async function copyText(text, msgNode) {
    try {
      await navigator.clipboard.writeText(text);
      msgNode.textContent = "복사했어요.";
    } catch (e) {
      msgNode.textContent = "복사하지 못했어요. 글을 직접 드래그해서 복사해 주세요.";
    }
  }
  App.copyText = copyText;

  // ---------------------------------------------------------------------
  // 화면 열기
  // ---------------------------------------------------------------------
  async function enter() {
    show(el.loadError, false);
    // 생성 중이면 화면만 다시 보여 주고 프로필은 다시 읽지 않는다(폼 유지)
    if (busy) return;
    const resp = await App.loadProfile();
    if (!resp.ok || !resp.data) {
      el.loadErrorText.textContent = App.errorText(resp, "프로필 불러오기");
      show(el.loadError, true);
      show(el.form, false);
      renderDemo();
      show(el.needProfile, false);
      return;
    }
    if (!resp.data.exists) {
      show(el.form, false);
      renderDemo();
      show(el.needProfile, true);
      return;
    }
    show(el.needProfile, false);
    renderChoice(resp.data.last_choice, resp.data.labels);
    renderProfileLine(resp.data);
    show(el.form, true);
    renderDemo();
    if (isPromptOpen()) schedulePreview(); // 프로필이 바뀌었을 수 있으니 펼쳐 둔 프롬프트 갱신
  }

  // ---------------------------------------------------------------------
  // 이벤트
  // ---------------------------------------------------------------------
  el.form.addEventListener("submit", (e) => {
    e.preventDefault();
    createMaterial();
  });
  el.btnPreview.addEventListener("click", togglePrompt);
  el.btnRetry.addEventListener("click", () => {
    if (lastAction) lastAction();
  });
  el.btnReload.addEventListener("click", enter);
  el.btnCopyPrompt.addEventListener("click", () => copyText(lastPrompt, el.copyPromptMsg));
  function updateTimeHint() {
    $("create-time-hint").textContent = matchesDemo(getFormValues())
      ? "미리 만든 자료라 2초쯤 걸려요"
      : el.includePapers.checked
      ? "보통 20~40초 걸려요 (논문 찾기 5~10초 더)"
      : "보통 20~40초 걸려요";
  }
  el.includePapers.addEventListener("change", updateTimeHint);
  updateTimeHint();

  el.form.addEventListener("input", (e) => {
    const name = e.target.name;
    if (FIELD_ERRORS[name] && !FIELD_ERRORS[name].hidden) {
      FIELD_ERRORS[name].hidden = true;
      e.target.removeAttribute("aria-invalid");
    }
    show(el.demoChipMsg, false); // 손으로 고치면 "칸을 채웠어요" 안내는 치움
    updateTimeHint();
    schedulePreview();
  });
  // 접었다 다시 펼치면 최신 값으로 갱신
  el.promptBox.addEventListener("toggle", () => {
    syncPreviewButton();
    if (programmaticOpen) {
      programmaticOpen = false;
      return;
    }
    if (el.promptBox.open) schedulePreview();
  });

  App.views.new = { enter, renderDemo };
})();
