#!/usr/bin/env python3
"""
Cross-OS Korean/Multilingual Transparent PNG Subtitle Strip Generator (Pillow).

Supports speaker-role color coding (NO name tags):
  - READER (타로마스터): #FFFFFF (crisp white)
  - CLIENT (내담자):     #7DD3FC (sky blue, with '— ' dialogue prefix)
  - GUEST  (관전자):     #FDE68A (soft amber, with '— ' dialogue prefix)

Reads a remapped segments JSON (preferred, preserves speaker_role) or an SRT file
(auto-infers CLIENT when a cue begins with '—').
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont


TIME_RE = re.compile(
    r"(\d{2}):(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*(\d{2}):(\d{2}):(\d{2})[,.](\d{3})"
)

SPEAKER_COLORS: dict[str, tuple[int, int, int, int]] = {
    "READER": (255, 255, 255, 255),  # #FFFFFF
    "CLIENT": (125, 211, 252, 255),  # #7DD3FC
    "GUEST": (253, 230, 138, 255),   # #FDE68A
}


def find_korean_font() -> str:
    candidates = [
        r"C:\Windows\Fonts\malgunbd.ttf",
        r"C:\Windows\Fonts\NotoSansKR-VF.ttf",
        r"C:\Windows\Fonts\malgun.ttf",
        "/System/Library/Fonts/AppleSDGothicNeo.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
        "/usr/share/fonts/truetype/nanum/NanumGothicBold.ttf",
    ]
    for c in candidates:
        if Path(c).exists():
            return c
    raise FileNotFoundError("No Korean TrueType/OpenType font found.")


def _to_sec(h: str, m: str, s: str, ms: str) -> float:
    return int(h) * 3600 + int(m) * 60 + int(s) + int(ms) / 1000.0


def load_cues_from_srt(srt_path: Path) -> list[dict[str, Any]]:
    raw = srt_path.read_text(encoding="utf-8-sig").strip()
    if not raw:
        return []
    blocks = re.split(r"\r?\n\r?\n+", raw)
    cues: list[dict[str, Any]] = []
    for blk in blocks:
        lines = [ln.rstrip() for ln in blk.splitlines()]
        if len(lines) < 3:
            continue
        m = TIME_RE.search(lines[1])
        if not m:
            continue
        txt = "\n".join(lines[2:]).strip()
        role = "CLIENT" if txt.lstrip().startswith("—") else "READER"
        cues.append(
            {
                "id": int(lines[0].strip()),
                "start": round(_to_sec(*m.groups()[:4]), 3),
                "end": round(_to_sec(*m.groups()[4:]), 3),
                "speaker_role": role,
                "text": txt,
            }
        )
    return cues


def load_cues_from_json(json_path: Path) -> tuple[list[dict[str, Any]], float]:
    data = json.loads(json_path.read_text(encoding="utf-8-sig"))
    cues = []
    for s in data.get("segments", []):
        txt = str(s.get("text_ko") or s.get("text") or "").strip()
        role = str(
            s.get("speaker_role")
            or ("CLIENT" if txt.lstrip().startswith("—") else "READER")
        ).upper()
        if role not in SPEAKER_COLORS:
            role = "READER"
        cues.append(
            {
                "id": int(s["id"]),
                "start": float(s["start"]),
                "end": float(s["end"]),
                "speaker_role": role,
                "text": txt,
            }
        )
    return cues, float(data.get("total_duration_sec", 0.0))


def render_sub_pngs(
    cues: list[dict[str, Any]],
    total_duration_sec: float,
    out_dir: Path,
    width: int = 1920,
    height: int = 220,
    font_size: int = 44,
    bottom_margin: int = 0,
    font_path: str | None = None,
) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    fpath = font_path or find_korean_font()
    font = ImageFont.truetype(fpath, size=font_size)

    blank = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    blank.save(out_dir / "blank.png")

    for c in cues:
        img = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        text = c["text"].strip()
        if text:
            role = str(c.get("speaker_role", "READER")).upper()
            text_color = SPEAKER_COLORS.get(role, SPEAKER_COLORS["READER"])
            draw = ImageDraw.Draw(img)
            bbox = draw.multiline_textbbox(
                (0, 0),
                text,
                font=font,
                align="center",
                spacing=10,
                stroke_width=2,
            )
            tw = bbox[2] - bbox[0]
            th = bbox[3] - bbox[1]
            pad_x = 34
            pad_y = 18
            box_w = tw + pad_x * 2
            box_h = th + pad_y * 2
            box_x = (width - box_w) / 2.0
            if bottom_margin > 0:
                box_y = height - bottom_margin - box_h
            else:
                box_y = (height - box_h) / 2.0

            draw.rounded_rectangle(
                [box_x, box_y, box_x + box_w, box_y + box_h],
                radius=16,
                fill=(18, 23, 34, 232),
                outline=(45, 55, 76, 180),
                width=1,
            )
            tx = box_x + pad_x - bbox[0]
            ty = box_y + pad_y - bbox[1]
            draw.multiline_text(
                (tx, ty),
                text,
                font=font,
                fill=text_color,
                align="center",
                spacing=10,
                stroke_width=2,
                stroke_fill=(0, 0, 0, 190),
            )
        img.save(out_dir / f"sub_{c['id']:04d}.png")

    concat_lines = ["ffconcat version 1.0"]
    cursor = 0.0
    min_dur = 0.02
    for c in sorted(cues, key=lambda x: x["start"]):
        if c["start"] > cursor + min_dur:
            gap = c["start"] - cursor
            concat_lines.append("file 'blank.png'")
            concat_lines.append(f"duration {gap:.3f}")
            cursor = c["start"]
        dur = max(min_dur, c["end"] - cursor)
        concat_lines.append(f"file 'sub_{c['id']:04d}.png'")
        concat_lines.append(f"duration {dur:.3f}")
        cursor += dur

    end_target = max(total_duration_sec, cursor)
    if end_target > cursor + min_dur:
        concat_lines.append("file 'blank.png'")
        concat_lines.append(f"duration {end_target - cursor + 0.5:.3f}")
    concat_lines.append("file 'blank.png'")

    concat_path = out_dir / "subs_concat.txt"
    with concat_path.open("w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(concat_lines) + "\n")
    return concat_path


def main() -> None:
    parser = argparse.ArgumentParser(description="Render speaker-colored transparent subtitle PNGs via Pillow")
    src = parser.add_mutually_exclusive_group(required=True)
    src.add_argument("--srt", type=Path, default=None)
    src.add_argument("--remapped-json", type=Path, default=None)
    parser.add_argument("--duration", type=float, default=0.0)
    parser.add_argument("--out-dir", required=True, type=Path)
    parser.add_argument("--width", type=int, default=1920)
    parser.add_argument("--height", type=int, default=220)
    parser.add_argument("--font-size", type=int, default=44)
    parser.add_argument("--bottom-margin", type=int, default=0)
    parser.add_argument("--font-path", type=str, default=None)
    args = parser.parse_args()

    if args.srt is not None:
        cues = load_cues_from_srt(args.srt)
        dur = args.duration if args.duration > 0 else (cues[-1]["end"] + 0.5 if cues else 1.0)
    else:
        assert args.remapped_json is not None
        cues, dur_json = load_cues_from_json(args.remapped_json)
        dur = args.duration if args.duration > 0 else dur_json

    concat_path = render_sub_pngs(
        cues=cues,
        total_duration_sec=dur,
        out_dir=args.out_dir,
        width=args.width,
        height=args.height,
        font_size=args.font_size,
        bottom_margin=args.bottom_margin,
        font_path=args.font_path,
    )
    print(f"Rendered {len(cues)} speaker-colored subtitle PNGs -> {concat_path}")


if __name__ == "__main__":
    main()
