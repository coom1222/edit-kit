"""전사. 엔진이 무엇이든 결과는 같은 transcript.json 형식으로 만든다."""

from __future__ import annotations

import importlib.util
import os
import re
import tarfile
import tempfile
import urllib.request
import wave
from pathlib import Path

from . import KitError
from .media import ffmpeg

RELEASE = "https://github.com/k2-fsa/sherpa-onnx/releases/download"
# 이름 -> (주소, 받은 뒤 있어야 하는 파일)
MODELS = {
    "turbo": (f"{RELEASE}/asr-models/sherpa-onnx-whisper-turbo.tar.bz2", "sherpa-onnx-whisper-turbo/turbo-tokens.txt"),
    "small": (f"{RELEASE}/asr-models/sherpa-onnx-whisper-small.tar.bz2", "sherpa-onnx-whisper-small/small-tokens.txt"),
    "vad": (f"{RELEASE}/asr-models/silero_vad.onnx", "silero_vad.onnx"),
    "segmentation": (f"{RELEASE}/speaker-segmentation-models/sherpa-onnx-pyannote-segmentation-3-0.tar.bz2",
                     "sherpa-onnx-pyannote-segmentation-3-0/model.onnx"),
    "embedding": (f"{RELEASE}/speaker-recongition-models/wespeaker_en_voxceleb_resnet34_LM.onnx",
                  "wespeaker_en_voxceleb_resnet34_LM.onnx"),
}
# 무음 구간에서 Whisper가 지어내는 대표 문장
HALLUCINATION = re.compile(
    r"^\s*(시청\s*해\s*주셔서\s*감사합니다|구독과\s*좋아요.*|좋아요와\s*구독.*|자막\s*제공.*|(mbc|sbs|kbs)\s*뉴스.*"
    r"|thanks? (you )?for watching|please subscribe.*|subtitles by.*)[.!]?\s*$", re.I)
CHUNK_SEC, GAP_SEC = 24.0, 2.5  # 이 길이까지, 이보다 가까운 말소리끼리 묶어 인식한다


def model_dir() -> Path:
    return Path(os.environ.get("EDIT_KIT_MODELS") or Path.home() / ".cache" / "edit_kit" / "models")


def need_model(name: str, download: bool = False) -> Path:
    url, rel = MODELS[name]
    path = model_dir() / rel
    if path.exists():
        return path
    if not download:
        raise KitError(f"모델이 없습니다: {path}\n먼저 실행: python -m edit_kit models {name}")
    model_dir().mkdir(parents=True, exist_ok=True)
    part = model_dir() / (url.rsplit("/", 1)[1] + ".part")
    urllib.request.urlretrieve(url, part)
    if url.endswith(".tar.bz2"):
        with tarfile.open(part) as tar:
            tar.extractall(model_dir(), filter="data")
        part.unlink()
    else:
        part.replace(path)
    return path


def pick_engine(wanted: str = "auto") -> str:
    found = [e for e, mod in (("faster-whisper", "faster_whisper"), ("sherpa", "sherpa_onnx"))
             if importlib.util.find_spec(mod)]
    if wanted == "auto" and found:
        return found[0]
    if wanted in found:
        return wanted
    raise KitError("전사 엔진이 없습니다. `pip install faster-whisper` 또는 `pip install sherpa-onnx numpy`를 하거나, "
                   "`import --transcript`로 이미 있는 전사 파일을 넣으세요.")


def spread_words(tokens: list[str], spans: list[tuple[float, float]]) -> list[dict]:
    """단어 시간이 없을 때, 말소리 구간(spans) 위에 글자 수 비율로 단어를 배치한다."""
    total = sum(e - s for s, e in spans)
    chars = sum(len(t) for t in tokens) or 1

    def at(x: float, is_end: bool) -> float:
        for s, e in spans:
            if x < e - s or (is_end and x <= e - s + 1e-6):
                return s + x
            x -= e - s
        return spans[-1][1]

    out, seen = [], 0
    for tok in tokens:
        a = at(total * seen / chars, False)
        seen += len(tok)
        b = at(total * seen / chars, True)
        out.append({"word": tok, "start": round(a, 3), "end": round(max(a + 0.04, b), 3)})
    return out


def _load_wav(path: Path):
    import numpy as np
    with wave.open(str(path), "rb") as w:
        return np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0


def _faster_whisper(wav: Path, lang: str, model: str) -> list[dict]:
    from faster_whisper import WhisperModel
    name = "large-v3-turbo" if model == "turbo" else model
    args = dict(language=lang, beam_size=5, vad_filter=True, word_timestamps=True, condition_on_previous_text=False,
                vad_parameters={"min_silence_duration_ms": 400, "speech_pad_ms": 200})

    def run(**device) -> list[dict]:
        segs, _ = WhisperModel(name, **device).transcribe(str(wav), **args)
        return [{"start": s.start, "end": s.end, "text": s.text.strip(), "no_speech_prob": round(s.no_speech_prob, 4),
                 "words": [{"word": w.word.strip(), "start": round(w.start, 3), "end": round(w.end, 3)}
                           for w in s.words or [] if w.word.strip()]} for s in segs]
    try:
        return run(device="cuda", compute_type="float16")
    except Exception as e:  # CUDA 라이브러리 유무에 따라 예외 종류가 다르다
        print(f"GPU를 쓰지 못해 CPU로 전사합니다: {str(e)[:120]}", flush=True)
        return run(device="cpu", compute_type="int8")


def _speech_spans(audio) -> list[tuple[float, float]]:
    import sherpa_onnx
    cfg = sherpa_onnx.VadModelConfig()
    cfg.silero_vad.model = str(need_model("vad"))
    cfg.silero_vad.threshold = 0.4
    cfg.silero_vad.min_silence_duration = 0.3
    cfg.silero_vad.min_speech_duration = 0.2
    cfg.silero_vad.max_speech_duration = CHUNK_SEC
    cfg.sample_rate = 16000
    vad = sherpa_onnx.VoiceActivityDetector(cfg, buffer_size_in_seconds=60)
    spans: list[tuple[float, float]] = []

    def drain() -> None:
        while not vad.empty():
            s = vad.front.start / 16000
            spans.append((s, s + len(vad.front.samples) / 16000))
            vad.pop()
    for i in range(0, len(audio), 512):
        vad.accept_waveform(audio[i:i + 512])
        drain()
    vad.flush()
    drain()
    return spans


def _sherpa(audio, lang: str, model: str) -> list[dict]:
    import sherpa_onnx
    tokens = need_model(model if model in ("turbo", "small") else "turbo")
    base = str(tokens)[: -len("tokens.txt")]
    rec = sherpa_onnx.OfflineRecognizer.from_whisper(
        encoder=base + "encoder.int8.onnx", decoder=base + "decoder.int8.onnx", tokens=str(tokens),
        language=lang, num_threads=min(8, os.cpu_count() or 4))
    # 가까운 말소리끼리 CHUNK_SEC 이하로 묶는다(Whisper는 짧은 조각도 30초만큼 계산하므로)
    chunks: list[list[tuple[float, float]]] = []
    for span in _speech_spans(audio):
        if chunks and span[0] - chunks[-1][-1][1] < GAP_SEC and span[1] - chunks[-1][0][0] <= CHUNK_SEC:
            chunks[-1].append(span)
        else:
            chunks.append([span])
    segs = []
    for n, spans in enumerate(chunks, 1):
        a, b = max(0.0, spans[0][0] - 0.15), spans[-1][1] + 0.15
        st = rec.create_stream()
        if hasattr(st, "set_option"):  # 기본 한도(초당 6토큰)는 빠른 한국어를 중간에 자른다
            st.set_option("max_tokens_per_second", "20")
        st.accept_waveform(16000, audio[int(a * 16000):int(b * 16000)])
        rec.decode_stream(st)
        text = st.result.text.strip()
        words = spread_words(text.split(), spans) if text else []
        # 문장 부호마다 세그먼트를 나눠 사람이 고치기 쉽게 한다
        start = 0
        for i, w in enumerate(words):
            if i == len(words) - 1 or w["word"][-1] in ".?!":
                part = words[start:i + 1]
                segs.append({"start": part[0]["start"], "end": part[-1]["end"],
                             "text": " ".join(x["word"] for x in part), "words": part})
                start = i + 1
        print(f"  전사 {n}/{len(chunks)}  {b:.0f}초", flush=True)
    return segs


def _diarize(audio, speakers: int, segs: list[dict]) -> None:
    """화자 이름(SPEAKER_00: 말을 가장 많이 한 사람)을 단어와 세그먼트에 붙인다."""
    import sherpa_onnx as so
    cfg = so.OfflineSpeakerDiarizationConfig(
        segmentation=so.OfflineSpeakerSegmentationModelConfig(
            pyannote=so.OfflineSpeakerSegmentationPyannoteModelConfig(model=str(need_model("segmentation"))), num_threads=4),
        embedding=so.SpeakerEmbeddingExtractorConfig(model=str(need_model("embedding")), num_threads=4),
        clustering=so.FastClusteringConfig(num_clusters=speakers, threshold=0.78),  # 0.50은 한 사람을 여러 명으로 나눈다
        min_duration_on=0.3, min_duration_off=0.5)
    turns = so.OfflineSpeakerDiarization(cfg).process(audio).sort_by_start_time()
    talk: dict[int, float] = {}
    for t in turns:
        talk[t.speaker] = talk.get(t.speaker, 0) + t.end - t.start
    name = {spk: f"SPEAKER_{i:02d}" for i, spk in enumerate(sorted(talk, key=lambda k: -talk[k]))}

    def who(s: float, e: float) -> str:
        best = max(turns, key=lambda t: min(e, t.end) - max(s, t.start), default=None)
        return name[best.speaker] if best else "SPEAKER_00"
    for seg in segs:
        for w in seg["words"]:
            w["speaker"] = who(w["start"], w["end"])
        votes = [w["speaker"] for w in seg["words"]] or [who(seg["start"], seg["end"])]
        seg["speaker"] = max(sorted(set(votes)), key=votes.count)
        # 문장 중간에서 한두 단어만 튀는 것은 오탐이 많아 문장 단위로 맞춘다
        for w in seg["words"]:
            w["speaker"] = seg["speaker"]


def transcribe(video: Path, lang: str, engine: str = "auto", model: str = "turbo", speakers: int = 0) -> dict:
    engine = pick_engine(engine)
    with tempfile.TemporaryDirectory(prefix="edit_kit_asr_") as tmp:
        wav = Path(tmp) / "a.wav"
        ffmpeg("-loglevel", "error", "-i", video, "-vn", "-ac", 1, "-ar", 16000, "-c:a", "pcm_s16le", wav, what="오디오 추출")
        audio = _load_wav(wav) if engine == "sherpa" or speakers else None
        segs = _sherpa(audio, lang, model) if engine == "sherpa" else _faster_whisper(wav, lang, model)
        segs = [s for s in segs if s["text"] and not HALLUCINATION.match(s["text"])]
        if speakers and segs:
            _diarize(audio, speakers, segs)
    return {"engine": engine, "model": model, "language": lang, "segments": segs}
