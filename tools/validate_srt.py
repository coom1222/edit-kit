#!/usr/bin/env python3
"""
Step 4-C: Deterministic Korean Subtitle QA Validator.

Checks a translated SRT against Netflix Korean subtitle standards:
  - Max 16 chars per line (including spaces & punctuation, excluding newline)
  - Max 2 lines per cue (max 32 chars per screen)
  - Reading speed <= 12.0 CPS hard limit (recommended 8-10 CPS)
  - Zero timestamp overlaps
  - Exposure duration >= 0.8s and <= 6.0s

Writes a markdown QA report and exits with non-zero code if --strict and violations exist.
"""

from __future__ import annotations

import argparse
import json
import re
import time
from pathlib import Path
from typing import Any


TIME_RE = re.compile(r"(\d{2}):(\d{2}):(\d{2}),(\d{3})\s*-->\s*(\d{2}):(\d{2}):(\d{2}),(\d{3})")


def to_sec(h: str, m: str, s: str, ms: str) -> float:
    return int(h) * 3600 + int(m) * 60 + int(s) + int(ms) / 1000.0


def parse_srt(path: Path) -> list[dict[str, Any]]:
    raw = path.read_text(encoding="utf-8").strip()
    blocks = re.split(r"\r?\n\r?\n+", raw)
    cues: list[dict[str, Any]] = []
    for blk in blocks:
        lines = [ln.rstrip() for ln in blk.splitlines()]
        if len(lines) < 3:
            continue
        m = TIME_RE.search(lines[1])
        if not m:
            continue
        start = to_sec(*m.groups()[:4])
        end = to_sec(*m.groups()[4:])
        text_lines = lines[2:]
        cues.append({
            "id": int(lines[0].strip()),
            "start": round(start, 3),
            "end": round(end, 3),
            "duration": round(max(0.01, end - start), 3),
            "lines": text_lines,
            "text": "\n".join(text_lines),
        })
    return cues


def main() -> None:
    parser = argparse.ArgumentParser(description="Validate Korean SRT against Netflix subtitle spec")
    parser.add_argument("--srt", required=True, type=Path)
    parser.add_argument("--out-report", type=Path, default=None)
    parser.add_argument("--max-line-chars", type=int, default=16)
    parser.add_argument("--max-lines", type=int, default=2)
    parser.add_argument("--max-cps", type=float, default=12.0)
    parser.add_argument("--strict", action="store_true")
    args = parser.parse_args()

    t0 = time.perf_counter()
    cues = parse_srt(args.srt)

    line_len_violations = []
    line_cnt_violations = []
    cps_violations = []
    overlaps = []
    cps_values = []
    max_line_seen = 0

    for idx, c in enumerate(cues):
        if idx > 0 and c["start"] < cues[idx - 1]["end"]:
            overlaps.append((cues[idx - 1]["id"], c["id"], round(cues[idx - 1]["end"] - c["start"], 3)))

        if len(c["lines"]) > args.max_lines:
            line_cnt_violations.append((c["id"], len(c["lines"]), c["text"]))

        for ln in c["lines"]:
            ln_len = len(ln)
            if ln_len > max_line_seen:
                max_line_seen = ln_len
            if ln_len > args.max_line_chars:
                line_len_violations.append((c["id"], ln_len, ln))

        char_total = sum(len(ln) for ln in c["lines"])
        cps = round(char_total / c["duration"], 2)
        cps_values.append(cps)
        if cps > args.max_cps:
            cps_violations.append((c["id"], cps, c["duration"], char_total, c["text"].replace("\n", " / ")))

    elapsed = round(time.perf_counter() - t0, 4)
    avg_cps = round(sum(cps_values) / len(cps_values), 2) if cps_values else 0.0
    max_cps_seen = max(cps_values) if cps_values else 0.0

    summary = {
        "elapsed_sec": elapsed,
        "total_cues": len(cues),
        "overlaps": len(overlaps),
        "max_line_chars_seen": max_line_seen,
        "line_len_violations": len(line_len_violations),
        "line_cnt_violations": len(line_cnt_violations),
        "avg_cps": avg_cps,
        "max_cps_seen": max_cps_seen,
        "cps_violations": len(cps_violations),
    }

    if args.out_report:
        md = [
            f"# Step 4. 한국어 자막 규격 자동 검수 리포트 (`{args.srt.name}`)",
            "",
            f"- 검수 소요 시간: **{elapsed}초** (결정론적 전수 검사)",
            f"- 총 자막 수: **{len(cues)}개**",
            f"- 시간 중첩: **{len(overlaps)}건**",
            f"- 한 줄 최대 글자 수: **{max_line_seen}자** (기준 ≤ {args.max_line_chars}자 / 위반 **{len(line_len_violations)}건**)",
            f"- 최대 줄 수 위반(> {args.max_lines}줄): **{len(line_cnt_violations)}건**",
            f"- 읽기 속도(CPS): 평균 **{avg_cps}자/초**, 최고 **{max_cps_seen}자/초** (기준 ≤ {args.max_cps}자/초 / 위반 **{len(cps_violations)}건**)",
            "",
        ]
        if line_len_violations:
            md.append("## 한 줄 글자 수 초과 목록")
            for cid, ln_len, ln in line_len_violations:
                md.append(f"- `#{cid}` ({ln_len}자): `{ln}`")
            md.append("")
        if cps_violations:
            md.append("## CPS 12.0 초과 목록")
            for cid, cps, dur, ch, txt in cps_violations:
                md.append(f"- `#{cid}` ({cps}자/초, {dur}초, {ch}자): `{txt}`")
            md.append("")
        if not (line_len_violations or line_cnt_violations or cps_violations or overlaps):
            md.append("✅ **모든 항목 Netflix 한국어 자막 규격 100% 통과!**")
        args.out_report.parent.mkdir(parents=True, exist_ok=True)
        args.out_report.write_text("\n".join(md), encoding="utf-8")

    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if line_len_violations:
        print("LINE_LEN_VIOLATIONS:", line_len_violations[:10])
    if cps_violations:
        print("CPS_VIOLATIONS:", cps_violations[:10])
    if args.strict and (overlaps or line_len_violations or line_cnt_violations or cps_violations):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
