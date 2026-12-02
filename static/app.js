/*
 * EduFit 화면 시작점: 해시 라우팅 (2단계 설계 8.1)
 *
 *  #/profile  → S1 프로필      (js/profile.js  App.views.profile)
 *  #/new      → S2 자료 만들기 (js/create.js   App.views.new)
 *  #/m/{id}   → S3 자료 읽기   (js/reader.js   App.views.material)
 *  #/m/{id}/p/{pid}  → S3 + 그 문단으로 이동·2초 강조 (4단계, S4 "관련 문단 보기" 도착점)
 *  #/m/{id}/quiz     → S4 퀴즈 전체  (js/quiz.js App.views.quiz, mode "full")
 *  #/m/{id}/review   → S4 복습      (틀린 문항만, mode "review")
 *  #/library  → S5 내 자료함   (js/library.js  App.views.library)
 *
 * 주소에 해시가 없으면 boot: GET /api/profile → exists:false 면 #/profile(첫 실행), 아니면 #/new.
 * 화면 전환은 <section class="view"> 중 하나만 보이게 하는 방식(페이지 새로고침 없음).
 */
(function () {
  "use strict";

  const App = window.App;
  const { $, show } = App;

  const VIEW_IDS = {
    profile: "view-profile",
    new: "view-new",
    material: "view-material",
    quiz: "view-quiz",
    library: "view-library",
  };
  const TITLES = {
    profile: "프로필",
    new: "자료 만들기",
    material: "자료 읽기",
    quiz: "퀴즈",
    library: "내 자료함",
  };

  let currentName = null;

  /** location.hash → { name, id?, pid?, mode? } / 모르는 주소면 null */
  function parseHash(hash) {
    const h = hash || "";
    const m = /^#\/m\/(\d+)\/?$/.exec(h);
    if (m) return { name: "material", id: Number(m[1]) };
    const mp = /^#\/m\/(\d+)\/p\/(s\d+p\d+)\/?$/.exec(h);
    if (mp) return { name: "material", id: Number(mp[1]), pid: mp[2] };
    const mq = /^#\/m\/(\d+)\/(quiz|review)\/?$/.exec(h);
    if (mq) return { name: "quiz", id: Number(mq[1]), mode: mq[2] === "review" ? "review" : "full" };
    if (h === "#/profile") return { name: "profile" };
    if (h === "#/new") return { name: "new" };
    if (h === "#/library") return { name: "library" };
    return null;
  }

  async function route() {
    const r = parseHash(location.hash);
    if (!r) {
      // 첫 접속·모르는 주소: 프로필이 없으면 S1, 있으면 S2
      const resp = await App.loadProfile();
      const exists = resp.ok && resp.data && resp.data.exists;
      const goProfile = resp.ok && resp.data && !exists;
      location.replace(goProfile ? "#/profile" : "#/new"); // hashchange → route() 다시
      return;
    }

    // 다른 자료로 가면 풀던 퀴즈 메모리 세션은 끝 (4단계 설계 8.4)
    const qs = App.state.quizSession;
    if (qs && r.id != null && qs.mid !== r.id) App.state.quizSession = null;

    // 이미 S3에서 같은 자료를 보고 있으면 다시 그리지 않고 문단 이동만 (#/m/3 ↔ #/m/3/p/s2p1)
    if (currentName === "material" && r.name === "material") {
      const view = App.views.material;
      if (view && view.isShowing && view.isShowing(r.id)) {
        if (r.pid) view.focus(r.pid);
        return;
      }
    }

    // 이전 화면 정리 (S3 도식 그리기 멈춤, S4 채점 대기 버림, S5 메뉴 닫기 등)
    if (currentName && currentName !== r.name) {
      const prev = App.views[currentName];
      if (prev && prev.leave) prev.leave();
    }
    if (currentName === r.name && (r.name === "material" || r.name === "quiz")) {
      const prev = App.views[r.name];
      if (prev && prev.leave) prev.leave();
    }
    currentName = r.name;

    // 한국어 표기(labels)는 프로필 응답에 들어 있으므로 S3·S5로 바로 들어와도 한 번은 읽어 둔다
    if (!App.state.profile) await App.loadProfile();
    if (parseHash(location.hash) === null || parseHash(location.hash).name !== r.name) return; // 그 사이 이동함

    show($("boot-loading"), false);
    Object.entries(VIEW_IDS).forEach(([name, id]) => show($(id), name === r.name));
    document.body.dataset.view = r.name;
    document.title = r.name === "new" ? "에듀핏" : `${TITLES[r.name]} · 에듀핏`;

    // 상단 메뉴: 지금 화면에 aria-current="page"
    document.querySelectorAll(".menu-item").forEach((a) => {
      const on = a.dataset.route === r.name;
      a.classList.toggle("is-active", on);
      if (on) a.setAttribute("aria-current", "page");
      else a.removeAttribute("aria-current");
    });

    window.scrollTo(0, 0);
    const view = App.views[r.name];
    if (r.name !== "material") {
      const h1 = $(VIEW_IDS[r.name]).querySelector("h1");
      if (h1) h1.focus({ preventScroll: true });
    }
    if (view && view.enter) await view.enter(r);
  }

  window.addEventListener("hashchange", route);
  App.loadDemo(); // 5단계: GET /api/demo 1번 (기다리지 않음, 실패하면 조용히 무시)
  route();
})();
