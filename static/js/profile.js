/*
 * S1 프로필 (#/profile)
 *
 * 흐름
 *  화면 열기   → enter() → GET /api/profile → renderForm() + renderWeaknesses()
 *  [저장]      → saveProfile() → PUT /api/profile {role, major, preferred_format, daily_minutes, age, gender}
 *               (6단계: 수준·목적은 S2에서 주제마다 고름. 빼고 보내면 서버가 기존 값을 유지, D6-8)
 *               (7단계: 나이·성별은 선택. 비워 두면 null 을 보내 지움, D7-3)
 *               → 처음 저장이면 #/new(S2)로, 수정이면 "저장했어요"
 *  [해결됨으로 표시] → resolveWeakness(id) → PATCH /api/weaknesses/{id} {"resolved": true}
 *               (4단계: 서버가 같은 개념의 질문·퀴즈 행을 모두 해결로 바꿈, D4-6)
 *               → GET /api/profile 다시 읽어 목록·"다음 자료에 반영돼요" 표시 갱신
 *
 * 저장은 영어 코드(student, beginner …), 화면 표시는 서버 labels(prompts.LABELS)의 한국어.
 */
(function () {
  "use strict";

  const App = window.App;
  const { $, make, show } = App;

  const el = {
    view: $("view-profile"),
    notice: $("profile-notice"),
    loadError: $("profile-load-error"),
    loadErrorText: $("profile-load-error-text"),
    btnReload: $("btn-profile-reload"),
    form: $("profile-form"),
    major: $("major"),
    daily: $("daily_minutes"),
    age: $("age"),
    btnSave: $("btn-save-profile"),
    saveMsg: $("profile-save-msg"),
    weaknessCard: $("weakness-card"),
    weaknessCount: $("weakness-count"),
    weaknessList: $("weakness-list"),
    weaknessEmpty: $("weakness-empty"),
    weaknessError: $("weakness-error"),
  };

  // 라디오 묶음: name → labels 그룹 이름 (서버 LABELS 키와 같음)
  const RADIO_GROUPS = ["role", "preferred_format", "gender"];
  const DEFAULTS = { preferred_format: "diagram", daily_minutes: 30 };
  const FIELDS = ["role", "major", "preferred_format", "daily_minutes", "age", "gender"];
  // 성별 기본 라벨 (서버 labels.gender 가 없을 때만). "선택 안 함"은 value "" → null 로 보냄 (D7-1)
  const GENDER_FALLBACK = { female: "여성", male: "남성", other: "기타" };

  // 다음 자료에 들어가는 약점 최대 수. 출처: app/prompts.py 의 MAX_WEAKNESSES (값을 바꾸면 여기도 같이)
  const MAX_WEAKNESSES = 5;

  let saving = false;

  /** 저장 줄 왼쪽 문구. 실패 문구만 빨간 글씨 */
  function setSaveMsg(text, isError) {
    el.saveMsg.textContent = text;
    el.saveMsg.classList.toggle("is-error", !!isError);
  }

  // ---------------------------------------------------------------------
  // 입력 오류 표시
  // ---------------------------------------------------------------------
  function fieldError(name) {
    return $(`${name}-error`);
  }

  function clearFieldErrors() {
    FIELDS.forEach((name) => {
      const node = fieldError(name);
      if (node) {
        node.textContent = "";
        show(node, false);
      }
    });
    el.major.removeAttribute("aria-invalid");
    el.daily.removeAttribute("aria-invalid");
    el.age.removeAttribute("aria-invalid");
  }

  function setFieldError(name, message) {
    const node = fieldError(name);
    if (!node) return false;
    node.textContent = message;
    show(node, true);
    if (name === "major") el.major.setAttribute("aria-invalid", "true");
    if (name === "daily_minutes") el.daily.setAttribute("aria-invalid", "true");
    if (name === "age") el.age.setAttribute("aria-invalid", "true");
    return true;
  }

  const MSG_FIELD = {
    role: "학생인지 직장인인지 골라 주세요.",
    major: "전공 또는 직무를 1~50자로 적어 주세요.",
    preferred_format: "선호 형식을 다시 골라 주세요.",
    daily_minutes: "하루 학습 시간은 1~600분 사이 숫자로 적어 주세요.",
    age: "나이는 10~100 사이 숫자로 적거나 비워 두세요.",
    gender: "성별을 다시 골라 주세요. 고르지 않아도 돼요.",
  };

  // ---------------------------------------------------------------------
  // 폼 그리기
  // ---------------------------------------------------------------------
  /** labels[group] 의 코드마다 라디오 칩을 만든다. checked 가 없으면 아무것도 고르지 않음. */
  function renderRadios(group, labels, checked) {
    const box = $(`${group}-options`);
    box.textContent = "";
    let table = (labels && labels[group]) || {};
    if (group === "gender") {
      // 맨 앞 "선택 안 함"(value "") — 고르지 않은 상태가 기본 (D7-1)
      const g = Object.keys(table).length > 0 ? table : GENDER_FALLBACK;
      table = Object.assign({ "": "선택 안 함" }, g);
    }
    Object.entries(table).forEach(([code, text]) => {
      const lab = make("label", { className: "chip" });
      const input = make("input", { attrs: { type: "radio", name: group, value: code } });
      if (code === checked) input.checked = true;
      lab.appendChild(input);
      lab.appendChild(document.createTextNode(" " + text));
      box.appendChild(lab);
    });
  }

  function renderForm(data) {
    const p = data.profile || {};
    const labels = data.labels || {};
    renderRadios("role", labels, p.role || "");
    renderRadios("preferred_format", labels, p.preferred_format || DEFAULTS.preferred_format);
    el.major.value = p.major || "";
    el.daily.value = p.daily_minutes != null ? String(p.daily_minutes) : String(DEFAULTS.daily_minutes);
    renderRadios("gender", labels, p.gender || "");
    el.age.value = p.age != null ? String(p.age) : "";
    el.btnSave.textContent = data.exists ? "저장" : "저장하고 자료 만들기";
    setSaveMsg(data.exists && data.updated_at ? `마지막 저장: ${App.dateTime(data.updated_at)}` : "");
    clearFieldErrors();
    show(el.form, true);
  }

  // ---------------------------------------------------------------------
  // S1-3 약점 목록
  // ---------------------------------------------------------------------
  /** 4단계: 같은 개념은 한 줄(D4-6) → "질문 2회 · 퀴즈 오답 1회". sources 가 없으면(옛 응답) 3단계 표시. */
  function sourceText(w) {
    if (w.sources && Object.keys(w.sources).length > 0) return App.weaknessSourceText(w);
    const name = App.label("weakness_source", w.source);
    if (w.source === "question") return `${name} ${w.count}회`;
    return w.count > 1 ? `${name} ${w.count}회` : name;
  }

  /** 제목 옆 "N / 5": N 은 약점 전체 수가 아니라 다음 자료에 반영되는(in_prompt) 수 */
  function renderCount(list) {
    const n = list.filter((w) => w.in_prompt).length;
    const meaning = `다음 자료에 반영되는 약점 ${n}개 (최대 ${MAX_WEAKNESSES}개)`;
    el.weaknessCount.textContent = "";
    el.weaknessCount.appendChild(make("span", { text: `${n} / ${MAX_WEAKNESSES}`, attrs: { "aria-hidden": "true" } }));
    el.weaknessCount.appendChild(make("span", { className: "sr-only", text: meaning }));
    el.weaknessCount.title = meaning;
    el.weaknessCount.classList.toggle("badge-weak", n > 0);
  }

  function renderWeaknesses(data) {
    const list = data.weaknesses || [];
    renderCount(list);
    el.weaknessList.textContent = "";
    show(el.weaknessError, false);
    list.forEach((w) => {
      const li = make("li", { className: "weakness", attrs: { "data-id": w.id } });
      const info = make("div", { className: "weakness-info" });
      info.appendChild(make("span", { className: "weakness-concept", text: w.concept }));
      info.appendChild(make("span", { className: "weakness-source", text: `(${sourceText(w)})` }));
      if (w.in_prompt) info.appendChild(make("span", { className: "badge badge-ok", text: "다음 자료에 반영돼요" }));
      li.appendChild(info);
      // S1-4 해결됨 표시
      const btn = make("button", { className: "btn btn-small", text: "해결됨으로 표시", attrs: { type: "button" } });
      btn.addEventListener("click", () => resolveWeakness(w, btn));
      li.appendChild(btn);
      el.weaknessList.appendChild(li);
    });
    show(el.weaknessEmpty, list.length === 0);
    show(el.weaknessCard, !!data.exists || list.length > 0);
  }

  async function resolveWeakness(w, btn) {
    btn.disabled = true;
    btn.textContent = "표시하는 중…";
    show(el.weaknessError, false);
    const resp = await App.api("PATCH", `/api/weaknesses/${encodeURIComponent(w.id)}`, { resolved: true });
    if (!resp.ok) {
      btn.disabled = false;
      btn.textContent = "해결됨으로 표시";
      el.weaknessError.textContent = App.errorText(resp, "약점 표시");
      show(el.weaknessError, true);
      return;
    }
    // 하나가 빠지면 "최근 5개"가 바뀌므로 목록을 다시 읽는다
    const again = await App.loadProfile();
    if (again.ok && again.data) {
      renderWeaknesses(again.data);
    } else {
      // 다시 읽기만 실패: 이 줄을 빼고 최근 순 앞 5개를 "반영"으로 다시 표시(서버 select_weaknesses 와 같은 규칙)
      const rest = ((App.state.profile && App.state.profile.weaknesses) || []).filter((x) => x.id !== w.id)
        .map((x, i) => ({ ...x, in_prompt: i < MAX_WEAKNESSES }));
      App.state.profile = { ...App.state.profile, weaknesses: rest };
      renderWeaknesses(App.state.profile);
    }
    App.toast(`'${w.concept}'을(를) 해결됨으로 표시했어요. 다음 자료부터 빠져요.`);
  }

  // ---------------------------------------------------------------------
  // S1-2 저장
  // ---------------------------------------------------------------------
  function readForm() {
    const values = {};
    RADIO_GROUPS.forEach((g) => {
      const c = el.form.querySelector(`input[name="${g}"]:checked`);
      values[g] = c ? c.value : "";
    });
    values.major = el.major.value.trim();
    values.daily_minutes = el.daily.value.trim();
    values.age = el.age.value.trim();
    return values;
  }

  function validateLocal(v) {
    clearFieldErrors();
    let first = null;
    const bad = (name) => {
      setFieldError(name, MSG_FIELD[name]);
      if (!first) first = name;
    };
    if (!v.role) bad("role");
    if (!v.major || v.major.length > 50) bad("major");
    const n = Number(v.daily_minutes);
    if (!/^\d+$/.test(v.daily_minutes) || n < 1 || n > 600) bad("daily_minutes");
    // 나이: 비우면 통과(선택). 적었으면 10~100 정수. type=number 에 글자를 넣으면 value 가 "" 이므로 validity 도 본다
    const ageBad = el.age.validity && el.age.validity.badInput;
    if (ageBad || (v.age !== "" && (!/^\d+$/.test(v.age) || Number(v.age) < 10 || Number(v.age) > 100))) bad("age");
    if (first) {
      const target = first === "major" ? el.major
        : first === "daily_minutes" ? el.daily
        : first === "age" ? el.age
        : el.form.querySelector(`input[name="${first}"]`);
      if (target) target.focus();
      return false;
    }
    return true;
  }

  async function saveProfile() {
    if (saving) return;
    const v = readForm();
    if (!validateLocal(v)) return;

    const wasNew = !(App.state.profile && App.state.profile.exists);
    const body = {
      role: v.role,
      major: v.major,
      preferred_format: v.preferred_format || DEFAULTS.preferred_format,
      daily_minutes: Number(v.daily_minutes),
      age: v.age === "" ? null : Number(v.age),  // 7단계: 두 키를 항상 보냄 (비우면 null = 지움, D7-3)
      gender: v.gender || null,
    };

    saving = true;
    el.btnSave.disabled = true;
    setSaveMsg("저장하고 있어요…");
    const resp = await App.api("PUT", "/api/profile", body);
    saving = false;
    el.btnSave.disabled = false;

    if (resp.ok && resp.data) {
      App.state.profile = resp.data;
      show(el.notice, false);
      if (wasNew) {
        App.toast("프로필을 저장했어요. 이제 배우고 싶은 주제를 적어 주세요.");
        location.hash = "#/new";
        return;
      }
      renderForm(resp.data);
      renderWeaknesses(resp.data);
      setSaveMsg("저장했어요. 다음 자료부터 바뀐 프로필에 맞춰 만들어요.");
      return;
    }

    if (resp.status === 422 && resp.data && Array.isArray(resp.data.detail)) {
      let placed = false;
      resp.data.detail.forEach((d) => {
        const field = Array.isArray(d.loc) ? d.loc[d.loc.length - 1] : null;
        if (MSG_FIELD[field]) placed = setFieldError(field, MSG_FIELD[field]) || placed;
      });
      setSaveMsg(placed ? "빨간 글씨로 표시한 칸을 고쳐 주세요." : "입력값을 다시 확인해 주세요.", true);
      return;
    }
    setSaveMsg(App.errorText(resp, "프로필 저장"), true);
  }

  // ---------------------------------------------------------------------
  // 화면 열기
  // ---------------------------------------------------------------------
  async function enter() {
    const flash = App.takeFlash();
    el.notice.textContent = flash;
    show(el.notice, !!flash);
    show(el.loadError, false);

    const resp = await App.loadProfile();
    if (!resp.ok || !resp.data) {
      el.loadErrorText.textContent = App.errorText(resp, "프로필 불러오기");
      show(el.loadError, true);
      show(el.form, false);
      show(el.weaknessCard, false);
      return;
    }
    if (!resp.data.exists && !flash) {
      el.notice.textContent = "처음 오셨네요. 나에게 맞는 교재를 만들려면 먼저 프로필을 적어 주세요.";
      show(el.notice, true);
    }
    renderForm(resp.data);
    renderWeaknesses(resp.data);
  }

  // ---------------------------------------------------------------------
  // 이벤트
  // ---------------------------------------------------------------------
  el.form.addEventListener("submit", (e) => {
    e.preventDefault();
    saveProfile();
  });
  el.form.addEventListener("input", (e) => {
    const node = fieldError(e.target.name);
    if (node && !node.hidden) {
      show(node, false);
      e.target.removeAttribute("aria-invalid");
    }
  });
  el.form.addEventListener("change", (e) => {
    const node = fieldError(e.target.name);
    if (node && !node.hidden) show(node, false);
  });
  el.btnReload.addEventListener("click", enter);

  App.views.profile = { enter };
})();
