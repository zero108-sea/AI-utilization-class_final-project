# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## 현재 상태

앱 이름은 **에듀핏(EduFit)**. 5단계 문서까지 작성 (2026-12-02). **캡처(`docs/report/캡처목록.md`)와 사용자 최종 확인이 남아 있어요.** 서버(`app/`), 화면(`static/`), 평가 도구(`eval/`), 테스트(`tests/`, 734 passed)가 있어요. S1 프로필, S2 자료 만들기(실시간 진행 표시), S3 자료 읽기(드래그 질문·"더 쉽게"·`[n]` 인용), S4 퀴즈(오답 → 관련 문단, 약점 기록)·복습, S5 내 자료함이 동작해요. 자료·질문·고친 문단·퀴즈 결과는 SQLite(`data/app.db`)에 저장돼요.

- 5단계는 발표가 없어져 영상 대본 대신 `docs/보고서.md`를 만들었어요(PDF 변환·캡처·학번과 이름 기입은 사용자가 직접).
- **평가는 40개 중 18개에서 사용자가 중단**(짝지은 7쌍, 모두 컴퓨터공학, 자동 지표만, 사람 채점 없음). `summary.md`의 평균은 7쌍이 아니라 성공한 9개씩의 평균이에요.
- **데모 모드는 코드·테스트만 있고 캐시는 만들지 않아요**(사용자 결정).
- **미해결:** 원칙 프롬프트가 만든 퀴즈에서 정답 번호가 해설과 어긋난 문항 1개 발견(`T01_advanced_principled` 1번). 출력 형식에 자기 검증 한 줄을 넣을지 사용자 결정 대기. 상단 메뉴 첫 항목("에듀핏")을 "자료 만들기"로 되돌릴지도 미정.

- 단계별 설계 문서: `docs/design/단계N_설계.md` (feature-architect 작성)
- 단계별 완료 보고: `docs/단계N_완료보고.md`
- 테스트: `tests/` (LLM 호출은 mock, 실제 Gemini/Groq를 부르지 않음)
- 최종 보고서: `docs/보고서.md`(부록 A = 협업 기록 원문 복사본), 사람용 안내: `README.md`

기준 문서:

- `docs/맞춤 교육자료 생성 웹앱 계획서 (학습과학 근거 기반).md` — 계획서 (계획서 본문에서는 `docs/plan.md`로 지칭). 학습과학 원칙 P1~P8, 기능 6개, 프롬프트 구조, 평가 계획, 5단계 작업 순서.
- `docs/화면설계서.html` — 화면설계서 (계획서에서는 `docs/screens.html`로 지칭). 화면 S1~S5, 화면별 구성 요소 번호, 화면별 API 목록.

사용자가 "plan.md N절", "기능 N", "S3의 6번" 처럼 지시하면 위 두 파일의 해당 부분을 먼저 읽을 것. 작업은 계획서 6절의 단계(1~5단계) 단위로 진행하며, 요청받은 단계 범위만 구현한다.

git 저장소 아님. 계획서는 단계마다 commit 하는 것을 전제로 함 → 필요하면 `git init` 제안.

## 앱 개요

자료가 없을 때 학습자 프로필(배경·수준·약점)에 맞춘 교재를 AI로 생성하고, 읽으면서 드래그 질문·"더 쉽게" 고쳐 쓰기·퀴즈로 공부하는 로컬 웹앱 (맥북 M1, 로컬 실행·시연).

## 계획된 구조 (1단계에서 확정)

| 구성 | 선택 |
| --- | --- |
| 화면 | HTML + 바닐라 JS + Mermaid.js(CDN). 빌드 도구 없음 |
| 서버 | FastAPI + uvicorn |
| 저장 | SQLite (프로필, 약점, 자료, 프롬프트 로그) |
| 본문 생성 | Gemini (모델명·키는 `.env`, 기본 `gemini-3.5-flash`, thinking `low`) |
| 짧은 질문·대체 | Groq (기본 `openai/gpt-oss-120b`) |
| 논문 | OpenAlex 기본, Semantic Scholar/arXiv 보조 (키 불필요) |

계획된 모듈: `llm.py`(Gemini 호출 + 재시도 + Groq 대체), `prompts.py`(4블록 조립), `papers.py`(OpenAlex 검색), `eval/run_eval.py`(전/후 비교 평가). 1단계에서 `llm.py`, `prompts.py`가 만들어졌고, 3단계에서 약점 개념 이름을 정하는 `concepts.py`, 4단계에서 논문 검색·인용 마무리 `papers.py`와 퀴즈 채점 `quiz.py`가 추가됐어요. 5단계에서 평가 `eval/`과 데모 캐시 `demo.py`가 추가됐어요. 실행 방법과 실제 폴더 구조는 아래 절을 보세요.

### 실행 방법 (5단계 기준, 맥북 M1)

```bash
# 1) 가상환경
/opt/homebrew/bin/python3.14 -m venv .venv

# 2) 의존성 설치 — 반드시 `python -m pip` 형태 + DYLD_LIBRARY_PATH
DYLD_LIBRARY_PATH=/opt/homebrew/opt/expat/lib .venv/bin/python -m pip install -r requirements.txt

# 3) 설정 파일 만들고 키 입력
cp .env.example .env

# 4) 서버 실행 → 브라우저로 http://127.0.0.1:8000/  (--workers 옵션 쓰지 말 것)
.venv/bin/uvicorn app.main:app --reload

# 5) 테스트 (LLM·OpenAlex는 mock, 임시 DB 사용, 734 passed)
.venv/bin/python -m pytest -q

# 6) 평가 (generate는 실제 Gemini, claims는 실제 AI 호출. 에이전트는 실행하지 말 것)
.venv/bin/python -m eval.run_eval generate [--limit 2]   # 이어하기 가능
.venv/bin/python -m eval.run_eval render-check            # 도식 브라우저 검사 페이지
.venv/bin/python -m eval.run_eval blind                   # 사람 채점 자료
.venv/bin/python -m eval.run_eval claims                  # 사실 주장 추출 (Groq)
.venv/bin/python -m eval.run_eval report                  # metrics.csv, summary.md, 그래프
```

- **`--workers` 옵션 금지:** 생성 진행 상태(`app/progress.py`의 `ProgressStore`)가 프로세스 메모리에 있어요. 워커가 여러 개면 `GET /api/jobs/{job_id}` 폴링이 다른 프로세스로 가서 404가 나요. 논문 검색 캐시(`papers.default_finder`, 30분)도 프로세스 메모리예요.
- **저장 위치:** SQLite 파일 `data/app.db` (`.env`의 `DB_PATH`로 바꿀 수 있음). 폴더가 없으면 서버가 자동으로 만들어요. `data/`는 `.gitignore`로 git에서 빠져요.
- **서버를 재시작해도** 자료·프로필은 DB에 남아 있어요. 생성 진행 상태(메모리)만 사라져요. 생성 중에 재시작되면 화면에 연결이 끊겼다는 문구가 나오고, 반쪽 자료는 저장되지 않아요.
- **테스트는 실제 `data/app.db`를 건드리지 않아요.** `tests/conftest.py`의 autouse 픽스처 `_isolated_db`가 매 테스트마다 `DB_PATH`를 임시 경로로 바꾸고 `main.get_db`/`main.get_progress`를 임시 객체로 교체해요. 테스트 수는 1단계 114 → 2단계 250 → 3단계 405 → 4단계 554 → 5단계 734.
- **평가 종료 코드:** 0 모두 ok / 1 사용법·설정 오류 / 2 실패 항목 남음 / 3 무료 한도(429) 2연속 / 4 혼잡(503)·시간 초과 3연속. 평가는 서버·DB를 쓰지 않고 Gemini만 쓰며(D5-3) 논문 검색을 하지 않아요(D5-2). Gemini 제한 시간은 평가만 180초(`eval/run_eval.py` `EVAL_GEMINI_TIMEOUT_SEC`)이고 앱 본문은 60초 그대로예요.
- **Gemini 무료 한도: 모델별 하루 20회** (2026-12-02 429 오류 본문 `GenerateRequestsPerDayPerProjectPerModel-FreeTier`로 확인). 앱과 평가가 같은 한도를 써요. 오류 본문에는 모델이 `gemini-3.6-flash`로 나왔어요(설정은 `gemini-3.5-flash`, 이유는 확인 필요).

- **pip 설치 주의:** 이 맥의 Homebrew Python이 시스템 libexpat(`_XML_SetAllocTrackerActivationThreshold` 없음)을 불러와서 pyexpat 로드가 실패해요. 그래서 pip 할 때만 `DYLD_LIBRARY_PATH=/opt/homebrew/opt/expat/lib`가 필요하고, `.venv/bin/pip`를 직접 부르면 실패하니 `.venv/bin/python -m pip` 형태로 써야 해요. 근본 해결은 `brew reinstall python@3.14`.
- **`.env`를 바꾸면 서버를 재시작해야 반영돼요.** `--reload`는 `.py` 변경만 감지하고 `.env` 변경은 감지하지 않아요.
- `.env` 키 이름 (값은 문서에 적지 않음):

| 키 | 기본값 | 뜻 |
| --- | --- | --- |
| `GEMINI_API_KEY` | (빈 값) | 비어 있으면 Gemini를 건너뛰고 바로 Groq로 생성 |
| `GEMINI_MODEL` | `gemini-3.5-flash` | 본문 생성 모델 |
| `GEMINI_THINKING_LEVEL` | `low` | 빈 값이면 thinkingConfig를 보내지 않음(모델 기본값). 기본 설정은 60초를 넘겨서 `low` 채택 |
| `GROQ_API_KEY` | (빈 값) | 비어 있으면 대체 불가 |
| `GROQ_MODEL` | `openai/gpt-oss-120b` | 드래그 질문(`/ask`) 우선 모델, 본문 생성·"더 쉽게"에서 Gemini 실패 시 대체 모델 |
| `DEMO_MODE` | `0` | 1이면 `demo/cache/*.json`에 있는 주제는 미리 만든 자료를 불러옴(자료 생성·미리보기만, `/ask`·`/rewrite`는 실제 AI). 지금 캐시는 없음 |
| `DB_PATH` | (빈 값 → `data/app.db`) | SQLite 파일 위치. 상대 경로는 프로젝트 폴더 기준 |
| `OPENALEX_API_KEY` | (빈 값) | 선택 사항(4단계, 설계 D4-21). 비어 있으면 키 없이 호출 → 같은 네트워크(IP) 사용자 모두가 하루 공용 예산 $0.10(검색 약 100회)을 함께 씀. 무료 키를 넣으면 하루 약 1000회. 키는 `api_key` 쿼리 파라미터로만 보내고(`papers.fetch_works()`), 이메일(`mailto`)은 보내지 않음. 한도 초과(429)여도 인용 없이 생성 계속 |

- 타임아웃과 재시도 간격은 `.env`가 아니라 `app/config.py` 상수예요. 본문 생성은 Gemini·Groq 각 60초, `/ask`는 Groq 10초·Gemini 20초(`ASK_*`), `/rewrite`는 각 30초(`REWRITE_*`), 논문 검색어 변환은 Groq 6초(`PAPER_QUERY_*`). 용도별 설정은 `config.settings_for("material"|"ask"|"rewrite"|"paper_query")`가 만들어요. OpenAlex 호출 제한 시간(8초, 연결 3초)·캐시 30분은 `app/papers.py` 상수(`HTTP_TIMEOUT`, `CACHE_TTL_SEC`)예요.
- **보안 메모 (로그):** httpx의 INFO 로그가 요청 URL 전체(OpenAlex `api_key` 쿼리 파라미터 포함)를 찍어서, `app/main.py`에서 `logging.getLogger("httpx").setLevel(logging.WARNING)`으로 올렸어요. 이 줄을 지우면 키가 서버 로그에 남아요. `eval/run_eval.py`에도 같은 설정이 있어요.

### 폴더 구조 (5단계 문서 작성 시점, `.venv`·`__pycache__` 제외)

```
.
├── CLAUDE.md                 # 이 파일 (Claude Code 작업 규칙)
├── README.md                 # 설치·실행·평가 안내 (5단계)
├── requirements.txt          # fastapi, uvicorn, pydantic, httpx, python-dotenv, pytest
├── .env.example              # .env 키 이름·기본값 견본 (.env는 git 제외)
├── .gitignore                # .env, .venv/, __pycache__/, *.db, data/ 등 제외
├── .claude/
│   ├── agents/               # feature-architect, backend-dev, ui-designer, tester, doc-writer
│   └── commands/progress.md  # /progress 진행 확인 명령어
├── app/
│   ├── __init__.py           # 빈 파일 (패키지 표시)
│   ├── config.py             # .env → Settings (DB_PATH 포함), 타임아웃·재시도 상수, settings_for() 용도별 설정
│   ├── main.py               # FastAPI 앱: 프로필·약점·미리보기·생성·진행 상태·자료함·내보내기·ask/rewrite/revert·quiz-result·demo API, static 제공 (httpx 로그 WARNING)
│   ├── db.py                 # Database: SQLite 테이블 6개, 프로필·약점·자료, add_question·add_paragraph_edit·revert_paragraph·add_quiz_result
│   ├── progress.py           # ProgressStore: 진행 상태(메모리, kind=material/ask/rewrite), describe() 화면 문구
│   ├── export.py             # to_markdown(): Markdown 내보내기, diagram_anchor()
│   ├── prompts.py            # build_prompt(): 4블록 조립 (생성·미리보기 공용), build_ask_prompt(), build_rewrite_prompt()
│   ├── llm.py                # generate_json(prefer, settings, on_progress): Gemini 재시도 + Groq 대체, failure_cause()
│   ├── concepts.py           # resolve_concept(), normalize_key(): 약점 개념 이름·묶음 키 (3단계), resolve_quiz_concept() (4단계)
│   ├── papers.py             # PaperFinder.find(): 검색어 변환(Groq)·OpenAlex 검색·30분 캐시, finalize_citations() (4단계)
│   ├── quiz.py               # grade(): 객관식·단답 채점, review_indices(): 복습 대상 (4단계, LLM 안 씀)
│   ├── demo.py               # DemoCache, CLI list/from-eval/export (5단계, export는 비권장)
│   └── schemas.py            # pydantic 모델, parse_material(), parse_ask_answer(), make_rewrite_validator(), _PID_RE
├── eval/                     # 평가 (5단계, 서버·DB 안 씀)
│   ├── run_eval.py           # 명령 generate/render-check/blind/claims/report, 중단 규칙·종료 코드
│   ├── topics.py             # 주제 10개, 가상 프로필 2개, build_plan() 40개
│   ├── prompts_eval.py       # 단순 프롬프트(4블록 규칙의 의도된 예외), 주장 추출 프롬프트
│   ├── models.py, store.py   # 평가용 모델, 결과 파일 저장
│   ├── metrics.py            # 읽기 난이도·구조 체크리스트·퀴즈 근거 일치율
│   ├── render_check.py       # 도식을 브라우저 Mermaid로 검사하는 페이지
│   ├── human.py              # 블라인드 채점 자료·CSV, mask_level_words()
│   ├── report.py             # metrics.csv, summary.md, 그래프 SVG
│   └── results/main/         # 실제 결과 (items/, metrics.csv, summary.md, chart_*.svg, run_log.jsonl)
├── static/
│   ├── index.html            # 화면 틀: 상단 메뉴, S1~S5 영역, 화면 안 모달
│   ├── app.js                # 해시 라우팅(#/profile, #/new, #/m/{id}, #/m/{id}/p/{pid}, #/m/{id}/quiz, #/m/{id}/review, #/library), 첫 실행이면 S1
│   ├── style.css             # 화면 스타일
│   ├── favicon.svg           # 파비콘·로고 (책 + 반짝임, #2f5bd3)
│   └── js/
│       ├── common.js         # api(), 실패 문구, confirmModal(), downloadMarkdown(), diagramAnchor()
│       ├── profile.js        # S1 프로필·약점 목록
│       ├── create.js         # S2 자료 만들기, 프롬프트 펼쳐보기/접기(togglePrompt), 진행 폴링(pollJob), 데모 주제 칩
│       ├── reader.js         # S3 자료 읽기(본문, 목차, Mermaid 도식, [n] 인용 링크·참고문헌, 떠올려 보기 [답 보기], 문단 이동 focusParagraph())
│       ├── qa.js             # S3 드래그 팝업·질문과 답 패널·더 쉽게·원문 비교·되돌리기 (3단계)
│       ├── quiz.js           # S4 퀴즈·복습 (문항마다 저장, 해설, [관련 문단 보기], 결과) (4단계)
│       └── library.js        # S5 내 자료함(목록, 이름 바꾸기, 삭제, Markdown, 퀴즈 점수·[복습하기], "복습 필요만 보기")
├── tests/
│   ├── conftest.py           # 가짜 LLM 서버, 가짜 sleep, 임시 DB 격리(_isolated_db, autouse)
│   ├── fixtures/material_ok.json  # 정상 자료 JSON 견본
│   ├── fixtures/openalex_works.json  # OpenAlex /works 응답 견본 (4단계)
│   ├── test_api.py           # 1단계 API 응답 검사 (2단계 변경 반영)
│   ├── test_api_profile.py   # 프로필·약점 API
│   ├── test_api_materials.py # 생성·저장·자료함·재시작 후 다시 열기
│   ├── test_api_ask.py       # 드래그 질문 API·약점 기록 (3단계)
│   ├── test_api_rewrite.py   # 더 쉽게·되돌리기·재시작 후 복원 (3단계)
│   ├── test_api_quiz.py      # 퀴즈 결과 저장·오답 약점·복습 대상 (4단계)
│   ├── test_quiz.py          # 채점 규칙·복습 대상 계산 (4단계)
│   ├── test_papers.py        # 검색어 변환·OpenAlex(httpx.MockTransport)·캐시·인용 마무리 (4단계)
│   ├── fixtures/demo_cache/, fixtures/eval_items/  # 데모 캐시·평가 항목 견본 (5단계)
│   ├── eval_helpers.py       # 평가 테스트 도우미 (5단계)
│   ├── test_eval_plan.py, test_eval_run.py, test_eval_metrics.py, test_eval_human_report.py  # 평가 (5단계)
│   ├── test_demo.py          # 데모 모드 (5단계)
│   ├── test_concepts.py      # 약점 개념 이름 정하기 (3단계)
│   ├── test_static.py        # alert/confirm 금지, S3 팝업·데모 배지·아이콘 등 화면 정적 검사 (3~5단계)
│   ├── test_db.py            # SQLite 저장소, 실제 DB 격리 확인
│   ├── test_progress.py      # 진행 상태 저장소·문구
│   ├── test_export.py        # Markdown 내보내기
│   ├── test_llm.py           # 재시도·대체 경로, 진행 콜백, 실패 원인 분류
│   ├── test_prompts.py       # 4블록 조립, 프로필별 학습자 블록
│   ├── test_schemas.py       # JSON 스키마 검증, diagram_after
│   ├── test_thinking_config.py    # GEMINI_THINKING_LEVEL 반영 검사
│   └── test_raw_control_chars.py  # 문자열 안 제어문자 허용·깨진 JSON 거부 검사
├── data/                     # app.db (서버가 자동 생성, git 제외)
└── docs/
    ├── 맞춤 교육자료 생성 웹앱 계획서 (학습과학 근거 기반).md
    ├── 화면설계서.html
    ├── 인공지능활용실습_개인_텀프로젝트_최종발표_공고_수정.pdf
    ├── AI_협업기록.md
    ├── 단계1_완료보고.md
    ├── 단계2_완료보고.md
    ├── 단계3_완료보고.md
    ├── 단계4_완료보고.md
    ├── 단계5_완료보고.md
    ├── 보고서.md              # 최종 제출용 (5단계)
    ├── report/캡처목록.md      # 사용자가 찍을 캡처 목록, 그림은 report/img/ (아직 없음)
    └── design/
        ├── 단계1_설계.md      # 1단계 설계 (2단계 때 갱신)
        ├── 단계2_설계.md      # 2단계 설계 (3·4단계 때 갱신)
        ├── 단계3_설계.md      # 3단계 설계 (4단계 때 D3-8 갱신)
        ├── 단계4_설계.md      # 4단계 설계 (feature-architect, §11.3 OpenAlex 실측)
        └── 단계5_설계.md      # 5단계 설계 (180초·하루 20회 한도·평가 중단은 아직 미반영)
```

### 여러 파일에 걸친 핵심 규칙

- **LLM 대체 경로:** Gemini 503 → 2·4·8초 간격 3회 재시도 → Groq 대체. 재시도 중/대체 모델 사용 사실을 화면에 그대로 표시하고, 자료에 생성 모델명을 저장해 S3 제목 아래 뱃지로 보여 줘요(`reader.js renderHeader()`: 평소 "Gemini · 모델명", 대체면 "대체 모델: 모델명" 뱃지 + 마우스를 올리거나 초점을 주면 사유 툴팁). S5 카드에도 모델명과 "대체 모델" 뱃지가 있어요. 자료 상단의 별도 대체 모델 안내 박스는 사용자 지시로 지웠으니(5단계) 다시 넣지 말 것.
  - 드래그 질문(`/ask`)은 반대: Groq 우선(10초 제한, `reasoning_effort=low`) → 실패 시 Gemini 1회(20초). **재시도 없음**(5초 목표). 코드: `llm.generate_json(prefer="groq", settings=config.settings_for("ask"))`.
  - "더 쉽게"(`/rewrite`)는 본문 생성과 같은 규칙: Gemini, 2·4·8초 재시도 → Groq 대체 (`prefer="gemini"`, `settings_for("rewrite")`).
  - 고친 글이나 `/ask` 답에 문단 id(`schemas._PID_RE` = `(?<![A-Za-z0-9])s\d+p\d+(?![0-9])`, "s1p2처럼" 같이 한글 조사가 붙은 경우 포함)가 있으면 검증 실패 → 다른 모델로 넘어가요.
- **프롬프트 4블록:** ① 원칙 블록(고정, 계획서 2절 표의 프롬프트 규칙 P1~P8) ② 학습자 블록(프로필 + 미해결 약점 최근 최대 5개 + 3단계부터 신분별 강조(직장인 → P3, 학생 → P6)·하루 학습 시간 분량 규칙. 이 두 줄은 자료 생성에만 들어가고 `/ask`·`/rewrite`에는 없음) ③ 요청 블록(주제·범위·분량·논문 초록) ④ 출력 형식 블록(JSON 스키마). 조립 결과는 `POST /api/prompt/preview`로 "프롬프트 펼쳐보기"에 전문 그대로 노출 — 생성과 미리보기가 같은 조립 함수를 써야 함. 예외는 평가 기준선인 `eval/prompts_eval.build_simple_prompt()`뿐이에요(앱에서는 쓰지 않음, D5-1).
- **출력 JSON 스키마** (계획서 4절, pydantic 검증): `title`, `intro{analogy, mindmap_mermaid}`, `terms[]`, `sections[{id, heading, paragraphs[{id, text}], diagram_mermaid, diagram_after, recall_question, recall_answer, summary}]`, `quiz[{q, choices, answer, explanation, source_paragraph}]`, `references[{n, title, url}]`.
  - 문단 id(`s1p1`)가 모든 상호작용의 키: 화면의 `data-pid`, `/rewrite` 대상, 퀴즈 `source_paragraph` → S3 문단 스크롤·강조.
- **자료 상태 보존:** 자료는 생성 즉시 자동 저장. 고친 문단(원문 함께 보관), 질문·답변 기록, 퀴즈 결과를 같은 자료에 붙여 저장 → S5에서 다시 열면 그대로 복원. 테이블 설계 시 이를 고려.
- **약점 목록:** S3 드래그 질문과 S4 퀴즈 오답에서 자동 누적 → S1에 표시 → 다음 생성 프롬프트 학습자 블록에 주입. "해결됨" 표시하면 제외.
  - 개념 이름은 `app/concepts.py`의 `resolve_concept()`가 정하고, `normalize_key()`가 같으면 같은 개념으로 묶어 횟수 +1 (행이 늘지 않음).
  - "해결됨" 개념을 다시 물으면 같은 행이 미해결로 다시 열려요(횟수 +1).
  - "더 쉽게"는 약점을 기록하지 않아요.
  - 퀴즈 오답도 약점이 돼요(`source='quiz'`). 개념 이름은 `concepts.resolve_quiz_concept()`(질문+정답 글 안 가장 긴 용어 → 없으면 섹션 제목, LLM 안 씀).
  - 질문 약점과 퀴즈 약점 (설계 D4-6 = D3-8 결정): **저장은 출처별 행 그대로, 표시·프롬프트·해결은 개념 한 줄.** `prompts.merge_weaknesses()`가 같은 `concept_key` 행을 묶어 S1·학습자 블록에 "질문 n회 · 퀴즈 오답 m회"처럼 한 줄로 보여 주고, `PATCH /api/weaknesses/{id}`의 "해결됨"은 같은 개념 행 전체에 적용돼요.
  - 복습에서 맞혀도 약점을 자동으로 "해결됨" 처리하지 않아요(D4-23, 안내만).
- **논문:** 초록에 있는 내용에만 `[n]` 인용. API 실패해도 인용 없이 생성 계속. 입문은 개요·피인용 많은 논문, 심화는 최근 3년 우선.
  - 흐름: `main.create_material()` → `papers.PaperFinder.find(topic, scope, level)` → `translate_query()`(Groq로 한국어 주제 → 영어 검색어, 실패하면 원문 주제) → `fetch_works()`(OpenAlex `/works`, 필터 `has_abstract:true,is_retracted:false,language:en`, 재시도 없음) → `pick()`(최대 5편, 초록 600자) → `prompts.build_prompt(..., papers)` → `llm.generate_json()` → `papers.finalize_citations()` → `db.save_material()`.
  - 검색 결과(ok·empty)는 30분 캐시(`CACHE_TTL_SEC = 1800`). 미리보기와 생성이 캐시를 공유해서 두 프롬프트가 같아요. 실패(failed)는 캐시하지 않아요.
  - **참고문헌은 서버가 채워요.** `finalize_citations()`가 검색 결과로 `references`를 만들고, 본문에서 없는 번호의 `[n]`은 지워요(LLM이 URL을 지어내지 않게, D4-8·D4-9).
  - 실패(시간 초과·연결·429 한도 초과 등)해도 예외 없이 `PaperSearchInfo(status="failed")` → 인용 없이 생성 계속, 진행 상태에 이유 문구.
  - OpenAlex로는 영어 검색어(또는 원문 주제)와 필터만 보내요. 사용자 프로필·이메일(`mailto`)은 보내지 않아요. 키는 `.env`의 `OPENALEX_API_KEY`(선택).
  - Semantic Scholar·arXiv 보조 검색은 넣지 않았어요(D4-22, 나중).
- **Mermaid:** 문법 오류 시 도식만 숨기고 본문은 표시. 도식은 설명 문단 바로 아래.
- **데모 모드 (코드·테스트만, 캐시 없음):** `.env`의 `DEMO_MODE=1`이면 `POST /api/prompt/preview`·`POST /api/materials`가 `main._demo_match()` → `DemoCache.match_entry()`로 `demo/cache/*.json`을 찾고, 맞으면 AI·OpenAlex 없이 저장해요(`main._save_demo()`). 캐시 만들기: `python -m app.demo from-eval --run main --items T01_beginner_principled`(가상 프로필). `python -m app.demo export`는 비권장(실제 프로필이 들어가고, DB 옆에 빈 `-wal`/`-shm`이 생길 수 있음).
- **평가 해석:** 구조 체크리스트 차이는 단순 프롬프트에 그 구조를 요구하지 않아 "준수율"로만 읽어요. 퀴즈 근거 일치율은 원칙이 더 낮아요(7쌍: 91.4% → 54.3%). 도식 판정은 휴리스틱이 아니라 `render_results.json`(브라우저) 기준이에요.

### API (화면설계서 기준, 1단계에서 확정 · 2~5단계에서 갱신)

✅ = 5단계까지 구현됨.

- 공통: `GET /api/demo` ✅ (5단계 추가: 데모 모드 켜짐 여부·캐시 목록 `main.demo_info()`, 화면설계서에 없던 경로, 사용자 승인 D5-13)

- S1: `GET/PUT /api/profile` ✅, `PATCH /api/weaknesses/{id}` ✅
- S1 (4단계 변경): `GET /api/profile`의 `weaknesses[]`가 개념 단위로 묶인 줄(`sources`·`ids` 추가), `PATCH /api/weaknesses/{id}`가 같은 개념 행 전체를 해결/되돌림 (D4-6)
- S2: `POST /api/prompt/preview` ✅ (학습자 블록을 DB 프로필에서 읽음. 4단계부터 `include_papers=true`면 실제 논문 검색(캐시) 후 초록을 넣고 응답에 `papers`), `POST /api/materials` ✅ (논문 검색 → 생성 → 인용 마무리 → 저장, id 반환, 응답에 `papers`), `GET /api/jobs/{job_id}` ✅ (2단계 추가: 진행 상태 폴링, 화면설계서에 없던 경로. 3단계부터 응답에 `kind`(`material`/`ask`/`rewrite`), 4단계부터 `stage`에 `searching_papers`, `papers_note`·`papers_status` 필드, 5단계부터 `stage`에 `demo_cache`). 5단계부터 미리보기·생성 응답에 `demo`(데모 꺼짐이면 `null`)
- S3: `GET /api/materials/{id}` ✅ (3단계부터 `questions[]`·`edits{}`가 채워짐), `POST /api/materials/{id}/ask` ✅, `POST /api/materials/{id}/rewrite` ✅, **`POST /api/materials/{id}/revert` ✅** (3단계 추가: "되돌리기", 화면설계서에 없던 경로, 사용자 승인 D3-1)
- S3·S4: `GET /api/materials/{id}`에 4단계부터 `include_papers`, `review_indices` 추가
- S4: `POST /api/materials/{id}/quiz-result` ✅ (4단계: 문항 1개씩 채점·저장(`main.quiz_result()` → `quiz.grade()` → `db.add_quiz_result()`), 오답이면 약점 기록. 단답 불일치면 저장 없이 `needs_confirm`. LLM 안 씀). 화면 해시 경로 `#/m/{id}/quiz`, `#/m/{id}/review`, `#/m/{id}/p/{pid}` 추가
- S5: `GET /api/materials` ✅ (4단계부터 항목에 `review_count`, `quiz_attempt_count`. `last_quiz`는 끝까지 푼 전체 풀기만), `PATCH/DELETE /api/materials/{id}` ✅, `GET /api/materials/{id}/export?fmt=md|html` — 현재 `fmt=md`만 ✅, `fmt=html`은 400 `UNSUPPORTED_FORMAT` (구현하지 않기로 함, D5-17)

## UI 규칙 (화면설계서 공통)

- 브라우저 `alert`/`confirm` 금지 → 모든 확인창은 화면 안 모달.
- AI 응답 대기 중 버튼 비활성화 + 진행 상태 표시.
- 본문 17px, 줄 길이 70자 안팎, 대화체('~해요'). 상단 메뉴: 에듀핏(S2 자료 만들기) / 내 자료함 / 프로필. 첫 실행이면 S1부터. (첫 항목은 사용자가 "에듀핏"으로 바꿈, "자료 만들기"로 되돌릴지 미정)
- 900px 미만: 목차는 상단 드롭다운, 질문 패널은 하단 시트.
- "학습 스타일" 대신 "선호 형식"으로 표기 (학습 스타일 맞춤은 근거 없음 — 계획서 1절). 맞춤의 실제 축은 수준과 약점.
- 앱 이름: 로고·상단 메뉴 첫 항목·탭 제목은 "에듀핏"(S2는 "에듀핏", 다른 화면은 "내 자료함 · 에듀핏" 형식), `FastAPI(title=)`은 EduFit.
- S1·S2 하단 버튼 줄은 `.create-bar`(왼쪽 보조, 오른쪽 끝 주 버튼). S2 [프롬프트 펼쳐보기]는 왼쪽 아래이고 다시 누르면 접혀요.
- S1 약점 뱃지 `n/5`는 전체 약점 수가 아니라 다음 자료에 반영되는 수예요.
- S4 [다음 문제 →]는 카드 오른쪽 아래, S5 카드는 전체가 자료 열기(퀴즈 버튼·⋯ 제외), 필터는 "복습 필요만 보기" 하나.
- 흐린 글자는 대비를 위해 `#94A3B8` 대신 `#64748B`를 써요.

## 서브 에이전트·커스텀 명령어

`.claude/agents/`, `.claude/commands/`에 정의. 단계마다 아래 순서로 맡긴다.

| 순서 | 에이전트 | 맡는 일 | 손대는 파일 |
| --- | --- | --- | --- |
| 1 | `feature-architect` | API·테이블·pydantic·프롬프트·실패 처리 설계 | `docs/design/단계N_설계.md`만 |
| 2 | `backend-dev` | 설계대로 서버 구현 (FastAPI, DB, llm/prompts/papers) | `*.py`, `requirements.txt`, `.env.example` |
| 3 | `ui-designer` | 화면설계서 S1~S5 구현 | `static/`만 |
| 4 | `tester` | pytest(LLM mock) + 완료 기준 판정 | `tests/`만 |
| 5 | `doc-writer` | AI 협업 기록, 실행 방법, README, 완료 보고, 평가 결과, 발표 대본 | `*.md`만 (`docs/design/` 제외) |

### 에이전트 위임 규칙 (사용자가 이름을 말하지 않아도 적용)

- "N단계 진행/구현해 줘" 요청 → feature-architect → backend-dev → ui-designer → tester → doc-writer 순서로 위임
- 설계 문서 작성 → feature-architect, 서버 코드 → backend-dev, static/ 화면 → ui-designer, 테스트 → tester, *.md 문서·협업 기록 → doc-writer
- 메인 세션은 직접 코드를 짜지 않고 계획 제시·승인 받기·에이전트 결과 요약만 함
- 에이전트 사이마다 결과를 사용자에게 보여 주고 다음 에이전트로 넘어가도 되는지 확인
- 아주 작은 수정(오타, 한두 줄)은 예외로 메인 세션이 직접 처리

- `/progress` — 계획서 6절 기준 현재 단계·남은 작업·일정 지연 확인 (읽기 전용). `/progress 3`이면 3단계만 자세히.
- 에이전트를 쓴 사실도 `docs/AI_협업기록.md`에 함께 기록.
- `backend-dev`·`ui-designer`·`tester` 정의에 **실제 DB(`data/app.db`) 접근 금지** 규칙이 있어요(확인용 서버·TestClient는 임시 `DB_PATH` 사용, 작업 전후 `stat`으로 불변 확인). 2단계·3단계에 각각 한 번씩 에이전트가 실제 `data/app.db`를 열었던 일 때문에 추가했어요.

## AI 협업 기록

과제 채점 항목. 단계 시작·종료 시 `docs/AI_협업기록.md`에 "날짜·시간 / 프롬프트 / Claude 응답 요약 / 사용자가 수정한 것·이유"를 한 줄씩 추가.

## git 명령 규칙

git 명령은 실행하지 않는다.`git add`, `commit`, `push`, `merge`, `checkout`, `reset` 등은 사용자가 직접 한다. 작업이 끝나면 커밋할 파일 목록과 커밋 메시지 예시만 제안한다.

## 작업 규칙 

수정 전에 계획을 먼저 보여 준다. 어떤 파일을 새로 만들거나 고칠지, 무엇을 바꿀지 목록으로 보여 주고 승인을 받은 뒤에 작업한다.

## 작업 전 설명 규칙

설명은 초보자 수준으로 한다.** 바꾼 코드가 어디와 어떻게 연결되는지 실제 흐름으로 설명한다.
   예: `GET /trips/1 → TripController.detail() → TripService.find() → TripMapper.xml의 select → detail.jsp`
   비유("택배 기사가…")보다 실제 클래스 이름, 메서드 이름, 값으로 설명한다.