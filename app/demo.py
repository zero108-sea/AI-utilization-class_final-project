"""데모 모드 캐시 (5단계 설계 7.1절).

- demo/cache/*.json 파일 하나 = 미리 만든 자료 하나(DemoCacheFile).
- DemoCache.match(): 주제·세부 범위(normalize_key)·분량·관련 논문 4개가 같은 캐시를 고른다.
  같은 것이 여럿이면 프로필 수준이 같은 것 → 없으면 created_at 최근 것 (D5-11).
- 캐시 만들기(사용자가 직접 실행):
    python -m app.demo from-eval --run main --items T01_beginner_principled,T08_beginner_principled  (권장)
    python -m app.demo export --ids 12,15   (비권장: 실제 프로필이 캐시 파일에 들어감, D5-19)
    python -m app.demo list
- export는 실제 DB를 읽기 전용(sqlite URI mode=ro)으로만 연다. app.db 모듈은 쓰지 않는다.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sqlite3
import sys
from pathlib import Path
from typing import Iterable, Sequence
from urllib.parse import quote

from pydantic import ValidationError

from app.concepts import normalize_key
from app.config import DEMO_CACHE_DIR, PROJECT_ROOT
from app.schemas import (
    DemoCacheFile,
    DemoEntryInfo,
    DemoHit,
    DemoInfo,
    DemoKey,
    DemoSource,
    LearnerProfile,
    LLMMeta,
    Material,
    MaterialRequest,
    PaperSearchInfo,
    PromptBlock,
)

logger = logging.getLogger("app.demo")

MSG_DEMO_ON = "데모 모드예요. 아래 주제는 미리 만든 자료를 바로 불러와요. 다른 주제는 평소처럼 AI가 만들어요."
MSG_DEMO_EMPTY = "데모 모드인데 미리 만든 자료가 없어요. README의 '데모 캐시 만들기'를 따라 해 주세요."
MSG_PREVIEW_HIT = "데모 모드: 미리 만든 자료의 프롬프트예요 ({date}에 만든 프로필 기준)."
MSG_CREATE_HIT = "데모 모드: 미리 만든 자료를 불러왔어요."
MSG_MISS = "캐시에 없는 주제라 평소처럼 AI가 만들어요."
MSG_EXPORT_WARNING = "주의: 실제 프로필이 캐시 파일에 들어가요. 공개 저장소라면 from-eval을 쓰세요."

EXPORT_SQL = """SELECT id, title, topic, scope, length, level, include_papers, profile_json, material_json,
       llm_meta_json, prompt_text, prompt_blocks_json, created_at
  FROM materials WHERE id = ?"""


def demo_papers_note(info: PaperSearchInfo | None) -> str:
    """진행 상태 papers_note (데모 캐시)."""
    if info is not None and info.status == "ok":
        return f"논문 {info.count}편 (데모 캐시)"
    return "데모 캐시: 인용 없이 만든 자료예요"


def hit_info(slug: str, cached: DemoCacheFile, message: str) -> DemoHit:
    return DemoHit(hit=True, slug=slug, level=cached.key.level, message=message)


def miss_info() -> DemoHit:
    return DemoHit(hit=False, slug=None, level=None, message=MSG_MISS)


# ---------------------------------------------------------------------------
# 캐시 읽기·맞추기
# ---------------------------------------------------------------------------
class DemoCache:
    """폴더의 캐시 파일을 한 번 읽어 둔다. 깨진 파일은 invalid_files에 이름만 남긴다."""

    def __init__(self, directory: Path | str = DEMO_CACHE_DIR):
        self.dir = Path(directory)
        self.entries: list[tuple[str, DemoCacheFile]] = []
        self.invalid_files: list[str] = []
        if not self.dir.is_dir():
            return
        for path in sorted(self.dir.glob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"), strict=False)
                cached = DemoCacheFile.model_validate(data)
            except (OSError, ValueError, ValidationError) as exc:
                # 사유는 로그에만(본문·경로 전체는 넣지 않음)
                logger.warning("데모 캐시 파일을 읽지 못함 file=%s reason=%s", path.name, type(exc).__name__)
                self.invalid_files.append(path.name)
                continue
            self.entries.append((path.stem, cached))

    def info(self, enabled: bool = True) -> DemoInfo:
        if not enabled:
            return DemoInfo(enabled=False, entries=[], invalid_files=[], message="")
        items = [
            DemoEntryInfo(slug=slug, topic=c.key.topic, scope=c.key.scope, length=c.key.length,
                          level=c.key.level, include_papers=c.key.include_papers,
                          title=c.material.title, model=c.llm.model, created_at=c.created_at)
            for slug, c in self.entries
        ]
        items.sort(key=lambda e: (e.created_at, e.slug), reverse=True)
        return DemoInfo(enabled=True, entries=items, invalid_files=list(self.invalid_files),
                        message=MSG_DEMO_ON if items else MSG_DEMO_EMPTY)

    def match_entry(self, req: MaterialRequest, profile_level: str) -> tuple[str, DemoCacheFile] | None:
        """(slug, 캐시) 또는 None. 4개 키 일치 → 수준 같은 것 우선 → created_at 최근."""
        t, s = normalize_key(req.topic), normalize_key(req.scope)
        same = [(slug, c) for slug, c in self.entries
                if normalize_key(c.key.topic) == t and normalize_key(c.key.scope) == s
                and c.key.length == req.length and c.key.include_papers == req.include_papers]
        if not same:
            return None
        same.sort(key=lambda e: (e[1].key.level == profile_level, e[1].created_at, e[0]), reverse=True)
        return same[0]

    def match(self, req: MaterialRequest, profile_level: str) -> DemoCacheFile | None:
        found = self.match_entry(req, profile_level)
        return found[1] if found else None


# ---------------------------------------------------------------------------
# 캐시 만들기
# ---------------------------------------------------------------------------
def _write_cache(cached: DemoCacheFile, path: Path, force: bool) -> bool:
    """tmp에 쓰고 os.replace. 이미 있으면 force일 때만 덮어씀. 썼으면 True."""
    if path.exists() and not force:
        print(f"{path.name}이 이미 있어서 건너뛰어요(--force면 덮어써요).")
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.write_text(cached.model_dump_json(indent=2), encoding="utf-8")
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()
    return True


def _papers_from_references(material: Material, include_papers: bool) -> PaperSearchInfo | None:
    """db 출처: 초록은 DB에 없으므로 references로 요약을 만든다(설계 7.1절)."""
    n = len(material.references)
    if n:
        return PaperSearchInfo(status="ok", count=n, papers=[],
                               message=f"데모 캐시: 논문 {n}편(저장된 참고문헌)")
    if include_papers:
        return PaperSearchInfo(status="empty", count=0, papers=[],
                               message="데모 캐시: 인용 없이 만든 자료예요")
    return None


def _ro_uri(db_path: Path) -> str:
    return "file:" + quote(str(db_path.resolve()), safe="/") + "?mode=ro"


def export_from_db(db_path: Path | str, ids: Sequence[int], out_dir: Path | str = DEMO_CACHE_DIR,
                   *, force: bool = False) -> list[Path]:
    """실제(또는 임시) DB에서 자료를 읽기 전용으로 꺼내 db-{id}.json을 만든다.

    DB 파일이 없으면 FileNotFoundError. 없는 id·검증 실패 id는 알리고 건너뛴다.
    고친 문단·질문·퀴즈 기록은 가져오지 않는다(material_json 원본만).
    """
    db_path = Path(db_path)
    out = Path(out_dir)
    if not db_path.is_file():
        raise FileNotFoundError(str(db_path))
    written: list[Path] = []
    conn = sqlite3.connect(_ro_uri(db_path), uri=True)
    conn.row_factory = sqlite3.Row
    try:
        for mid in ids:
            row = conn.execute(EXPORT_SQL, (int(mid),)).fetchone()
            if row is None:
                print(f"id {mid}를 찾지 못했어요.")
                continue
            try:
                material = Material.model_validate_json(row["material_json"])
                profile = LearnerProfile.model_validate_json(row["profile_json"])
                meta = LLMMeta.model_validate_json(row["llm_meta_json"])
                blocks = [PromptBlock.model_validate(b) for b in json.loads(row["prompt_blocks_json"])]
                include_papers = bool(row["include_papers"])
                cached = DemoCacheFile(
                    key=DemoKey(topic=row["topic"], scope=row["scope"] or "", length=row["length"],
                                level=row["level"], include_papers=include_papers),
                    created_at=row["created_at"],
                    source=DemoSource(type="db", ref=str(row["id"])),
                    profile=profile,
                    prompt_text=row["prompt_text"],
                    prompt_blocks=blocks,
                    papers=_papers_from_references(material, include_papers),
                    material=material,
                    llm=meta.model_copy(update={"demo_cached": False}),
                )
            except (ValidationError, ValueError) as exc:
                print(f"id {mid}는 저장된 자료 형식이 맞지 않아 건너뛰어요({type(exc).__name__}).")
                continue
            path = out / f"db-{row['id']}.json"
            if _write_cache(cached, path, force):
                written.append(path)
    finally:
        conn.close()
    return written


def _split_blocks(full_text: str, built_blocks: list[PromptBlock]) -> list[PromptBlock]:
    """저장된 프롬프트 전문을 4블록으로 나눈다(제목 줄 '## [제목]' 기준)."""
    titles = [b.title for b in built_blocks]
    heads = [f"## [{t}]\n" for t in titles]
    positions = []
    start = 0
    for h in heads:
        i = full_text.find(h, start)
        if i < 0:
            raise ValueError("프롬프트에서 블록 제목을 찾지 못함")
        positions.append(i)
        start = i + len(h)
    out = []
    for k, (b, h, pos) in enumerate(zip(built_blocks, heads, positions)):
        end = positions[k + 1] if k + 1 < len(positions) else len(full_text)
        text = full_text[pos + len(h):end]
        if k + 1 < len(positions):
            text = text[:-2] if text.endswith("\n\n") else text
        out.append(PromptBlock(key=b.key, title=b.title, text=text))
    return out


def export_from_eval(results_dir: Path | str, item_ids: Iterable[str],
                     out_dir: Path | str = DEMO_CACHE_DIR, *, force: bool = False) -> list[Path]:
    """평가 결과(items/{id}.json)에서 원칙·ok 항목만 eval-{id}.json 캐시로 만든다.

    프로필은 평가용 가상 프로필(개인정보 없음, D5-19). 논문 없이 만든 자료라 include_papers=false.
    """
    from app import prompts  # 순환 방지용 지연 import
    from eval.models import EvalItemResult
    from eval.topics import profile_for

    results_dir = Path(results_dir)
    out = Path(out_dir)
    written: list[Path] = []
    for item_id in item_ids:
        item_id = item_id.strip()
        if not item_id:
            continue
        path_in = results_dir / "items" / f"{item_id}.json"
        try:
            res = EvalItemResult.model_validate_json(path_in.read_text(encoding="utf-8"))
        except FileNotFoundError:
            print(f"{item_id}: 평가 결과 파일이 없어요.")
            continue
        except (ValidationError, ValueError) as exc:
            print(f"{item_id}: 평가 결과 파일을 읽지 못했어요({type(exc).__name__}).")
            continue
        if res.variant != "principled":
            print(f"{item_id}: 단순 프롬프트 자료는 데모 캐시로 쓸 수 없어요(원칙 항목만).")
            continue
        if res.status != "ok" or res.material is None or res.llm is None:
            print(f"{item_id}: 생성에 성공한 항목이 아니라 건너뛰어요.")
            continue
        try:
            material = Material.model_validate(res.material)
            profile = profile_for(res)
            req = MaterialRequest(topic=res.topic, scope=res.scope, length="normal", include_papers=False)
            built = prompts.build_prompt(req, profile, [], papers=None)
            if built.full_text == res.prompt_text:
                blocks = built.blocks
            else:  # 템플릿이 바뀐 뒤라도 실제로 보낸 전문을 블록으로 나눠 쓴다
                blocks = _split_blocks(res.prompt_text, built.blocks)
            cached = DemoCacheFile(
                key=DemoKey(topic=res.topic, scope=res.scope, length="normal", level=res.level,
                            include_papers=False),
                created_at=res.finished_at,
                source=DemoSource(type="eval", ref=res.item_id),
                profile=profile,
                prompt_text=res.prompt_text,
                prompt_blocks=blocks,
                papers=None,
                material=material,
                llm=res.llm.model_copy(update={"demo_cached": False}),
            )
        except (ValidationError, ValueError) as exc:
            print(f"{item_id}: 캐시로 바꾸지 못했어요({type(exc).__name__}).")
            continue
        path = out / f"eval-{item_id}.json"
        if _write_cache(cached, path, force):
            written.append(path)
    return written


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def _parse_ids(text: str) -> list[int]:
    ids = []
    for part in text.split(","):
        part = part.strip()
        if part:
            ids.append(int(part))
    return ids


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.demo", description="데모 캐시 만들기·보기")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_list = sub.add_parser("list", help="지금 캐시 목록")
    p_list.add_argument("--dir", default=str(DEMO_CACHE_DIR))

    p_exp = sub.add_parser("export", help="(비권장) 앱 DB의 자료를 캐시로. 실제 프로필이 들어가요")
    p_exp.add_argument("--ids", required=True, help="materials id, 쉼표로 구분 (예: 12,15)")
    p_exp.add_argument("--db", default=None, help="DB 파일 (기본: .env의 DB_PATH 또는 data/app.db)")
    p_exp.add_argument("--out", default=str(DEMO_CACHE_DIR))
    p_exp.add_argument("--force", action="store_true")

    p_eval = sub.add_parser("from-eval", help="(권장) 평가 결과의 원칙 자료를 캐시로")
    p_eval.add_argument("--run", default="main", help="평가 실행 id (eval/results/{run})")
    p_eval.add_argument("--items", required=True, help="item_id, 쉼표로 구분 (예: T01_beginner_principled)")
    p_eval.add_argument("--out", default=str(DEMO_CACHE_DIR))
    p_eval.add_argument("--force", action="store_true")

    args = parser.parse_args(argv)

    if args.cmd == "list":
        cache = DemoCache(args.dir)
        info = cache.info(True)
        if not info.entries:
            print("캐시가 비어 있어요.")
        for e in info.entries:
            print(f"{e.slug}  {e.title}  주제={e.topic}  범위={e.scope or '-'}  분량={e.length}  "
                  f"수준={e.level}  논문={'켬' if e.include_papers else '끔'}  모델={e.model}")
        if info.invalid_files:
            print("읽지 못한 파일: " + ", ".join(info.invalid_files))
        return 0

    if args.cmd == "export":
        print(MSG_EXPORT_WARNING)
        try:
            ids = _parse_ids(args.ids)
        except ValueError:
            print("--ids는 숫자를 쉼표로 구분해 주세요 (예: 12,15).")
            return 1
        if args.db:
            db_path = Path(args.db).expanduser()
            if not db_path.is_absolute():
                db_path = PROJECT_ROOT / db_path
        else:
            from app.config import get_settings
            db_path = get_settings().db_path
        try:
            written = export_from_db(db_path, ids, args.out, force=args.force)
        except FileNotFoundError:
            print(f"DB 파일이 없어요: {db_path}")
            return 1
        except sqlite3.Error as exc:
            print(f"DB를 읽기 전용으로 열지 못했어요: {type(exc).__name__}: {exc}")
            return 1
        for p in written:
            print(f"만듦: {p}")
        return 0

    if args.cmd == "from-eval":
        results_dir = PROJECT_ROOT / "eval" / "results" / args.run
        items = [s for s in args.items.split(",") if s.strip()]
        written = export_from_eval(results_dir, items, args.out, force=args.force)
        for p in written:
            print(f"만듦: {p}")
        return 0 if written or not items else 2
    return 1


if __name__ == "__main__":
    sys.exit(main())
