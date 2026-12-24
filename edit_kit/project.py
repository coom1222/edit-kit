"""project.json / 프리셋 / 데이터 파일 읽기·쓰기와 경로 검사."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from . import KIT_ROOT, KitError

FOLDERS = ("01_source", "02_subtitle", "03_edit", "04_output", "05_report")
PRESET_DIR = KIT_ROOT / "presets"
SCHEMA = KIT_ROOT / "schema" / "project.schema.json"


def read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        raise KitError(f"파일이 없습니다: {path}") from None
    except json.JSONDecodeError as e:
        raise KitError(f"JSON 문법 오류: {path} ({e})") from None


def write_json(path: Path, data: Any) -> None:
    write_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def write_text(path: Path, text: str) -> None:
    """임시 파일에 쓴 뒤 교체한다. OS와 무관하게 UTF-8, LF. 내용이 같으면 수정 시각을 남기려고 건너뛴다."""
    if path.exists() and path.read_bytes() == text.encode("utf-8"):
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    os.replace(tmp, path)


def inside(path: Path | str, *roots: Path) -> Path:
    """path가 roots 중 하나의 안쪽일 때만 실제 경로를 돌려준다(.. 와 심볼릭 링크 포함 검사)."""
    real = Path(path).expanduser().resolve()
    if not any(real.is_relative_to(Path(r).resolve()) for r in roots):
        raise KitError(f"허용된 폴더 밖의 경로입니다: {path}")
    return real


def deep_merge(base: dict, over: dict) -> dict:
    """dict는 합치고, 리스트와 값은 over가 이긴다."""
    out = dict(base)
    for k, v in over.items():
        out[k] = deep_merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


_TYPES = {"object": dict, "array": list, "string": str, "boolean": bool, "integer": int,
          "number": (int, float), "null": type(None)}


def check_schema(value: Any, schema: dict, where: str = "project") -> list[str]:
    """project.schema.json에 쓰인 키워드만 처리하는 작은 검사기(추가 의존성 없음)."""
    types = schema.get("type")
    if types:
        names = [types] if isinstance(types, str) else types
        ok = any(isinstance(value, _TYPES[t]) and not (isinstance(value, bool) and t in ("integer", "number"))
                 for t in names)
        if not ok:
            return [f"{where}: {'/'.join(names)} 타입이어야 합니다"]
    errs: list[str] = []
    if "enum" in schema and value not in schema["enum"]:
        errs.append(f"{where}: {schema['enum']} 중 하나여야 합니다")
    if isinstance(value, str) and "pattern" in schema and not re.search(schema["pattern"], value):
        errs.append(f"{where}: 형식이 맞지 않습니다 ({value!r})")
    if isinstance(value, list):
        if len(value) < schema.get("minItems", 0):
            errs.append(f"{where}: 최소 {schema['minItems']}개가 필요합니다")
        for i, v in enumerate(value):
            errs += check_schema(v, schema.get("items", {}), f"{where}[{i}]")
    if isinstance(value, dict):
        props, extra = schema.get("properties", {}), schema.get("additionalProperties", True)
        errs += [f"{where}.{k}: 필수 항목입니다" for k in schema.get("required", []) if k not in value]
        for k, v in value.items():
            if k in props:
                errs += check_schema(v, props[k], f"{where}.{k}")
            elif extra is False:
                errs.append(f"{where}.{k}: 알 수 없는 항목입니다")
            elif isinstance(extra, dict):
                errs += check_schema(v, extra, f"{where}.{k}")
    return errs


def list_presets() -> dict[str, str]:
    return {p.stem: read_json(p).get("description", "") for p in sorted(PRESET_DIR.glob("[!_]*.json"))}


def load_preset(name: str, overrides: dict | None = None) -> dict:
    if name not in list_presets():
        raise KitError(f"프리셋이 없습니다: {name} (가능: {', '.join(list_presets())})")
    merged = deep_merge(read_json(PRESET_DIR / "_base.json"), read_json(PRESET_DIR / f"{name}.json"))
    return deep_merge(merged, overrides or {})


class Project:
    """프로젝트 폴더 하나. 모든 파일 위치는 여기서만 정한다."""

    def __init__(self, root: Path | str):
        self.root = Path(root).resolve()
        self.data: dict = read_json(self.root / "project.json")
        errs = check_schema(self.data, read_json(SCHEMA))
        ids = [s.get("id") for s in self.data.get("sources", []) if isinstance(s, dict)]
        if len(ids) != len(set(ids)):
            errs.append("project.sources: id가 중복됩니다")
        if errs:
            raise KitError("project.json 오류\n- " + "\n- ".join(errs))
        self.preset = load_preset(self.data["preset"], self.data.get("overrides"))
        roles = {r["id"]: r for r in self.preset["roles"]}
        for rid, change in self.data.get("roles", {}).items():
            roles[rid] = {"color": "#FFFFFF", "prefix": "", "label": rid, **roles.get(rid, {}), **change, "id": rid}
        self.roles: dict[str, dict] = roles
        self.sources: list[dict] = self.data["sources"]
        self.lang: str = self.data.get("subtitle_language") or self.data.get("language", "ko")

    @property
    def default_role(self) -> str:
        return next(iter(self.roles))

    @property
    def limits(self) -> dict:
        table = self.preset["subtitle_limits"]
        return table.get(self.lang, table["default"])

    def save(self) -> None:
        write_json(self.root / "project.json", self.data)

    def source(self, sid: str | None) -> dict:
        """clip_id가 없는 옛 cuts.json은 첫 번째 원본으로 본다."""
        if sid is None:
            return self.sources[0]
        for s in self.sources:
            if s["id"] == sid:
                return s
        raise KitError(f"원본 id가 없습니다: {sid} (가능: {[s['id'] for s in self.sources]})")

    def source_path(self, src: dict) -> Path:
        path = inside(self.root / src["path"], self.root)
        if not path.exists():
            raise KitError(f"원본 영상이 없습니다: {path}")
        return path

    def transcript_path(self, sid: str) -> Path:
        # 원본이 하나면 tools/cut_reviewer.py가 읽는 이름을 쓴다.
        name = "transcript.json" if len(self.sources) == 1 else f"{sid}_transcript.json"
        return self.root / "02_subtitle" / name

    @property
    def cuts_path(self) -> Path:
        return self.root / "03_edit" / "cuts.json"

    def output(self, oid: str | None = None) -> dict:
        outs = self.data["outputs"]
        for o in outs:
            if oid is None or o["id"] == oid:
                return o
        raise KitError(f"출력 id가 없습니다: {oid} (가능: {[o['id'] for o in outs]})")

    def segments_path(self, out: dict) -> Path:
        first = out["id"] == self.data["outputs"][0]["id"]
        return self.root / "03_edit" / ("remapped_segments.json" if first else f"remapped_{out['id']}.json")

    def srt_path(self, out: dict) -> Path:
        return self.root / "02_subtitle" / f"{out['id']}_{self.lang.upper()}_cut.srt"

    def video_path(self, out: dict) -> Path:
        return self.root / "04_output" / out["file"]

    def report(self, name: str) -> Path:
        return self.root / "05_report" / name
