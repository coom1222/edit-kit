"""edit_kit MCP 서버(stdio). Claude Code, Antigravity, Codex가 같은 편집 단계를 도구로 부른다.

환경 변수
  EDIT_KIT_ROOT         프로젝트를 만들고 읽을 폴더. 이 밖의 경로는 거부한다(필수)
  EDIT_KIT_MEDIA_ROOTS  원본 영상을 읽어도 되는 추가 폴더. 여러 개면 OS 경로 구분자(Windows ;, 그 외 :)로 나눈다
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from contextlib import redirect_stdout
from functools import wraps
from pathlib import Path

KIT = Path(__file__).resolve().parent
sys.path.insert(0, str(KIT))

try:
    from mcp.server.mcpserver import MCPServer as Server  # mcp 2.x
    from mcp.server.mcpserver.exceptions import ToolError
except ImportError:
    from mcp.server.fastmcp import FastMCP as Server  # mcp 1.x
    from mcp.server.fastmcp.exceptions import ToolError

from edit_kit import KitError, pipeline  # noqa: E402
from edit_kit.project import Project, inside, list_presets, read_json  # noqa: E402

if not os.environ.get("EDIT_KIT_ROOT"):
    sys.exit("EDIT_KIT_ROOT 환경 변수에 작업 폴더를 지정하세요.")
ROOT = Path(os.environ["EDIT_KIT_ROOT"]).expanduser().resolve()
MEDIA = [Path(p).expanduser().resolve() for p in os.environ.get("EDIT_KIT_MEDIA_ROOTS", "").split(os.pathsep) if p]
ROOT.mkdir(parents=True, exist_ok=True)

server = Server("edit-kit", instructions=(
    "영상 편집 키트. 순서: create_project -> transcribe -> (전사 교정) -> propose_cuts -> get_cuts/set_cuts -> "
    "build_subtitles -> validate -> render. 오래 걸리는 작업은 running을 돌려주니 status로 확인한다. "
    "전사문 교정은 02_subtitle/transcript.json의 text를 고친다. 자세한 규칙은 skills/edit-any-video/SKILL.md."))
jobs: dict[str, tuple[str, subprocess.Popen, Path]] = {}


def tool(fn):
    """KitError는 모델이 읽을 수 있는 오류로 바꾸고, print가 stdio 통신을 깨지 않게 막는다."""
    @wraps(fn)
    def safe(*args, **kwargs):
        try:
            with redirect_stdout(sys.stderr):
                return fn(*args, **kwargs)
        except KitError as e:
            raise ToolError(str(e)) from None
    return server.tool()(safe)


def open_project(project: str) -> Project:
    root = inside(ROOT / project, ROOT)
    running = jobs.get(str(root))
    if running and running[1].poll() is None:
        raise KitError(f"{running[0]} 작업이 아직 실행 중입니다. status로 확인하세요.")
    return Project(root)


def start_job(pr: Project, step: str, args: list[str], wait_sec: int) -> dict:
    """CLI를 별도 프로세스로 돌린다. 클라이언트의 도구 제한 시간에 걸리지 않게 wait_sec만 기다린다."""
    log = pr.report(f"job_{step}.log")
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("w", encoding="utf-8") as f:
        proc = subprocess.Popen([sys.executable, "-m", "edit_kit", step, str(pr.root), *args], cwd=KIT,
                                stdin=subprocess.DEVNULL, stdout=f, stderr=subprocess.STDOUT, env={**os.environ, "PYTHONUTF8": "1"})
    jobs[str(pr.root)] = (step, proc, log)
    try:
        proc.wait(timeout=max(0, min(wait_sec, 600)))
    except subprocess.TimeoutExpired:
        pass
    return job_state(pr.root)


def job_state(root: Path) -> dict:
    if str(root) not in jobs:
        return {"state": "none"}
    step, proc, log = jobs[str(root)]
    code = proc.poll()
    state = "running" if code is None else "done" if code == 0 else "failed"
    return {"step": step, "state": state, "log": log.read_text(encoding="utf-8", errors="replace")[-1500:]}


@tool
def presets() -> dict:
    """쓸 수 있는 프리셋 이름과 설명."""
    return list_presets()


@tool
def create_project(project: str, videos: list[str], preset: str = "plain_talk", language: str = "ko",
                   title: str = "", badge: str = "", speakers: int = 0) -> dict:
    """새 프로젝트를 만든다. project는 작업 폴더 기준 이름, videos는 원본 경로. speakers: 0=구분 안 함, -1=자동."""
    paths = [(None, inside(ROOT / v, ROOT, *MEDIA)) for v in videos]
    return pipeline.status(pipeline.create(inside(ROOT / project, ROOT), paths, None, preset, language, title, badge, speakers))


@tool
def probe(project: str) -> list[dict]:
    """원본의 해상도, 길이, 코덱."""
    return pipeline.probe(open_project(project))


@tool
def transcribe(project: str, engine: str = "auto", model: str = "turbo", force: bool = False, wait_sec: int = 45) -> dict:
    """전사한다. running이면 status로 끝났는지 확인한다."""
    if engine not in ("auto", "faster-whisper", "sherpa") or model.startswith("-"):
        raise KitError("engine 또는 model 값이 잘못됐습니다.")
    args = ["--engine", engine, "--model", model] + (["--force"] if force else [])
    return start_job(open_project(project), "transcribe", args, wait_sec)


@tool
def get_transcript(project: str, source: str | None = None, start: float = 0, end: float = 600) -> dict:
    """전사 세그먼트(id, 시간, 화자, 문장)를 구간으로 읽는다."""
    pr = open_project(project)
    segs = read_json(pr.transcript_path(pr.source(source)["id"]))["segments"]
    keys = ("id", "start", "end", "speaker_role", "speaker", "text")
    return {"total": len(segs), "segments": [{k: s[k] for k in keys if k in s} for s in segs if start <= s["start"] < end]}


@tool
def correct_transcript(project: str, edits: list[dict] | None = None, source: str | None = None,
                       terms: list[list[str]] | None = None) -> dict:
    """전사를 고친다. edits: [{"id": 3, "text": "바른 문장", "speaker_role": "CLIENT"}]. 번역은 text_ko처럼 넣는다.
    terms: [["완즈", "완드"]]처럼 되풀이되는 오인식을 모든 원본에서 한 번에 바꾼다."""
    pr = open_project(project)
    return {**(pipeline.add_terms(pr, terms) if terms else {}), **pipeline.correct_transcript(pr, edits or [], source)}


@tool
def propose_cuts(project: str, force: bool = False) -> dict:
    """긴 무음을 뺀 컷을 제안한다. 이미 있으면 force 없이는 덮지 않는다."""
    return pipeline.plan(open_project(project), force)


@tool
def get_cuts(project: str) -> dict:
    """cuts.json 전체."""
    return read_json(open_project(project).cuts_path)


@tool
def set_cuts(project: str, cuts: list[dict]) -> dict:
    """컷 목록을 통째로 바꾼다. 각 컷: cut_id, clip_id, start, end(원본 초), title, selected."""
    pr = open_project(project)
    old = read_json(pr.cuts_path) if pr.cuts_path.exists() else {}
    return pipeline.set_cuts(pr, {**old, "cuts": cuts})


@tool
def build_subtitles(project: str, force: bool = False) -> list[dict]:
    """컷에 맞춰 자막 JSON과 SRT를 만든다. 컷이나 전사를 고친 뒤에는 다시 실행한다."""
    return pipeline.build_subtitles(open_project(project), None, force)


@tool
def validate(project: str) -> dict:
    """자막 규격(글자 수, 줄 수, 읽기 속도, 겹침)과 영상 길이를 검사한다."""
    return pipeline.qa(open_project(project))


@tool
def render(project: str, preview_cuts: list[str] | None = None, wait_sec: int = 45) -> dict:
    """영상을 만든다. preview_cuts에 cut_id를 주면 그 컷만 preview.mp4로 만든다."""
    args = [f"--preview={','.join(preview_cuts)}"] if preview_cuts else []
    return start_job(open_project(project), "render", args, wait_sec)


@tool
def status(project: str) -> dict:
    """진행 상태, 다음 단계, 실행 중인 작업."""
    root = inside(ROOT / project, ROOT)
    return {**pipeline.status(Project(root)), "job": job_state(root)}


if __name__ == "__main__":
    server.run()
