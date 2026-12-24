# edit-kit: 어떤 영상이든 같은 구성으로 편집하는 키트

영상을 넣으면 전사, 컷 제안, 자막, 검사, 렌더를 차례로 한다. 화면 모양은 프리셋으로 고르고, 영상마다 다른 값(제목, 화자, 표기 교정)은 코드가 아니라 `project.json`에 적는다.

```text
영상 ─ new ─▶ project.json
              │
              ├ transcribe ─▶ 02_subtitle/transcript.json   ← 사람·에이전트가 문장 교정
              ├ plan ───────▶ 03_edit/cuts.json             ← studio 화면에서 컷 고르기
              ├ subtitle ───▶ 03_edit/remapped_segments.json, 02_subtitle/main_KO_cut.srt
              ├ qa ─────────▶ 05_report/qa.json
              └ render ─────▶ 04_output/<이름>_final.mp4, 05_report/frames_main.png
```

## 1. 빠른 시작

필요한 것은 Python 3.11 이상과 ffmpeg이다. ffprobe는 없어도 된다.

**Windows (PowerShell 5.1)**

```powershell
Set-Location C:\Projects\edit-kit; python -m venv .venv; .\.venv\Scripts\Activate.ps1; python -m pip install -r requirements.txt
python -m edit_kit new C:\edit_projects\ep04 "C:\Users\me\Videos\새 영상.mp4" --preset tarot_consult --badge "EP.04  연애운" --title "헤더에 넣을 제목" --speakers 2
python -m edit_kit run C:\edit_projects\ep04
```

**macOS / Linux (zsh)**

```zsh
cd ~/edit-kit && python3 -m venv .venv && source .venv/bin/activate && python3 -m pip install -r requirements.txt
python3 -m edit_kit new ~/edit_projects/ep04 ~/Movies/새영상.mp4 --preset podcast_interview --title "헤더에 넣을 제목" --speakers 2
python3 -m edit_kit run ~/edit_projects/ep04
```

전사 엔진은 하나가 필요하다.

- **NVIDIA GPU가 있는 PC**: `python -m pip install faster-whisper`. 설치돼 있으면 먼저 쓴다.
- **그 외**: `python -m edit_kit models`로 sherpa-onnx용 Whisper turbo(약 560MB)와 VAD를 받는다. Hugging Face 계정이나 토큰은 필요 없다.
- **화자 구분(`--speakers`)을 쓸 때**: `python -m edit_kit models segmentation embedding`도 실행한다. 엔진과 상관없이 필요하다.

모델은 `~/.cache/edit_kit/models`에 저장된다. 다른 곳에 두려면 `EDIT_KIT_MODELS`에 폴더를 지정한다.

### 확인하면서 진행하기

`run`은 끝까지 한 번에 간다. 결과물을 공개할 영상이라면 중간에 멈춰 확인하는 편이 낫다.

```powershell
python -m edit_kit run C:\edit_projects\ep04 --until qa
python -m edit_kit studio C:\edit_projects\ep04
python -m edit_kit subtitle C:\edit_projects\ep04; python -m edit_kit render C:\edit_projects\ep04 --preview C01,C02
python -m edit_kit run C:\edit_projects\ep04
```

`run`은 이미 있는 전사와 컷을 그대로 쓰므로 고친 내용이 사라지지 않는다. QA를 통과하지 못하면 렌더 전에 멈춘다.

### 자막이 틀렸을 때

`studio` 화면의 **자막 교정** 탭에서 고친다. 고친 내용은 전사에 저장되고, 같은 원본을 쓰는 모든 출력에 반영된다.

1. **되풀이되는 오인식**: 위 칸에 `완즈` → `완드`처럼 적고 **모두 바꾸기**를 누른다. `project.json`의 `replacements`에도 남아 다른 원본과 다시 전사한 결과에도 적용된다. 다른 뜻으로도 쓰이는 짧은 단어는 넣지 않는다.
2. **한 문장만 틀림**: 시간을 눌러 소리를 듣고 문장을 고친다. 말한 사람도 여기서 바꾼다.
3. **자막 저장** → **자막 적용·검사** → **영상 만들기** 순서로 누른다. 줄바꿈과 시간은 키트가 다시 맞춘다.

## 2. 명령

| 명령 | 하는 일 |
|---|---|
| `new` | 폴더와 `project.json`을 만들고 영상을 넣는다. 여러 개면 `ep1=a.mp4 ep2=b.mp4`처럼 id를 붙일 수 있다 |
| `import` | 다른 도구로 만든 전사(`--transcript`), 컷(`--cuts`), 자막(`--segments`)을 가져온다 |
| `probe` | 해상도와 길이를 다시 읽는다 |
| `transcribe` | 전사한다. `--engine`, `--model`, `--speakers`로 설정을 바꿀 수 있다 |
| `plan` | 긴 무음을 뺀 컷을 제안한다. 같은 입력이면 항상 같은 결과가 나온다 |
| `subtitle` | 컷에 맞춰 자막을 만든다 |
| `qa` | `tools/validate_srt.py --strict`와 길이 검사를 한다 |
| `render` | 영상을 만든다. `--preview C01,C02`는 그 컷만 `preview.mp4`로 만든다 |
| `studio` | 컷과 자막을 고치는 검수 화면(`tools/cut_reviewer.py`)을 연다 |
| `run` | `transcribe`부터 `render`까지 하고 단계별 시간을 `05_report/run_report.md`에 남긴다 |
| `status` | 어디까지 됐고 다음에 무엇을 할지 보여 준다 |
| `presets`, `models` | 프리셋 목록 / 모델 내려받기 |

`plan`, `transcribe`, `subtitle`은 이미 있는 결과를 덮지 않는다. 다시 만들려면 `--force`를 붙인다.

## 3. 포맷: 영상 하나에 `project.json` 하나

형식은 `schema/project.schema.json`에 있고, 읽을 때마다 검사한다.

| 항목 | 뜻 |
|---|---|
| `preset` | `presets/`의 이름 |
| `language`, `subtitle_language` | 말하는 언어와 자막 언어. 다르면 전사 세그먼트의 `text_ko` 같은 번역 필드를 자막에 쓴다 |
| `sources[]` | 원본. `id`, `path`, 헤더용 `badge`와 `title`, 전환 카드 `title_card` |
| `speaker_map` | 전사의 화자 이름을 역할로 바꾼다. 예: `{"SPEAKER_00": "CLIENT"}` |
| `roles` | 이 영상에서만 역할 이름이나 색을 바꾼다 |
| `replacements` | `[틀린 표기, 바른 표기]` 목록 |
| `asr` | 전사 엔진, 모델, 화자 수 |
| `outputs[]` | 만들 영상. `cuts`에 cut_id를 적으면 그 컷만 넣는다(검수 화면에서 체크를 끈 컷은 빠진다). `title_cards: false`면 전환 카드를 넣지 않는다. `rough: true`면 자막 없는 컷본도 만든다 |
| `overrides` | 프리셋 값 중 이 영상에서만 바꿀 것. 예: `{"subtitle_bar": {"font_size": 50}}` |

프로젝트 폴더의 파일은 다음과 같다.

| 파일 | 내용 | 고쳐도 되는가 |
|---|---|---|
| `01_source/original.mp4` | 원본(여러 개면 `<id>.mp4`). 가능하면 하드링크라 용량이 늘지 않는다 | 아니오 |
| `02_subtitle/transcript.json` | `segments[]`: `id, start, end, text, speaker_role, words[]` | `text`, `speaker_role`은 예 |
| `03_edit/cuts.json` | `cuts[]`: `cut_id, clip_id, start, end, title, selected`. 시간은 원본 기준 초 | 예 |
| `03_edit/remapped_segments.json` | 편집본 시간의 자막 | 가능하지만 전사를 고치는 편이 안전하다 |
| `02_subtitle/main_KO_cut.srt` | 업로드용 자막 | 아니오(다시 만들어진다) |
| `05_report/` | QA, 검수 프레임, 단계별 시간 | - |

자막 문장은 `transcript.json`의 `text`를 기준으로 만든다. 문장만 고치고 `subtitle`을 다시 실행하면 단어 시간, 줄바꿈, 말머리를 키트가 맞춘다.

## 4. 프리셋: 화면 모양과 규칙

| 프리셋 | 쓰는 곳 | 모양 |
|---|---|---|
| `tarot_consult` | 타로, 상담, 손 작업 | 헤더 + 축소 화면 + 하단 자막바. |
| `podcast_interview` | 진행자와 출연자의 대화 | 헤더 + 조금 더 큰 화면 + 역할별 색 |
| `plain_talk` | 혼자 말하는 영상, 강의 | 원본을 화면 전체에 두고 자막만 얹음 |

`presets/_base.json`이 기본값이고, 각 프리셋은 다른 값만 적는다. 새 프리셋은 JSON 파일 하나를 추가하면 된다.

- `canvas`, `header`, `viewport`, `subtitle_bar`, `title_card`: 위치, 크기, 색
- `roles`: 역할 이름, 자막색, 말머리. 전사에 이름 대신 `SPEAKER_00`만 있으면 많이 말한 순서대로 역할이 붙는다
- `subtitle_limits`: 한국어는 한 줄 16자, 2줄, 초당 12자. 줄 수는 2로 고정이다
- `cut_rules`: 무음 기준(dB), 잘라 낼 무음 길이, 컷 최소·최대 길이
- `audio`: 음량(-16 LUFS)
- `fonts`: OS별 글꼴 후보. 위에서부터 있는 것을 쓴다

## 5. MCP: 에이전트가 직접 조작

`mcp_server.py`는 위 명령을 도구로 제공한다. Claude Code, Antigravity, Codex에서 "이 영상 편집해 줘"라고 하면 에이전트가 단계별로 부른다.

도구: `presets`, `create_project`, `probe`, `transcribe`, `get_transcript`, `correct_transcript`, `propose_cuts`, `get_cuts`, `set_cuts`, `build_subtitles`, `validate`, `render`, `status`

| 앱 | 설정 위치 | 예시 |
|---|---|---|
| Claude Code | 작업할 폴더의 `.mcp.json` | `config/claude_code.mcp.json` |
| Antigravity | `C:\Users\<이름>\.gemini\antigravity\mcp_config.json` | `config/antigravity.mcp_config.json` |
| Codex | `~/.codex/config.toml` | `config/codex.config.toml` |

예시의 경로를 자기 PC에 맞게 바꾼다. 이미 다른 MCP 서버가 있으면 `mcpServers` 안에 `edit-kit` 항목만 추가한다. Windows에서는 `command`에 `.venv\Scripts\python.exe`의 전체 경로를 쓴다.

- 프로젝트는 `EDIT_KIT_ROOT` 안에서만 만들고 읽는다. 원본은 여기에 더해 `EDIT_KIT_MEDIA_ROOTS`에 적은 폴더에서만 읽는다. `..`이나 심볼릭 링크로 벗어나는 경로는 거부한다.
- 임의 명령을 실행하는 도구는 없다.
- 전사와 렌더는 별도 프로세스로 돌고, 45초가 지나면 `running`을 돌려준다. 끝났는지는 `status`로 확인한다. MCP 서버가 꺼지면 이 확인은 할 수 없지만 결과 파일은 폴더에 남는다.

## 6. 스킬: 에이전트용 작업 순서

`skills/edit-any-video/SKILL.md`에 프리셋 고르는 법, 전사 교정 규칙, 사람이 확인할 시점, 끝내기 전 검사, 하지 말 것을 적었다. 문장 교정 기준은 같은 폴더의 `ko-subtitles.md`에 있다.

- Claude Code: 이 폴더를 `.claude/skills/edit-any-video`로 복사하면 자동으로 불러온다.
- 다른 에이전트: "`skills/edit-any-video/SKILL.md`를 읽고 이 영상을 편집해 줘"라고 한다.

## 7. 코드 설명

| 파일 | 역할 |
|---|---|
| `edit_kit/__main__.py` | 명령줄 처리 |
| `edit_kit/pipeline.py` | 각 단계와 `run`, 시간 기록, 검수 화면 실행. CLI와 MCP가 함께 쓴다 |
| `edit_kit/project.py` | `project.json`과 프리셋 읽기, 형식 검사, 파일 위치, 경로 제한 |
| `edit_kit/media.py` | ffmpeg 호출, 영상 정보, 원본 가져오기, 무음 찾기, 인코더 고르기 |
| `edit_kit/asr.py` | 전사(faster-whisper, sherpa-onnx)와 화자 구분 |
| `edit_kit/timeline.py` | 컷 제안, 컷 검사, 원본 시간을 편집본 시간으로 변환 |
| `edit_kit/subtitle.py` | 자막 나누기, 읽기 속도 맞추기, SRT 저장 |
| `edit_kit/render.py` | 배경과 카드 그리기, 컷 합성, 자막 입히기, 검수 프레임 |
| `mcp_server.py` | MCP 도구 |
| `tests/` | `python -m pytest tests`. 영상과 모델 없이 1초 안에 끝난다 |

`tools/`의 도구: `segment_en_srt.py`(자막 나누기), `render_sub_pngs_pil.py`(자막 그림), `validate_srt.py`(검사), `cut_reviewer.py`(검수 화면).

동작 방식 중 알아 둘 것:

- **컷 길이는 프레임 단위로 맞춘다.** 컷이 많아도 자막과 소리가 뒤로 밀리지 않는다.
- **맞닿은 컷은 이어서 렌더한다.** 긴 구간을 나눈 자리에서 소리가 끊기지 않는다.
- **읽기 속도가 빠르면** 자막을 앞뒤 빈 시간으로 늘리고, 이웃 자막과 경계를 조금 옮긴다. 그래도 넘으면 내용을 지우지 않고 QA에서 실패로 알린다. 예외로, 빠르게 끼어든 "네", "음" 같은 맞장구는 생략한다.
- **최종 인코더**는 NVENC, VideoToolbox, libx264 순으로 실제로 되는 것을 고른다. `EDIT_KIT_ENCODER=libx264`로 고정할 수 있다.

## 8. 실측

4코어 CPU, GPU 없음, Linux에서 잰 값이다(2026-12-23). 원본 데이터는 각 프로젝트의 `05_report/timings.json`에 남는다.

| 작업 | 원본 | 결과 | 전사 | 렌더 | 전체 |
|---|---|---|---:|---:|---:|
| clip1 일부, 전사부터 끝까지(sherpa turbo, 화자 2명) | 80초 | 56.7초 | 26.1초 | 35.2초 | 62.1초 |
| clip3 전체, 기존 전사와 컷을 가져와 렌더 | 951.6초 | 579.7초 | - | 371.0초 | 371.3초 |

- 두 결과 모두 `validate_srt.py --strict`에서 겹침, 글자 수, 줄 수, 읽기 속도 위반이 0건이다.
- clip3 완성본의 첫·중간·마지막 컷 소리를 원본과 비교했을 때 밀림은 0ms였다.
- clip1 일부의 전사는 기존 faster-whisper(large-v3-turbo) 결과와 글자 기준 95.9% 일치했다. 둘 다 사람이 만든 정답은 아니다.

## 9. 알려진 한계

- `plan`은 무음만 뺀다. 하이라이트를 고르는 일은 사람이나 에이전트가 한다.
- sherpa-onnx는 단어 시간을 주지 않아 말소리 구간에 글자 수로 나눠 배치한다. 위 80초 구간을 기존 faster-whisper 단어 시간과 비교하면 차이가 중앙값 0.2초, 90%가 1.0초 안쪽이었다. 정확한 시간이 필요하면 faster-whisper를 쓴다.
- 자동 화자 구분은 누가 진행자인지 모른다. 많이 말한 순서로 역할을 붙이므로 뒤바뀔 수 있다. clip1 일부에서도 사람은 맞게 나눴지만 역할이 반대여서 `speaker_map`으로 바로잡았다.
- 검수 화면은 전사문을 보여 준다. 16자로 나뉜 최종 자막은 `preview`로 확인한다.
- 원본이 여러 개면 검수 화면 위쪽에서 원본을 바꿔 가며 본다. 컷 순서는 `cuts.json`에서 바꾼다.
- 검수 화면에서는 문장의 시간을 바꾸거나 문장을 나누고 합칠 수 없다.
- 검수 화면의 FCPXML은 24fps로 고정돼 있다. 30fps 원본이면 편집 프로그램에서 프레임레이트를 확인한다.
- 자막 상자의 색과 모서리는 `tools/render_sub_pngs_pil.py`에 고정돼 있다. 글자색, 크기, 위치만 프리셋으로 바꾼다.
- 세로 캔버스(쇼츠) 프리셋은 아직 없다.
- Windows, macOS, faster-whisper, GPU 인코더 경로는 코드에 있지만 이번에는 Linux CPU에서만 실행해 봤다.
