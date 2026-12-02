# 에듀핏 (EduFit)

공부할 자료가 없을 때, 내 배경과 수준에 맞는 교재를 AI가 만들어 주고, 읽다가 모르는 문장을 바로 묻고 고치며 공부하는 **로컬 웹앱**이에요. 만드는 규칙은 학습과학 원칙 8개(P1~P8)에서 나와요.

인공지능활용실습 개인 프로젝트예요. 

## 할 수 있는 것

| 기능 | 설명 |
| --- | --- |
| 프로필 맞춤 교재 | 신분·전공·수준·목적·약점에 맞춰 교재를 만들고, AI에 보낸 프롬프트 전문을 볼 수 있어요 |
| 도식이 있는 교재 화면 | 비유 → 마인드맵 → 핵심 용어 → 섹션(도식·떠올려 보기·요약) → 용어집 |
| 드래그 질문·더 쉽게 | 문장을 드래그해 "왜?"를 묻거나 문단을 쉽게 고쳐요. 원문 비교와 되돌리기가 돼요 |
| 퀴즈·복습 | 오답이면 해설과 함께 관련 문단으로 이동해요. 틀린 개념은 다음 교재에 반영돼요 |
| 관련 논문 | OpenAlex에서 찾은 논문 초록을 근거로 `[n]` 인용을 붙여요 |
| 내 자료함 | 자동 저장, 다시 열기, 이름 바꾸기, 삭제, Markdown 내보내기 |

## 필요한 것

- macOS(맥북 M1에서 만들고 확인했어요)와 Homebrew Python 3.14
- Gemini API 키, Groq API 키. 둘 중 하나만 있어도 생성은 시도하지만, 둘 다 있어야 한쪽이 실패할 때 대체돼요
- 인터넷 연결(AI 호출, 도식 라이브러리 Mermaid CDN)
- OpenAlex 키는 선택이에요

## 설치와 실행

프로젝트 폴더에서 차례대로 실행해요.

```bash
# 1) 가상환경
/opt/homebrew/bin/python3.14 -m venv .venv

# 2) 패키지 설치 (맥 주의: 반드시 이 모양 그대로)
DYLD_LIBRARY_PATH=/opt/homebrew/opt/expat/lib .venv/bin/python -m pip install -r requirements.txt

# 3) 설정 파일 만들고 키 채우기
cp .env.example .env

# 4) 서버 실행 → 브라우저에서 http://127.0.0.1:8000/
.venv/bin/uvicorn app.main:app --reload
```

**맥 pip 주의.** 이 프로젝트를 만든 맥에서는 Homebrew Python이 시스템 libexpat을 불러와 pip가 실패했어요. 그래서 2)처럼 `DYLD_LIBRARY_PATH`를 붙이고, `.venv/bin/pip` 대신 `.venv/bin/python -m pip`를 써요. 다른 컴퓨터에서 문제가 없으면 앞의 `DYLD_LIBRARY_PATH=…`는 빼도 돼요. 근본 해결은 `brew reinstall python@3.14`예요(실행해 보지는 않음, 확인 필요).

처음 열면 프로필 화면이 나와요. 프로필을 저장하면 상단 메뉴 "에듀핏"에서 자료를 만들 수 있어요.

## `.env` 키 이름

값은 이 문서에 적지 않아요. `.env`는 git에 올리지 마세요(`.gitignore`에 들어 있어요).

| 키 | 꼭 필요? | 뜻 |
| --- | --- | --- |
| `GEMINI_API_KEY` | 권장 | 본문 생성. 비우면 바로 Groq로 만들어요 |
| `GEMINI_MODEL` | 기본값 있음 | 본문 생성 모델 이름 |
| `GEMINI_THINKING_LEVEL` | 기본값 있음 | 생각 단계. 비우면 모델 기본값(느릴 수 있음) |
| `GROQ_API_KEY` | 권장 | 드래그 질문, Gemini 실패 시 대체 |
| `GROQ_MODEL` | 기본값 있음 | Groq 모델 이름 |
| `OPENALEX_API_KEY` | 선택 | 비우면 키 없이 호출(같은 네트워크가 하루 약 100회를 함께 씀) |
| `DEMO_MODE` | 기본 꺼짐 | 아래 "데모 모드" 참고 |
| `DB_PATH` | 선택 | SQLite 파일 위치. 비우면 `data/app.db` |

## 테스트

```bash
.venv/bin/python -m pytest -q      # 734 passed
```

실제 AI와 논문 API를 부르지 않고 임시 DB를 써요. 키가 없어도 돌아가고 `data/app.db`를 건드리지 않아요.

## 평가 (단순 프롬프트 vs 원칙 프롬프트)

같은 주제를 두 프롬프트로 만들어 비교해요. 서버와 DB는 쓰지 않아요.

```bash
.venv/bin/python -m eval.run_eval generate --limit 2   # 2개만 시험 (실제 Gemini 호출)
.venv/bin/python -m eval.run_eval generate             # 40개 생성. 끊기면 같은 명령으로 이어하기
.venv/bin/python -m eval.run_eval render-check         # 도식 검사 페이지 → 브라우저로 열고 결과 JSON 저장
.venv/bin/python -m eval.run_eval blind                # 사람 채점용 자료와 CSV
.venv/bin/python -m eval.run_eval claims               # 사실 주장 추출 (Groq 호출)
.venv/bin/python -m eval.run_eval report               # 표와 그래프
```

결과는 `eval/results/main/`에 있어요(`summary.md`, `metrics.csv`, `chart_*.svg`). 지금 결과는 **40개 중 18개**이고 사람 채점은 하지 않았어요. 이번 프로젝트에서 실제로 실행한 명령은 `generate`·`render-check`·`report`이고, `blind`·`claims`의 실제 실행 기록은 없어요(자동 테스트만 있음).

`generate` 종료 코드:

| 코드 | 뜻 |
| --- | --- |
| 0 | 모두 성공 |
| 1 | 사용법·설정 오류(예: Gemini 키 없음, 이전 결과와 설정이 다름) |
| 2 | 실패한 항목이 남음 |
| 3 | 무료 한도(429)가 2개 항목 연속 → 멈춤 |
| 4 | 혼잡(503)·시간 초과가 3개 항목 연속 → 멈춤 |

## 자주 겪는 문제

| 증상 | 이유와 할 일 |
| --- | --- |
| Gemini 503(혼잡) | 앱은 2·4·8초 간격으로 3번 다시 시도한 뒤 Groq로 넘어가요. 자료에 "대체 모델" 뱃지가 붙어요 |
| Gemini 429(한도 초과) | 무료 한도가 **모델별 하루 20회**였어요(2026-12-02 오류 본문에서 확인). 앱과 평가가 같은 한도를 써요. 기다리거나 Groq로 만들어요 |
| `.env`를 바꿨는데 그대로예요 | 서버를 끄고 다시 켜세요. `--reload`는 `.env` 변경을 알아채지 못해요 |
| 생성 중 "진행 상태를 찾을 수 없어요."가 나와요 | `--workers` 옵션을 쓰지 마세요. 진행 상태가 프로세스 메모리에 있어서 워커가 여러 개면 찾지 못해요 |
| 화면이 옛날 모습이에요 | 강력 새로고침(`Cmd+Shift+R`)을 해요 |
| 도식이 안 보여요 | 인터넷(CDN)이 막혔거나 도식 문법 오류예요. 본문은 그대로 읽을 수 있어요 |

## 데모 모드

코드는 있지만 **미리 만든 캐시는 제공하지 않아요.** 만들려면 다음 한 줄을 실행하고 `.env`의 `DEMO_MODE=1`로 바꾼 뒤 서버를 다시 켜요(이 프로젝트에서 화면으로 확인하지는 않았어요).

```bash
.venv/bin/python -m app.demo from-eval --run main --items T01_beginner_principled
```

`python -m app.demo export --ids …`는 **권장하지 않아요.** 실제 프로필이 캐시 파일에 들어가고, 읽기 전용이어도 DB 옆에 빈 `-wal`/`-shm` 파일이 생길 수 있어요.

## 폴더 구조

```
app/          서버 (FastAPI, 프롬프트, AI 호출, 논문 검색, 퀴즈 채점, SQLite)
static/       화면 (HTML, CSS, 바닐라 JS)
eval/         평가 도구와 결과 (results/main/)
tests/        자동 테스트
docs/         계획서, 화면설계서, 설계, 완료 보고, 협업 기록, 보고서
.claude/      Claude Code 서브 에이전트 5개와 /progress 명령어
data/         app.db (서버가 자동 생성, git 제외)
```

## 알려진 한계

- AI가 만든 퀴즈에서 **정답 번호가 해설과 어긋난 문항 1개**를 평가 중에 찾았고 아직 고치지 않았어요. 해설도 함께 읽어 주세요.
- 사실 정확도와 실제 학습 효과는 재지 않았어요.
- HTML 내보내기는 없고 Markdown만 돼요.

## 문서

- [보고서](docs/보고서.md) · [AI 협업 기록](docs/AI_협업기록.md) · [캡처 목록](docs/report/캡처목록.md)
- [계획서](<docs/맞춤 교육자료 생성 웹앱 계획서 (학습과학 근거 기반).md>) · [화면설계서](docs/화면설계서.html) · [설계 문서](docs/design/)
- 완료 보고: [1단계](docs/단계1_완료보고.md) · [2단계](docs/단계2_완료보고.md) · [3단계](docs/단계3_완료보고.md) · [4단계](docs/단계4_완료보고.md) · [5단계](docs/단계5_완료보고.md)
