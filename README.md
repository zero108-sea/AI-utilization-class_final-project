# 에듀핏 (EduFit)

공부할 자료가 없을 때, **내 배경과 수준에 맞춘 교재를 AI가 만들어 주는 로컬 웹앱**이에요. 읽다가 모르는 문장은 바로 묻고, 어려운 문단은 쉽게 고쳐 쓰고, 퀴즈로 확인해요.

인공지능활용실습 개인 프로젝트예요.

## 무엇이 다른가요?

- **학습과학 원칙 반영 :** 교재를 만드는 규칙이 학습과학 원칙 8개(P1~P8)에서 나와요. 그래서 도입 비유, 핵심 용어 미리보기, 섹션 요약, 떠올려 보기 질문, 설명 바로 아래 도식이 들어가요.

- **내 맞춤형 교재 생성 :** "시각형·청각형" 같은 학습 스타일에 맞춰 가르치는 방법은 근거가 없어서 쓰지 않아요. 대신 내 수준과 내가 자주 막히는 개념에 맞춰요. 글·그림 중 무엇을 좋아하는지("선호 형식")는 편의를 위한 선택지로만 둬요.

- **내 약점 자동 반영 :** 드래그해서 물어본 개념과 퀴즈에서 틀린 개념이 약점 목록에 들어가고, 다음 교재를 만들 때 AI에게 함께 전달돼요.

## 주요 기능

- **맞춤 교재 만들기:** 프로필(신분·전공·수준·목적·약점)에 맞춰 교재를 만들어요. AI에게 보낸 지시문(프롬프트) 전문도 볼 수 있어요.
- **도식이 있는 교재 화면:** 비유 → 마인드맵 → 핵심 용어 → 섹션(도식·떠올려 보기·요약) 순서로 읽어요.
- **드래그 질문·더 쉽게:** 문장을 드래그하면 [왜?]·[예를 들면?]·[더 쉽게]·[용어 뜻]이 떠요. 고친 문단은 원문과 비교하고 되돌릴 수 있어요.
- **퀴즈와 복습:** 틀리면 해설과 함께 관련 문단으로 이동해요.
- **퀴즈 정답 검산:** 저장하기 전에 다른 AI가 객관식을 다시 풀어 정답 번호가 맞는지 확인해요.
- **관련 논문 인용:** 논문 검색 서비스 OpenAlex에서 찾은 초록을 근거로 `[n]` 인용을 붙여요.
- **내 자료함:** 자동 저장, 다시 열기, 이름 바꾸기, 삭제, Markdown 내보내기가 돼요.

## 빠른 시작

**필요한 것:** macOS(맥북 M1에서 만들고 확인했어요), Homebrew Python 3.14, 인터넷 연결, AI 키 2개(Gemini, Groq).

프로젝트 폴더에서 차례대로 붙여 넣어요.

```bash
# 1) 가상환경 만들기
/opt/homebrew/bin/python3.14 -m venv .venv

# 2) 패키지 설치
.venv/bin/python -m pip install -r requirements.txt

# 3) 설정 파일 만들기 → .env를 열어 GEMINI_API_KEY, GROQ_API_KEY를 채워요
cp .env.example .env

# 4) 서버 실행
.venv/bin/uvicorn app.main:app --reload
```

브라우저에서 http://127.0.0.1:8000/ 을 열어요. 끌 때는 터미널에서 `Ctrl+C`를 눌러요.

- 키는 하나만 있어도 생성은 시도해요. 둘 다 있어야 Gemini가 실패할 때 Groq로 대신 만들고, 퀴즈 정답 검산도 돼요.
- `.env`는 git에 올리지 마세요(`.gitignore`에 들어 있어요). `.env`를 고치면 서버를 다시 켜야 반영돼요.
- **2)에서 설치가 실패하면(맥):** 이 프로젝트를 만든 맥에서는 pip가 실패해서 아래처럼 실행했어요.
  ```bash
  DYLD_LIBRARY_PATH=/opt/homebrew/opt/expat/lib .venv/bin/python -m pip install -r requirements.txt
  ```

## 사용 흐름

1. 처음 열면 프로필 화면이 나와요. 채우고 [저장하고 자료 만들기]를 눌러요.
2. 주제를 적고 [자료 만들기]를 눌러요. 만드는 동안 진행 상태가 화면에 나와요.
3. 읽다가 모르는 문장을 드래그해서 묻거나 [더 쉽게]로 고쳐 써요.
4. 다 읽으면 퀴즈를 풀어요. 틀린 개념은 프로필의 약점 목록에 쌓여요.
5. 만든 자료는 "내 자료함"에 자동 저장돼요. 다시 열면 질문·고친 문단·퀴즈 결과가 그대로 있어요.

## 평가 결과 요약

원칙을 넣은 프롬프트(원칙)와 주제만 주는 프롬프트(단순)로 같은 주제의 교재를 만들어 비교했어요.

- **범위:** 계획한 40개(주제 10개 × 입문/심화 × 단순/원칙) 중 **26개를 만들었어요.** 같은 주제·수준에서 두 프롬프트가 모두 있는 **11쌍**(컴퓨터공학 7, 교양 입문 4)을 비교했어요.
- 나머지 14개(교양 심화 8, 컴퓨터공학 실패 6)는 Gemini 무료 한도(모델별 하루 20회) 때문에 만들지 못했어요.
- Gemini만 썼고, 논문 검색은 하지 않았고, 사람 채점도 하지 않았어요.

| 지표 (11쌍 평균) | 단순 | 원칙 | 원칙이 나은 쌍 |
| --- | --- | --- | --- |
| 문장 평균 길이 (짧을수록 읽기 쉬움) | 55.0자 | 42.8자 | 10/11 |
| 긴 문장(50자 초과) 비율 | 48.8% | 28.1% | 10/11 |
| 퀴즈 정답이 근거 문단과 맞는 비율 | 85.5% | 52.7% | 1/11 (같음 3) |

- **문장은 원칙 쪽이 더 짧고 쉬웠어요.**
- **퀴즈 근거 일치율은 원칙 쪽이 더 낮았어요.** 이 지표는 정답 글자가 근거 문단에 들어 있는지 글자로 비교해서, 정답을 풀어 쓰면 놓칠 수 있어요. 하지만 실제 정답 오류도 1건 있었어요. 이런 오류를 줄이려고 앱에 퀴즈 정답 검산을 넣었고, 평가 자료의 객관식 102문항을 검산했더니 그 1문항만 어긋났어요(사람이 보니 실제 오류였어요).
- 도식 65개는 모두 브라우저(Mermaid 11.4.1)에서 제대로 그려졌어요.
- 자동 테스트는 848개가 모두 통과해요.

자세한 표는 [eval/results/main/summary.md](eval/results/main/summary.md)에 있어요.

## 한계

- 실제 일반인을 통한 학습 효과(점수가 오르는지)까지는 재지 않았어요.
- 퀴즈 정답 검산은 두 AI가 똑같이 틀리면 찾지 못하고, 단답형은 검산하지 않아요. 해설도 함께 읽어 주세요.
- Markdown 내보내기만 되고 HTML 내보내기는 없어요.

## 더 알아보기

- [AI 협업 기록](docs/AI_협업기록.md) · [5단계 설계 문서](docs/design/단계5_설계.md)
- 단계별 완료 보고: [1단계](<docs/개발 단계별 완료 보고/단계1_완료보고.md>) · [2단계](<docs/개발 단계별 완료 보고/단계2_완료보고.md>) · [3단계](<docs/개발 단계별 완료 보고/단계3_완료보고.md>) · [4단계](<docs/개발 단계별 완료 보고/단계4_완료보고.md>) · [5단계](<docs/개발 단계별 완료 보고/단계5_완료보고.md>)
- 평가 결과: [요약](eval/results/main/summary.md) · [퀴즈 정답 검산](eval/results/main/quiz_check/summary.md)

---

## 개발자 참고

아래 항목은 눌러서 펼쳐 보세요.

<details>
<summary><b>폴더 구조</b></summary>

```
app/          서버 (FastAPI, 프롬프트, AI 호출, 논문 검색, 퀴즈 검산·채점, SQLite)
static/       화면 (HTML, CSS, 바닐라 JS)
eval/         평가 도구(생성, 도식 검사, 퀴즈 검산, 채점 자료)와 결과 (results/main/)
tests/        자동 테스트
docs/         5단계 설계, 개발 단계별 완료 보고, 협업 기록
.claude/      Claude Code 서브 에이전트 5개와 /progress 명령어
data/         app.db (서버가 자동 생성, git 제외)
```

</details>

<details>
<summary><b>.env 키 이름</b></summary>

값은 이 문서에 적지 않아요.

| 키 | 꼭 필요? | 뜻 |
| --- | --- | --- |
| `GEMINI_API_KEY` | 권장 | 본문 생성. 비우면 바로 Groq로 만들어요 |
| `GEMINI_MODEL` | 기본값 있음 | 본문 생성 모델 이름 |
| `GEMINI_THINKING_LEVEL` | 기본값 있음 | 생각 단계. 비우면 모델 기본값(느릴 수 있음) |
| `GROQ_API_KEY` | 권장 | 드래그 질문, 퀴즈 정답 검산, Gemini 실패 시 대체 |
| `GROQ_MODEL` | 기본값 있음 | Groq 모델 이름 |
| `OPENALEX_API_KEY` | 선택 | 비우면 키 없이 호출(같은 네트워크가 하루 약 100회를 함께 씀) |
| `DEMO_MODE` | 기본 꺼짐 | 아래 "데모 모드" 참고 |
| `DB_PATH` | 선택 | SQLite 파일 위치. 비우면 `data/app.db` |

</details>

<details>
<summary><b>테스트</b></summary>

```bash
.venv/bin/python -m pytest -q      # 848 passed
```

실제 AI와 논문 API를 부르지 않고 임시 DB를 써요. 키가 없어도 돌아가고 `data/app.db`를 건드리지 않아요.

</details>

<details>
<summary><b>퀴즈 정답 검산 처리 규칙</b></summary>

본문을 만든 뒤 Groq가 **정답과 해설을 보지 않고** 객관식을 풀고, 표시된 정답과 비교해요.

`POST /api/materials → main.create_material() → llm.generate_json() → quiz_check.check_quiz() → db.save_material()`

| 검산 결과 | 처리 |
| --- | --- |
| 정답이 같음 | 그대로 저장해요 |
| 정답이 다름 | 그 문항을 빼고 저장해요. 빼면 3문항보다 적어질 때는 빼지 않고 "정답 확인 필요"를 붙여요 |
| Groq가 답을 하나로 못 고름 | "정답 확인 필요"를 붙여요 |
| Groq 실패, 키 없음 | 검산 없이 저장하고 퀴즈 화면에 알려요 |

- "정답 확인 필요" 문항은 틀려도 약점으로 기록하지 않아요.
- 빼기는 `app/config.py`의 `QUIZ_CHECK_DROP`이 정해요(지금 `True`). `False`면 빼지 않고 표시만 해요.
- 검산을 넣기 전에 만든 자료는 검산되지 않았어요.

</details>

<details>
<summary><b>평가 명령과 종료 코드</b></summary>

평가는 서버와 DB를 쓰지 않아요. 결과는 `eval/results/main/`에 있어요.

```bash
.venv/bin/python -m eval.run_eval generate --limit 2         # 2개만 시험 (실제 Gemini 호출)
.venv/bin/python -m eval.run_eval generate                   # 40개 생성. 끊기면 같은 명령으로 이어하기
.venv/bin/python -m eval.run_eval render-check               # 도식 검사 페이지 → 브라우저로 열고 결과 JSON 저장
.venv/bin/python -m eval.run_eval quiz-check --limit 2       # 2개만 퀴즈 검산 (실제 Groq 호출)
.venv/bin/python -m eval.run_eval quiz-check                 # 모두 검산. 이어하기 가능
.venv/bin/python -m eval.run_eval quiz-check --summary-only  # AI 호출 없이 검산 요약만 다시 쓰기
.venv/bin/python -m eval.run_eval report                     # 표와 그래프
```

- `quiz-check`는 만든 자료를 고치지 않고 `quiz_check/` 폴더에만 써요. 어긋난 문항은 `quiz_check/review.csv`에 모여요. 사람이 `verdict` 칸에 `오류맞음`/`잘못의심`/`애매함`을 적고 `--summary-only`를 실행하면 반영돼요.
- 평가 자료 원본은 고치지 않아서, 검산에서 찾은 오류(`T01_advanced_principled` 1번)가 그대로 있어요.
- `summary.md`의 "단순 전체/원칙 전체" 평균은 11쌍 기준이 아니라 성공한 자료 전체(단순 13개·원칙 13개)의 평균이에요. 위 "평가 결과 요약"의 수치는 `metrics.csv`에서 11쌍만 골라 다시 계산한 값이에요.
- 실제로 실행한 명령은 `generate`·`render-check`·`quiz-check`·`report`예요. `blind`·`claims`는 실행 기록이 없고 자동 테스트만 있어요.

| 종료 코드 | `generate` | `quiz-check` |
| --- | --- | --- |
| 0 | 모두 성공 | 모두 됨(`--limit`로 남긴 것은 괜찮아요) |
| 1 | 사용법·설정 오류(예: Gemini 키 없음, 이전 결과와 설정이 다름) | 사용법 오류, Groq 키 없음, 검산할 자료 없음 |
| 2 | 실패한 항목이 남음 | 실패한 항목이 남음 |
| 3 | 무료 한도(429)가 2개 항목 연속 → 멈춤 | Groq 무료 한도(429)가 2개 연속 → 멈춤 |
| 4 | 혼잡(503)·시간 초과가 3개 항목 연속 → 멈춤 | 없음 |

</details>

<details>
<summary><b>사람 채점 (선택)</b></summary>

이 프로젝트의 결과에는 사람 채점이 없어요. 궁금하면 직접 해 볼 수 있어요. 두 주제만 골라도 되고, 모든 칸을 채우지 않아도 돼요.

```bash
.venv/bin/python -m eval.run_eval blind --only T01,T07   # 1) 채점할 자료 만들기 (AI 호출 없음)
# 2) eval/results/main/blind/의 B01.md부터 읽고 eval/results/main/human_scoring.csv를 채워요
.venv/bin/python -m eval.run_eval report                 # 3) 표에 반영
```

| 열 | 적는 값 | 기준 |
| --- | --- | --- |
| `level_guess` | `입문` 또는 `심화` | 글만 보고 어느 수준용인지 맞혀요 |
| `level_fit` | 1~5 | 내가 고른 수준의 학습자에게 맞는 정도(1 전혀 안 맞음, 5 아주 잘 맞음). 교양 심화는 반론·비판·해석 차이를 다루는지 봐요 |
| `naturalness` | 1~5 | 한국어가 자연스러운 정도(1 읽기 힘듦, 5 사람이 쓴 글 같음) |
| `translationese_count` | 0 이상 정수 | 번역투·어색한 조사를 본 횟수 |
| `p1_background_link` | `예`/`아니오`/`해당없음` | 도입부가 학습자 배경과 이어지는지. 도입부가 없으면 `해당없음` |
| `p8_misconception` | 0~4 | 객관식 해설 중 오답의 오해를 짚은 개수 |
| `notes` | 자유 | 메모 |

- 학습자 배경은 가상 프로필이에요. 홀수 주제(T01, T03…)는 컴퓨터공학과 2학년, 짝수 주제(T02, T04…)는 웹 서비스 기획자 5년차예요.
- **점수는 사람이 직접 적어요.** AI는 점수를 채우지 않아요. 비운 칸은 평균에서 빠지고, 아무것도 채우지 않으면 `(미채점)`으로 나와요.
- `blind_key.csv`는 다 채점한 뒤에 여세요(어느 프롬프트로 만든 자료인지 적혀 있어요). 단순 자료는 구조가 달라 짐작될 수 있는 "부분 블라인드"예요.
- 다른 주제로 다시 만들려면 `--force`가 필요해요. 옛 채점표는 `.bak` 한 벌만 남으니 따로 복사해 두세요.
- 사실 정확도까지 보려면 `blind` 뒤에 `.venv/bin/python -m eval.run_eval claims --topics T01,T07`(실제 AI 호출)을 실행하고 `fact_claims.csv`의 `verdict`에 `맞음`/`틀림`/`확인불가`를 적어요.
- 채점자가 한 명이고 자료가 적으면 경향으로만 읽으세요.

</details>

<details>
<summary><b>데모 모드</b></summary>

코드는 있지만 **미리 만든 캐시는 제공하지 않아요.** 만들려면 아래를 실행하고 `.env`의 `DEMO_MODE=1`로 바꾼 뒤 서버를 다시 켜요(화면으로 확인하지는 않았어요).

```bash
.venv/bin/python -m app.demo from-eval --run main --items T01_beginner_principled
```

`python -m app.demo export`는 권장하지 않아요. 실제 프로필이 캐시 파일에 들어가고, DB 옆에 빈 `-wal`/`-shm` 파일이 생길 수 있어요.

</details>

<details>
<summary><b>자주 겪는 문제</b></summary>

| 증상 | 이유와 할 일 |
| --- | --- |
| Gemini 503(혼잡) | 앱은 2·4·8초 간격으로 3번 다시 시도한 뒤 Groq로 넘어가요. 자료에 "대체 모델" 뱃지가 붙어요 |
| Gemini 429(한도 초과) | 무료 한도가 모델별 하루 20회였어요(2026-12-02 오류 본문에서 확인). 앱과 평가가 같은 한도를 써요 |
| `.env`를 바꿨는데 그대로예요 | 서버를 다시 켜세요. `--reload`는 `.env` 변경을 알아채지 못해요 |
| 생성 중 "진행 상태를 찾을 수 없어요."가 나와요 | `--workers` 옵션을 쓰지 마세요. 진행 상태가 프로세스 메모리에 있어서 워커가 여러 개면 찾지 못해요 |
| 화면이 옛날 모습이에요 | 강력 새로고침(`Cmd+Shift+R`)을 해요 |
| 도식이 안 보여요 | 인터넷(CDN)이 막혔거나 도식 문법 오류예요. 본문은 그대로 읽을 수 있어요 |
| pip 설치가 실패해요(맥) | Homebrew Python이 시스템 libexpat을 불러와서예요. `DYLD_LIBRARY_PATH=…`를 붙이고, `.venv/bin/pip` 대신 `.venv/bin/python -m pip`를 써요. 근본 해결은 `brew reinstall python@3.14`예요(실행해 보지는 않음, 확인 필요) |

</details>
