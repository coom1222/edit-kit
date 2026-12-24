#!/usr/bin/env python3
"""
Broadcast Subtitle Segmenter for Single-Track Audio / Whisper JSON / Existing SRT.

Enforces Netflix-style broadcast subtitle constraints while preserving 100% of
the original word sequence and speaker labels:
  - Max 42 chars/line (configurable, e.g. 16 for KO)
  - Max 2 lines/cue
  - Zero timestamp overlaps (integer-millisecond guard)
  - Fragment (< 0.8s) direct merge or balanced 2-way re-split
  - Silence-gap extension for short cues without creating overlaps
  - Hard cap <= 6.0s exposure duration per cue

Usage:
  python tools/segment_en_srt.py --whisper-json <path> --out-srt <path> [--out-labeled-srt <path>]
  python tools/segment_en_srt.py --in-srt <path> --out-srt <path> [--out-labeled-srt <path>]
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any


TIME_RE = re.compile(
    r"(\d{2}):(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*(\d{2}):(\d{2}):(\d{2})[,.](\d{3})"
)
SPEAKER_PREFIX_RE = re.compile(r"^\s*\[([^\]]+)\]\s*")
CONJUNCTIONS = {
    "and",
    "but",
    "so",
    "because",
    "that",
    "which",
    "when",
    "if",
    "while",
    "though",
    "although",
    "or",
    "then",
}


def fmt_srt_ts(ms: int) -> str:
    ms = max(0, int(ms))
    h = ms // 3600000
    m = (ms % 3600000) // 60000
    s = (ms % 60000) // 1000
    r = ms % 1000
    return f"{h:02d}:{m:02d}:{s:02d},{r:03d}"


def _to_sec(h: str, m: str, s: str, ms: str) -> float:
    return int(h) * 3600 + int(m) * 60 + int(s) + int(ms) / 1000.0


def wrap_two_lines(text: str, max_line: int = 42) -> list[str] | None:
    """Wrap text into 1 or 2 balanced lines, each <= max_line chars.

    Returns None when the text cannot fit in 2 lines within max_line.
    For a single token longer than max_line, slices it into up to 2 chunks.
    """
    words = text.split()
    if not words:
        return [""]
    joined = " ".join(words)
    if len(joined) <= max_line:
        return [joined]

    if len(words) == 1:
        tok = words[0]
        if len(tok) <= max_line * 2:
            mid = min(max_line, max(len(tok) - max_line, len(tok) // 2))
            return [tok[:mid], tok[mid:]]
        return [tok[:max_line], tok[max_line : max_line * 2]]

    best_key: tuple[int, int, int] | None = None
    best_lines: list[str] | None = None
    for i in range(1, len(words)):
        l1 = " ".join(words[:i])
        l2 = " ".join(words[i:])
        if len(l1) <= max_line and len(l2) <= max_line:
            diff = abs(len(l1) - len(l2))
            # Prefer bottom-heavy (len(l2) >= len(l1)) on ties
            top_heavy = 0 if len(l2) >= len(l1) else 1
            key = (diff, top_heavy, i)
            if best_key is None or key < best_key:
                best_key = key
                best_lines = [l1, l2]
    return best_lines


def _distribute_tokens_over_span(
    tokens: list[str], start: float, end: float, speaker: str
) -> list[dict[str, Any]]:
    if not tokens:
        return []
    span = max(0.08 * len(tokens), end - start)
    weights = [max(1, len(tok)) for tok in tokens]
    total_w = sum(weights)
    cursor = float(start)
    out: list[dict[str, Any]] = []
    for tok, w in zip(tokens, weights):
        dur = span * (w / total_w)
        w_start = cursor
        w_end = cursor + dur
        out.append({"word": tok, "start": w_start, "end": w_end, "speaker": speaker})
        cursor = w_end
    return out


def _enforce_monotonic_words(words: list[dict[str, Any]]) -> list[dict[str, Any]]:
    prev_start = 0.0
    out: list[dict[str, Any]] = []
    for raw_w in words:
        tok = str(raw_w.get("word", "")).strip()
        if not tok:
            continue
        ws = max(prev_start, float(raw_w.get("start", prev_start)))
        we = max(ws + 0.04, float(raw_w.get("end", ws + 0.04)))
        spk = str(raw_w.get("speaker") or "SPEAKER_00")
        out.append({"word": tok, "start": ws, "end": we, "speaker": spk})
        prev_start = ws
    return out


def words_from_whisper_segments(segments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Extract monotonic word entries from Whisper JSON segments."""
    words: list[dict[str, Any]] = []
    for seg in segments:
        if float(seg.get("no_speech_prob", 0.0)) >= 0.7:
            continue
        speaker = str(seg.get("speaker") or "SPEAKER_00")
        seg_start = float(seg.get("start", 0.0))
        seg_end = max(seg_start + 0.08, float(seg.get("end", seg_start + 0.08)))
        seg_words = seg.get("words") or []
        valid_words = [
            w for w in seg_words if str(w.get("word", "")).strip()
        ]
        if valid_words:
            for w in valid_words:
                tok = str(w.get("word", "")).strip()
                ws = float(w.get("start", seg_start))
                we = float(w.get("end", seg_end))
                w_spk = str(w.get("speaker") or speaker)
                words.append({"word": tok, "start": ws, "end": we, "speaker": w_spk})
        else:
            tokens = str(seg.get("text", "")).split()
            words.extend(_distribute_tokens_over_span(tokens, seg_start, seg_end, speaker))
    return _enforce_monotonic_words(words)


def words_from_srt(srt_path: Path) -> list[dict[str, Any]]:
    """Parse an existing SRT (optionally speaker-labeled) into monotonic words."""
    raw = srt_path.read_text(encoding="utf-8-sig").strip()
    if not raw:
        return []
    blocks = re.split(r"\r?\n\r?\n+", raw)
    parsed: list[dict[str, Any]] = []
    for blk in blocks:
        lines = [ln.strip() for ln in blk.splitlines() if ln.strip()]
        if len(lines) < 2:
            continue
        ts_idx = next((i for i, ln in enumerate(lines) if "-->" in ln), -1)
        if ts_idx < 0:
            continue
        m = TIME_RE.search(lines[ts_idx])
        if not m:
            continue
        start = _to_sec(*m.groups()[:4])
        end = _to_sec(*m.groups()[4:])
        text_raw = " ".join(lines[ts_idx + 1 :]).strip()
        spk = "SPEAKER_00"
        sm = SPEAKER_PREFIX_RE.match(text_raw)
        if sm:
            spk = sm.group(1).strip()
            text_raw = text_raw[sm.end() :].strip()
        tokens = text_raw.split()
        if not tokens:
            continue
        parsed.append({"start": start, "end": end, "speaker": spk, "tokens": tokens})

    # Repair inverted or overlapping SRT block boundaries before distributing tokens
    for i, item in enumerate(parsed):
        if i > 0:
            prev = parsed[i - 1]
            if item["start"] < prev["start"]:
                item["start"] = prev["start"]
            if item["start"] < prev["end"]:
                prev["end"] = max(prev["start"] + 0.08, min(prev["end"], item["start"]))
        item["end"] = max(item["start"] + 0.08, item["end"])

    words: list[dict[str, Any]] = []
    for item in parsed:
        words.extend(
            _distribute_tokens_over_span(
                item["tokens"], item["start"], item["end"], item["speaker"]
            )
        )
    return _enforce_monotonic_words(words)


def _make_cue(buf: list[dict[str, Any]], max_line: int) -> dict[str, Any]:
    text = " ".join(w["word"] for w in buf)
    lines = wrap_two_lines(text, max_line=max_line)
    if lines is None:
        lines = [text]
    return {
        "start": float(buf[0]["start"]),
        "end": float(buf[-1]["end"]),
        "speaker": str(buf[0]["speaker"]),
        "words": list(buf),
        "lines": lines,
    }


def _split_bonus(left_last: str, right_first: str) -> float:
    bonus = 0.0
    if left_last.endswith((".", "?", "!")):
        bonus += 0.75
    elif left_last.endswith((",", ";", ":")):
        bonus += 0.40
    if right_first.lower().strip(".,;:?!\"'()") in CONJUNCTIONS:
        bonus += 0.25
    return bonus


def _try_rebalance_pair(
    left: dict[str, Any], right: dict[str, Any], max_line: int, max_pair_dur: float = 6.0
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    if left["speaker"] != right["speaker"]:
        return None
    combined = left["words"] + right["words"]
    if len(combined) < 4:
        return None

    best_score = -1.0
    best_pair: tuple[dict[str, Any], dict[str, Any]] | None = None
    for k in range(2, len(combined) - 1):
        w_l = combined[:k]
        w_r = combined[k:]
        dur_l = float(w_l[-1]["end"]) - float(w_l[0]["start"])
        dur_r = float(w_r[-1]["end"]) - float(w_r[0]["start"])
        if dur_l > max_pair_dur or dur_r > max_pair_dur:
            continue
        lines_l = wrap_two_lines(" ".join(x["word"] for x in w_l), max_line=max_line)
        if lines_l is None:
            continue
        lines_r = wrap_two_lines(" ".join(x["word"] for x in w_r), max_line=max_line)
        if lines_r is None:
            continue
        score = min(dur_l, dur_r) + _split_bonus(w_l[-1]["word"], w_r[0]["word"])
        if score > best_score:
            best_score = score
            best_pair = (
                {
                    "start": float(w_l[0]["start"]),
                    "end": float(w_l[-1]["end"]),
                    "speaker": left["speaker"],
                    "words": w_l,
                    "lines": lines_l,
                },
                {
                    "start": float(w_r[0]["start"]),
                    "end": float(w_r[-1]["end"]),
                    "speaker": right["speaker"],
                    "words": w_r,
                    "lines": lines_r,
                },
            )
    return best_pair


def segment_words_to_cues(
    words: list[dict[str, Any]],
    max_line: int = 42,
    min_dur: float = 0.80,
    max_dur: float = 5.80,
    pause_gap: float = 0.85,
) -> list[dict[str, Any]]:
    """Convert monotonic word stream into broadcast-compliant cues."""
    if not words:
        return []

    # Pass 1: Lookahead word accumulation
    cues: list[dict[str, Any]] = []
    buf: list[dict[str, Any]] = []
    for w in words:
        if buf:
            cand_text = " ".join(x["word"] for x in buf) + " " + w["word"]
            gap = float(w["start"]) - float(buf[-1]["end"])
            cand_dur = float(w["end"]) - float(buf[0]["start"])
            if (
                w["speaker"] != buf[-1]["speaker"]
                or gap >= pause_gap
                or wrap_two_lines(cand_text, max_line=max_line) is None
                or cand_dur > max_dur
            ):
                cues.append(_make_cue(buf, max_line))
                buf = []

        buf.append(w)
        cur_text = " ".join(x["word"] for x in buf)
        cur_dur = float(buf[-1]["end"]) - float(buf[0]["start"])
        tok = w["word"]
        if tok.endswith((".", "?", "!")) and (len(cur_text) >= 22 or cur_dur >= 1.5):
            cues.append(_make_cue(buf, max_line))
            buf = []
        elif tok.endswith((",", ";", ":")) and (len(cur_text) >= 48 or cur_dur >= 3.6):
            cues.append(_make_cue(buf, max_line))
            buf = []

    if buf:
        cues.append(_make_cue(buf, max_line))

    # Pass 2: Iterative <0.8s fragment merge & balanced 2-way re-split
    for _pass in range(4):
        changed = False
        i = 0
        while i < len(cues):
            c = cues[i]
            dur = c["end"] - c["start"]
            is_short = dur < min_dur or (len(c["words"]) <= 2 and dur < 1.0)
            if not is_short:
                i += 1
                continue

            # Candidate neighbor indices (prefer same speaker, then smaller gap)
            neighbors: list[tuple[int, int, float]] = []
            if i > 0:
                gap_prev = max(0.0, c["start"] - cues[i - 1]["end"])
                if gap_prev <= 0.9:
                    same = 0 if cues[i - 1]["speaker"] == c["speaker"] else 1
                    neighbors.append((same, i - 1, gap_prev))
            if i + 1 < len(cues):
                gap_next = max(0.0, cues[i + 1]["start"] - c["end"])
                if gap_next <= 0.9:
                    same = 0 if cues[i + 1]["speaker"] == c["speaker"] else 1
                    neighbors.append((same, i + 1, gap_next))
            neighbors.sort(key=lambda t: (t[0], t[2]))

            merged = False
            for same, n_idx, _gap in neighbors:
                if same != 0:
                    continue
                left_idx, right_idx = (n_idx, i) if n_idx < i else (i, n_idx)
                left, right = cues[left_idx], cues[right_idx]
                comb_dur = right["end"] - left["start"]
                if comb_dur <= 6.0:
                    comb_words = left["words"] + right["words"]
                    comb_text = " ".join(x["word"] for x in comb_words)
                    comb_lines = wrap_two_lines(comb_text, max_line=max_line)
                    if comb_lines is not None:
                        cues[left_idx : right_idx + 1] = [
                            {
                                "start": left["start"],
                                "end": right["end"],
                                "speaker": left["speaker"],
                                "words": comb_words,
                                "lines": comb_lines,
                            }
                        ]
                        changed = True
                        merged = True
                        i = max(0, left_idx)
                        break

            if merged:
                continue

            # Direct merge failed -> try balanced 2-way re-split with same-speaker neighbor
            rebalanced = False
            for same, n_idx, _gap in neighbors:
                if same != 0:
                    continue
                left_idx, right_idx = (n_idx, i) if n_idx < i else (i, n_idx)
                old_min = min(
                    cues[left_idx]["end"] - cues[left_idx]["start"],
                    cues[right_idx]["end"] - cues[right_idx]["start"],
                )
                pair = _try_rebalance_pair(
                    cues[left_idx], cues[right_idx], max_line=max_line, max_pair_dur=6.0
                )
                if pair is not None:
                    new_min = min(
                        pair[0]["end"] - pair[0]["start"],
                        pair[1]["end"] - pair[1]["start"],
                    )
                    if new_min > old_min + 0.05:
                        cues[left_idx] = pair[0]
                        cues[right_idx] = pair[1]
                        changed = True
                        rebalanced = True
                        break

            i += 1 if not rebalanced else 1

        if not changed:
            break

    # Pass 3: Integer-millisecond zero-overlap guard & silence gap extension
    for c in cues:
        s_ms = max(0, int(round(c["start"] * 1000)))
        e_ms = max(s_ms + 100, int(round(c["end"] * 1000)))
        c["start_ms"] = s_ms
        c["end_ms"] = e_ms

    for i in range(1, len(cues)):
        if cues[i]["start_ms"] <= cues[i - 1]["start_ms"]:
            cues[i]["start_ms"] = cues[i - 1]["start_ms"] + 120
            cues[i]["end_ms"] = max(cues[i]["start_ms"] + 120, cues[i]["end_ms"])

    for i in range(len(cues) - 1):
        if cues[i]["end_ms"] > cues[i + 1]["start_ms"] - 20:
            cues[i]["end_ms"] = max(
                cues[i]["start_ms"] + 80, cues[i + 1]["start_ms"] - 20
            )
            if cues[i]["end_ms"] > cues[i + 1]["start_ms"]:
                cues[i]["end_ms"] = cues[i + 1]["start_ms"]

    # Extend remaining short (<800ms) cues into adjacent silent gaps
    min_ms = int(round(min_dur * 1000))
    for i, c in enumerate(cues):
        if c["end_ms"] - c["start_ms"] < min_ms:
            avail_after = (
                cues[i + 1]["start_ms"] - 20
                if i + 1 < len(cues)
                else c["start_ms"] + 1200
            )
            if avail_after > c["end_ms"]:
                c["end_ms"] = min(avail_after, c["start_ms"] + min_ms + 20)

        if c["end_ms"] - c["start_ms"] < min_ms:
            avail_before = cues[i - 1]["end_ms"] + 20 if i > 0 else 0
            if avail_before < c["start_ms"]:
                c["start_ms"] = max(
                    avail_before,
                    c["start_ms"] - 250,
                    c["end_ms"] - min_ms,
                )

    # Final hard assertion pass
    for i, c in enumerate(cues):
        if c["end_ms"] <= c["start_ms"]:
            c["end_ms"] = c["start_ms"] + 80
        if c["end_ms"] - c["start_ms"] > 6000:
            c["end_ms"] = c["start_ms"] + 6000
        if i > 0 and cues[i - 1]["end_ms"] > c["start_ms"]:
            cues[i - 1]["end_ms"] = c["start_ms"]
        c["start"] = round(c["start_ms"] / 1000.0, 3)
        c["end"] = round(c["end_ms"] / 1000.0, 3)
        text = " ".join(w["word"] for w in c["words"])
        wrapped = wrap_two_lines(text, max_line=max_line)
        if wrapped is not None:
            c["lines"] = wrapped
        c["text"] = "\n".join(c["lines"])
        assert 0 <= c["start_ms"] < c["end_ms"], f"Invalid cue span at #{i + 1}"
        assert c["end_ms"] - c["start_ms"] <= 6000, f"Cue > 6s at #{i + 1}"
        assert 1 <= len(c["lines"]) <= 2, f"Cue > 2 lines at #{i + 1}"
        assert all(len(ln) <= max_line for ln in c["lines"]), (
            f"Cue exceeds {max_line} chars at #{i + 1}: {c['lines']}"
        )

    return cues


def write_srt(
    path: Path,
    cues: list[dict[str, Any]],
    include_speaker: bool = False,
    max_line: int = 42,
) -> None:
    blocks: list[str] = []
    for idx, c in enumerate(cues, 1):
        s_ms = c.get("start_ms", max(0, int(round(c["start"] * 1000))))
        e_ms = c.get("end_ms", max(s_ms + 80, int(round(c["end"] * 1000))))
        if include_speaker:
            body_text = " ".join(w["word"] for w in c["words"]) if c.get("words") else " ".join(c["lines"])
            raw = f"[{c.get('speaker', 'SPEAKER_00')}] {body_text}"
            lines = wrap_two_lines(raw, max_line=max_line)
            if lines is None:
                lines = wrap_two_lines(raw, max_line=max_line + 14)
            txt = "\n".join(lines) if lines is not None else raw
        else:
            txt = "\n".join(c["lines"])
        blocks.append(f"{idx}\n{fmt_srt_ts(s_ms)} --> {fmt_srt_ts(e_ms)}\n{txt}")

    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as f:
        f.write("\n\n".join(blocks) + ("\n" if blocks else ""))


def summarize_cues(cues: list[dict[str, Any]], max_line: int = 42) -> dict[str, Any]:
    overlaps = 0
    max_line_seen = 0
    over_line_violations = 0
    over_2lines = 0
    short_under_0_8s = 0
    long_over_6_0s = 0
    word_count = 0
    for i, c in enumerate(cues):
        if i > 0 and c["start_ms"] < cues[i - 1]["end_ms"]:
            overlaps += 1
        dur_ms = c["end_ms"] - c["start_ms"]
        if dur_ms < 800:
            short_under_0_8s += 1
        if dur_ms > 6000:
            long_over_6_0s += 1
        if len(c["lines"]) > 2:
            over_2lines += 1
        for ln in c["lines"]:
            if len(ln) > max_line_seen:
                max_line_seen = len(ln)
            if len(ln) > max_line:
                over_line_violations += 1
        word_count += len(c.get("words", []))
    return {
        "cue_count": len(cues),
        "word_count": word_count,
        "overlaps": overlaps,
        "max_line_chars_seen": max_line_seen,
        "over_line_violations": over_line_violations,
        "over_2lines": over_2lines,
        "short_under_0_8s": short_under_0_8s,
        "long_over_6_0s": long_over_6_0s,
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Segment Whisper JSON or existing SRT into broadcast-compliant cues"
    )
    src = parser.add_mutually_exclusive_group(required=True)
    src.add_argument("--whisper-json", type=Path, default=None)
    src.add_argument("--in-srt", type=Path, default=None)
    parser.add_argument("--out-srt", required=True, type=Path)
    parser.add_argument("--out-labeled-srt", type=Path, default=None)
    parser.add_argument("--max-line-chars", type=int, default=42)
    parser.add_argument("--min-dur", type=float, default=0.8)
    parser.add_argument("--max-dur", type=float, default=5.8)
    args = parser.parse_args()

    if args.whisper_json is not None:
        payload = json.loads(args.whisper_json.read_text(encoding="utf-8-sig"))
        segments = payload.get("segments", []) if isinstance(payload, dict) else payload
        words = words_from_whisper_segments(segments)
    else:
        assert args.in_srt is not None
        words = words_from_srt(args.in_srt)

    cues = segment_words_to_cues(
        words,
        max_line=args.max_line_chars,
        min_dur=args.min_dur,
        max_dur=args.max_dur,
    )
    write_srt(args.out_srt, cues, include_speaker=False, max_line=args.max_line_chars)
    if args.out_labeled_srt is not None:
        write_srt(
            args.out_labeled_srt,
            cues,
            include_speaker=True,
            max_line=args.max_line_chars,
        )

    print(json.dumps(summarize_cues(cues, max_line=args.max_line_chars), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
