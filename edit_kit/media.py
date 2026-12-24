"""ffmpeg 호출 모음. ffprobe 없이 ffmpeg 하나만 있으면 동작한다."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from functools import lru_cache
from pathlib import Path

from . import REPO_ROOT, KitError


@lru_cache
def ffmpeg_bin() -> str:
    """EDIT_KIT_FFMPEG -> 가상환경 안 ffmpeg -> PATH 순서로 찾는다."""
    exe = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
    bindir = "Scripts" if os.name == "nt" else "bin"
    for cand in (os.environ.get("EDIT_KIT_FFMPEG"), REPO_ROOT / ".venv" / bindir / exe,
                 Path(sys.executable).parent / exe, shutil.which("ffmpeg")):
        if cand and Path(cand).is_file():
            return str(cand)
    raise KitError("ffmpeg를 찾지 못했습니다. PATH에 넣거나 EDIT_KIT_FFMPEG에 경로를 지정하세요.")


def ffmpeg(*args: object, what: str = "ffmpeg", check: bool = True) -> str:
    """ffmpeg를 실행하고 stderr(로그)를 돌려준다."""
    cmd = [ffmpeg_bin(), "-nostdin", "-y", "-hide_banner", *map(str, args)]
    res = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8", errors="replace")
    if check and res.returncode:
        raise KitError(f"{what} 실패:\n{res.stderr[-1500:]}")
    return res.stderr


def parse_probe(log: str) -> dict:
    """`ffmpeg -i` 로그에서 필요한 값만 읽는다. 회전·비정방 픽셀은 화면에 보이는 크기로 환산."""
    dur = re.search(r"Duration: (\d+):(\d+):([\d.]+)", log)
    video = re.search(r"Stream #.*?Video: (\w+).*?[ ,](\d{2,5})x(\d{2,5})(.*)", log)
    if not dur or not video:
        raise KitError("영상 정보를 읽지 못했습니다. 영상 파일이 맞는지 확인하세요.")
    w, h, rest = int(video[2]), int(video[3]), video[4]
    sar = re.search(r"SAR (\d+):(\d+)", rest)
    if sar and int(sar[1]) and int(sar[2]):
        w = round(w * int(sar[1]) / int(sar[2]))
    rot = re.search(r"rotation of (-?[\d.]+)", log)
    if rot and round(abs(float(rot[1]))) % 180 == 90:
        w, h = h, w
    fps = re.search(r"([\d.]+) fps", rest)
    audio = re.search(r"Stream #.*?Audio: (\w+)", log)
    return {
        "duration_sec": round(int(dur[1]) * 3600 + int(dur[2]) * 60 + float(dur[3]), 2),
        "width": w, "height": h, "fps": float(fps[1]) if fps else 30.0,
        "video_codec": video[1], "pix_fmt": (re.search(r"Video: .*?, (yuv\w+)", log) or [None, ""])[1],
        "audio_codec": audio[1] if audio else None,
    }


def probe(path: Path) -> dict:
    if not Path(path).is_file():
        raise KitError(f"영상 파일이 없습니다: {path}")
    return parse_probe(ffmpeg("-i", path, check=False))


def ingest(src: Path, dst: Path) -> str:
    """원본을 01_source에 mp4로 넣는다. 원본 파일은 바꾸지 않는다.

    브라우저 검수기가 바로 틀 수 있는 mp4(H.264/AAC)는 링크 또는 복사, 나머지는 변환한다.
    """
    info = probe(src)
    if dst.exists():
        raise KitError(f"이미 있습니다: {dst}")
    dst.parent.mkdir(parents=True, exist_ok=True)
    copy_v = info["video_codec"] == "h264" and info["pix_fmt"] in ("yuv420p", "yuvj420p")
    if copy_v and info["audio_codec"] == "aac" and src.suffix.lower() == ".mp4":
        try:
            os.link(src, dst)
            return "link"
        except OSError:  # 다른 드라이브면 하드링크가 안 된다
            shutil.copyfile(src, dst)
            return "copy"
    vcodec = ["-c:v", "copy"] if copy_v else ["-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p"]
    if info["audio_codec"]:
        inputs, audio = ["-i", src], ["-map", "0:v:0", "-map", "0:a:0", "-c:a", "aac", "-b:a", "192k"]
    else:  # 소리가 없는 영상은 무음 트랙을 붙여 뒤 단계를 같게 만든다
        inputs = ["-i", src, "-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=48000"]
        audio = ["-map", "0:v:0", "-map", "1:a:0", "-c:a", "aac", "-shortest"]
    part = dst.with_name("ingest_part.mp4")
    ffmpeg("-loglevel", "error", *inputs, *audio, *vcodec, "-movflags", "+faststart", part, what="원본 변환")
    os.replace(part, dst)
    return "remux" if copy_v else "transcode"


def silences(path: Path, db: float, min_sec: float = 0.3) -> list[tuple[float, float]]:
    """무음 구간 [(시작, 끝)]."""
    log = ffmpeg("-i", path, "-vn", "-af", f"silencedetect=noise={db}dB:d={min_sec}", "-f", "null", "-", what="무음 분석")
    starts = [max(0.0, float(x)) for x in re.findall(r"silence_start: (-?[\d.]+)", log)]
    ends = [float(x) for x in re.findall(r"silence_end: ([\d.]+)", log)]
    if len(ends) < len(starts):
        ends.append(parse_probe(log)["duration_sec"])
    return list(zip(starts, ends))


@lru_cache
def video_encoder() -> tuple[str, tuple[str, ...]]:
    """최종 인코더. GPU 인코더는 실제로 한 번 돌려 보고 되는 것만 고른다."""
    options = {
        "h264_nvenc": ("-c:v", "h264_nvenc", "-preset", "p5", "-rc", "vbr", "-cq", "21", "-b:v", "0"),
        "h264_videotoolbox": ("-c:v", "h264_videotoolbox", "-b:v", "8000k"),
    }
    forced = os.environ.get("EDIT_KIT_ENCODER")
    for name, args in options.items():
        if forced and forced != name:
            continue
        log = ffmpeg("-loglevel", "error", "-f", "lavfi", "-i", "color=s=640x360:r=30:d=0.2", "-pix_fmt", "yuv420p",
                     *args, "-f", "null", "-", check=False)
        if not log.strip():
            return name, args
    return "libx264", ("-c:v", "libx264", "-preset", "veryfast", "-crf", "20")
