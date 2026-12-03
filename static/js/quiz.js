/*
 * S4 퀴즈 (#/m/{id}/quiz 전체 풀기, #/m/{id}/review 복습) — 4단계 설계 8.4
 *
 * 흐름
 *  주소 #/m/21/quiz → app.js route() → enter({id: 21, mode: "full"}) → GET /api/materials/21
 *   → App.state.quizSession 이 같은 자료·같은 모드로 남아 있으면 이어서, 아니면 새 세션
 *       {mid, mode, attempt_no: null, order: [0..4], pos, answers{}, confirm{}, unsaved{}, done, finished}
 *   → renderQuestion()   S4-1 진행 "3 / 5" + 막대, S4-2 문항(객관식 보기 버튼 / 단답 입력)
 *  보기 클릭·단답 [확인] → submit() → 그 문항 입력 모두 비활성 + "채점하는 중…"
 *   → POST /api/materials/21/quiz-result {attempt_no, mode, quiz_index, answer, self_marked}  (문항마다 저장, D4-3)
 *   → status "saved"/"already_answered" → 정답 "✓ 정답", 고른 오답 "✗ 내가 고른 답" + S4-3 해설
 *        해설 = App.cleanPids(explanation) (문단 id가 섞여 있으면 "'2. Q·K·V 계산' 부분"으로, D4-15)
 *        오답이면 약점 문구("약점 목록에 'Q·K·V'를 넣었어요") + [관련 문단 보기 (2. Q·K·V 계산)]
 *   → status "needs_confirm"(단답 불일치) → "정답: …. 내 답이 같은 뜻인가요?" [같은 뜻이에요][틀린 걸로 할게요]
 *        → 같은 요청에 self_marked true/false 를 붙여 다시 POST
 *  해설 상자 아래(카드 오른쪽 끝) [다음 문제 →] → goNext(). 초점은 해설 제목 → Tab: 관련 문단 보기 → (다시 저장) → 다음 문제
 *  [관련 문단 보기] → location.hash = "#/m/21/p/s2p1" → S3 reader.js focusParagraph() (세션은 메모리에 남음)
 *   → S3 상단 "퀴즈를 풀던 중이에요 (3/5) [퀴즈로 돌아가기]" → 다시 이 화면, 같은 문항 해설부터
 *  마지막 문항 뒤 [결과 보기] → showResult() "5문항 중 3문항 맞았어요", 틀린 문항 목록, [틀린 문제만 다시 풀기]
 *  복습(#/m/21/review): 문항 = 서버 review_indices(최근 답이 틀린 문항)만 (사용자 결정 D4-5: 회상 질문 카드는 넣지 않음)
 *
 * 퀴즈 정답 검산(5단계 설계 14.6): detail.llm.quiz_check (없으면 아무것도 안 보임)
 *   message → renderCheckNote() #quiz-check-note 한 줄 (뺀 문항·표시 문항·확인 실패 문구 모두 서버 글)
 *   flagged[].quiz_index(0부터, 저장된 자료 기준) → flagOf(qi) → 문항·결과 목록에 "정답 확인 필요" 뱃지
 *   응답 weakness_skipped → 해설 상자에 "약점에는 넣지 않았어요" 이유
 *
 * 저장 실패(서버 꺼짐·500): 채점은 화면에서 먼저 보여 주고 "결과를 저장하지 못했어요 [다시 저장]".
 *   다시 보내도 서버 UNIQUE(시도, 문항) 덕분에 중복 저장되지 않음(already_answered).
 * 규칙: alert/confirm 안 씀. 서버·자료 글자는 모두 textContent. LLM 은 부르지 않음(채점은 서버 규칙).
 */
(function () {
  "use strict";

  const App = window.App;
  const { $, make, show } = App;

  const MARKS = ["①", "②", "③", "④", "⑤", "⑥", "⑦", "⑧"];
  const SHORT_MAX = 100; // 서버 QuizResultRequest.answer 글 최대 길이
  const MSG_NET = "서버와 연결이 끊겼어요. 서버가 켜져 있으면 [다시 저장]을 눌러 주세요.";
  const FLAG_TEXT = "정답 확인 필요";
  // 검산이 고른 답(solved)은 정답 힌트가 되므로 보여 주지 않는다
  const FLAG_WHY = {
    mismatch: "AI가 다시 풀었을 때 다른 답이 나온 문항이에요.",
    unsure: "AI가 다시 풀었을 때 답을 하나로 고르지 못한 문항이에요.",
  };
  const FATAL_CODES = ["ATTEMPT_NOT_FOUND", "ATTEMPT_MODE_MISMATCH", "QUIZ_ITEM_NOT_FOUND", "INVALID_ANSWER"];

  const el = {
    view: $("view-quiz"),
    loading: $("quiz-loading"),
    error: $("quiz-error"),
    errorText: $("quiz-error-text"),
    btnReload: $("btn-quiz-reload"),
    wrap: $("quiz-wrap"),
    materialTitle: $("quiz-material-title"),
    heading: $("quiz-heading"),
    back: $("quiz-back"),
    progress: $("quiz-progress"),
    progressText: $("quiz-progress-text"),
    remain: $("quiz-remain"),
    bar: $("quiz-progressbar"),
    barFill: $("quiz-progressbar-fill"),
    checkNote: $("quiz-check-note"),
    stage: $("quiz-stage"),
    result: $("quiz-result"),
    live: $("quiz-live"),
  };

  let token = 0;        // 다른 화면으로 가면 늦게 온 응답을 버리는 표시
  let detail = null;    // GET /api/materials/{id} 응답
  let route = null;     // { id, mode }
  let busy = false;     // 채점 요청 중

  // ---------------------------------------------------------------------
  // 작은 도우미
  // ---------------------------------------------------------------------
  function session() {
    return App.state.quizSession;
  }

  function material() {
    return detail.material;
  }

  function clip(s, n) {
    const t = String(s || "").split(/\s+/).join(" ").trim();
    return t.length > n ? t.slice(0, n) + "…" : t;
  }

  function announce(text) {
    el.live.textContent = "";
    // 같은 문장을 연달아 알려도 읽히게 한 박자 뒤에 넣음
    setTimeout(() => { el.live.textContent = text; }, 30);
  }

  function choiceText(item, i) {
    return `${MARKS[i] || `${i + 1}.`} ${App.cleanPids(item.choices[i], material())}`;
  }

  /** 정답 글 (객관식이면 "③ Query와 Key", 단답이면 정답 글) */
  function correctLabel(item, correct) {
    if (item.choices && item.choices.length > 0) {
      const i = typeof correct === "number" ? correct : item.answer;
      return item.choices[i] != null ? choiceText(item, i) : String(correct);
    }
    return String(correct != null ? correct : item.answer);
  }

  /**
   * [관련 문단 보기] 목적지: source_paragraph 가 자료에 있는 문단이면 그것,
   * "s2" 처럼 섹션만 가리키면 그 섹션 첫 문단. 둘 다 아니면 null (버튼 숨김).
   */
  function relatedTarget(item) {
    const m = material();
    const pid = String(item.source_paragraph || "").trim();
    const loc = App.paraSection(m, pid);
    if (loc) return { pid, label: loc.label };
    const sm = /^s(\d+)/.exec(pid);
    if (sm) {
      const secs = m.sections || [];
      const idx = secs.findIndex((s) => s.id === `s${sm[1]}`);
      if (idx >= 0 && secs[idx].paragraphs && secs[idx].paragraphs.length > 0) {
        return { pid: secs[idx].paragraphs[0].id, label: App.sectionLabel(idx + 1, secs[idx]) };
      }
    }
    return null;
  }

  // ---------------------------------------------------------------------
  // 퀴즈 정답 검산 결과 (5단계 설계 14.6)
  // ---------------------------------------------------------------------
  function quizCheck() {
    return (detail.llm && detail.llm.quiz_check) || null;
  }

  /** 저장된 자료의 qi번(0부터) 문항이 표시됐으면 {quiz_index, kind}, 아니면 null */
  function flagOf(qi) {
    const c = quizCheck();
    return (c && (c.flagged || []).find((f) => f.quiz_index === qi)) || null;
  }

  function flagBadge() {
    return make("span", { className: "badge badge-warn badge-small quiz-flag", text: FLAG_TEXT });
  }

  /** 진행 막대 아래 안내 한 줄. 알릴 것이 없거나 풀 문항이 없으면 숨김 */
  function renderCheckNote() {
    const c = quizCheck();
    const msg = (c && c.message) || "";
    el.checkNote.textContent = msg;
    show(el.checkNote, !!msg && session().order.length > 0);
  }

  function goRelated(pid) {
    const s = session();
    if (s) App.state.quizReturn = { mid: s.mid, mode: s.mode };
    location.hash = `#/m/${detail.id}/p/${pid}`; // → S3 reader.js focusParagraph(pid)
  }

  function relatedButton(item) {
    const t = relatedTarget(item);
    if (!t) return null;
    const b = make("button", {
      className: "btn",
      text: `관련 문단 보기 (${t.label})`,
      attrs: { type: "button" },
    });
    b.addEventListener("click", () => goRelated(t.pid));
    return b;
  }

  // ---------------------------------------------------------------------
  // 세션 (메모리, 4단계 설계 8.4)
  // ---------------------------------------------------------------------
  function newSession(d, mode) {
    const n = (d.material.quiz || []).length;
    const order = mode === "review"
      ? (d.review_indices || []).filter((i) => i >= 0 && i < n)
      : Array.from({ length: n }, (_, i) => i);
    return {
      mid: d.id,
      mode,
      attempt_no: null,  // 첫 답을 저장하면 서버가 정해 줌
      order,
      pos: 0,
      answers: {},       // quiz_index → {given, selfMarked, is_correct(true|false|null), correct, status, weakness, weakness_status, message}
      confirm: {},       // quiz_index → {given, correct}  (단답 needs_confirm)
      unsaved: {},       // quiz_index → true  (채점은 보였지만 서버에 못 넣음)
      done: false,       // 결과 화면까지 감
      finished: false,   // [자료로 돌아가기] 등으로 끝냄 → 다음 진입은 새 시도
    };
  }

  // ---------------------------------------------------------------------
  // S4 머리줄·진행 표시
  // ---------------------------------------------------------------------
  function renderHead() {
    const s = session();
    el.materialTitle.textContent = detail.title;
    el.heading.textContent = s.mode === "review" ? "복습: 틀린 문항 다시 풀기" : "퀴즈";
    el.back.setAttribute("href", `#/m/${detail.id}`);
    renderCheckNote();
    document.title = `${s.mode === "review" ? "복습" : "퀴즈"} · ${detail.title} · 에듀핏`;
  }

  function answeredCount(s) {
    return s.order.filter((qi) => s.answers[qi]).length;
  }

  /** S4-1 진행 표시 */
  function renderProgress() {
    const s = session();
    const total = s.order.length;
    show(el.progress, total > 0);
    if (total === 0) return;
    const answered = answeredCount(s);
    const cur = Math.min(s.pos + 1, total);
    if (s.mode === "review") {
      el.progressText.textContent = s.done
        ? `복습: 틀린 ${total}문항 · 다 풀었어요`
        : `복습: 틀린 ${total}문항 · ${cur}번째`;
    } else {
      el.progressText.textContent = s.done ? `${total} / ${total} · 다 풀었어요` : `${cur} / ${total}`;
    }
    // 오른쪽 끝: 아직 답하지 않은 문항 수(지금 문항 포함). 다 풀었으면 왼쪽 글이 알려 주므로 비움
    const left = total - answered;
    el.remain.textContent = s.done ? "" : left > 0 ? `${left}문항 남음` : "남은 문항 없음";
    el.bar.setAttribute("aria-valuemax", String(total));
    el.bar.setAttribute("aria-valuenow", String(answered));
    el.bar.setAttribute("aria-valuetext", `전체 ${total}문항 중 ${answered}문항 답함`);
    el.barFill.style.width = `${Math.round((answered / total) * 100)}%`;
  }

  // ---------------------------------------------------------------------
  // S4-2 문항 + S4-3 해설
  // ---------------------------------------------------------------------
  function renderCurrent(focusQuestion) {
    const s = session();
    show(el.result, false);
    show(el.stage, true);
    renderProgress();
    if (s.order.length === 0) {
      renderEmptyReview();
      return;
    }
    if (s.pos >= s.order.length) {
      showResult();
      return;
    }
    renderQuestion(s.order[s.pos]);
    if (focusQuestion) {
      const q = $("quiz-q-text");
      if (q) q.focus({ preventScroll: false });
    }
  }

  function renderEmptyReview() {
    el.stage.textContent = "";
    el.stage.appendChild(make("h2", { text: "지난번에 틀린 문항이 없어요.", attrs: { tabindex: "-1", id: "quiz-q-text" } }));
    el.stage.appendChild(make("p", {
      className: "quiz-text",
      text: "최근에 푼 답이 모두 맞았어요. 며칠 지나 전체 퀴즈를 다시 풀어 보면 오래 기억하는 데 도움이 돼요.",
    }));
    const actions = make("div", { className: "actions" });
    const again = make("a", { className: "btn btn-primary", text: "퀴즈 다시 풀기", attrs: { href: `#/m/${detail.id}/quiz` } });
    again.addEventListener("click", () => { App.state.quizSession = null; });
    const back = make("a", { className: "btn", text: "자료로 돌아가기", attrs: { href: `#/m/${detail.id}` } });
    back.addEventListener("click", () => { App.state.quizSession = null; });
    actions.appendChild(again);
    actions.appendChild(back);
    el.stage.appendChild(actions);
  }

  function renderQuestion(qi) {
    const s = session();
    const m = material();
    const item = m.quiz[qi];
    const ans = s.answers[qi] || null;
    const conf = s.confirm[qi] || null;
    const stage = el.stage;
    stage.textContent = "";
    stage.dataset.qi = String(qi);

    const no = s.mode === "review" ? `복습 ${s.pos + 1} · 원래 Q${qi + 1}` : `Q${qi + 1}`;
    const qno = make("p", { className: "quiz-qno", text: no });
    stage.appendChild(qno);
    const flag = flagOf(qi);
    const head = make("h2", { className: "quiz-q", text: App.cleanPids(item.q, m), attrs: { id: "quiz-q-text", tabindex: "-1" } });
    if (flag) {
      qno.id = "quiz-qno";
      qno.append(" ", flagBadge());
      stage.appendChild(make("p", { className: "quiz-flag-why", text: FLAG_WHY[flag.kind] || FLAG_WHY.unsure, attrs: { id: "quiz-flag-why" } }));
      head.setAttribute("aria-describedby", "quiz-qno quiz-flag-why"); // 초점이 질문으로 바로 가도 뱃지를 읽어 줌
    }
    stage.appendChild(head);

    if (item.choices && item.choices.length > 0) {
      stage.appendChild(renderChoices(qi, item, ans));
    } else {
      stage.appendChild(renderShort(qi, item, ans, conf));
    }

    // 채점 중·오류 안내 줄
    stage.appendChild(make("p", { className: "quiz-status" + (ans ? " is-done" : ""), attrs: { id: "quiz-status", "aria-live": "polite" } }));

    if (ans) {
      stage.appendChild(renderFeedback(item, ans));
      if (s.unsaved[qi]) stage.appendChild(renderUnsaved(qi, ans));
      stage.appendChild(renderNext());
    }
  }

  /** 객관식: 보기마다 <button> (고르면 바로 채점) */
  function renderChoices(qi, item, ans) {
    const box = make("div", { className: "choices" + (ans ? " is-done" : ""), attrs: { role: "group", "aria-labelledby": "quiz-q-text" } });
    const correct = ans && typeof ans.correct === "number" ? ans.correct : item.answer;
    item.choices.forEach((c, i) => {
      const b = make("button", { className: "choice js-quiz-input", attrs: { type: "button", "data-index": i } });
      b.appendChild(make("span", { className: "choice-mark", text: MARKS[i] || `${i + 1}.` }));
      b.appendChild(make("span", { className: "choice-text", text: App.cleanPids(c, material()) }));
      if (ans) {
        b.disabled = true;
        const picked = ans.given === i;
        const isRight = i === correct;
        const tags = [];
        if (isRight) {
          b.classList.add("is-correct");
          tags.push("✓ 정답");
        }
        if (picked) {
          b.classList.add("is-picked");
          if (!isRight) b.classList.add("is-wrong");
          tags.push(isRight ? "내가 고른 답" : "✗ 내가 고른 답");
        }
        if (tags.length > 0) b.appendChild(make("span", { className: "choice-tag", text: tags.join(" · ") }));
        if (picked) b.setAttribute("aria-current", "true");
      } else {
        b.addEventListener("click", () => submit(qi, i, null));
      }
      box.appendChild(b);
    });
    return box;
  }

  /** 단답: 입력 + [확인]. needs_confirm 이면 자기 채점 질문. */
  function renderShort(qi, item, ans, conf) {
    const box = make("div", { className: "short" });
    if (ans) {
      box.appendChild(make("p", { className: "short-line", text: `내 답: ${ans.given}` }));
      box.appendChild(make("p", { className: "short-line short-correct", text: `정답: ${correctLabel(item, ans.correct)}` }));
      return box;
    }
    const id = `quiz-short-${qi}`;
    box.appendChild(make("label", { className: "short-label", text: "답을 적어 주세요", attrs: { for: id } }));
    const row = make("div", { className: "short-row" });
    const input = make("input", {
      className: "js-quiz-input",
      attrs: { id, type: "text", maxlength: String(SHORT_MAX), autocomplete: "off", "aria-describedby": "quiz-status" },
    });
    const ok = make("button", { className: "btn btn-primary js-quiz-input", text: "확인", attrs: { type: "button" } });
    row.appendChild(input);
    row.appendChild(ok);
    box.appendChild(row);
    box.appendChild(make("p", { className: "hint", text: "띄어쓰기·조사가 달라도 맞게 채점해요. 다른 표현이면 같은 뜻인지 물어볼게요." }));

    const send = () => {
      const v = input.value.trim();
      if (!v) {
        setStatus("답을 적어 주세요.", true);
        input.focus();
        return;
      }
      submit(qi, v, null);
    };
    ok.addEventListener("click", send);
    input.addEventListener("keydown", (e) => {
      if (e.isComposing || e.keyCode === 229) return; // 한글 조합 중 Enter 무시
      if (e.key === "Enter") {
        e.preventDefault();
        send();
      }
    });

    if (conf) {
      // needs_confirm: 정규화로는 정답과 같지 않음 → 학습자에게 묻는다 (저장은 아직 안 됨)
      input.value = conf.given;
      input.disabled = true;
      ok.disabled = true;
      const ask = make("div", { className: "self-mark", attrs: { role: "group", "aria-label": "자기 채점" } });
      ask.appendChild(make("p", { className: "self-mark-q", text: `정답: ${correctLabel(item, conf.correct)}. 내 답이 같은 뜻인가요?` }));
      const yes = make("button", { className: "btn js-quiz-input", text: "같은 뜻이에요", attrs: { type: "button" } });
      const no = make("button", { className: "btn js-quiz-input", text: "틀린 걸로 할게요", attrs: { type: "button" } });
      const redo = make("button", { className: "btn btn-small js-quiz-input", text: "다시 적을게요", attrs: { type: "button" } });
      yes.addEventListener("click", () => submit(qi, conf.given, true));
      no.addEventListener("click", () => submit(qi, conf.given, false));
      redo.addEventListener("click", () => {
        delete session().confirm[qi];
        renderQuestion(qi);
        const again = $(`quiz-short-${qi}`);
        if (again) again.focus();
      });
      const actions = make("div", { className: "actions" });
      actions.appendChild(yes);
      actions.appendChild(no);
      actions.appendChild(redo);
      ask.appendChild(actions);
      box.appendChild(ask);
      setTimeout(() => yes.focus(), 0);
    }
    return box;
  }

  function weaknessLine(ans) {
    const w = ans.weakness;
    if (!w || ans.status !== "saved" || ans.is_correct !== false) return "";
    const c = w.concept || "";
    let text = ans.weakness_status === "created"
      ? `약점 목록에 '${c}'${App.eulReul(c)} 넣었어요`
      : `약점 '${c}'에 한 번 더 기록했어요 (${App.weaknessSourceText(w)})`;
    if (w.in_prompt) text += " · 다음 자료에 반영돼요";
    return text;
  }

  /** S4-3 해설 상자: 글 + [관련 문단 보기] */
  function renderFeedback(item, ans) {
    const wrong = ans.is_correct === false;
    const box = make("section", {
      className: "quiz-feedback" + (ans.is_correct === true ? " is-correct" : wrong ? " is-wrong" : ""),
      attrs: { "aria-labelledby": "quiz-feedback-title" },
    });
    const title = ans.is_correct === true ? "맞았어요" : wrong ? "왜 틀렸을까요" : "정답을 확인해 보세요";
    box.appendChild(make("h3", { text: title, attrs: { id: "quiz-feedback-title", tabindex: "-1" } }));
    if (ans.selfMarked === true && ans.is_correct === true) {
      box.appendChild(make("p", { className: "hint", text: "내가 같은 뜻이라고 채점했어요." }));
    }
    if (ans.is_correct === null) {
      box.appendChild(make("p", { className: "hint", text: `정답: ${correctLabel(item, ans.correct)}. 저장하면 채점이 확정돼요.` }));
    }
    // 해설: 원본은 그대로 두고 화면에서만 문단 id → 섹션 이름 (D4-15)
    box.appendChild(make("p", { className: "quiz-text", text: App.cleanPids(item.explanation, material()) }));

    const wl = weaknessLine(ans);
    if (wl) box.appendChild(make("p", { className: "quiz-weak", text: wl }));
    else if (ans.weakness_skipped) {
      box.appendChild(make("p", { className: "quiz-weak is-skipped", text: "정답이 확실하지 않은 문항이라 약점에는 넣지 않았어요." }));
    }

    const rel = relatedButton(item);
    if (rel) {
      const actions = make("div", { className: "actions quiz-actions" });
      actions.appendChild(rel);
      box.appendChild(actions);
    }
    return box;
  }

  /** 저장 실패 안내 + [다시 저장] (해설 상자와 [다음 문제] 사이) */
  function renderUnsaved(qi, ans) {
    const err = make("div", { className: "quiz-unsaved", attrs: { role: "alert" } });
    err.appendChild(make("p", { text: `결과를 저장하지 못했어요. ${ans.message || ""}`.trim() }));
    const retry = make("button", { className: "btn btn-small js-quiz-input", text: "다시 저장", attrs: { type: "button" } });
    retry.addEventListener("click", () => submit(qi, ans.given, ans.selfMarked));
    err.appendChild(retry);
    return err;
  }

  /** 카드 오른쪽 아래 [다음 문제 →] / 마지막이면 [결과 보기] (S1 [저장]과 같은 .create-bar 줄) */
  function renderNext() {
    const s = session();
    const last = s.pos >= s.order.length - 1;
    const next = make("button", { className: "btn btn-primary", text: last ? "결과 보기" : "다음 문제", attrs: { type: "button" } });
    if (!last) next.appendChild(make("span", { text: " →", attrs: { "aria-hidden": "true" } }));
    next.addEventListener("click", goNext);
    const bar = make("div", { className: "create-bar quiz-next" });
    const end = make("div", { className: "create-bar-end" });
    end.appendChild(next);
    bar.appendChild(end);
    return bar;
  }

  function goNext() {
    const s = session();
    if (!s || busy) return;
    s.pos += 1;
    if (s.pos >= s.order.length) {
      s.pos = s.order.length;
      showResult();
      return;
    }
    renderCurrent(true);
  }

  function setStatus(text, warn) {
    const n = $("quiz-status");
    if (!n) return;
    n.textContent = text;
    n.classList.toggle("is-warn", !!warn);
  }

  function setInputsDisabled(on) {
    el.view.querySelectorAll(".js-quiz-input").forEach((b) => { b.disabled = on; });
  }

  // ---------------------------------------------------------------------
  // 채점 요청 (POST /api/materials/{id}/quiz-result)
  // ---------------------------------------------------------------------
  /** 서버가 못 받았을 때 화면에서 먼저 보여 줄 채점 (객관식은 확실, 단답은 자기 채점 값 또는 모름) */
  function localGrade(item, answer, selfMarked) {
    if (item.choices && item.choices.length > 0) return answer === item.answer;
    if (selfMarked === true) return true;
    if (selfMarked === false) return false;
    return null;
  }

  async function submit(qi, answer, selfMarked) {
    const s = session();
    if (busy || !s) return;
    busy = true;
    const myToken = token;
    const onResult = el.result && !el.result.hidden;
    setInputsDisabled(true);
    setStatus("채점하는 중…");

    const body = {
      attempt_no: s.attempt_no, // 다시 저장할 때도 지금 시도 번호 (첫 답이 실패했으면 그 사이 정해진 번호)
      mode: s.mode,
      quiz_index: qi,
      answer,
      self_marked: selfMarked == null ? null : !!selfMarked,
    };
    const resp = await App.api("POST", `/api/materials/${encodeURIComponent(s.mid)}/quiz-result`, body);
    busy = false;
    if (myToken !== token || session() !== s) return; // 그 사이 다른 화면·새 시도
    const item = material().quiz[qi];

    if (resp.ok && resp.data) {
      const d = resp.data;
      if (d.status === "needs_confirm") {
        delete s.answers[qi];
        delete s.unsaved[qi];
        s.confirm[qi] = { given: answer, correct: d.correct_answer };
        announce(`정답: ${correctLabel(item, d.correct_answer)}. 내 답이 같은 뜻인지 골라 주세요.`);
      } else {
        if (d.attempt_no != null) s.attempt_no = d.attempt_no;
        if (Array.isArray(d.review_indices)) detail.review_indices = d.review_indices;
        const rec = d.result || {};
        delete s.confirm[qi];
        delete s.unsaved[qi];
        s.answers[qi] = {
          given: rec.given_answer != null ? rec.given_answer : answer,
          selfMarked: !!rec.self_marked,
          is_correct: !!d.is_correct,
          correct: d.correct_answer,
          status: d.status,
          weakness: d.weakness || null,
          weakness_status: d.weakness_status || null,
          weakness_saved: !!d.weakness || rec.weakness_id != null,
          weakness_skipped: !!d.weakness_skipped,
          message: "",
        };
        announce(d.is_correct ? "맞았어요." : `틀렸어요. 정답: ${correctLabel(item, d.correct_answer)}.`);
      }
      return rerender(qi, onResult);
    }

    const detailErr = App.errorDetail(resp);
    const code = detailErr && detailErr.code;
    if (resp.status === 404 && code === "NOT_FOUND") {
      return showFatal("자료를 찾을 수 없어요. 삭제됐을 수 있어요.", "library");
    }
    if (FATAL_CODES.includes(code)) {
      // 시도 기록이 어긋남 → 이 세션은 버리고 처음부터 (설계 6.4)
      return showFatal(detailErr.message || "퀴즈를 처음부터 다시 열어 주세요.", "restart");
    }
    if (resp.status === 422) {
      setInputsDisabled(false);
      setStatus("답을 보낼 수 없어요. 답은 1~100자로 적어 주세요.", true);
      return;
    }

    // 서버 꺼짐·저장 실패(500 SAVE_FAILED) 등: 채점은 화면에서 먼저 보여 주고 [다시 저장]
    const message = resp.networkError ? MSG_NET : App.errorText(resp, "퀴즈 결과 저장");
    s.unsaved[qi] = true;
    delete s.confirm[qi];
    s.answers[qi] = {
      given: answer,
      selfMarked: selfMarked == null ? false : !!selfMarked,
      is_correct: localGrade(item, answer, selfMarked),
      correct: item.answer,
      status: "unsaved",
      weakness: null,
      weakness_status: null,
      message,
    };
    console.warn("퀴즈 결과 저장 실패", resp.status, code || "");
    announce("결과를 저장하지 못했어요.");
    rerender(qi, onResult);
  }

  /** 응답 뒤 다시 그리기: 결과 화면에서 [다시 저장]했으면 결과 화면, 아니면 그 문항 */
  function rerender(qi, onResult) {
    const s = session();
    if (onResult || s.done) {
      showResult();
      return;
    }
    renderProgress();
    if (s.order[s.pos] === qi) {
      renderQuestion(qi);
      const t = $("quiz-feedback-title");
      if (t) {
        t.focus({ preventScroll: true });
        revealFeedback();
      }
    }
  }

  /** 해설부터 [다음 문제]까지 보이게 스크롤. 다 안 들어가면 해설 첫 줄이 상단 메뉴에 가리지 않는 만큼만. */
  function revealFeedback() {
    const top = el.stage.querySelector(".quiz-feedback").getBoundingClientRect().top - 100;
    const bottom = el.stage.querySelector(".quiz-next").getBoundingClientRect().bottom + 24 - window.innerHeight;
    const dy = top < 0 ? top : Math.max(0, Math.min(top, bottom));
    if (dy !== 0) window.scrollBy({ top: dy, behavior: App.scrollBehavior() });
  }

  /** 세션을 이어 갈 수 없는 오류: 안내 + [처음부터] 또는 [내 자료함으로] */
  function showFatal(message, action) {
    show(el.result, false);
    show(el.stage, true);
    el.stage.textContent = "";
    const box = make("div", { className: "error-box", attrs: { role: "alert" } });
    box.appendChild(make("p", { className: "error-title", text: message }));
    const actions = make("div", { className: "actions" });
    if (action === "library") {
      actions.appendChild(make("a", { className: "btn", text: "내 자료함으로", attrs: { href: "#/library" } }));
    } else {
      const b = make("button", { className: "btn btn-primary", text: "처음부터", attrs: { type: "button" } });
      b.addEventListener("click", () => {
        App.state.quizSession = null;
        enter(route);
      });
      actions.appendChild(b);
      actions.appendChild(make("a", { className: "btn", text: "자료로 돌아가기", attrs: { href: `#/m/${detail.id}` } }));
    }
    box.appendChild(actions);
    el.stage.appendChild(box);
  }

  // ---------------------------------------------------------------------
  // 결과 화면
  // ---------------------------------------------------------------------
  function showResult() {
    const s = session();
    const m = material();
    s.done = true;
    show(el.stage, false);
    show(el.result, true);
    renderProgress();
    const box = el.result;
    box.textContent = "";

    const total = s.order.length;
    const rows = s.order.map((qi) => ({ qi, a: s.answers[qi] || null }));
    const correct = rows.filter((r) => r.a && r.a.is_correct === true).length;
    const wrong = rows.filter((r) => r.a && r.a.is_correct === false);
    const unsavedN = Object.keys(s.unsaved).length;
    const skipped = rows.filter((r) => !r.a).length;

    const title = s.mode === "review"
      ? `복습: 틀린 ${total}문항 중 ${correct}문항 맞았어요`
      : `${total}문항 중 ${correct}문항 맞았어요`;
    box.appendChild(make("h2", { text: title, attrs: { id: "quiz-result-title", tabindex: "-1" } }));

    if (wrong.length === 0 && unsavedN === 0 && skipped === 0) {
      box.appendChild(make("p", {
        className: "quiz-text",
        text: s.mode === "review"
          ? "이번엔 모두 맞았어요. 며칠 지나 전체 퀴즈를 다시 풀어 보면 오래 기억하는 데 도움이 돼요."
          : "모두 맞았어요. 며칠 뒤 [복습하기]로 다시 떠올려 보세요.",
      }));
    } else if (wrong.length > 0) {
      // 약점 문구는 실제로 기록된 문항·기록하지 않은 문항이 있을 때만
      const lines = ["틀린 문항은 해설이 가리킨 문단을 다시 읽어 보세요."];
      if (wrong.some((r) => r.a.weakness_saved)) lines.push("틀린 개념은 프로필의 약점 목록에 넣었어요.");
      if (wrong.some((r) => r.a.weakness_skipped)) lines.push(`'${FLAG_TEXT}' 문항은 정답이 확실하지 않아 약점에는 넣지 않았어요.`);
      box.appendChild(make("p", { className: "quiz-text", text: lines.join(" ") }));
    }
    if (s.mode === "review" && correct > 0) {
      // D4-23: 자동으로 해결하지 않고 안내만
      const p = make("p", { className: "hint" });
      p.appendChild(document.createTextNode("이제 아는 개념이라면 "));
      p.appendChild(make("a", { text: "프로필의 약점 목록", attrs: { href: "#/profile" } }));
      p.appendChild(document.createTextNode("에서 '해결됨'으로 표시할 수 있어요."));
      box.appendChild(p);
    }
    if (s.mode === "full") {
      box.appendChild(make("p", {
        className: "hint",
        text: unsavedN > 0
          ? "저장 안 된 답이 있으면 이 점수는 내 자료함에 보이지 않아요."
          : "이 점수는 자료와 함께 저장돼서 내 자료함에 보여요.",
      }));
    }

    if (unsavedN > 0) {
      const warn = make("div", { className: "quiz-unsaved", attrs: { role: "alert" } });
      warn.appendChild(make("p", { text: `저장 안 된 답 ${unsavedN}개` }));
      const retry = make("button", { className: "btn btn-small js-quiz-input", text: "다시 저장", attrs: { type: "button" } });
      retry.addEventListener("click", retryAllUnsaved);
      warn.appendChild(retry);
      box.appendChild(warn);
    }

    if (wrong.length > 0) {
      box.appendChild(make("h3", { text: "틀린 문항" }));
      const ol = make("ol", { className: "wrong-list" });
      wrong.forEach(({ qi }) => {
        const item = m.quiz[qi];
        const li = make("li", { className: "wrong-item" });
        const q = make("p", { className: "wrong-q", text: `Q${qi + 1}. ${clip(App.cleanPids(item.q, m), 40)}` });
        if (flagOf(qi)) q.append(" ", flagBadge());
        li.appendChild(q);
        const rel = relatedButton(item);
        if (rel) {
          rel.classList.add("btn-small");
          li.appendChild(rel);
        }
        ol.appendChild(li);
      });
      box.appendChild(ol);
    }

    const actions = make("div", { className: "actions" });
    const reviewN = (detail.review_indices || []).length;
    if (reviewN > 0) {
      const again = make("button", {
        className: "btn btn-primary",
        text: s.mode === "review" ? `한 번 더 복습하기 (${reviewN})` : `틀린 문제만 다시 풀기 (${reviewN})`,
        attrs: { type: "button" },
      });
      again.addEventListener("click", () => {
        s.finished = true;
        App.state.quizSession = null;
        const target = `#/m/${detail.id}/review`;
        if (location.hash === target) enter({ id: detail.id, mode: "review" }); // 같은 주소면 hashchange 가 없음
        else location.hash = target;
      });
      actions.appendChild(again);
    }
    const back = make("a", { className: "btn", text: "자료로 돌아가기", attrs: { href: `#/m/${detail.id}` } });
    back.addEventListener("click", () => { s.finished = true; });
    actions.appendChild(back);
    box.appendChild(actions);

    const t = $("quiz-result-title");
    if (t) t.focus({ preventScroll: true });
    window.scrollTo(0, 0);
  }

  /** 결과 화면 [다시 저장]: 저장 못 한 답을 하나씩 다시 보낸다 */
  async function retryAllUnsaved() {
    const s = session();
    const list = Object.keys(s.unsaved).map(Number).sort((a, b) => a - b);
    for (const qi of list) {
      const a = s.answers[qi];
      if (!a) continue;
      await submit(qi, a.given, a.selfMarked);
      if (session() !== s || s.unsaved[qi]) break; // 또 실패하면 멈춤
    }
    if (session() === s) showResult();
  }

  // ---------------------------------------------------------------------
  // 화면 열기·닫기
  // ---------------------------------------------------------------------
  async function enter(r) {
    const myToken = ++token;
    route = { id: r.id, mode: r.mode === "review" ? "review" : "full" };
    busy = false;
    show(el.error, false);
    show(el.wrap, false);
    show(el.loading, true);

    const resp = await App.api("GET", `/api/materials/${encodeURIComponent(route.id)}`);
    if (myToken !== token) return;
    show(el.loading, false);
    if (!resp.ok || !resp.data) {
      el.errorText.textContent = resp.status === 404
        ? "자료를 찾을 수 없어요. 삭제됐을 수 있어요."
        : resp.status === 422
          ? "자료 주소가 올바르지 않아요."
          : App.errorText(resp, "퀴즈 불러오기");
      show(el.btnReload, resp.status !== 404 && resp.status !== 422);
      show(el.error, true);
      return;
    }
    detail = resp.data;
    if (!detail.material || !Array.isArray(detail.material.quiz)) {
      el.errorText.textContent = "이 자료에는 퀴즈가 없어요.";
      show(el.btnReload, false);
      show(el.error, true);
      return;
    }

    // 같은 자료·같은 모드의 끝나지 않은 세션이면 이어서 (S3 "관련 문단 보기" 갔다 돌아온 경우)
    let s = session();
    if (!s || s.mid !== detail.id || s.mode !== route.mode || s.finished) {
      s = newSession(detail, route.mode);
      App.state.quizSession = s;
    }
    renderHead();
    show(el.wrap, true);
    if (s.done) {
      showResult();
    } else {
      renderCurrent(false);
      const answeredHere = s.order[s.pos] != null && s.answers[s.order[s.pos]];
      const target = answeredHere ? $("quiz-feedback-title") : $("quiz-q-text");
      if (target) target.focus({ preventScroll: true });
    }
  }

  function leave() {
    token += 1; // 늦게 온 채점 응답은 화면에 그리지 않음 (서버에는 저장됨 → 다시 보내면 already_answered)
    busy = false;
  }

  el.btnReload.addEventListener("click", () => { if (route) enter(route); });
  el.back.addEventListener("click", () => {
    const s = session();
    if (s && s.done) s.finished = true; // 결과까지 본 뒤 돌아가면 끝. 풀던 중이면 S3에 "퀴즈로 돌아가기"
  });

  App.views.quiz = { enter, leave };
})();
