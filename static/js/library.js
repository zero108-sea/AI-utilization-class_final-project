/*
 * S5 내 자료함 (#/library)
 *
 * 흐름
 *  화면 열기      → enter() → GET /api/materials → renderList() (최근 순, 서버 정렬 그대로) → refresh() (개수·필터)
 *  카드 누르기    → 제목 링크(.card-title)의 ::after 가 카드를 덮고 있어 어디를 눌러도 "#/m/{id}" → S3
 *                  (퀴즈 버튼, ⋯ 메뉴, 이름 바꾸기 입력은 자료를 열지 않음. ⋯ 메뉴가 열려 있으면 첫 클릭은 메뉴만 닫음)
 *  복습 필요만 보기 → change → refresh(): review_count > 0 인 카드만 보임 (서버 호출 없음, 화면을 나가면 꺼짐)
 *  북마크만 보기   → change → refresh(): bookmarked 인 카드만. 둘 다 켜면 AND (7단계 D7-17)
 *  ☆ 누르기       → toggleBookmark() → 바로 ★로 바꿔 보이고 PUT /api/materials/{id}/bookmark {"bookmarked"}
 *                  → 실패하면 ☆로 되돌리고 카드 메시지 줄에 오류 (7단계 D7-16, 카드 열기와 분리)
 *  ⋯ 이름 바꾸기 → startRename() 인라인 입력 → Enter → PATCH /api/materials/{id} {"title"} → 카드 제목 갱신
 *  ⋯ Markdown    → App.downloadMarkdown(id) → GET /api/materials/{id}/export?fmt=md
 *  ⋯ 삭제        → App.confirmModal() (화면 안 확인창) → DELETE /api/materials/{id} → 204 → 카드 제거
 *  [퀴즈 풀기]   → (quiz_attempt_count 0) #/m/{id}/quiz → S4 전체 풀기 (js/quiz.js)
 *  [복습하기 (n)] → (quiz_attempt_count ≥ 1) #/m/{id}/review → S4 복습: 최근 답이 틀린 문항만(D4-5).
 *                  review_count 0 이면 "틀린 문항이 없어요" + [퀴즈 다시 풀기]
 *
 * S5-1 중 검색·정렬은 없음(설계 D2-5). 필터는 "복습 필요만 보기"·"북마크만 보기" 둘 (정렬은 그대로, D7-18).
 */
(function () {
  "use strict";

  const App = window.App;
  const { $, make, show } = App;

  const el = {
    loading: $("library-loading"),
    error: $("library-error"),
    errorText: $("library-error-text"),
    btnReload: $("btn-library-reload"),
    list: $("material-list"),
    empty: $("library-empty"),
    count: $("library-count"),
    tools: $("library-tools"),
    reviewOnly: $("review-only"),
    bookmarkOnly: $("bookmark-only"),
    filterStatus: $("library-filter-status"),
    filterEmpty: $("library-filter-empty"),
  };

  let items = [];
  let openMenu = null; // 지금 열린 ⋯ 메뉴 { pop, btn }

  // ---------------------------------------------------------------------
  // S5-2 자료 카드
  // ---------------------------------------------------------------------
  function quizText(item) {
    const q = item.last_quiz;
    return q ? `퀴즈 ${q.score}/${q.total}` : "퀴즈 안 품";
  }

  /** 메타 한 줄: 항목 사이를 " · " 로 잇는다 (줄이 바뀌어도 · 가 줄 맨 앞에 오지 않게 앞쪽은 붙는 빈칸) */
  function metaLine(className, parts) {
    const p = make("p", { className });
    parts.forEach((part, i) => {
      if (i > 0) p.append("\u00a0· ");
      p.append(part);
    });
    return p;
  }

  function renderCard(item) {
    const li = make("li", { className: "material-card", attrs: { "data-id": item.id } });

    const main = make("div", { className: "card-main" });
    const titleRow = make("div", { className: "card-title-row" });
    // 카드 전체 클릭: 이 링크의 ::after 가 카드를 덮는다(style.css). 퀴즈 버튼과 ⋯ 만 그 위에 있다.
    titleRow.appendChild(make("a", { className: "card-title", text: item.title, attrs: { href: `#/m/${item.id}` } }));
    main.appendChild(titleRow);

    // 첫 줄 학습 정보
    const study = [
      make("span", { text: `주제: ${item.topic}` }),
      make("span", { text: quizText(item) }),
    ];
    if (item.question_count > 0 || item.edit_count > 0) {
      study.push(make("span", { text: `질문 ${item.question_count}` }), make("span", { text: `고침 ${item.edit_count}` }));
    }
    const studyLine = metaLine("card-meta", study);
    studyLine.prepend(make("span", { className: "badge badge-small", text: App.label("level", item.level) || item.level }), " ");
    main.appendChild(studyLine);

    // 둘째 줄 생성 정보 (대체 모델 사용 사실은 항상 표시)
    const origin = [
      make("time", { text: App.shortDate(item.created_at), attrs: { datetime: item.created_at } }),
      make("span", { text: `${App.providerName(item.llm_provider)} (${item.llm_model})` }),
    ];
    if (item.llm_fallback) origin.push(make("span", { className: "badge badge-small badge-fallback", text: "대체 모델" }));
    if (item.restructured_from) origin.push(make("span", { className: "badge badge-small", text: "재구성한 자료" }));
    main.appendChild(metaLine("card-meta card-origin", origin));

    const rowMsg = make("p", { className: "card-msg hint", attrs: { "aria-live": "polite" } });
    main.appendChild(rowMsg);
    li.appendChild(main);

    // S5-3 더보기 메뉴
    const moreWrap = make("div", { className: "more" });
    const moreBtn = make("button", {
      className: "btn btn-small more-btn",
      text: "⋯",
      attrs: { type: "button", "aria-haspopup": "menu", "aria-expanded": "false", "aria-label": `${item.title} 더보기` },
    });
    const pop = make("div", { className: "more-pop", attrs: { role: "menu" } });
    pop.hidden = true;

    const addItem = (text, onClick, disabledNote) => {
      const b = make("button", { className: "more-item", text, attrs: { type: "button", role: "menuitem" } });
      if (disabledNote) {
        b.disabled = true;
        b.appendChild(make("span", { className: "soon", text: disabledNote }));
      } else {
        b.addEventListener("click", () => {
          closeMenu();
          onClick();
        });
      }
      pop.appendChild(b);
      return b;
    };
    addItem("이름 바꾸기", () => startRename(li, item));
    addItem("Markdown 내보내기", async () => {
      rowMsg.textContent = "파일을 만들고 있어요…";
      const err = await App.downloadMarkdown(item.id);
      rowMsg.textContent = err || "내려받았어요.";
    });
    addItem("HTML 내보내기", null, "준비 중");
    const del = addItem("삭제", () => askDelete(li, item));
    del.classList.add("is-danger");

    moreBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      if (openMenu && openMenu.pop === pop) return closeMenu();
      closeMenu();
      pop.hidden = false;
      moreBtn.setAttribute("aria-expanded", "true");
      openMenu = { pop, btn: moreBtn };
      const first = pop.querySelector("button:not(:disabled)");
      if (first) first.focus();
    });
    pop.addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        e.preventDefault();
        closeMenu(true);
      }
    });

    moreWrap.appendChild(moreBtn);
    moreWrap.appendChild(pop);

    // 카드 오른쪽: ☆ + 퀴즈 버튼 + ⋯ (☆ 은 카드 덮개 링크 위층이라 눌러도 자료가 열리지 않음, D7-16)
    const actions = renderQuizActions(item);
    actions.prepend(makeBookmarkButton(item, rowMsg));
    actions.appendChild(moreWrap);
    li.appendChild(actions);
    return li;
  }

  // ---------------------------------------------------------------------
  // 북마크 ☆ (7단계 F2)
  // ---------------------------------------------------------------------
  function paintBookmark(btn, on, title) {
    btn.textContent = on ? "★" : "☆";
    btn.setAttribute("aria-pressed", String(!!on));
    btn.setAttribute("aria-label", `${title} 북마크`);
    btn.title = on ? "북마크 빼기" : "북마크하기";
    btn.classList.toggle("is-on", !!on);
  }

  function makeBookmarkButton(item, rowMsg) {
    const btn = make("button", { className: "btn btn-small bookmark-btn", attrs: { type: "button" } });
    paintBookmark(btn, item.bookmarked, item.title);
    btn.addEventListener("click", (e) => {
      e.preventDefault();
      e.stopPropagation();
      toggleBookmark(item, btn, rowMsg);
    });
    return btn;
  }

  /** 즉시 바꿔 보이고 PUT. 실패하면 되돌림. 대기 중에는 그 버튼만 비활성화. */
  async function toggleBookmark(item, btn, rowMsg) {
    if (btn.disabled) return;
    const before = !!item.bookmarked;
    const next = !before;
    item.bookmarked = next;
    paintBookmark(btn, next, item.title);
    btn.disabled = true;
    rowMsg.textContent = "";
    const resp = await App.api("PUT", `/api/materials/${encodeURIComponent(item.id)}/bookmark`, { bookmarked: next });
    btn.disabled = false;
    if (resp.ok && resp.data) {
      item.bookmarked = !!resp.data.bookmarked;
      paintBookmark(btn, item.bookmarked, item.title);
      refresh();
      return;
    }
    item.bookmarked = before;
    paintBookmark(btn, before, item.title);
    rowMsg.textContent = resp.status === 404 ? "자료를 찾을 수 없어요. 삭제됐을 수 있어요." : App.errorText(resp, "북마크");
  }

  /** 카드 오른쪽 퀴즈 버튼 (4단계 설계 8.5). ⋯ 는 renderCard() 가 뒤에 붙인다 */
  function renderQuizActions(item) {
    const row = make("div", { className: "card-actions" });
    const startFresh = () => { App.state.quizSession = null; }; // 새 시도로 시작
    if (!item.quiz_attempt_count) {
      const a = make("a", { className: "btn btn-small btn-soft quiz-btn", text: "퀴즈 풀기", attrs: { href: `#/m/${item.id}/quiz` } });
      a.addEventListener("click", startFresh);
      row.appendChild(a);
      return row;
    }
    const n = item.review_count || 0;
    if (n > 0) {
      const a = make("a", {
        className: "btn btn-small btn-primary quiz-btn",
        text: `복습하기 (${n})`,
        attrs: { href: `#/m/${item.id}/review`, title: "지난번에 틀린 문항만 다시 풀어요" },
      });
      a.addEventListener("click", startFresh);
      row.appendChild(a);
    } else {
      const hintId = `review-none-${item.id}`;
      row.appendChild(make("span", { className: "hint", text: "틀린 문항이 없어요", attrs: { id: hintId } }));
      const again = make("a", {
        className: "btn btn-small btn-soft quiz-btn",
        text: "퀴즈 다시 풀기",
        attrs: { href: `#/m/${item.id}/quiz`, "aria-describedby": hintId },
      });
      again.addEventListener("click", startFresh);
      row.appendChild(again);
    }
    return row;
  }

  function closeMenu(focusButton) {
    if (!openMenu) return;
    openMenu.pop.hidden = true;
    openMenu.btn.setAttribute("aria-expanded", "false");
    if (focusButton) openMenu.btn.focus();
    openMenu = null;
  }

  function renderList() {
    el.list.textContent = "";
    items.forEach((item) => el.list.appendChild(renderCard(item)));
    refresh();
  }

  /** 개수·필터·빈 화면을 items 에 맞춘다. 목록을 그린 뒤, 이름 바꾸기·삭제 뒤, 체크박스를 누를 때 부른다. */
  function refresh() {
    const review = el.reviewOnly.checked;
    const bm = el.bookmarkOnly.checked;
    const only = review || bm;
    // 두 필터가 켜지면 AND (복습 필요 + 북마크, D7-17)
    const shown = new Set(items.filter((x) => (!review || x.review_count > 0) && (!bm || x.bookmarked))
      .map((x) => String(x.id)));
    el.list.querySelectorAll(".material-card").forEach((li) => show(li, shown.has(li.dataset.id)));
    el.count.textContent = `${items.length}개`;
    show(el.count, items.length > 0);
    show(el.tools, items.length > 0);
    el.filterStatus.textContent = only ? `전체 ${items.length}개 중 ${shown.size}개를 보고 있어요.` : "";
    show(el.filterEmpty, items.length > 0 && shown.size === 0);
    show(el.empty, items.length === 0);
  }

  /** 개수·필터 줄을 숨기고 필터를 끈다 (화면을 나갈 때, 다시 불러올 때) */
  function resetTools() {
    el.reviewOnly.checked = false;
    el.bookmarkOnly.checked = false;
    [el.count, el.tools, el.filterEmpty].forEach((node) => show(node, false));
  }

  // ---------------------------------------------------------------------
  // 이름 바꾸기 (인라인 입력: Enter 저장, Esc 취소)
  // ---------------------------------------------------------------------
  function startRename(li, item) {
    const row = li.querySelector(".card-title-row");
    const msg = li.querySelector(".card-msg");
    row.textContent = "";
    const input = make("input", {
      className: "rename-input",
      attrs: { type: "text", maxlength: "100", "aria-label": "새 제목" },
    });
    input.value = item.title;
    const btnSave = make("button", { className: "btn btn-small btn-primary", text: "저장", attrs: { type: "button" } });
    const btnCancel = make("button", { className: "btn btn-small", text: "취소", attrs: { type: "button" } });
    row.appendChild(input);
    row.appendChild(btnSave);
    row.appendChild(btnCancel);
    msg.textContent = "Enter로 저장, Esc로 취소해요.";
    input.focus();
    input.select();

    let saving = false;
    const restore = () => {
      const fresh = renderCard(item);
      li.replaceWith(fresh);
      refresh();
      const link = fresh.querySelector(".card-title");
      if (link) link.focus();
    };
    const save = async () => {
      if (saving) return;
      const title = input.value.trim();
      if (!title || title.length > 100) {
        msg.textContent = "제목은 1~100자로 써 주세요.";
        input.setAttribute("aria-invalid", "true");
        input.focus();
        return;
      }
      if (title === item.title) return restore();
      saving = true;
      btnSave.disabled = true;
      btnCancel.disabled = true;
      input.disabled = true;
      msg.textContent = "저장하고 있어요…";
      const resp = await App.api("PATCH", `/api/materials/${encodeURIComponent(item.id)}`, { title });
      saving = false;
      btnSave.disabled = false;
      btnCancel.disabled = false;
      input.disabled = false;
      if (resp.ok && resp.data) {
        Object.assign(item, resp.data);
        restore();
        App.toast("이름을 바꿨어요.");
        return;
      }
      msg.textContent = resp.status === 422
        ? "제목은 1~100자로 써 주세요."
        : App.errorText(resp, "이름 바꾸기");
      input.focus();
    };
    btnSave.addEventListener("click", save);
    btnCancel.addEventListener("click", restore);
    input.addEventListener("keydown", (e) => {
      if (e.isComposing) return; // 한글 조합 중 Enter 는 무시
      if (e.key === "Enter") {
        e.preventDefault();
        save();
      } else if (e.key === "Escape") {
        e.preventDefault();
        if (!saving) restore();
      }
    });
    input.addEventListener("input", () => input.removeAttribute("aria-invalid"));
  }

  // ---------------------------------------------------------------------
  // 삭제 (화면 안 확인 모달)
  // ---------------------------------------------------------------------
  function askDelete(li, item) {
    App.confirmModal({
      title: "이 자료를 삭제할까요?",
      body: `'${item.title}'을(를) 지워요. 이 자료의 질문·고친 문단·퀴즈 기록·형광펜도 함께 지워지고 되돌릴 수 없어요. (내 약점 목록은 남아요)`,
      confirmText: "삭제",
      danger: true,
      onConfirm: async () => {
        const resp = await App.api("DELETE", `/api/materials/${encodeURIComponent(item.id)}`);
        if (resp.ok || resp.status === 404) {
          items = items.filter((x) => x.id !== item.id);
          li.remove();
          refresh();
          App.toast(resp.ok ? "자료를 삭제했어요." : "이미 지워진 자료예요.");
          return "";
        }
        return App.errorText(resp, "삭제");
      },
    });
  }

  // ---------------------------------------------------------------------
  // 화면 열기
  // ---------------------------------------------------------------------
  async function enter() {
    closeMenu();
    resetTools();
    show(el.error, false);
    show(el.empty, false);
    show(el.loading, true);
    const resp = await App.api("GET", "/api/materials");
    show(el.loading, false);
    if (!resp.ok || !resp.data) {
      el.list.textContent = "";
      el.errorText.textContent = App.errorText(resp, "목록 불러오기");
      show(el.error, true);
      return;
    }
    items = resp.data.items || [];
    renderList();
  }

  // ---------------------------------------------------------------------
  // 이벤트
  // ---------------------------------------------------------------------
  el.btnReload.addEventListener("click", enter);
  el.reviewOnly.addEventListener("change", refresh);
  el.bookmarkOnly.addEventListener("change", refresh);
  document.addEventListener("click", (e) => {
    if (!openMenu || openMenu.pop.contains(e.target)) return;
    closeMenu();
    // 메뉴를 닫으려고 카드를 누른 것이면 자료는 열지 않는다 (detail 0 = 키보드 Enter 는 그대로 연다)
    if (e.detail > 0 && e.target.closest(".card-title")) e.preventDefault();
  });

  App.views.library = { enter, leave: () => { closeMenu(); resetTools(); } };
})();
