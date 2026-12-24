"""컷 제안과 원본 시간 -> 편집본 시간 변환. 모두 같은 입력이면 같은 결과가 나온다."""

from __future__ import annotations

from . import KitError
from .project import Project


def propose_spans(words: list[dict], silences: list[tuple[float, float]], duration: float, rules: dict) -> list[tuple[float, float]]:
    """말이 이어지는 구간은 두고 긴 무음만 뺀 [(시작, 끝)]."""
    if not words:
        return []

    def quiet(a: float, b: float) -> float:
        return sum(max(0.0, min(b, e) - max(a, s)) for s, e in silences)

    runs = [[words[0]["start"], words[0]["end"]]]
    for prev, w in zip(words, words[1:]):
        gap = w["start"] - runs[-1][1]
        # 말은 없어도 소리(웃음, 카드 놓는 소리 등)가 나는 틈은 max_quiet_action_sec까지 남긴다
        is_silent = gap > 0 and quiet(runs[-1][1], w["start"]) >= gap * 0.6
        if gap > (rules["max_silence_sec"] if is_silent else rules["max_quiet_action_sec"]):
            runs.append([w["start"], w["end"]])
        else:
            runs[-1][1] = max(runs[-1][1], w["end"])

    spans: list[list[float]] = []
    for s, e in runs:
        s, e = max(0.0, s - rules["pad_before_sec"]), min(duration, e + rules["pad_after_sec"])
        if spans and s - spans[-1][1] < 0.3:
            spans[-1][1] = e
        else:
            spans.append([s, e])
    # 너무 짧은 컷은 6초 안쪽의 이웃에 붙이고, 외딴 컷은 뺀다
    out: list[list[float]] = []
    for i, (s, e) in enumerate(spans):
        if out and (e - s < rules["min_cut_sec"] or out[-1][1] - out[-1][0] < rules["min_cut_sec"]) and s - out[-1][1] <= 6:
            out[-1][1] = e
        elif e - s >= rules["min_cut_sec"] or (i + 1 < len(spans) and spans[i + 1][0] - e <= 6) or len(spans) == 1:
            out.append([s, e])
    return [(round(s, 3), round(e, 3)) for s, e in out if e - s >= min(rules["min_cut_sec"], duration)]


def split_long(span: tuple[float, float], words: list[dict], max_sec: float) -> list[tuple[float, float]]:
    """긴 구간을 검수하기 쉽게 나눈다. 앞뒤가 맞닿아 있어 이어 붙이면 끊김이 없다."""
    s, e = span
    if e - s <= max_sec:
        return [span]
    inner = [(a, b) for a, b in zip(words, words[1:]) if s + max_sec * 0.4 <= a["end"] <= s + max_sec and b["start"] < e]
    if not inner:
        cut = s + max_sec
    else:  # 문장이 끝나고 틈이 가장 긴 곳
        a, b = max(inner, key=lambda p: (p[0]["word"][-1:] in ".?!", p[1]["start"] - p[0]["end"]))
        cut = round((a["end"] + max(a["end"], b["start"])) / 2, 3)
    return [(s, cut), *split_long((cut, e), words, max_sec)]


def describe(cut: dict, segments: list[dict]) -> dict:
    """검수 화면에 보이는 요약, 첫 문장, 끝 문장, 세그먼트 수를 전사문에서 채운다. 이미 쓴 요약과 제목은 남긴다."""
    segs = [x for x in segments if cut["start"] <= (x["start"] + x["end"]) / 2 <= cut["end"]]
    text = " ".join(x["text"] for x in segs)
    cut.setdefault("title", (text[:28] + "…" if len(text) > 28 else text) or "말 없음")
    cut.setdefault("ko_summary", text[:120])
    cut.update(preview_start=segs[0]["text"] if segs else "", preview_end=segs[-1]["text"] if segs else "", segment_count=len(segs))
    return cut


def make_cuts(sid: str, spans: list[tuple[float, float]], first_no: int = 1) -> list[dict]:
    return [{"cut_id": f"C{no:02d}", "clip_id": sid, "start": s, "end": e, "selected": True,
             "editorial_reason": "자동 제안: 말이 이어지는 구간"} for no, (s, e) in enumerate(spans, first_no)]


def check_cuts(project: Project, cuts: list[dict]) -> None:
    """사람이나 에이전트가 고친 컷을 받을 때의 검사."""
    errs, seen = [], set()
    for i, c in enumerate(cuts):
        cid = c.get("cut_id")
        name = cid or f"{i + 1}번째 컷"
        if not isinstance(cid, str) or not cid or cid in seen:
            errs.append(f"{name}: cut_id가 없거나 중복입니다")
        seen.add(cid)
        try:
            src = project.source(c.get("clip_id"))
            s, e = float(c["start"]), float(c["end"])
        except (KeyError, TypeError, ValueError, KitError) as ex:
            errs.append(f"{name}: clip_id/start/end를 확인하세요 ({ex})")
            continue
        if not 0 <= s < e <= src.get("duration_sec", e) + 0.05 or e - s < 0.2:
            errs.append(f"{name}: 구간이 잘못됐습니다 ({s}~{e}, 원본 {src.get('duration_sec')}초)")
    if errs:
        raise KitError("cuts.json 오류\n- " + "\n- ".join(errs))


def build_output(project: Project, cuts: list[dict], out: dict) -> list[dict]:
    """출력 하나의 타임라인. 출력이 정한 컷 중에서도 검수 화면에서 체크를 끈 컷은 뺀다."""
    only = out.get("cuts")
    if only:
        off = {c["cut_id"] for c in cuts if not c.get("selected", True)}
        only = [cid for cid in only if cid not in off]
        if not only:
            raise KitError(f"출력 {out['id']}에 남은 컷이 없습니다.")
    return build_timeline(project, cuts, only, out.get("title_cards", True))


def build_timeline(project: Project, cuts: list[dict], only: list[str] | None = None, cards: bool = True) -> list[dict]:
    """선택된 컷과 타이틀 카드를 순서대로 놓은 목록. 길이는 프레임 단위로 맞춰 누적 오차를 없앤다."""
    fps = project.preset["canvas"]["fps"]
    known = {c["cut_id"] for c in cuts}
    if only and set(only) - known:
        raise KitError(f"없는 cut_id입니다: {sorted(set(only) - known)}")
    chosen = [c for c in cuts if (c["cut_id"] in only if only else c.get("selected", True))]
    if not chosen:
        raise KitError("선택된 컷이 없습니다.")
    items: list[dict] = []
    cursor, carded = 0, set()  # 프레임 수

    def add(item: dict, seconds: float) -> None:
        nonlocal cursor
        n = max(1, round(seconds * fps))
        items.append({**item, "frames": n, "duration": round(n / fps, 3),
                      "new_start": round(cursor / fps, 3), "new_end": round((cursor + n) / fps, 3)})
        cursor += n

    for c in chosen:
        src = project.source(c.get("clip_id"))
        card = src.get("title_card")
        if cards and card and src["id"] not in carded:
            add({"type": "title_card", "cut_id": f"T_{src['id']}", **card}, card.get("duration", project.preset["title_card"]["duration"]))
        carded.add(src["id"])
        add({"type": "cut", "cut_id": c["cut_id"], "clip_id": src["id"], "title": c.get("title", ""), "start": float(c["start"])},
            float(c["end"]) - float(c["start"]))
    return items


def map_words(items: list[dict], words_by_source: dict[str, list[dict]]) -> list[dict]:
    """각 컷 안의 단어를 편집본 시간으로 옮긴다. 단어 중심이 컷 안에 있으면 포함."""
    out = []
    for it in items:
        if it["type"] != "cut":
            continue
        s, shift = it["start"], it["new_start"] - it["start"]
        for w in words_by_source[it["clip_id"]]:
            if s <= (w["start"] + w["end"]) / 2 < s + it["duration"]:
                a = max(it["new_start"], w["start"] + shift)
                b = min(it["new_end"], max(a + 0.04, w["end"] + shift))
                out.append({**w, "start": min(a, b - 0.02), "end": b, "cut_id": it["cut_id"]})
    return out
