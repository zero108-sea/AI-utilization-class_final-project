/*
 * 공통 도우미 (모든 화면이 window.App 으로 같이 씀)
 *
 *  - App.api(method, url, body)      fetch 공통. { ok, status, data, networkError, headers }
 *  - App.loadProfile()               GET /api/profile → App.state.profile 에 보관
 *  - App.requireProfile(message)     409 PROFILE_REQUIRED 받았을 때 S1(#/profile)로 보냄
 *  - App.describeReason(), App.classifyFailures(), App.describeLlmFailure()
 *                                    LLM 실패 사유 → 한국어 문장 (app/progress.py REASON_TEXT 와 같은 표현)
 *  - App.confirmModal()              화면 안 확인창 (브라우저 confirm 대신)
 *  - App.toast()                     화면 아래 짧은 알림
 *  - (5단계) App.loadDemo()          GET /api/demo → App.demo, 켜져 있으면 상단 "데모 모드" 배지
 *  - App.downloadMarkdown(id)        GET /api/materials/{id}/export?fmt=md → 파일 다운로드
 *  - (4단계) App.renderParaText()    문단 글 + 인용 [n] 링크 / App.textRange() 여러 글자 노드에 걸친 Range
 *            App.cleanPids()         해설 속 문단 id → "'2. Q·K·V 계산' 부분" / App.paraSection()
 *            App.weaknessSourceText() 묶인 약점 줄 "질문 2회 · 퀴즈 오답 1회"
 *
 * 규칙: alert/confirm/prompt 쓰지 않음. 서버에서 온 글자는 textContent 로만 넣음.
 */
(function () {
  "use strict";

  const App = (window.App = window.App || {});
  App.views = App.views || {};
  // quizSession: S4 메모리 세션(4단계 설계 8.4) — 같은 탭에서 S4 → S3 → S4 로 오가도 이어 푼다. 새로고침하면 사라짐.
  App.state = App.state || { profile: null, quizSession: null };

  // ---------------------------------------------------------------------
  // DOM 도우미
  // ---------------------------------------------------------------------
  const $ = (id) => document.getElementById(id);

  /** make("p", { className, text, attrs: {...} }) → 요소. text 는 textContent 로 들어감. */
  function make(tag, opts) {
    const node = document.createElement(tag);
    if (opts) {
      if (opts.className) node.className = opts.className;
      if (opts.text != null) node.textContent = opts.text;
      if (opts.attrs) {
        for (const [k, v] of Object.entries(opts.attrs)) {
          if (v === false || v == null) continue;
          node.setAttribute(k, v === true ? "" : String(v));
        }
      }
    }
    return node;
  }

  function show(node, on) {
    if (node) node.hidden = !on;
  }

  App.$ = $;
  App.make = make;
  App.show = show;

  // ---------------------------------------------------------------------
  // fetch 공통
  // ---------------------------------------------------------------------
  /**
   * 반환: { ok, status, data, headers } / 서버가 꺼져 있으면 { networkError: true }.
   * 204(본문 없음)·JSON 아닌 본문이면 data = null.
   */
  async function api(method, url, body) {
    const init = { method, headers: {} };
    if (body !== undefined) {
      init.headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(body);
    }
    let res;
    try {
      res = await fetch(url, init);
    } catch (e) {
      return { ok: false, status: 0, data: null, networkError: true };
    }
    let data = null;
    if (res.status !== 204) {
      try {
        const text = await res.text();
        data = text ? JSON.parse(text) : null;
      } catch (e) {
        data = null;
      }
    }
    return { ok: res.ok, status: res.status, data, headers: res.headers };
  }
  App.api = api;

  /** 서버 오류 형식 {"detail": {code, message, cause, llm, raw_output}} 이면 detail 객체. */
  function errorDetail(resp) {
    const d = resp && resp.data && resp.data.detail;
    return d && typeof d === "object" && !Array.isArray(d) ? d : null;
  }
  App.errorDetail = errorDetail;

  const MSG_SERVER_DOWN = "서버에 연결할 수 없어요. uvicorn이 켜져 있는지 확인해 주세요.";
  App.MSG_SERVER_DOWN = MSG_SERVER_DOWN;

  /** 빠른 요청(목록·저장 등)의 실패를 한 문장으로. */
  function errorText(resp, what) {
    if (resp.networkError) return MSG_SERVER_DOWN;
    const d = errorDetail(resp);
    if (d && d.message) return d.message;
    return `${what} 중 예상하지 못한 오류가 났어요 (HTTP ${resp.status}). 서버 콘솔 로그를 확인해 주세요.`;
  }
  App.errorText = errorText;

  // ---------------------------------------------------------------------
  // 프로필 (S1·S2 공통)
  // ---------------------------------------------------------------------
  /** GET /api/profile → App.state.profile = ProfileResponse. */
  async function loadProfile() {
    const resp = await api("GET", "/api/profile");
    if (resp.ok && resp.data) App.state.profile = resp.data;
    return resp;
  }
  App.loadProfile = loadProfile;

  /** labels(서버 prompts.LABELS)로 영어 코드 → 한국어. 모르면 코드 그대로. */
  function label(group, code) {
    const p = App.state.profile;
    const table = p && p.labels && p.labels[group];
    return (table && table[code]) || code || "";
  }
  App.label = label;

  /** 409 PROFILE_REQUIRED → S1로 보내고 S1 상단에 서버 문구를 보여 준다. */
  function requireProfile(message) {
    App.flash = message || "먼저 프로필을 저장해 주세요. 프로필에 맞춰 교재를 만들어요.";
    if (App.state.profile) App.state.profile.exists = false;
    location.hash = "#/profile";
  }
  App.requireProfile = requireProfile;

  /** 한 번만 읽히는 안내 문구 (다른 화면에서 넘어올 때). */
  App.takeFlash = function () {
    const m = App.flash || "";
    App.flash = "";
    return m;
  };

  // ---------------------------------------------------------------------
  // 날짜 표시
  // ---------------------------------------------------------------------
  /** "2026-12-02T10:20:41" → "12/2" */
  function shortDate(iso) {
    const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(iso || "");
    if (!m) return iso || "";
    return `${Number(m[2])}/${Number(m[3])}`;
  }
  /** "2026-12-02T10:20:41" → "2026-12-02 10:20" */
  function dateTime(iso) {
    const m = /^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2})/.exec(iso || "");
    return m ? `${m[1]} ${m[2]}` : iso || "";
  }
  App.shortDate = shortDate;
  App.dateTime = dateTime;

  // ---------------------------------------------------------------------
  // LLM 표시용 한국어 문구
  // ---------------------------------------------------------------------
  const PROVIDER_LABEL = { gemini: "Gemini", groq: "Groq" };

  const OUTCOME_LABEL = {
    ok: "성공",
    retryable_error: "일시 오류(다시 시도 대상)",
    fatal_error: "오류(다시 시도 안 함)",
    timeout: "시간 초과",
    invalid_output: "형식이 맞지 않는 답",
    skipped: "건너뜀(API 키 없음)",
  };

  function providerName(p) {
    return PROVIDER_LABEL[p] || p || "알 수 없음";
  }
  App.providerName = providerName;

  /** "gemini_timeout" → ["gemini", "timeout"] */
  function splitReason(reason) {
    const idx = (reason || "").indexOf("_");
    if (idx <= 0) return ["", ""];
    return [reason.slice(0, idx), reason.slice(idx + 1)];
  }

  /**
   * 사유 코드값("gemini_auth_error" 등)을 사람이 읽는 문장으로 바꾼다.
   * app/progress.py REASON_TEXT 와 같은 표현이어야 한다.
   */
  function describeReason(reason, retries) {
    if (!reason) return "";
    const [provider, kind] = splitReason(reason);
    const who = providerName(provider);
    switch (kind) {
      case "unavailable_after_retries":
        return `${who}가 혼잡해 ${retries}회 다시 시도했지만 실패했어요`;
      case "unavailable":
        return `${who}가 혼잡하거나 연결되지 않았어요`;
      case "rate_limited":
        return `${who} 사용 한도를 넘었어요(429)`;
      case "auth_error":
        return `${who} API 키가 맞지 않아요`;
      case "bad_request":
        return `${who}가 요청 형식을 거절했어요(400)`;
      case "model_not_found":
        return `${who} 모델 이름을 찾을 수 없어요(404). .env의 모델명을 확인해 주세요`;
      case "timeout":
        return `${who}가 제시간에 답하지 않았어요`;
      case "invalid_output":
        return `${who}의 답이 정해진 JSON 형식에 맞지 않았어요`;
      case "no_key":
        return `${who} API 키가 설정되어 있지 않아요`;
      default: {
        const m = (kind || "").match(/^error_(\d+)$/);
        if (m) return `${who}에서 오류가 났어요(HTTP ${m[1]})`;
        return `${who}: ${kind}`;
      }
    }
  }
  App.describeReason = describeReason;

  // ---------------------------------------------------------------------
  // 실패 원인 분류 (app/llm.py _reason()·failure_cause() 값에 맞춤)
  //   kind: no_key | auth | model | rate_limit | busy | network | timeout
  //         | invalid | bad_request | other
  //   group: config(사용자가 .env로 고칠 수 있음) | busy(잠시 뒤 다시) | invalid | other
  // ---------------------------------------------------------------------
  const ENV_KEY = { gemini: "GEMINI_API_KEY", groq: "GROQ_API_KEY" };
  const ENV_MODEL = { gemini: "GEMINI_MODEL", groq: "GROQ_MODEL" };

  const KIND_GROUP = {
    no_key: "config",
    auth: "config",
    model: "config",
    rate_limit: "busy",
    busy: "busy",
    network: "busy",
    timeout: "busy",
    invalid: "invalid",
    bad_request: "other",
    other: "other",
  };

  // 400인데 실제로는 키 문제인 경우 (llm.py _reason()의 판별 문자열 + Gemini 안내 문구)
  const KEY_ERROR_PATTERN = /API_KEY_INVALID|PERMISSION_DENIED|invalid_api_key|API key not valid/i;

  /** 사유 뒷부분("model_not_found" 등) → kind. 모르는 값이면 null. */
  function kindFromReason(reasonKind, attempt) {
    switch (reasonKind) {
      case "no_key": return "no_key";
      case "auth_error": return "auth";
      case "model_not_found": return "model";
      case "rate_limited": return "rate_limit";
      case "timeout": return "timeout";
      case "invalid_output": return "invalid";
      case "bad_request": return "bad_request";
      case "unavailable":
      case "unavailable_after_retries":
        // 응답 코드 없이 실패했으면 연결 실패, 5xx 면 혼잡
        return attempt && attempt.status_code == null ? "network" : "busy";
      default:
        return /^error_\d+$/.test(reasonKind || "") ? "other" : null;
    }
  }

  /** attempts[] 한 줄(outcome·status_code·message) → kind. 사유 코드가 없을 때만 쓴다. */
  function kindFromAttempt(a) {
    const code = a.status_code;
    switch (a.outcome) {
      case "skipped": return "no_key";
      case "timeout": return "timeout";
      case "invalid_output": return "invalid";
      case "retryable_error": return code == null ? "network" : "busy";
      case "fatal_error":
        if (code === 401 || code === 403) return "auth";
        if (code === 400) return KEY_ERROR_PATTERN.test(a.message || "") ? "auth" : "bad_request";
        if (code === 404) return "model";
        if (code === 429) return "rate_limit";
        if (code != null && code >= 500) return "busy";
        return "other";
      default:
        return "other";
    }
  }

  /**
   * llm 메타를 제공자별 실패 원인 목록으로 정리한다.
   * 1차 모델은 fallback_reason, 대체 모델은 secondary_failure_reason 을 우선 쓰고,
   * 사유가 없을 때만 attempts 로 짐작한다.
   * 반환: [{ provider, model, role("first"|"fallback"), kind, group, attempt, tries }]
   */
  function classifyFailures(llmMeta) {
    const attempts = (llmMeta && llmMeta.attempts) || [];
    if (attempts.length === 0) return [];
    const order = [];
    const byProvider = {};
    attempts.forEach((a) => {
      if (!byProvider[a.provider]) {
        byProvider[a.provider] = [];
        order.push(a.provider);
      }
      byProvider[a.provider].push(a);
    });

    // 제공자 → 서버가 정한 사유 뒷부분
    const reasonKindOf = {};
    [llmMeta.fallback_reason, llmMeta.secondary_failure_reason].forEach((r) => {
      const [p, k] = splitReason(r);
      if (p && !reasonKindOf[p]) reasonKindOf[p] = k;
    });

    return order.map((provider, i) => {
      const list = byProvider[provider];
      const last = list[list.length - 1];
      let kind = null;
      if (reasonKindOf[provider]) kind = kindFromReason(reasonKindOf[provider], last);
      if (!kind) kind = kindFromAttempt(last);
      return {
        provider,
        model: last.model || "",
        role: i === 0 ? "first" : "fallback",
        kind,
        group: KIND_GROUP[kind] || "other",
        attempt: last,
        tries: list.length,
      };
    });
  }
  App.classifyFailures = classifyFailures;

  /** 분류 결과 한 개 → 화면에 보일 한 줄 문장. */
  function failureSentence(f) {
    const who = providerName(f.provider);
    const model = f.model ? `'${f.model}'` : "설정된 모델";
    const http = f.attempt.status_code == null ? "" : `(HTTP ${f.attempt.status_code})`;
    switch (f.kind) {
      case "no_key":
        return `API 키가 없어 건너뛰었어요. .env의 ${ENV_KEY[f.provider]}에 키를 넣어 주세요.`;
      case "auth":
        return `API 키가 맞지 않거나 권한이 없어요${http}. .env의 ${ENV_KEY[f.provider]} 값을 확인해 주세요.`;
      case "model":
        return `모델 ${model}을(를) 찾을 수 없어요${http}. 단종됐거나 이름이 틀렸을 수 있어요. .env의 ${ENV_MODEL[f.provider]} 값을 ${who}에서 지금 쓸 수 있는 모델명으로 바꿔 주세요.`;
      case "rate_limit":
        return `무료 사용 한도를 넘었어요${http}. 한도가 풀릴 때까지 잠시 기다려야 해요.`;
      case "busy":
        return f.tries > 1
          ? `서버가 혼잡해요${http}. ${f.tries}번 시도(재시도 ${f.tries - 1}회)했지만 모두 실패했어요.`
          : `서버가 혼잡하거나 일시적인 오류가 났어요${http}.`;
      case "network":
        return f.tries > 1
          ? `서버에 연결하지 못했어요. ${f.tries}번 시도했지만 모두 실패했어요. 인터넷 연결을 확인해 주세요.`
          : "서버에 연결하지 못했어요. 인터넷 연결을 확인해 주세요.";
      case "timeout":
        return "정해진 시간 안에 답하지 않았어요(시간 초과).";
      case "invalid":
        return "답은 왔지만 정해진 JSON 형식에 맞지 않았어요.";
      case "bad_request":
        return `요청을 거절했어요${http}.` + (f.attempt.message ? ` 서버 메시지: ${f.attempt.message}` : "");
      default:
        return `오류가 났어요${http}.` + (f.attempt.message ? ` 서버 메시지: ${f.attempt.message}` : "");
    }
  }
  App.failureSentence = failureSentence;

  /** 줄 앞 머리말: "1차 Gemini(gemini-x)" / "대체 Groq(openai/...)" */
  function failureTag(f) {
    const role = f.role === "first" ? "1차" : "대체";
    return `${role} ${providerName(f.provider)}${f.model ? `(${f.model})` : ""}`;
  }
  App.failureTag = failureTag;

  /** .env에서 확인할 항목 목록: "GEMINI_MODEL(Gemini 모델명), GROQ_API_KEY(Groq 키)" */
  function envChecklist(configFailures) {
    const items = [];
    configFailures.forEach((f) => {
      const who = providerName(f.provider);
      const item = f.kind === "model"
        ? `${ENV_MODEL[f.provider]}(${who} 모델명)`
        : `${ENV_KEY[f.provider]}(${who} 키)`;
      if (!items.includes(item)) items.push(item);
    });
    return items.join(", ");
  }

  /**
   * 503/502 오류의 제목·본문·다시 시도 강조 여부.
   * cause(서버 llm.failure_cause 결과)가 있으면 그 분류를 따르고, 제목은 서버 문구(serverMessage)를 쓴다.
   * → 서버 MSG_BY_CAUSE 와 화면 제목이 항상 같은 문장.
   * 반환: { title, body, retryStrong, retryNote }
   */
  function describeLlmFailure(code, failures, cause, serverMessage) {
    const config = failures.filter((f) => f.group === "config");
    const busy = failures.filter((f) => f.group === "busy");

    if (code === "INVALID_OUTPUT") {
      return {
        title: "AI 응답 형식이 맞지 않았어요.",
        body: "AI가 답은 보냈지만 교재 JSON 형식(필수 항목, 문단 id 등)에 맞지 않아 쓸 수 없었어요. " +
          "같은 요청이라도 다시 시도하면 대개 맞는 형식으로 와요. 아래에서 AI가 보낸 원문 앞부분을 볼 수 있어요.",
        retryStrong: true,
        retryNote: "",
      };
    }

    // cause 가 없으면(옛 응답) 시도 기록으로 원인을 짐작한다.
    let c = cause;
    if (!c) {
      if (config.length > 0) c = "config";
      else if (busy.length > 0 && busy.length === failures.length) {
        const kinds = new Set(busy.map((f) => f.kind));
        if (kinds.size === 1 && kinds.has("rate_limit")) c = "rate_limit";
        else if (kinds.size === 1 && kinds.has("network")) c = "network";
        else if (kinds.size === 1 && kinds.has("timeout")) c = "timeout";
        else c = "busy";
      } else c = "unknown";
    }

    let info;
    switch (c) {
      case "config": {
        const allConfig = config.length > 0 && config.length === failures.length;
        let body = config.length > 0
          ? `프로젝트 폴더의 .env 파일에서 이 항목을 확인해 주세요: ${envChecklist(config)}. `
          : "프로젝트 폴더의 .env 파일에서 API 키와 모델명을 확인해 주세요. ";
        body += "고친 뒤에는 서버(uvicorn)를 껐다가 다시 켜야 적용돼요.";
        if (!allConfig && busy.length > 0) {
          const busyNames = busy.map((f) => providerName(f.provider)).join("·");
          body += ` ${busyNames}는 지금 일시적으로 쓸 수 없는 상태라, 설정을 고쳐 두면 다른 모델로 바로 만들 수 있어요.`;
        }
        info = {
          title: "AI 설정을 확인해 주세요.",
          body,
          retryStrong: false,
          retryNote: allConfig || busy.length === 0
            ? "설정을 고치고 서버를 다시 켜기 전에는 '다시 시도'를 눌러도 같은 오류가 나요."
            : "설정을 고치기 전이라도 혼잡이 풀리면 '다시 시도'로 만들어질 수 있어요.",
        };
        break;
      }
      case "rate_limit":
        info = {
          title: "AI 무료 사용 한도를 넘었어요. 잠시 뒤 다시 시도해 주세요.",
          body: "무료 요금제는 분·일 단위 사용량이 정해져 있어요. 보통 몇 분에서 하루 안에 풀려요.",
          retryStrong: true,
          retryNote: "",
        };
        break;
      case "network":
        info = {
          title: "AI 서버에 연결하지 못했어요. 인터넷 연결을 확인한 뒤 다시 시도해 주세요.",
          body: "이 컴퓨터에서 Gemini·Groq 서버로 요청이 나가지 못했어요. 와이파이나 VPN 상태를 확인해 주세요.",
          retryStrong: true,
          retryNote: "",
        };
        break;
      case "timeout":
        info = {
          title: "AI가 제시간에 답하지 않았어요. 잠시 뒤 다시 시도해 주세요.",
          body: "AI 서버가 바쁘면 답이 늦어질 수 있어요. 분량을 '짧게'로 줄이면 더 빨리 끝나요.",
          retryStrong: true,
          retryNote: "",
        };
        break;
      case "busy":
        info = {
          title: "지금 AI 서버가 혼잡해요. 잠시 뒤 다시 시도해 주세요.",
          body: busy.some((f) => f.kind === "rate_limit")
            ? "설정 문제는 아니에요. 혼잡하거나 무료 사용 한도에 걸렸어요. 보통 몇 분 안에 풀려요."
            : "설정 문제는 아니에요. 보통 몇 분 안에 풀려요.",
          retryStrong: true,
          retryNote: "",
        };
        break;
      default:
        info = {
          title: "AI가 자료를 만들지 못했어요.",
          body: "아래 모델별 이유를 확인해 주세요. 잠시 뒤 다시 시도해도 같으면 서버 콘솔 로그를 확인해 주세요.",
          retryStrong: true,
          retryNote: "",
        };
    }
    if (serverMessage) info.title = serverMessage;
    return info;
  }
  App.describeLlmFailure = describeLlmFailure;

  // ---------------------------------------------------------------------
  // 시도 기록 표 (LLMMeta.attempts)
  // ---------------------------------------------------------------------
  function renderAttempts(container, attempts) {
    container.textContent = "";
    if (!attempts || attempts.length === 0) {
      container.appendChild(make("p", { className: "hint", text: "기록된 시도가 없어요." }));
      return;
    }
    const wrap = make("div", { className: "table-wrap" });
    const table = make("table", { className: "attempts" });
    const thead = make("thead");
    const headRow = make("tr");
    const cols = ["#", "제공자", "모델", "HTTP", "결과", "앞서 기다린 시간", "메모"];
    cols.forEach((c) => headRow.appendChild(make("th", { text: c })));
    thead.appendChild(headRow);
    table.appendChild(thead);

    const tbody = make("tbody");
    attempts.forEach((a, i) => {
      const tr = make("tr");
      const cells = [
        String(i + 1),
        providerName(a.provider),
        a.model || "-",
        a.status_code == null ? "-" : String(a.status_code),
        OUTCOME_LABEL[a.outcome] || a.outcome,
        a.wait_before_sec ? `${a.wait_before_sec}초` : "-",
        a.message || "-",
      ];
      cells.forEach((v, j) => tr.appendChild(make("td", { text: v, attrs: { "data-label": cols[j] } })));
      tbody.appendChild(tr);
    });
    table.appendChild(tbody);
    wrap.appendChild(table);
    container.appendChild(wrap);
  }
  App.renderAttempts = renderAttempts;

  // ---------------------------------------------------------------------
  // 화면 안 확인 모달 (브라우저 confirm 대신)
  // ---------------------------------------------------------------------
  const modal = {
    root: $("modal"),
    title: $("modal-title"),
    body: $("modal-body"),
    list: $("modal-list"),
    note: $("modal-note"),
    error: $("modal-error"),
    cancel: $("modal-cancel"),
    confirm: $("modal-confirm"),
    onConfirm: null,
    running: false,
    lastFocus: null,
  };

  /**
   * App.confirmModal({ title, body, confirmText, danger, onConfirm })
   * onConfirm 은 async 함수. 문자열을 돌려주면 그 문구를 모달 안 오류로 보여 주고 닫지 않는다.
   */
  function confirmModal(opts) {
    modal.title.textContent = opts.title || "";
    modal.body.textContent = opts.body || "";
    // 5단계: 안내용 모달(데모 배지) — items 목록, note 작은 글, hideCancel 이면 [확인]만
    modal.list.textContent = "";
    (opts.items || []).forEach((t) => modal.list.appendChild(make("li", { text: t })));
    show(modal.list, !!(opts.items && opts.items.length));
    modal.note.textContent = opts.note || "";
    show(modal.note, !!opts.note);
    show(modal.cancel, !opts.hideCancel);
    modal.error.textContent = "";
    show(modal.error, false);
    modal.confirm.textContent = opts.confirmText || "확인";
    modal.confirm.classList.toggle("btn-danger", !!opts.danger);
    modal.confirm.classList.toggle("btn-primary", !opts.danger);
    modal.confirm.disabled = false;
    modal.cancel.disabled = false;
    modal.onConfirm = opts.onConfirm || null;
    modal.running = false;
    modal.lastFocus = document.activeElement;
    show(modal.root, true);
    // 지우기 같은 위험한 동작이면 [취소]에 먼저 초점
    (opts.danger ? modal.cancel : modal.confirm).focus();
  }

  function closeModal() {
    if (modal.running) return;
    show(modal.root, false);
    modal.onConfirm = null;
    if (modal.lastFocus && document.contains(modal.lastFocus)) modal.lastFocus.focus();
  }

  modal.cancel.addEventListener("click", closeModal);
  modal.root.addEventListener("click", (e) => {
    if (e.target === modal.root) closeModal();
  });
  modal.root.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      e.preventDefault();
      closeModal();
    } else if (e.key === "Tab") {
      // 초점이 모달 밖으로 나가지 않게 두 버튼 사이를 돈다
      const items = [modal.cancel, modal.confirm].filter((b) => !b.disabled && !b.hidden);
      if (items.length === 0) return e.preventDefault();
      const i = items.indexOf(document.activeElement);
      e.preventDefault();
      const next = e.shiftKey ? (i <= 0 ? items.length - 1 : i - 1) : (i + 1) % items.length;
      items[next].focus();
    }
  });
  modal.confirm.addEventListener("click", async () => {
    if (modal.running) return;
    const fn = modal.onConfirm;
    if (!fn) return closeModal();
    modal.running = true;
    modal.confirm.disabled = true;
    modal.cancel.disabled = true;
    const original = modal.confirm.textContent;
    modal.confirm.textContent = "처리하는 중…";
    let result;
    try {
      result = await fn();
    } catch (e) {
      result = "처리하지 못했어요. 다시 시도해 주세요.";
    }
    modal.running = false;
    modal.confirm.disabled = false;
    modal.cancel.disabled = false;
    modal.confirm.textContent = original;
    if (typeof result === "string" && result) {
      modal.error.textContent = result;
      show(modal.error, true);
      return;
    }
    closeModal();
  });
  App.confirmModal = confirmModal;

  // ---------------------------------------------------------------------
  // 짧은 알림
  // ---------------------------------------------------------------------
  const toastEl = { root: $("toast"), text: $("toast-text"), action: $("toast-action") };
  let toastTimer = null;
  let toastHandler = null;

  /** App.toast("저장했어요", { actionText: "열기", onAction() {} }) */
  function toast(text, opts) {
    toastEl.text.textContent = text;
    toastHandler = opts && opts.onAction ? opts.onAction : null;
    toastEl.action.textContent = (opts && opts.actionText) || "";
    show(toastEl.action, !!toastHandler);
    show(toastEl.root, true);
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(() => show(toastEl.root, false), toastHandler ? 12000 : 5000);
  }
  toastEl.action.addEventListener("click", () => {
    show(toastEl.root, false);
    if (toastHandler) toastHandler();
  });
  App.toast = toast;

  // ---------------------------------------------------------------------
  // 5단계: 데모 모드 (GET /api/demo)
  // ---------------------------------------------------------------------
  App.demo = null; // DemoInfo. 데모 모드가 꺼졌거나 못 읽었으면 null

  const LENGTH_TEXT = { short: "짧게", normal: "보통" };
  const LEVEL_TEXT = { beginner: "입문", intermediate: "중급", advanced: "심화" };

  /**
   * 캐시 목록을 주제 단위로 묶는다. 서버는 주제·범위·분량·논문 4개로 자료를 찾고,
   * 수준은 프로필을 보고 고르므로 수준만 다른 캐시는 칩 하나로 보여 준다.
   */
  function demoTopics() {
    const map = new Map();
    ((App.demo && App.demo.entries) || []).forEach((e) => {
      const key = JSON.stringify([e.topic, e.scope || "", e.length, !!e.include_papers]);
      if (!map.has(key)) {
        map.set(key, {
          topic: e.topic, scope: e.scope || "", length: e.length,
          include_papers: !!e.include_papers, levels: [],
        });
      }
      const lv = LEVEL_TEXT[e.level] || e.level;
      const levels = map.get(key).levels;
      if (!levels.includes(lv)) levels.push(lv);
    });
    const order = Object.values(LEVEL_TEXT);
    map.forEach((t) => t.levels.sort((a, b) => order.indexOf(a) - order.indexOf(b)));
    return Array.from(map.values());
  }
  App.demoTopics = demoTopics;

  /** "입문 · 보통 · 논문 빼기" */
  App.demoTopicMeta = (t) =>
    [t.levels.join("/"), LENGTH_TEXT[t.length] || t.length, t.include_papers ? "논문 포함" : "논문 빼기"].join(" · ");

  function openDemoModal() {
    const info = App.demo;
    if (!info) return;
    let note = "드래그 질문과 '더 쉽게'는 데모 모드에서도 실제 AI를 불러요.";
    if ((info.invalid_files || []).length) note += ` 읽지 못한 캐시 파일: ${info.invalid_files.join(", ")}`;
    confirmModal({
      title: "데모 모드",
      body: info.message,
      items: demoTopics().map((t) => `${t.topic}${t.scope ? ` (${t.scope})` : ""} — ${App.demoTopicMeta(t)}`),
      note,
      hideCancel: true,
    });
  }

  /** 앱 시작 때 한 번. 꺼져 있거나 실패하면 아무것도 바꾸지 않는다. */
  App.loadDemo = async function () {
    const resp = await api("GET", "/api/demo");
    if (!resp.ok || !resp.data || resp.data.enabled !== true) return;
    App.demo = resp.data;
    show($("demo-badge"), true);
    if (App.views.new && App.views.new.renderDemo) App.views.new.renderDemo();
  };
  $("demo-badge").addEventListener("click", openDemoModal);

  // ---------------------------------------------------------------------
  // Markdown 내보내기 (S3 상단, S5 더보기 메뉴)
  // ---------------------------------------------------------------------
  /** Content-Disposition 의 filename*=UTF-8''... 를 읽는다. 없으면 fallback. */
  function filenameFrom(headers, fallback) {
    const cd = (headers && headers.get("Content-Disposition")) || "";
    const star = /filename\*=UTF-8''([^;]+)/i.exec(cd);
    if (star) {
      try {
        return decodeURIComponent(star[1].trim());
      } catch (e) { /* 아래로 */ }
    }
    const plain = /filename="?([^";]+)"?/i.exec(cd);
    return plain ? plain[1] : fallback;
  }

  /**
   * GET /api/materials/{id}/export?fmt=md 를 받아 파일로 저장한다.
   * 실패하면 오류 문장을, 성공하면 "" 을 돌려준다(화면에 alert 없이 표시하려고).
   */
  async function downloadMarkdown(id) {
    let res;
    try {
      res = await fetch(`/api/materials/${encodeURIComponent(id)}/export?fmt=md`);
    } catch (e) {
      return MSG_SERVER_DOWN;
    }
    if (!res.ok) {
      let data = null;
      try { data = await res.json(); } catch (e) { data = null; }
      return errorText({ status: res.status, data }, "내보내기");
    }
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    const a = make("a", { attrs: { href: url, download: filenameFrom(res.headers, `material-${id}.md`) } });
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    return "";
  }
  App.downloadMarkdown = downloadMarkdown;

  // ---------------------------------------------------------------------
  // 도식 위치 규칙 (app/export.py diagram_anchor 와 같은 규칙)
  // ---------------------------------------------------------------------
  /** 도식을 붙일 문단 id: diagram_after 가 이 섹션 문단이면 그것, 아니면 섹션 마지막 문단. */
  function diagramAnchor(section) {
    const paras = section.paragraphs || [];
    if (paras.length === 0) return "";
    const after = section.diagram_after || "";
    if (after && paras.some((p) => p.id === after)) return after;
    return paras[paras.length - 1].id;
  }
  App.diagramAnchor = diagramAnchor;

  /** "1. 왜 어텐션인가". heading 이 이미 "숫자."로 시작하면 번호를 붙이지 않는다(export.section_label 과 같음). */
  function sectionLabel(index, section) {
    const h = section.heading || "";
    return /^\s*\d+\./.test(h) ? h : `${index}. ${h}`;
  }
  App.sectionLabel = sectionLabel;

  // ---------------------------------------------------------------------
  // 4단계: 문단 id ↔ 섹션, 해설 속 문단 id 바꾸기, 인용 링크가 섞인 문단 글
  // ---------------------------------------------------------------------
  /** 문단 id → { index(1부터), section, label("2. Q·K·V 계산") } / 없으면 null. */
  function paraSection(material, pid) {
    const secs = (material && material.sections) || [];
    for (let i = 0; i < secs.length; i += 1) {
      if ((secs[i].paragraphs || []).some((p) => p.id === pid)) {
        return { index: i + 1, section: secs[i], label: sectionLabel(i + 1, secs[i]) };
      }
    }
    return null;
  }
  App.paraSection = paraSection;

  /**
   * 해설 등에 섞인 문단 id(s1p2)를 섹션 이름으로 바꾼다 (app/export.py clean_pids 와 같은 규칙, D4-15).
   *   자료에 있는 문단 → "'2. Q·K·V 계산' 부분", 없는 id → "이 자료의 관련 부분".
   * 규칙식은 schemas._PID_RE 와 같다: 앞이 영문·숫자가 아니고 뒤가 숫자가 아닌 s\d+p\d+ ("s1p2처럼"도 잡힘).
   * (앞쪽 조건은 lookbehind 대신 묶음 1로 받아 그대로 돌려놓는다 — 오래된 Safari 대비)
   */
  function cleanPids(text, material) {
    return String(text || "").replace(/(^|[^A-Za-z0-9])(s\d+p\d+)(?![0-9])/g, (all, before, pid) => {
      const loc = paraSection(material, pid);
      return before + (loc ? `'${loc.label}' 부분` : "이 자료의 관련 부분");
    });
  }
  App.cleanPids = cleanPids;

  /** references[] → Map(n → {n, title, url}) */
  function refsMap(material) {
    const map = new Map();
    ((material && material.references) || []).forEach((r) => map.set(Number(r.n), r));
    return map;
  }
  App.refsMap = refsMap;

  function isHttpUrl(url) {
    return /^https?:\/\//i.test(String(url || ""));
  }
  App.isHttpUrl = isHttpUrl;

  /**
   * node 안을 글자 + 인용 링크로 채운다 (4단계 설계 8.3 ①).
   *   "…처리해요 [1]." → 글자 노드 "…처리해요 " + <a class="cite">[1]</a> + 글자 노드 "."
   * refs 에 그 번호가 있고 url 이 http(s) 일 때만 링크(새 탭, rel="noopener noreferrer"), 아니면 "[n]" 글자 그대로.
   * 링크 글자가 "[n]" 이라 node.textContent 는 원문 text 와 항상 같다 → 드래그 선택·overlapText·원문 비교가 그대로 동작.
   * 서버 글자는 모두 텍스트 노드/textContent 로만 넣는다(innerHTML 안 씀).
   */
  function renderParaText(node, text, refs) {
    const s = String(text == null ? "" : text);
    node.textContent = "";
    const re = /\[(\d+)\]/g;
    let last = 0;
    let m;
    while ((m = re.exec(s)) !== null) {
      if (m.index > last) node.appendChild(document.createTextNode(s.slice(last, m.index)));
      const n = Number(m[1]);
      const ref = refs ? refs.get(n) : null;
      if (ref && isHttpUrl(ref.url)) {
        const title = ref.title || `참고문헌 ${n}`;
        node.appendChild(make("a", {
          className: "cite",
          text: m[0],
          attrs: {
            href: ref.url,
            target: "_blank",
            rel: "noopener noreferrer",
            draggable: "false", // 링크 위에서 시작한 드래그도 글자 선택이 되게
            title: `${title} — 새 탭에서 열려요`,
            "aria-label": `참고문헌 ${n}: ${title} (새 탭)`,
            "data-ref": n,
          },
        }));
      } else {
        node.appendChild(document.createTextNode(m[0]));
      }
      last = re.lastIndex;
    }
    if (last < s.length) node.appendChild(document.createTextNode(s.slice(last)));
  }
  App.renderParaText = renderParaText;

  /**
   * 요소 안 글자 위치(textContent 기준 start~end) → Range.
   * 문단 안에 인용 링크가 섞여 글자 노드가 여러 개여도 TreeWalker 로 따라가며 위치를 찾는다.
   */
  function textRange(root, start, end) {
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    const r = document.createRange();
    let pos = 0;
    let startSet = false;
    let node;
    while ((node = walker.nextNode())) {
      const len = node.data.length;
      if (!startSet && start <= pos + len) {
        r.setStart(node, start - pos);
        startSet = true;
      }
      if (startSet && end <= pos + len) {
        r.setEnd(node, end - pos);
        return r;
      }
      pos += len;
    }
    return null;
  }
  App.textRange = textRange;

  /**
   * 묶인 약점 줄의 출처 문구 (app/prompts.py _weakness_line 표와 같음, D4-6)
   *   질문만 "질문 2회" / 퀴즈만 1회 "퀴즈 오답" / 퀴즈만 n회 "퀴즈 오답 n회" / 둘 다 "질문 2회 · 퀴즈 오답 1회"
   * sources 가 없으면(옛 응답) source·count 로 만든다.
   */
  function weaknessSourceText(w) {
    const src = (w && w.sources && Object.keys(w.sources).length > 0)
      ? w.sources
      : { [w.source]: w.count };
    const q = Number(src.question || 0);
    const z = Number(src.quiz || 0);
    if (q > 0 && z > 0) return `질문 ${q}회 · 퀴즈 오답 ${z}회`;
    if (q > 0) return `질문 ${q}회`;
    if (z > 1) return `퀴즈 오답 ${z}회`;
    return "퀴즈 오답";
  }
  App.weaknessSourceText = weaknessSourceText;

  /** 받침 있으면 '을', 없으면 '를'. 한글이 아니면 '을(를)'. */
  function eulReul(word) {
    const w = String(word || "");
    const ch = w.charCodeAt(w.length - 1);
    if (ch >= 0xac00 && ch <= 0xd7a3) return (ch - 0xac00) % 28 ? "을" : "를";
    return "을(를)";
  }
  App.eulReul = eulReul;

  /** 움직임 줄이기 설정이면 부드러운 스크롤 대신 즉시 이동 */
  App.scrollBehavior = function () {
    return window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth";
  };
})();
