"""전사문 + 컷 -> 규격에 맞는 자막(remapped_segments.json, SRT).

원칙: 말한 내용을 몰래 지우지 않는다. 읽기 속도를 못 맞춘 자막은 지우는 대신 QA에서 드러난다.
"""

from __future__ import annotations

import hashlib
import json
import math
import re

from segment_en_srt import fmt_srt_ts, segment_words_to_cues, wrap_two_lines  # tools/

from . import KitError
from .asr import spread_words
from .project import Project, read_json, write_json, write_text
from .timeline import build_output, map_words

BACKCHANNEL = {"네", "네네", "예", "어", "음", "아", "응", "오", "아아", "어어"}


def replace_terms(text: str, pairs: list[list[str]]) -> str:
    """여러 번 실행해도 결과가 같은 치환."""
    for wrong, right in pairs:
        if wrong in right:  # "완즈" -> "완즈 카드" 처럼 겹칠 때 두 번 바뀌지 않게
            text = text.replace(right, "\0").replace(wrong, right).replace("\0", right)
        else:
            text = text.replace(wrong, right)
    return text


def clean_text(text: str) -> str:
    """자막 끝과 문장 사이의 마침표를 뺀다(말줄임표와 소수점은 유지)."""
    text = re.sub(r"(?<!\.)\.(?=\s|$)", "", " ".join(text.split()))
    return " ".join(text.split())


def role_of(project: Project, seg: dict) -> str:
    raw = str(seg.get("speaker_role") or seg.get("speaker") or "")
    role = project.data.get("speaker_map", {}).get(raw, raw)
    if role in project.roles:
        return role
    m = re.fullmatch(r"SPEAKER_(\d+)", raw)  # 화자분리 순번 -> 프리셋 역할 순서
    names = list(project.roles)
    return names[int(m[1])] if m and int(m[1]) < len(names) else project.default_role


def load_transcript(project: Project, sid: str) -> dict:
    """전사문을 읽고 표기 교정을 적용한다. 바뀌면 파일에도 저장해 검수기와 내용을 맞춘다."""
    path = project.transcript_path(sid)
    data = read_json(path)
    pairs = project.preset["replacements"] + project.data.get("replacements", [])
    changed = False
    for seg in data["segments"]:
        fixed = replace_terms(seg["text"], pairs)
        if fixed != seg["text"]:
            seg.setdefault("text_raw", seg["text"])
            seg["text"], changed = fixed, True
    if changed:
        write_json(path, data)
    return data


def transcript_words(project: Project, sid: str) -> list[dict]:
    """세그먼트의 text를 정답으로 보고 단어 시간을 맞춘다. 사람이 text만 고쳐도 자막에 반영된다."""
    data = load_transcript(project, sid)
    field = "text" if project.lang == project.data["language"] else f"text_{project.lang}"
    missing = [s["id"] for s in data["segments"] if field not in s]
    if missing:
        raise KitError(f"{sid}: 번역문 {field}가 없는 세그먼트 {len(missing)}개 (예: {missing[:5]})")
    out: list[dict] = []
    for seg in data["segments"]:
        tokens = clean_text(seg[field]).split()
        if not tokens:
            continue
        timed = [w for w in seg.get("words") or [] if str(w["word"]).strip()]
        if len(timed) == len(tokens):
            words = [{"word": t, "start": float(w["start"]), "end": float(w["end"])} for t, w in zip(tokens, timed)]
        else:
            spans = [(float(w["start"]), max(float(w["start"]) + 0.04, float(w["end"]))) for w in timed]
            words = spread_words(tokens, spans or [(float(seg["start"]), float(seg["end"]))])
        role = role_of(project, seg)
        out += [{**w, "role": role} for w in words]
    return sorted(out, key=lambda w: w["start"])


def fit_lines(words: list[dict], prefix: str, max_line: int) -> list[tuple[list[dict], list[str]]]:
    """2줄에 안 들어가면 의미가 덜 끊기는 곳에서 반으로 나눈다. 말머리는 첫 자막에만 붙인다."""
    text = prefix + " ".join(w["word"] for w in words)
    lines = wrap_two_lines(text, max_line=max_line)
    if lines and "".join(lines).replace(" ", "") == text.replace(" ", ""):
        return [(words, lines)]
    if len(words) == 1:  # 한 단어가 너무 길면 글자로 나눈다
        w = words[0]
        half = len(w["word"]) // 2
        mid = (w["start"] + w["end"]) / 2
        words = [{**w, "word": w["word"][:half], "end": mid}, {**w, "word": w["word"][half:], "start": mid}]
    size = [len(" ".join(x["word"] for x in words[:k])) for k in range(1, len(words))]
    total = len(text)
    k = 1 + min(range(len(size)), key=lambda i: abs(size[i] - total / 2) - 8 * (words[i + 1]["start"] - words[i]["end"]))
    return fit_lines(words[:k], prefix, max_line) + fit_lines(words[k:], "", max_line)


def pace(cues: list[dict], max_cps: float, min_ms: int, end_ms: int) -> None:
    """읽는 시간이 모자란 자막에 빈 시간을 먼저 주고, 그래도 모자라면 여유 있는 이웃과 경계를 조금 옮긴다."""
    def need(c: dict) -> int:
        return max(min_ms, math.ceil(sum(map(len, c["lines"])) / (max_cps - 0.05) * 1000))

    def lack(c: dict) -> int:
        return need(c) - (c["e"] - c["s"])

    for _ in range(4):
        for i, c in enumerate(cues):
            if lack(c) <= 0:
                continue
            nxt, prv = (cues[i + 1] if i + 1 < len(cues) else None), (cues[i - 1] if i else None)
            c["e"] += max(0, min(lack(c), (nxt["s"] if nxt else end_ms) - c["e"], c["e0"] + 1200 - c["e"]))
            if lack(c) > 0:
                c["s"] -= max(0, min(lack(c), c["s"] - (prv["e"] if prv else 0), c["s"] - (c["s0"] - 500)))
            if lack(c) > 0 and nxt and nxt["s"] - c["e"] < 5:
                move = max(0, min(lack(c), -lack(nxt), nxt["s0"] + 700 - nxt["s"]))
                c["e"], nxt["s"] = c["e"] + move, nxt["s"] + move
            if lack(c) > 0 and prv and c["s"] - prv["e"] < 5:
                move = max(0, min(lack(c), -lack(prv), c["s"] - (c["s0"] - 500)))
                c["s"], prv["e"] = c["s"] - move, prv["e"] - move


def make_cues(project: Project, items: list[dict], words_by_source: dict[str, list[dict]]) -> list[dict]:
    lim = project.limits
    if lim["max_lines"] != 2:
        raise KitError("subtitle_limits.max_lines는 2만 지원합니다.")
    mapped = map_words(items, words_by_source)
    # 컷과 역할이 다르면 한 자막으로 합쳐지지 않게 speaker 자리에 둘 다 넣는다
    tagged = [{**w, "speaker": f"{w['cut_id']}|{w['role']}"} for w in mapped]
    raw = segment_words_to_cues(tagged, max_line=lim["max_line_chars"], min_dur=lim["min_sec"],
                                max_dur=lim["max_sec"], pause_gap=0.75)
    cues: list[dict] = []
    for c in raw:
        cut_id, role = c["speaker"].split("|")
        parts = fit_lines(c["words"], project.roles[role].get("prefix", ""), lim["max_line_chars"])
        for i, (words, lines) in enumerate(parts):
            s = c["start_ms"] if i == 0 else round(words[0]["start"] * 1000)
            e = c["end_ms"] if i == len(parts) - 1 else round(words[-1]["end"] * 1000)
            s = max(s, cues[-1]["e"] if cues else 0)
            cues.append({"s": s, "e": max(s + 60, e), "lines": lines, "role": role, "cut_id": cut_id})
    for c in cues:
        c["s0"], c["e0"] = c["s"], c["e"]
    end_ms = int(items[-1]["new_end"] * 1000)

    def fast(c: dict) -> bool:
        return sum(map(len, c["lines"])) * 1000 / (c["e"] - c["s"]) > lim["max_cps"]

    pace(cues, lim["max_cps"], round(lim["min_sec"] * 1000), end_ms)
    # 끼어든 짧은 맞장구만 생략한다(broadcast-ko-subtitles 2절)
    kept = [c for c in cues if not (fast(c) and re.sub(r"[—\s,.?!]", "", "".join(c["lines"])) in BACKCHANNEL)]
    if len(kept) < len(cues):
        pace(kept, lim["max_cps"], round(lim["min_sec"] * 1000), end_ms)
    return kept


def _digest(segments: list[dict]) -> str:
    return hashlib.sha256(json.dumps(segments, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:16]


def timeline_digest(items: list[dict]) -> str:
    return _digest([{k: it.get(k) for k in ("cut_id", "clip_id", "start", "frames")} for it in items])


def matches_timeline(data: dict, items: list[dict]) -> bool:
    """자막이 지금 컷으로 만든 것인지. 가져온 옛 파일에는 지문이 없어 길이만 비교한다."""
    if "timeline_digest" in data:
        return data["timeline_digest"] == timeline_digest(items)
    return abs(data.get("total_duration_sec", 0) - items[-1]["new_end"]) < 0.1


def was_edited(path) -> bool:
    """이 키트가 만든 뒤 손으로 고친 자막인지."""
    if not path.exists():
        return False
    old = read_json(path)
    return old.get("generated_digest") != _digest(old.get("segments", []))


def write_srt(project: Project, out: dict, segments: list[dict]) -> None:
    write_text(project.srt_path(out), "\n\n".join(
        f"{i}\n{fmt_srt_ts(round(s['start'] * 1000))} --> {fmt_srt_ts(round(s['end'] * 1000))}\n{s['text']}"
        for i, s in enumerate(segments, 1)) + "\n")


def build(project: Project, oid: str | None = None, force: bool = False) -> dict:
    """출력 하나의 자막을 만든다. 손으로 고친 자막은 force 없이는 덮지 않고 SRT만 다시 쓴다."""
    out = project.output(oid)
    cuts = read_json(project.cuts_path)
    items = build_output(project, cuts["cuts"], out)
    path = project.segments_path(out)
    total = items[-1]["new_end"]
    if was_edited(path) and not force:
        old = read_json(path)
        if not matches_timeline(old, items):
            raise KitError(f"{path.name}을 손으로 고쳤는데 컷이 달라졌습니다. 다시 만들려면 --force를 쓰세요(손으로 고친 내용은 사라집니다).")
        write_srt(project, out, old["segments"])
        return {"output": out["id"], "cues": len(old["segments"]), "duration_sec": total, "kept_manual_edits": True}

    used = {it["clip_id"] for it in items if it["type"] == "cut"}
    cues = make_cues(project, items, {sid: transcript_words(project, sid) for sid in sorted(used)})
    segments = [{"id": i, "start": c["s"] / 1000, "end": c["e"] / 1000, "speaker_role": c["role"], "cut_id": c["cut_id"],
                 "text": "\n".join(c["lines"])} for i, c in enumerate(cues, 1)]
    roles: dict[str, int] = {}
    for s in segments:
        roles[s["speaker_role"]] = roles.get(s["speaker_role"], 0) + 1
    write_json(path, {"edit_name": f"{project.data['name']}/{out['id']}", "total_duration_sec": total,
                      "cue_count": len(segments), "role_cue_counts": roles, "generated_digest": _digest(segments),
                      "timeline_digest": timeline_digest(items),
                      "segments": segments})
    write_srt(project, out, segments)

    if out["id"] == project.data["outputs"][0]["id"]:  # 편집본 시간을 cuts.json에도 적어 둔다(기존 형식)
        at = {it["cut_id"]: it for it in items}
        for c in cuts["cuts"]:
            it = at.get(c["cut_id"])
            c.update({"new_start": it["new_start"], "new_end": it["new_end"]} if it else {"new_start": None, "new_end": None})
        cuts["selected_duration_sec"] = round(total, 2)
        write_json(project.cuts_path, cuts)
    return {"output": out["id"], "cues": len(segments), "duration_sec": total, "roles": roles}
