import json
import sys
from pathlib import Path

import pytest

KIT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(KIT))

from edit_kit import KitError, media, pipeline, subtitle, timeline  # noqa: E402
from edit_kit.project import SCHEMA, Project, check_schema, inside, list_presets, load_preset, read_json, write_json  # noqa: E402

RULES = load_preset("plain_talk")["cut_rules"]


def word(text, start, end):
    return {"word": text, "start": start, "end": end}


@pytest.fixture
def make(tmp_path):
    """영상 없이 project.json, 전사, 컷만 있는 프로젝트."""
    def _make(segments, cuts, sources=("clip1",), **extra):
        data = read_json(KIT / "templates" / "project.json")
        data.update(preset="tarot_consult", **extra)
        data["sources"] = [{"id": s, "path": f"01_source/{s}.mp4", "duration_sec": 100, "width": 1280, "height": 720} for s in sources]
        write_json(tmp_path / "project.json", data)
        pr = Project(tmp_path)
        for s in sources:
            write_json(pr.transcript_path(s), {"segments": segments})
        pipeline.set_cuts(pr, {"cuts": cuts})
        return pr
    return _make


def seg(i, start, end, text, role="READER", words=None):
    return {"id": i, "start": start, "end": end, "text": text, "speaker_role": role, "words": words or []}


def cut(cid, start, end, clip="clip1", **kw):
    return {"cut_id": cid, "clip_id": clip, "start": start, "end": end, **kw}


# ---------- 형식 ----------

def test_template_and_presets_are_valid():
    schema = read_json(SCHEMA)
    assert check_schema(read_json(KIT / "templates" / "project.json"), schema) == []
    for name in list_presets():
        p = load_preset(name)
        assert p["roles"] and p["subtitle_limits"]["ko"]["max_line_chars"] == 16
        assert p["subtitle_bar"]["y"] + p["subtitle_bar"]["height"] <= p["canvas"]["height"]


def test_schema_reports_every_mistake():
    data = read_json(KIT / "templates" / "project.json")
    data.update(typo=1, language="korean")
    data["sources"][0]["path"] = "../other.mp4"
    data["outputs"][0]["file"] = "../../x.mp4"
    assert len(check_schema(data, read_json(SCHEMA))) == 4


# ---------- 경로 ----------

def test_path_guard(tmp_path):
    root, other = tmp_path / "root", tmp_path / "root2"
    root.mkdir(), other.mkdir()
    assert inside(root / "a" / "b", root) == (root / "a" / "b").resolve()
    for bad in (root / ".." / "root2", other, "/etc/passwd"):
        with pytest.raises(KitError):
            inside(bad, root)
    try:
        (root / "link").symlink_to(other)
    except OSError:
        return  # Windows에서 링크 권한이 없을 때
    with pytest.raises(KitError):
        inside(root / "link" / "x", root)


# ---------- 컷 ----------

def test_plan_drops_long_silence_and_keeps_speech():
    words = [word("하나", 1, 2), word("둘", 2.3, 4), word("셋", 10, 11), word("넷", 11.2, 13)]
    spans = timeline.propose_spans(words, [(4, 10)], 20, RULES)
    assert spans == [(0.8, 4.35), (9.8, 13.35)]
    assert spans == timeline.propose_spans(words, [(4, 10)], 20, RULES)


def test_plan_keeps_short_non_silent_gap():
    words = [word("하나", 1, 3), word("둘", 5.5, 8)]
    assert len(timeline.propose_spans(words, [], 20, RULES)) == 1      # 소리가 있는 2.5초
    assert len(timeline.propose_spans(words, [(3, 5.5)], 20, RULES)) == 2  # 무음 2.5초


def test_split_long_is_contiguous():
    words = [word("말.", i, i + 0.8) for i in range(100)]
    parts = timeline.split_long((0, 100), words, 30)
    assert parts[0][0] == 0 and parts[-1][1] == 100
    assert all(a[1] == b[0] for a, b in zip(parts, parts[1:]))
    assert max(e - s for s, e in parts) <= 30


def test_bad_cuts_are_rejected(make):
    for bad in ([cut("A", 5, 3)], [cut("A", 0, 5), cut("A", 6, 9)], [cut("A", 0, 500)], [cut("A", 0, 5, clip="nope")]):
        with pytest.raises(KitError):
            make([], bad)


# ---------- 시간 변환 ----------

def test_timeline_maps_source_time_to_edit_time(make):
    pr = make([], [cut("A", 10, 12), cut("B", 20, 25, selected=False), cut("C", 30, 33)])
    items = timeline.build_timeline(pr, read_json(pr.cuts_path)["cuts"])
    assert [(i["cut_id"], i["new_start"], i["new_end"]) for i in items] == [("A", 0, 2), ("C", 2, 5)]
    out = timeline.map_words(items, {"clip1": [word("a", 10.5, 11), word("x", 21, 22), word("c", 31, 31.5)]})
    assert [(w["word"], w["start"], w["cut_id"]) for w in out] == [("a", 0.5, "A"), ("c", 3, "C")]


def test_title_card_shifts_timeline_and_touching_cuts_join(make):
    pr = make([], [cut("A", 10, 12), cut("B", 12, 14)])
    pr.sources[0]["title_card"] = {"headline": "제목", "duration": 2.0}
    items = timeline.build_timeline(pr, read_json(pr.cuts_path)["cuts"])
    assert [i["new_start"] for i in items] == [0, 2, 4]
    from edit_kit.render import join_touching
    assert [i["frames"] for i in join_touching(items, 30)] == [60, 120]


# ---------- 자막 ----------

def test_subtitles_meet_limits_and_keep_every_word(make):
    text = "그러니까 제가 말씀드리고 싶은 건 지금 상황이 생각보다 나쁘지 않다는 거예요. 조금만 더 기다려 보시면 좋겠습니다."
    pr = make([seg(1, 1, 9, text), seg(2, 9.2, 10, "정말요?", "CLIENT")], [cut("A", 0, 15)])
    assert subtitle.build(pr)["cues"] >= 3
    data = read_json(pr.segments_path(pr.output()))["segments"]
    joined = "".join(s["text"] for s in data).replace("\n", "").replace(" ", "")
    assert joined == (text.replace(".", "") + "—정말요?").replace(" ", "")
    assert data[-1]["speaker_role"] == "CLIENT" and data[-1]["text"].startswith("— ")
    assert all(a["end"] <= b["start"] for a, b in zip(data, data[1:]))
    assert pipeline.qa(pr)["ok"]


def test_too_fast_speech_fails_qa_instead_of_losing_words(make):
    text = "이건 정말 너무 빨라서 도저히 읽을 수가 없는 자막입니다 아무리 봐도 그래요"
    pr = make([seg(1, 0.1, 1.0, text)], [cut("A", 0, 1.2)])
    subtitle.build(pr)
    assert not pipeline.qa(pr)["ok"]
    assert "그래요" in pr.srt_path(pr.output()).read_text(encoding="utf-8")


def test_editing_text_or_terms_updates_subtitles(make):
    pr = make([seg(1, 1, 4, "완두가 많아요", words=[word("완두가", 1, 2), word("많아요", 2, 4)])], [cut("A", 0, 6)])
    subtitle.build(pr)
    assert "완드가 많아요" in pr.srt_path(pr.output()).read_text(encoding="utf-8")
    pipeline.correct_transcript(pr, [{"id": 1, "text": "완드가 정말 많네요", "speaker_role": "GUEST"}])
    subtitle.build(pr)
    assert "— 완드가 정말 많네요" in pr.srt_path(pr.output()).read_text(encoding="utf-8")
    assert subtitle.replace_terms(subtitle.replace_terms("완즈", [["완즈", "완즈 카드"]]), [["완즈", "완즈 카드"]]) == "완즈 카드"


def test_manual_subtitle_edit_is_not_overwritten(make):
    pr = make([seg(1, 1, 4, "안녕하세요 여러분")], [cut("A", 0, 6)])
    subtitle.build(pr)
    path = pr.segments_path(pr.output())
    data = read_json(path)
    data["segments"][0]["text"] = "반갑습니다"
    write_json(path, data)
    assert subtitle.build(pr)["kept_manual_edits"]
    assert "반갑습니다" in pr.srt_path(pr.output()).read_text(encoding="utf-8")
    pipeline.set_cuts(pr, {"cuts": [cut("A", 0, 5)]})
    with pytest.raises(KitError):
        subtitle.build(pr)


def test_translation_field(make):
    s = {**seg(1, 1, 4, "Hello everyone"), "text_ko": "여러분 안녕하세요"}
    pr = make([s], [cut("A", 0, 6)], language="en", subtitle_language="ko")
    subtitle.build(pr)
    assert "여러분 안녕하세요" in pr.srt_path(pr.output()).read_text(encoding="utf-8")


# ---------- ffmpeg 로그 ----------

def test_probe_without_ffprobe():
    log = ("  Duration: 00:01:20.50, start: 0.0\n"
           "  Stream #0:0[0x1](und): Video: hevc (Main) (hvc1 / 0x31637668), yuv420p10le(tv), 3840x2160 [SAR 1:1 DAR 16:9], 29.97 fps\n"
           "      displaymatrix: rotation of -90.00 degrees\n")
    info = media.parse_probe(log)
    assert (info["width"], info["height"], info["fps"], info["duration_sec"]) == (2160, 3840, 29.97, 80.5)
    assert info["audio_codec"] is None and info["video_codec"] == "hevc"


def test_kit_has_no_episode_info():
    code = "".join(p.read_text(encoding="utf-8") for p in (KIT / "edit_kit").glob("*.py"))
    assert not any(t in code for t in ("EPISODE_META", "연락운", "속마음"))
    json.loads((KIT / "config" / "claude_code.mcp.json").read_text(encoding="utf-8"))


# ---------- 검수 화면 ----------

def two_sources(make):
    segs = [seg(1, 0, 2, "완즈가 나왔네요"), seg(2, 3, 5, "그렇군요")]
    return make(segs, [cut("A", 0, 5, "clip1"), cut("B", 0, 5, "clip2")], ("clip1", "clip2"),
                outputs=[{"id": "all", "file": "all.mp4"}, {"id": "one", "file": "one.mp4", "cuts": ["A", "B"], "title_cards": False}],
                replacements=[])


def test_studio_saves_sentences_roles_and_terms(make):
    pr = two_sources(make)
    pr.data["overrides"] = {"replacements": []}
    pr.save()
    ui = pipeline.StudioBackend(pr)
    ui.save_segments([{"id": 2, "text": "그렇죠", "speaker_role": "CLIENT"}], [["완즈", "완드"]], "clip2")
    assert [(s["text"], s["speaker_role"]) for s in ui.load("clip2")["segments"]] == [("완드가 나왔네요", "READER"), ("그렇죠", "CLIENT")]
    assert [s["text"] for s in ui.load("clip1")["segments"]] == ["완드가 나왔네요", "그렇군요"]  # 표기 교정은 모든 원본에
    assert ui.build()["ok"]
    for bad in ([["완", "원"]], [["완즈", ""]], [["완즈", "완즈"]], [["완즈"]]):
        with pytest.raises(KitError):
            ui.save_segments([], bad)


def test_unchecked_cut_leaves_every_output(make):
    pr = two_sources(make)
    pr.sources[0]["title_card"] = {"headline": "제목"}
    pr.save()
    ui = pipeline.StudioBackend(pr)
    cuts = ui.load("clip2")["cuts"]
    assert [c["cut_id"] for c in cuts["cuts"]] == ["B"]
    cuts["cuts"][0]["selected"] = False
    ui.save_cuts(cuts, "clip2")
    pr = Project(pr.root)
    data = read_json(pr.cuts_path)["cuts"]
    assert [[i["cut_id"] for i in timeline.build_output(pr, data, o)] for o in pr.data["outputs"]] == [["T_clip1", "A"], ["A"]]
