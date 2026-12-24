"""단계별 작업. CLI(__main__.py)와 MCP 서버(mcp_server.py)가 같은 함수를 부른다."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from . import KIT_ROOT, TOOLS_DIR, KitError, asr, media, render as renderer, subtitle, timeline
from .project import FOLDERS, Project, load_preset, read_json, write_json, write_text

STEPS = ("transcribe", "plan", "subtitle", "qa", "render")


@contextmanager
def timed(project: Project, step: str):
    """걸린 시간을 05_report/timings.json에 쌓는다."""
    entry = {"step": step, "started_at": datetime.now().isoformat(timespec="seconds")}
    t0 = time.perf_counter()
    try:
        yield entry
        entry["ok"] = entry.get("ok", True)
    except BaseException:
        entry["ok"] = False
        raise
    finally:
        entry["sec"] = round(time.perf_counter() - t0, 2)
        path = project.report("timings.json")
        log = read_json(path) if path.exists() else []
        write_json(path, [*log, entry])


# ---------- 준비 ----------

def create(root: Path, videos: list[tuple[str | None, Path]], name: str | None = None, preset: str = "plain_talk",
           language: str = "ko", title: str = "", badge: str = "", speakers: int = 0) -> Project:
    """프로젝트 폴더를 만들고 원본을 넣는다. videos는 (id 또는 None, 경로)."""
    root = Path(root).resolve()
    if (root / "project.json").exists():
        raise KitError(f"이미 프로젝트가 있습니다: {root}")
    load_preset(preset)
    if not videos:
        raise KitError("영상이 하나 이상 필요합니다.")
    for _, v in videos:
        media.probe(v)
    data = read_json(KIT_ROOT / "templates" / "project.json")
    data.update(name=name or root.name, preset=preset, language=language)
    data["asr"]["speakers"] = speakers
    data["outputs"] = [{"id": "main", "file": f"{root.name}_final.mp4"}]
    data["sources"] = []
    for f in FOLDERS:
        (root / f).mkdir(parents=True, exist_ok=True)
    for i, (sid, video) in enumerate(videos, 1):
        sid = sid or f"clip{i}"
        rel = "01_source/original.mp4" if len(videos) == 1 else f"01_source/{sid}.mp4"
        how = media.ingest(Path(video), root / rel)
        info = media.probe(root / rel)
        print(f"  원본 {sid}: {info['width']}x{info['height']} {info['duration_sec']}초 ({how})", flush=True)
        data["sources"].append({
            "id": sid, "path": rel, "original_name": Path(video).name, "title": title or Path(video).stem,
            "badge": badge or (f"EP.{i:02d}" if len(videos) > 1 else ""), "title_card": None,
            **{k: info[k] for k in ("duration_sec", "width", "height", "fps")}})
    write_json(root / "project.json", data)
    return Project(root)


def probe(project: Project) -> list[dict]:
    """원본 정보를 다시 읽어 project.json에 기록한다."""
    result = []
    with timed(project, "probe"):
        for src in project.sources:
            info = media.probe(project.source_path(src))
            src.update({k: info[k] for k in ("duration_sec", "width", "height", "fps")})
            result.append({"id": src["id"], **info})
        project.save()
    return result


def _ready(project: Project) -> None:
    if any("duration_sec" not in s or "width" not in s for s in project.sources):
        probe(project)


def _save_transcript(project: Project, sid: str, data: dict) -> dict:
    """어떤 전사 결과든 같은 형식으로 저장한다. 원래 있던 다른 필드는 남긴다."""
    _ready(project)
    segs = data.get("segments") or []
    for i, s in enumerate(segs, 1):
        try:
            s.update(id=s.get("id", i), start=round(float(s["start"]), 3), end=round(float(s["end"]), 3), text=str(s["text"]).strip())
        except (KeyError, TypeError, ValueError):
            raise KitError(f"전사 {i}번째 세그먼트에 start/end/text가 필요합니다.") from None
    data = {k: v for k, v in data.items() if k != "source_path"}  # 다른 PC의 절대 경로는 남기지 않는다
    data.update(clip_id=sid, duration_sec=project.source(sid)["duration_sec"], segment_count=len(segs), segments=segs)
    write_json(project.transcript_path(sid), data)
    subtitle.load_transcript(project, sid)  # 표기 교정 적용
    return {"source": sid, "segments": len(segs), "file": str(project.transcript_path(sid))}


def import_data(project: Project, transcript: Path | None = None, cuts: Path | None = None,
                segments: Path | None = None, sid: str | None = None) -> dict:
    """다른 도구로 만든 전사·컷·자막을 가져온다."""
    result: dict = {}
    src = project.source(sid)
    if transcript:
        result["transcript"] = _save_transcript(project, src["id"], read_json(transcript))
    if cuts:
        data, kept = read_json(cuts), []
        ids, card = {s["id"] for s in project.sources}, None
        for c in data["cuts"]:
            if c.get("type") == "title_card":  # 카드는 project.json에 둔다(검수기는 영상 컷만 다룬다)
                card = {k: c[k] for k in ("eyebrow", "headline", "subnote", "duration") if k in c}
                continue
            if c.get("clip_id") not in ids:
                c["clip_id"] = src["id"]
            if card:
                project.source(c["clip_id"])["title_card"], card = card, None
            kept.append(c)
        data["cuts"] = kept
        project.save()
        result["cuts"] = set_cuts(project, data)
    if segments:
        write_json(project.segments_path(project.output()), read_json(segments))
        result["segments"] = "가져옴"
    return result


# ---------- 단계 ----------

def transcribe(project: Project, engine: str | None = None, model: str | None = None, speakers: int | None = None,
               force: bool = False) -> list[dict]:
    cfg, result = project.data.get("asr", {}), []
    with timed(project, "transcribe") as log:
        for src in project.sources:
            sid = src["id"]
            if project.transcript_path(sid).exists() and not force:
                result.append({"source": sid, "skipped": "전사 파일이 이미 있음"})
                continue
            data = asr.transcribe(project.source_path(src), project.data["language"], engine or cfg.get("engine", "auto"),
                                  model or cfg.get("model", "turbo"), cfg.get("speakers", 0) if speakers is None else speakers)
            result.append({**_save_transcript(project, sid, data), "engine": data["engine"], "model": data["model"]})
        log["detail"] = result
    return result


def correct_transcript(project: Project, edits: list[dict], sid: str | None = None) -> dict:
    """세그먼트의 문장이나 역할을 고친다. 시간은 건드리지 않는다."""
    path = project.transcript_path(project.source(sid)["id"])
    data = read_json(path)
    by_id = {s["id"]: s for s in data["segments"]}
    for e in edits:
        seg, extra = by_id.get(e.get("id")), set(e) - {"id", "text", "speaker_role"}
        if seg is None or any(not re.fullmatch(r"text_[a-z]{2}", k) for k in extra):
            raise KitError(f"고칠 수 없는 항목입니다: {e} (가능: id, text, speaker_role, text_<언어>)")
        if "speaker_role" in e and e["speaker_role"] not in project.roles:
            raise KitError(f"없는 역할입니다: {e['speaker_role']} (가능: {list(project.roles)})")
        if "text" in e:
            seg.setdefault("text_raw", seg["text"])
        seg.update({k: str(v) for k, v in e.items() if k != "id"})
    write_json(path, data)
    return {"edited": len(edits)}


def set_cuts(project: Project, data: dict) -> dict:
    """컷 목록을 검사하고 저장한다."""
    _ready(project)
    cuts = data.get("cuts") or []
    for c in cuts:
        c.setdefault("clip_id", project.sources[0]["id"])
        c.setdefault("selected", True)
    timeline.check_cuts(project, cuts)
    segs = {s["id"]: read_json(p)["segments"] if (p := project.transcript_path(s["id"])).exists() else [] for s in project.sources}
    for c in cuts:
        timeline.describe(c, segs[c["clip_id"]])
        c["duration"] = round(float(c["end"]) - float(c["start"]), 3)
    total = sum(s["duration_sec"] for s in project.sources)
    used = sum(c["duration"] for c in cuts if c["selected"])
    data = {"schema_version": "2.0", "edit_name": project.data["name"], **data}
    data.setdefault("original_segment_count", sum(map(len, segs.values())))
    data.update(original_duration_sec=round(total, 2), selected_duration_sec=round(used, 2), cut_count=len(cuts),
                compression_ratio_pct=round((1 - used / total) * 100, 1), cuts=cuts)
    write_json(project.cuts_path, data)
    return {"cuts": len(cuts), "selected": sum(bool(c["selected"]) for c in cuts), "original_sec": data["original_duration_sec"],
            "selected_sec": data["selected_duration_sec"], "cut_pct": data["compression_ratio_pct"]}


def plan(project: Project, force: bool = False) -> dict:
    """말소리와 무음만으로 컷을 제안한다. 내용 판단은 사람이나 에이전트가 이어서 한다."""
    if project.cuts_path.exists() and not force:
        raise KitError("cuts.json이 이미 있습니다. 다시 만들려면 --force를 쓰세요(고친 컷이 사라집니다).")
    _ready(project)
    rules, cuts = project.preset["cut_rules"], []
    with timed(project, "plan") as log:
        for src in project.sources:
            segs = subtitle.load_transcript(project, src["id"])["segments"]
            words = sorted((w for s in segs for w in (s.get("words") or [{"word": s["text"] or "-", "start": s["start"], "end": s["end"]}])),
                           key=lambda w: w["start"])
            quiet = media.silences(project.source_path(src), rules["silence_db"])
            spans = [part for span in timeline.propose_spans(words, quiet, src["duration_sec"], rules)
                     for part in timeline.split_long(span, words, rules["max_cut_sec"])]
            if not spans:  # 말이 없는 영상은 통째로 둔다
                spans = [(0.0, src["duration_sec"])]
            cuts += timeline.make_cuts(src["id"], spans, len(cuts) + 1)
        log["detail"] = result = set_cuts(project, {"cuts": cuts})
    return result


def build_subtitles(project: Project, oid: str | None = None, force: bool = False) -> list[dict]:
    with timed(project, "subtitle") as log:
        ids = [oid] if oid else [o["id"] for o in project.data["outputs"]]
        log["detail"] = result = [subtitle.build(project, i, force) for i in ids]
    return result


def qa(project: Project) -> dict:
    """tools/validate_srt.py --strict 를 출력마다 실행하고, 렌더된 영상이 있으면 길이도 본다."""
    lim, checks = project.limits, []
    with timed(project, "qa") as log:
        for out in project.data["outputs"]:
            srt = project.srt_path(out)
            if not srt.exists():
                raise KitError("자막이 없습니다. subtitle을 먼저 실행하세요.")
            res = subprocess.run(
                [sys.executable, str(TOOLS_DIR / "validate_srt.py"), "--srt", str(srt), "--strict",
                 "--max-line-chars", str(lim["max_line_chars"]), "--max-lines", str(lim["max_lines"]), "--max-cps", str(lim["max_cps"]),
                 "--out-report", str(project.report(f"qa_{out['id']}.md"))],
                stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8", env={**os.environ, "PYTHONUTF8": "1"})
            if "{" not in res.stdout:
                raise KitError(f"validate_srt 실행 실패:\n{res.stderr[-800:]}")
            item = {"output": out["id"], **json.JSONDecoder().raw_decode(res.stdout[res.stdout.index("{"):])[0]}
            data = read_json(project.segments_path(out))
            problems = [] if res.returncode == 0 else [f"자막 규격 위반: {project.report('qa_' + out['id'] + '.md').name} 참고"]
            has_speech = any(read_json(project.transcript_path(s["id"]))["segments"] for s in project.sources)
            if not data["segments"] and has_speech:
                problems.append("자막이 0개입니다")
            if data["segments"] and data["segments"][-1]["end"] > data["total_duration_sec"] + 0.05:
                problems.append("마지막 자막이 영상 끝을 넘습니다")
            video = project.video_path(out)
            if video.exists() and video.stat().st_mtime >= project.segments_path(out).stat().st_mtime:
                item["video_sec"] = media.probe(video)["duration_sec"]
                if abs(item["video_sec"] - data["total_duration_sec"]) > 0.15:
                    problems.append(f"영상 길이가 다릅니다: {item['video_sec']}초 / 계획 {data['total_duration_sec']}초")
            checks.append({**item, "problems": problems, "ok": not problems})
        ok = all(c["ok"] for c in checks)
        log.update(ok=ok, detail={"ok": ok})
        write_json(project.report("qa.json"), {"ok": ok, "outputs": checks})
    return {"ok": ok, "outputs": checks}


def render(project: Project, oid: str | None = None, preview: list[str] | None = None) -> list[dict]:
    result = []
    with timed(project, "preview" if preview else "render") as log:
        for i in [oid] if oid or preview else [o["id"] for o in project.data["outputs"]]:
            info = renderer.render(project, i, preview)
            if not preview:
                sheet = project.report(f"frames_{project.output(i)['id']}.png")
                renderer.frame_sheet(project, Path(info["file"]), read_json(project.segments_path(project.output(i)))["segments"], sheet)
                info["frames"] = str(sheet)
            result.append(info)
        log["detail"] = result
    return result


def run(project: Project, until: str = "render", force: bool = False, allow_qa_fail: bool = False) -> dict:
    """처음부터 끝까지. 이미 있는 전사와 컷은 다시 만들지 않는다."""
    t0, start = time.perf_counter(), len(read_json(project.report("timings.json"))) if project.report("timings.json").exists() else 0
    checked: dict = {}
    try:
        for step in STEPS[: STEPS.index(until) + 1]:
            print(f"[{step}]", flush=True)
            if step == "transcribe":
                transcribe(project, force=force)
            elif step == "plan" and (force or not project.cuts_path.exists()):
                plan(project, force=force)
            elif step == "subtitle":
                build_subtitles(project)
            elif step == "qa":
                checked = qa(project)
                if not checked["ok"] and not allow_qa_fail:
                    print("QA를 통과하지 못해 렌더 전에 멈췄습니다.", flush=True)
                    break
            elif step == "render":
                render(project)
                print("[qa: 렌더 결과]", flush=True)
                checked = qa(project)
    finally:
        report(project, read_json(project.report("timings.json"))[start:], time.perf_counter() - t0, checked)
    return {"ok": checked.get("ok", True), "sec": round(time.perf_counter() - t0, 1), "report": str(project.report("run_report.md"))}


def report(project: Project, entries: list[dict], total: float, checked: dict) -> None:
    source_sec = sum(s.get("duration_sec", 0) for s in project.sources)
    lines = [f"# 실행 기록: {project.data['name']}", "", f"- 시각: {datetime.now():%Y-%m-%d %H:%M}", f"- 프리셋: {project.data['preset']}",
             f"- 원본 길이: {source_sec:.1f}초 / 전체 처리: {total:.1f}초", "", "| 단계 | 초 | 결과 |", "|---|---:|---|"]
    lines += [f"| {e['step']} | {e['sec']} | {'정상' if e['ok'] else '확인 필요'} |" for e in entries]
    for c in checked.get("outputs", []):
        lines += ["", f"## 출력 {c['output']}", "", f"- 자막 {c['total_cues']}개, 평균 {c['avg_cps']} CPS, 최고 {c['max_cps_seen']} CPS",
                  f"- 겹침 {c['overlaps']} / 글자 수 {c['line_len_violations']} / 줄 수 {c['line_cnt_violations']} / 읽기 속도 {c['cps_violations']}"]
        lines += [f"- 문제: {p}" for p in c["problems"]]
    write_text(project.report("run_report.md"), "\n".join(lines) + "\n")


def status(project: Project) -> dict:
    """어디까지 됐고 다음에 무엇을 하면 되는지."""
    done = {"transcribe": all(project.transcript_path(s["id"]).exists() for s in project.sources), "plan": project.cuts_path.exists()}
    notes = []
    if done["transcribe"] and done["plan"]:
        for out in project.data["outputs"]:
            path, video = project.segments_path(out), project.video_path(out)
            items = timeline.build_output(project, read_json(project.cuts_path)["cuts"], out)
            fresh = path.exists() and subtitle.matches_timeline(read_json(path), items) and all(
                project.transcript_path(s["id"]).stat().st_mtime <= path.stat().st_mtime for s in project.sources)
            shown = fresh and video.exists() and video.stat().st_mtime >= path.stat().st_mtime
            done["subtitle"] = done.get("subtitle", True) and fresh
            done["render"] = done.get("render", True) and shown
            if path.exists() and not fresh:
                notes.append(f"{out['id']}: 컷이나 전사가 바뀌어 자막을 다시 만들어야 합니다")
            elif video.exists() and not shown:
                notes.append(f"{out['id']}: 자막이나 컷이 바뀌어 다시 렌더해야 합니다")
    nxt = next((s for s in ("transcribe", "plan", "subtitle", "render") if not done.get(s)), "완료")
    qa_file = project.report("qa.json")
    return {"name": project.data["name"], "root": str(project.root), "preset": project.data["preset"], "sources": project.sources,
            "done": done, "next": nxt, "notes": notes, "qa_ok": read_json(qa_file)["ok"] if qa_file.exists() and done.get("subtitle") else None,
            "outputs": [str(project.video_path(o)) for o in project.data["outputs"] if project.video_path(o).exists()]}


# ---------- 검수 화면 ----------

class StudioBackend:
    """tools/cut_reviewer.py 화면이 읽고 쓰는 곳을 이 프로젝트로 연결한다."""

    def __init__(self, project: Project, sid: str | None = None):
        self.root, self.first = project.root, project.source(sid)["id"]
        self.name = project.data["name"]

    def _open(self) -> Project:  # 화면을 띄운 동안 다른 도구가 고친 내용도 반영한다
        return Project(self.root)

    def load(self, sid: str | None = None) -> dict:
        pr = self._open()
        src = pr.source(sid or self.first)
        data, cuts = subtitle.load_transcript(pr, src["id"]), read_json(pr.cuts_path)
        mine = [c for c in cuts["cuts"] if pr.source(c.get("clip_id"))["id"] == src["id"]]
        return {
            "source": src["id"], "sources": [{"id": s["id"], "label": s.get("badge") or s["id"]} for s in pr.sources],
            "roles": [{"id": r["id"], "label": r["label"], "color": r["color"]} for r in pr.roles.values()],
            "cuts": {**cuts, "original_duration_sec": src["duration_sec"], "cuts": mine},
            "segments": [{"id": s["id"], "start": s["start"], "end": s["end"], "text": s["text"],
                          "speaker_role": subtitle.role_of(pr, s)} for s in data["segments"]],
            "terms": pr.data.get("replacements", []), "can_build": True}

    def video(self, sid: str | None = None) -> Path:
        pr = self._open()
        return pr.source_path(pr.source(sid or self.first))

    def save_cuts(self, data: dict, sid: str | None = None) -> None:
        merge_studio(self._open(), sid or self.first, data["cuts"])

    def save_segments(self, edits: list[dict], terms: list[list[str]], sid: str | None = None) -> None:
        pr = self._open()
        add_terms(pr, terms)
        correct_transcript(pr, edits, sid or self.first)

    def build(self) -> dict:
        """고친 전사와 컷으로 자막을 다시 만들고 검사한다."""
        pr = self._open()
        build_subtitles(pr)
        checked = qa(pr)
        return {"ok": checked["ok"], "outputs": [{"output": c["output"], "cues": c["total_cues"], "problems": c["problems"]}
                                                 for c in checked["outputs"]]}

    def render(self) -> dict:
        built = self.build()
        if not built["ok"]:
            raise KitError("자막 검사를 통과하지 못해 영상을 만들지 않았습니다.")
        return {"ok": True, "files": [str(r["file"]) for r in render(self._open())]}


def add_terms(project: Project, terms: list[list[str]]) -> dict:
    """표기 교정을 project.json에 더한다. 모든 원본과 다음 전사에도 적용된다."""
    known = project.data.setdefault("replacements", [])
    for pair in terms:
        if len(pair) != 2 or not all(isinstance(t, str) for t in pair) or len(pair[0].strip()) < 2 or not pair[1].strip() or pair[0] == pair[1]:
            raise KitError(f"표기 교정은 [틀린 표기(2글자 이상), 바른 표기]여야 합니다: {pair}")
        if list(pair) not in known:
            known.append(list(pair))
    project.save()
    return {"replacements": len(known)}


def studio(project: Project, sid: str | None = None, port: int = 8765) -> None:
    """컷과 자막을 고치는 검수 화면을 연다."""
    import cut_reviewer  # tools/
    if not project.cuts_path.exists() or not project.transcript_path(project.source(sid)["id"]).exists():
        raise KitError("전사와 컷이 먼저 필요합니다. run --until qa를 실행하세요.")
    try:
        server = cut_reviewer.make_server(StudioBackend(project, sid), port=port)
    except OSError:
        raise KitError(f"포트 {port}를 열지 못했습니다. 사용 중이면 --port를 바꾸세요.") from None
    print(f"브라우저에서 http://127.0.0.1:{port} 를 여세요. 끝내려면 Ctrl+C.", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


def merge_studio(project: Project, sid: str, edited: list[dict]) -> None:
    data, new = read_json(project.cuts_path), {c["cut_id"]: c for c in edited}
    data["cuts"] = [new.get(c["cut_id"], c) if project.source(c.get("clip_id"))["id"] == sid else c for c in data["cuts"]]
    set_cuts(project, data)
