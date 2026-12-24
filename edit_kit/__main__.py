"""python -m edit_kit <명령>"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import KitError, asr, pipeline
from .project import Project, list_presets


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="python -m edit_kit", description="어떤 영상이든 같은 구성으로 편집하는 키트")
    sub = ap.add_subparsers(dest="cmd", required=True, metavar="명령")

    def cmd(name: str, text: str, project: bool = True) -> argparse.ArgumentParser:
        p = sub.add_parser(name, help=text, description=text)
        if project:
            p.add_argument("project", type=Path, help="프로젝트 폴더")
        return p

    p = cmd("new", "프로젝트를 만들고 원본 영상을 넣는다")
    p.add_argument("videos", nargs="+", help="영상 경로. id를 정하려면 id=경로")
    p.add_argument("--preset", default="plain_talk", choices=list(list_presets()))
    p.add_argument("--name")
    p.add_argument("--title", default="", help="헤더 제목(원본마다 다르면 project.json에서 고친다)")
    p.add_argument("--badge", default="", help="헤더 왼쪽 라벨")
    p.add_argument("--language", default="ko")
    p.add_argument("--speakers", type=int, default=0, help="화자 수. 0=구분 안 함, -1=자동 추정")
    p = cmd("import", "이미 있는 전사/컷/자막 JSON을 가져온다")
    p.add_argument("--source", help="원본 id(기본: 첫 번째)")
    for name in ("transcript", "cuts", "segments"):
        p.add_argument(f"--{name}", type=Path)
    cmd("probe", "원본 해상도·길이를 다시 읽는다")
    p = cmd("transcribe", "말을 글로 옮긴다")
    p.add_argument("--engine", choices=["auto", "faster-whisper", "sherpa"])
    p.add_argument("--model")
    p.add_argument("--speakers", type=int)
    p.add_argument("--force", action="store_true")
    p = cmd("plan", "긴 무음을 뺀 컷을 제안한다")
    p.add_argument("--force", action="store_true")
    p = cmd("subtitle", "컷에 맞춰 자막을 만든다")
    p.add_argument("--output")
    p.add_argument("--force", action="store_true", help="손으로 고친 자막도 다시 만든다")
    cmd("qa", "자막 규격과 영상 길이를 검사한다")
    p = cmd("render", "영상을 만든다")
    p.add_argument("--output")
    p.add_argument("--preview", help="쉼표로 구분한 cut_id만 04_output/preview.mp4로")
    p = cmd("studio", "컷 검수 화면을 연다")
    p.add_argument("--source")
    p.add_argument("--port", type=int, default=8765)
    p = cmd("run", "전사부터 렌더까지 이어서 한다")
    p.add_argument("--until", default="render", choices=pipeline.STEPS)
    p.add_argument("--force", action="store_true", help="전사와 컷도 다시 만든다")
    p.add_argument("--allow-qa-fail", action="store_true")
    cmd("status", "진행 상태와 다음 단계를 보여 준다")
    cmd("presets", "프리셋 목록", project=False)
    p = cmd("models", "sherpa-onnx 모델을 내려받는다", project=False)
    p.add_argument("names", nargs="*", default=["turbo", "vad"], help=f"{', '.join(asr.MODELS)} (기본: turbo vad)")
    return ap


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):  # Windows 콘솔의 cp949에서도 한글이 깨지지 않게
        stream.reconfigure(encoding="utf-8", errors="replace")
    a = parser().parse_args(argv)
    try:
        if a.cmd == "presets":
            result: object = list_presets()
        elif a.cmd == "models":
            unknown = set(a.names) - set(asr.MODELS)
            if unknown:
                raise KitError(f"모르는 모델입니다: {sorted(unknown)}")
            result = {n: str(asr.need_model(n, download=True)) for n in a.names}
        elif a.cmd == "new":
            videos = []
            for v in a.videos:  # "clip3=경로" 또는 "경로"
                head, eq, tail = v.partition("=")
                videos.append((head, Path(tail)) if eq and head.isidentifier() and not Path(v).exists() else (None, Path(v)))
            pr = pipeline.create(a.project, videos, a.name, a.preset, a.language, a.title, a.badge, a.speakers)
            result = pipeline.status(pr)
        else:
            pr = Project(a.project)
            if a.cmd == "import":
                result = pipeline.import_data(pr, a.transcript, a.cuts, a.segments, a.source)
            elif a.cmd == "transcribe":
                result = pipeline.transcribe(pr, a.engine, a.model, a.speakers, a.force)
            elif a.cmd == "plan":
                result = pipeline.plan(pr, a.force)
            elif a.cmd == "subtitle":
                result = pipeline.build_subtitles(pr, a.output, a.force)
            elif a.cmd == "render":
                result = pipeline.render(pr, a.output, a.preview.split(",") if a.preview else None)
            elif a.cmd == "run":
                result = pipeline.run(pr, a.until, a.force, a.allow_qa_fail)
            elif a.cmd == "studio":
                result = pipeline.studio(pr, a.source, a.port)
            else:
                result = {"probe": pipeline.probe, "qa": pipeline.qa, "status": pipeline.status}[a.cmd](pr)
    except KitError as e:
        print(f"오류: {e}", file=sys.stderr)
        return 1
    if result is not None:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    return 2 if isinstance(result, dict) and result.get("ok") is False else 0


if __name__ == "__main__":
    raise SystemExit(main())
