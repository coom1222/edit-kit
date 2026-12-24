"""프리셋 모양대로 화면을 그리고 ffmpeg로 합친다."""

from __future__ import annotations

import shutil
import sys
import tempfile
import time
from pathlib import Path

import render_sub_pngs_pil as subs  # tools/
from PIL import Image, ImageColor, ImageDraw, ImageFont

from . import KitError, subtitle
from .media import ffmpeg, video_encoder
from .project import Project, read_json
from .timeline import build_output, build_timeline


def font_path(project: Project, weight: str) -> str:
    os_name = {"win32": "windows", "darwin": "macos"}.get(sys.platform, "linux")
    for cand in project.preset["fonts"][weight][os_name]:
        if Path(cand).exists():
            return cand
    return subs.find_korean_font()


def _draw_fit(draw: ImageDraw.ImageDraw, xy: tuple[int, int], text: str, font_file: str, size: int, color: str, max_w: int) -> int:
    """폭을 넘으면 글자를 줄이고, 그래도 넘으면 말줄임한다. 그린 글자의 오른쪽 끝을 돌려준다."""
    small = max(14, int(size * 0.7))
    font = ImageFont.truetype(font_file, size)
    while size > small and draw.textlength(text, font=font) > max_w:
        size -= 1
        font = ImageFont.truetype(font_file, size)
    if draw.textlength(text, font=font) > max_w:
        while text and draw.textlength(text + "…", font=font) > max_w:
            text = text[:-1]
        text += "…"
    draw.text(xy, text, font=font, fill=color)
    return draw.textbbox(xy, text, font=font)[2]


def fit_box(project: Project, src: dict) -> tuple[int, int, int, int]:
    """원본 비율을 지키며 영상 영역 가운데에 놓은 (너비, 높이, x, y). 모두 짝수."""
    vp, cw = project.preset["viewport"], project.preset["canvas"]["width"]
    small = vp["small_source"] if src["width"] < vp["small_source"]["below_width"] else vp
    scale = min(small["max_width"] / src["width"], small["max_height"] / src["height"])
    w, h = (int(round(v * scale)) // 2 * 2 for v in (src["width"], src["height"]))
    return w, h, (cw - w) // 4 * 2, (vp["y0"] + (vp["y1"] - vp["y0"] - h) // 2) // 2 * 2


def draw_frame(project: Project, src: dict, path: Path) -> None:
    """영상 뒤에 깔리는 배경(헤더, 테두리, 자막바)."""
    p, bold, regular = project.preset, font_path(project, "bold"), font_path(project, "regular")
    W, H, head, bar = p["canvas"]["width"], p["canvas"]["height"], p["header"], p["subtitle_bar"]
    img = Image.new("RGB", (W, H), p["canvas"]["background"])
    d = ImageDraw.Draw(img)
    if head["enabled"]:
        hh = head["height"]
        off = (hh - 84) // 2  # 좌표는 높이 84 기준
        d.rectangle([0, 0, W, hh], fill=head["background"])
        d.line([0, hh, W, hh], fill=head["line"])
        right = W - 48
        if head["legend"] and len(project.roles) > 1:
            text = "  ·  ".join(f"{r.get('color_name', '')}{'(' + r['prefix'].strip() + ')' if r.get('prefix') else ''}: {r['label']}"
                                for r in project.roles.values())
            font = ImageFont.truetype(regular, head["legend_size"])
            right -= int(d.textlength(text, font=font)) + 1
            d.text((right, 30 + off), text, font=font, fill=head["legend_color"])
            right -= 40
        d.rectangle([48, 22 + off, 54, 62 + off], fill=head["accent"])
        x = 70
        if src.get("badge"):
            x = _draw_fit(d, (x, 26 + off), src["badge"], bold, head["badge_size"], head["accent"], 520) + 22
            d.line([x, 26 + off, x, 58 + off], fill=head["separator"])
            x += 22
        _draw_fit(d, (x, 23 + off), src.get("title", ""), bold, head["title_size"], head["title_color"], right - x)
    if p["viewport"]["border"]:
        w, h, x, y = fit_box(project, src)
        d.rounded_rectangle([x - 3, y - 3, x + w + 2, y + h + 2], radius=6, fill="#000000", outline=p["viewport"]["border"], width=2)
    if bar["background"]:
        d.rectangle([0, bar["y"], W, H], fill=bar["background"])
        d.line([0, bar["y"], W, bar["y"]], fill=bar["line"])
    img.save(path)


def draw_card(project: Project, item: dict, path: Path) -> None:
    c, bold, regular = project.preset["title_card"], font_path(project, "bold"), font_path(project, "regular")
    W, H = project.preset["canvas"]["width"], project.preset["canvas"]["height"]
    m, y = W // 12, H * 290 // 1080
    img = Image.new("RGB", (W, H), c["background"])
    d = ImageDraw.Draw(img)
    d.rectangle([m, y, m + 90, y + 7], fill=c["accent"])
    _draw_fit(d, (m, y + 34), item.get("eyebrow", ""), bold, 30, c["accent"], W - 2 * m)
    _draw_fit(d, (m, y + 118), item["headline"], bold, c["headline_size"], c["headline_color"], W - 2 * m)
    d.line([m, y + 270, W - m, y + 270], fill=c["line"], width=2)
    _draw_fit(d, (m, y + 306), item.get("subnote", ""), regular, 32, c["subnote_color"], W - 2 * m)
    _draw_fit(d, (m, H - 120), c["footer"], regular, 22, c["footer_color"], W - 2 * m)
    img.save(path)


def join_touching(items: list[dict], fps: int) -> list[dict]:
    """맞닿은 컷은 한 덩어리로 렌더해 이음매의 소리 끊김을 없앤다."""
    out: list[dict] = []
    for it in items:
        last = out[-1] if out else None
        if (last and it["type"] == last["type"] == "cut" and it["clip_id"] == last["clip_id"]
                and abs(last["start"] + last["frames"] / fps - it["start"]) < 0.034):
            last["frames"] += it["frames"]
        else:
            out.append(dict(it))
    return out


def render(project: Project, oid: str | None = None, preview: list[str] | None = None) -> dict:
    """출력 하나를 만든다. preview에 cut_id를 주면 그 컷만 04_output/preview.mp4로 만든다."""
    out = project.output(oid)
    p = project.preset
    fps, W = p["canvas"]["fps"], p["canvas"]["width"]
    cuts = read_json(project.cuts_path)["cuts"]
    items = build_timeline(project, cuts, preview) if preview else build_output(project, cuts, out)
    total = items[-1]["new_end"]
    if preview:
        used = {it["clip_id"] for it in items if it["type"] == "cut"}
        cues = [{"id": i, "start": c["s"] / 1000, "end": c["e"] / 1000, "speaker_role": c["role"], "text": "\n".join(c["lines"])}
                for i, c in enumerate(subtitle.make_cues(
                    project, items, {s: subtitle.transcript_words(project, s) for s in sorted(used)}), 1)]
        final = project.root / "04_output" / "preview.mp4"
    else:
        data = read_json(project.segments_path(out))
        if not subtitle.matches_timeline(data, items):
            raise KitError("컷이 바뀌었는데 자막이 예전 것입니다. subtitle을 먼저 실행하세요.")
        cues, final = data["segments"], project.video_path(out)

    # tools/render_sub_pngs_pil.py의 색 표를 프리셋 역할로 바꿔 끼운다
    subs.SPEAKER_COLORS.clear()
    subs.SPEAKER_COLORS.update({r.upper(): (*ImageColor.getrgb(v["color"]), 255) for r, v in project.roles.items()})
    subs.SPEAKER_COLORS.setdefault("READER", (255, 255, 255, 255))

    times: dict[str, float] = {}
    final.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="edit_kit_render_") as tmp_name:
        tmp, t0 = Path(tmp_name), time.perf_counter()
        frames: dict[str, Path] = {}
        parts = join_touching(items, fps)
        quick = ["-r", fps, "-c:v", "libx264", "-preset", "ultrafast", "-crf", 16, "-pix_fmt", "yuv420p",
                 "-c:a", "pcm_s16le", "-ar", 48000, "-ac", 2]
        for n, it in enumerate(parts, 1):
            seg, dur = tmp / f"seg_{n:03d}.mov", it["frames"] / fps
            if it["type"] == "title_card":
                card, fade = tmp / f"card_{n}.png", p["title_card"]["fade"]
                draw_card(project, it, card)
                ffmpeg("-loglevel", "error", "-i", card, "-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=48000",
                       "-filter_complex", f"[0:v]format=yuv420p,loop=loop=-1:size=1,setpts=N/{fps}/TB,fade=t=in:d={fade},"
                       f"fade=t=out:st={dur - fade:.3f}:d={fade}[v];[1:a]atrim=0:{dur:.6f}[a]",
                       "-map", "[v]", "-map", "[a]", "-frames:v", it["frames"], *quick, seg, what=f"카드 {it['cut_id']}")
                continue
            src = project.source(it["clip_id"])
            if src["id"] not in frames:
                frames[src["id"]] = tmp / f"frame_{src['id']}.png"
                draw_frame(project, src, frames[src["id"]])
            w, h, x, y = fit_box(project, src)
            small = p["viewport"]["small_source"]
            sharp = ",unsharp=3:3:0.35:3:3:0.0" if small["unsharp"] and src["width"] < small["below_width"] else ""
            ffmpeg("-loglevel", "error", "-ss", f"{it['start']:.3f}", "-t", f"{dur + 0.5:.3f}", "-i", project.source_path(src),
                   "-i", frames[src["id"]], "-filter_complex",
                   f"[0:v]scale={w}:{h}:flags=lanczos{sharp},setsar=1,fps={fps},tpad=stop_mode=clone:stop_duration=2[vid];"
                   f"[1:v]format=yuv420p,loop=loop=-1:size=1,setpts=N/{fps}/TB[bg];[bg][vid]overlay={x}:{y}:shortest=1[v];"
                   f"[0:a:0]aresample=48000,apad,atrim=0:{dur:.6f},afade=t=in:d=0.06,afade=t=out:st={max(0, dur - 0.06):.3f}:d=0.06[a]",
                   "-map", "[v]", "-map", "[a]", "-frames:v", it["frames"], *quick, seg, what=f"컷 {it['cut_id']}")
            print(f"  컷 {n}/{len(parts)} {it['cut_id']} ({dur:.1f}초)", flush=True)
        listing = tmp / "parts.txt"
        listing.write_text("".join(f"file 'seg_{n:03d}.mov'\n" for n in range(1, len(parts) + 1)), encoding="utf-8")
        times["cut_sec"], t0 = time.perf_counter() - t0, time.perf_counter()

        bar = p["subtitle_bar"]
        strip = subs.render_sub_pngs(cues, total, tmp / "subs", width=W, height=bar["height"],
                                     font_size=bar["font_size"], font_path=font_path(project, "bold"))
        times["sub_png_sec"], t0 = time.perf_counter() - t0, time.perf_counter()

        encoder, vargs = video_encoder()
        a = p["audio"]
        source = ["-f", "concat", "-safe", 0, "-i", listing]
        done = tmp / "final.mp4"
        ffmpeg("-loglevel", "error", *source, "-f", "concat", "-safe", 0, "-i", strip, "-filter_complex",
               f"[1:v]fps={fps},format=rgba[sub];[0:v][sub]overlay=0:{bar['y']}:eof_action=pass,format=yuv420p[v]",
               "-map", "[v]", "-map", "0:a:0", "-r", fps, *vargs,
               "-af", f"loudnorm=I={a['lufs']}:TP={a['true_peak']}:LRA={a['lra']},aresample=48000",
               "-c:a", "aac", "-b:a", "192k", "-ac", 2, "-t", f"{total:.3f}", "-movflags", "+faststart", done, what="최종 합성")
        _move(done, final)
        if out.get("rough") and not preview:
            ffmpeg("-loglevel", "error", *source, "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", tmp / "rough.mp4", what="컷본 저장")
            _move(tmp / "rough.mp4", project.root / "03_edit" / f"{out['id']}_rough.mp4")
        times["final_sec"] = time.perf_counter() - t0
    return {"file": str(final), "encoder": encoder, "duration_sec": total, "cues": len(cues),
            "size_mb": round(final.stat().st_size / 1e6, 2), **{k: round(v, 2) for k, v in times.items()}}


def _move(src: Path, dst: Path) -> None:
    dst.unlink(missing_ok=True)
    shutil.move(src, dst)


def frame_sheet(project: Project, video: Path, cues: list[dict], path: Path, count: int = 6) -> None:
    """역할마다 한 장씩, 나머지는 고르게 뽑은 검수용 프레임 모음."""
    if not cues:
        return
    picks = {next(c["id"] for c in cues if c["speaker_role"] == r): None for r in {c["speaker_role"] for c in cues}}
    longest = max(cues, key=lambda c: max(map(len, c["text"].split("\n"))))
    picks[longest["id"]] = None
    for i in range(count):
        if len(picks) < count:
            picks[cues[i * (len(cues) - 1) // max(1, count - 1)]["id"]] = None
    chosen = [c for c in cues if c["id"] in picks]
    tw = 800
    th = tw * project.preset["canvas"]["height"] // project.preset["canvas"]["width"]
    sheet = Image.new("RGB", (tw * 2 + 12, (th + 12) * ((len(chosen) + 1) // 2)), "#30363D")
    with tempfile.TemporaryDirectory(prefix="edit_kit_qa_") as tmp:
        for i, c in enumerate(chosen):
            shot = Path(tmp) / f"{i}.png"
            ffmpeg("-loglevel", "error", "-ss", f"{(c['start'] + c['end']) / 2:.3f}", "-i", video, "-frames:v", 1, shot, what="프레임 추출")
            with Image.open(shot) as im:
                sheet.paste(im.resize((tw, th)), ((i % 2) * (tw + 12), (i // 2) * (th + 12)))
    path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(path)
