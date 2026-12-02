"""평가 결과 파일 저장소 (5단계 설계 5.5·5.6절). DB를 쓰지 않는다.

eval/results/{run_id}/
  manifest.json, run_log.jsonl, items/{item_id}.json, ...
- 항목 파일은 {name}.tmp에 쓰고 os.replace → 도중에 멈춰도 반쪽 JSON이 남지 않는다.
- CSV는 utf-8-sig(BOM)로 쓰고 읽는다(맥 Numbers·Excel 한글).
"""

from __future__ import annotations

import csv
import json
import os
import shutil
from pathlib import Path
from typing import Iterable, Sequence

from pydantic import ValidationError

from eval.models import EvalItemResult, Manifest

CSV_ENCODING = "utf-8-sig"

# manifest에서 비교하는 칸(값이 다르면 이미 만든 결과와 섞이지 않게 멈춤). sleep_sec 같은 실행 옵션은 제외.
MANIFEST_COMPARE_FIELDS = (
    "gemini_model", "gemini_thinking_level", "temperature", "material_version",
    "principled_template_sha256", "simple_template_sha256", "profiles", "topics",
)


def atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


class LoadResult:
    """load() 결과: result(읽었으면), broken(파일은 있는데 못 읽음), runs(깨진 파일에서 건진 시도 수)."""

    __slots__ = ("result", "broken", "runs")

    def __init__(self, result: EvalItemResult | None, broken: bool = False, runs: int = 0):
        self.result = result
        self.broken = broken
        self.runs = runs


class ResultStore:
    def __init__(self, out_dir: Path | str):
        self.dir = Path(out_dir)
        self.items_dir = self.dir / "items"
        self.manifest_path = self.dir / "manifest.json"
        self.log_path = self.dir / "run_log.jsonl"

    # -- 항목 -------------------------------------------------------------
    def item_path(self, item_id: str) -> Path:
        return self.items_dir / f"{item_id}.json"

    def load(self, item_id: str) -> LoadResult:
        path = self.item_path(item_id)
        if not path.is_file():
            return LoadResult(None)
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            return LoadResult(None, broken=True)
        try:
            return LoadResult(EvalItemResult.model_validate_json(text))
        except (ValidationError, ValueError):
            runs = 0
            try:
                data = json.loads(text)
                if isinstance(data, dict) and isinstance(data.get("runs"), int):
                    runs = data["runs"]
            except ValueError:
                pass
            return LoadResult(None, broken=True, runs=runs)

    def write(self, result: EvalItemResult) -> Path:
        path = self.item_path(result.item_id)
        atomic_write_text(path, result.model_dump_json(indent=2))
        return path

    def load_all(self) -> list[EvalItemResult]:
        """읽을 수 있는 항목 전부(ok·failed). 깨진 파일은 빠진다."""
        out: list[EvalItemResult] = []
        if not self.items_dir.is_dir():
            return out
        for path in sorted(self.items_dir.glob("*.json")):
            lr = self.load(path.stem)
            if lr.result is not None:
                out.append(lr.result)
        return out

    def append_log(self, entry: dict) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        with open(self.log_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")

    # -- manifest ---------------------------------------------------------
    def read_manifest(self) -> Manifest | None:
        if not self.manifest_path.is_file():
            return None
        try:
            return Manifest.model_validate_json(self.manifest_path.read_text(encoding="utf-8"))
        except (ValidationError, ValueError, OSError):
            return None

    def ensure_manifest(self, current: Manifest, *, force: bool = False) -> list[str]:
        """manifest가 없으면 쓰고 []. 있고 비교 칸이 같으면 []. 다르면 차이 목록(force면 새로 쓰고 목록 반환)."""
        old = self.read_manifest()
        if old is None:
            atomic_write_text(self.manifest_path, current.model_dump_json(indent=2))
            return []
        diffs = []
        old_d = old.model_dump(mode="json")
        cur_d = current.model_dump(mode="json")
        for f in MANIFEST_COMPARE_FIELDS:
            if old_d.get(f) != cur_d.get(f):
                if isinstance(cur_d.get(f), (dict, list)):
                    diffs.append(f"{f}: 이전 값과 다름")
                else:
                    diffs.append(f"{f}: {old_d.get(f)!r} → {cur_d.get(f)!r}")
        if diffs and force:
            atomic_write_text(self.manifest_path, current.model_dump_json(indent=2))
        return diffs


# ---------------------------------------------------------------------------
# CSV 도우미
# ---------------------------------------------------------------------------
def write_csv(path: Path, header: Sequence[str], rows: Iterable[Sequence]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    try:
        with open(tmp, "w", encoding=CSV_ENCODING, newline="") as f:
            w = csv.writer(f)
            w.writerow(list(header))
            for r in rows:
                w.writerow(list(r))
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()


def append_csv_rows(path: Path, header: Sequence[str], rows: Iterable[Sequence]) -> None:
    """없으면 헤더(BOM 포함)부터 쓰고, 있으면 뒤에 붙인다(BOM은 처음 한 번만)."""
    new = not path.is_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding=CSV_ENCODING if new else "utf-8", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(list(header))
        for r in rows:
            w.writerow(list(r))


def read_csv(path: Path) -> list[dict[str, str]]:
    if not path.is_file():
        return []
    with open(path, encoding=CSV_ENCODING, newline="") as f:
        return [dict(r) for r in csv.DictReader(f)]


def backup(path: Path) -> Path | None:
    """--force일 때: 기존 파일을 {name}.bak으로 옮긴다(이미 .bak이 있으면 덮어씀)."""
    if not path.exists():
        return None
    bak = path.with_name(path.name + ".bak")
    shutil.move(str(path), str(bak))
    return bak
