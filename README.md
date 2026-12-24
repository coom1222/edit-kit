# edit-kit

영상을 넣으면 전사, 컷 편집, 한국어 자막, 검사, 렌더까지 같은 구성으로 처리하는 편집 키트

- 상담, 인터뷰, 팟캐스트, 강의처럼 **말이 중심인 가로 영상**용
- 명령줄, 로컬 검수 화면, AI 도구(MCP) 중 편한 방법으로 사용
- 영상마다 다른 값은 `project.json`에, 화면 모양은 프리셋에 저장. 코드 수정 불필요
- 개발하면서 겪은 문제와 해결 방법은 [TROUBLESHOOTING.md](TROUBLESHOOTING.md)

## 1. 동작 흐름

```text
영상 ─ new ─▶ project.json
              │
              ├ transcribe ─▶ 전사              02_subtitle/transcript.json
              ├ plan ───────▶ 컷 제안            03_edit/cuts.json
              ├ subtitle ───▶ 컷에 맞춘 자막      02_subtitle/main_KO_cut.srt
              │      ↕  studio 화면에서 사람이 컷과 자막 수정
              ├ qa ─────────▶ 자막 규격 검사      05_report/qa.json
              └ render ─────▶ 완성 영상          04_output/<이름>_final.mp4
```

자동으로 되는 일과 사람이 할 일

| 자동 | 사람 또는 AI가 판단 |
|---|---|
| 전사, 화자 구분, 긴 무음 제거 | 어떤 내용을 남길지, 핵심 메시지 |
| 자막 줄바꿈, 시간 맞추기, 규격 검사 | 전사와 번역이 맞는지 |
| 화면 배치, 음량 맞추기, 렌더 | 공개해도 되는 내용인지 |

## 2. 설치

필요한 것: Python 3.11 이상, ffmpeg

**Windows (PowerShell 5.1)**

```powershell
git clone https://github.com/coom1222/edit-kit C:\Projects\edit-kit
Set-Location C:\Projects\edit-kit; python -m venv .venv; .\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

**macOS / Linux**

```zsh
git clone https://github.com/coom1222/edit-kit ~/edit-kit
cd ~/edit-kit && python3 -m venv .venv && source .venv/bin/activate
python -m pip install -r requirements.txt
```

전사 엔진은 하나만 있으면 됨

| 환경 | 설치 |
|---|---|
| NVIDIA GPU가 있는 PC | `python -m pip install faster-whisper` |
| 그 외 | `python -m edit_kit models` (약 560MB, 계정이나 토큰 불필요) |
| 화자를 구분할 때 추가 | `python -m edit_kit models segmentation embedding` |

모델 저장 위치는 `~/.cache/edit_kit/models`. 바꾸려면 환경 변수 `EDIT_KIT_MODELS`에 폴더 지정

## 3. 첫 영상 편집

아래 명령은 `edit-kit` 폴더에서 실행. Windows에서는 경로만 `C:\edit_projects\ep01` 형태로 변경

```zsh
# 1. 프로젝트 만들기
python -m edit_kit new ~/edit_projects/ep01 ~/Movies/새영상.mp4 --preset podcast_interview --title "헤더에 넣을 제목" --speakers 2

# 2. 전사부터 검사까지
python -m edit_kit run ~/edit_projects/ep01 --until qa

# 3. 화면에서 컷과 자막 확인
python -m edit_kit studio ~/edit_projects/ep01

# 4. 렌더
python -m edit_kit run ~/edit_projects/ep01
```

- 완성 영상: `~/edit_projects/ep01/04_output/`
- 확인 없이 끝까지 만들려면 2, 3번을 건너뛰고 4번만 실행
- 컷 몇 개만 먼저 보려면 `python -m edit_kit render ~/edit_projects/ep01 --preview C01,C02`
- `run`은 고쳐 둔 전사와 컷을 덮어쓰지 않음. 검사를 통과하지 못하면 렌더 전에 멈춤

## 4. 검수 화면 (`studio`)

명령을 실행하면 나오는 주소(기본 `http://127.0.0.1:8765`)를 브라우저에서 열기

**컷 탭**

- 컷을 누르면 그 구간 재생
- 체크를 끄면 완성 영상에서 제외, 다시 켜면 복구
- 바꾼 뒤 **cuts.json 저장**

**자막 교정 탭**

1. 반복해서 틀리는 말: 틀린 표기와 바른 표기를 적고 **모두 바꾸기**. 용어집(`replacements`)에도 저장
2. 한 번만 틀린 문장: 시간을 눌러 소리를 듣고 문장 수정. 말한 사람도 변경 가능
3. **자막 저장** → **자막 적용·검사** → **영상 만들기**

용어집에는 다른 뜻으로도 쓰이는 짧은 단어를 넣지 않기

## 5. AI 도구로 사용 (MCP)

Claude Code, Antigravity, Codex에 연결하면 "이 영상 편집해 줘"라는 요청으로 같은 단계를 실행

| 앱 | 설정 위치 | 예시 파일 |
|---|---|---|
| Claude Code | 작업할 폴더의 `.mcp.json` | `config/claude_code.mcp.json` |
| Antigravity | `C:\Users\<이름>\.gemini\antigravity\mcp_config.json` | `config/antigravity.mcp_config.json` |
| Codex | `~/.codex/config.toml` | `config/codex.config.toml` |

1. 예시 파일의 내용을 설정 위치에 넣고 경로를 자기 PC에 맞게 수정
2. `command`에는 2장에서 만든 `.venv` 안의 Python 전체 경로 입력
3. `EDIT_KIT_ROOT`에는 작업 폴더, `EDIT_KIT_MEDIA_ROOTS`에는 원본 영상 폴더 입력

- 도구 13개: `presets`, `create_project`, `probe`, `transcribe`, `get_transcript`, `correct_transcript`, `propose_cuts`, `get_cuts`, `set_cuts`, `build_subtitles`, `validate`, `render`, `status`
- 지정한 폴더 밖의 파일은 읽거나 쓰지 않고, 임의 명령을 실행하는 도구도 없음
- MCP로 연결해도 검수 화면은 자동으로 열리지 않음. `studio` 명령으로 직접 열기
- AI가 따를 작업 순서와 자막 교정 기준은 `skills/edit-any-video/`. Claude Code에서는 이 폴더를 `.claude/skills/edit-any-video`로 복사

## 6. 프리셋

| 프리셋 | 쓰는 곳 | 화면 |
|---|---|---|
| `tarot_consult` | 타로, 상담, 손 작업 | 헤더 + 축소한 영상 + 하단 자막 칸 |
| `podcast_interview` | 진행자와 출연자의 대화 | 헤더 + 조금 더 큰 영상 + 역할별 자막색 |
| `plain_talk` | 혼자 말하는 영상, 강의 | 원본을 화면 전체에 두고 자막만 추가 |

새 모양은 `presets/`에 JSON 파일을 하나 추가. `_base.json`과 다른 값만 적으면 됨

| 항목 | 내용 |
|---|---|
| `canvas`, `header`, `viewport`, `subtitle_bar`, `title_card` | 위치, 크기, 색 |
| `roles` | 역할 이름, 자막색, 말머리 |
| `subtitle_limits` | 한국어 기본값: 한 줄 16자, 2줄, 초당 12자 |
| `cut_rules` | 무음 기준, 컷 최소·최대 길이 |
| `audio`, `fonts` | 음량(기본 -16 LUFS), OS별 글꼴 |

## 7. 영상별 설정 (`project.json`)

| 항목 | 내용 |
|---|---|
| `preset` | 사용할 프리셋 |
| `language`, `subtitle_language` | 말하는 언어, 자막 언어. 서로 다르면 전사 문장마다 `text_ko` 같은 번역을 채워야 함 |
| `sources[]` | 원본 영상, 헤더 제목(`title`), 라벨(`badge`) |
| `speaker_map` | 화자와 역할 연결. 예: `{"SPEAKER_00": "GUEST"}` |
| `replacements` | 용어집. `[틀린 표기, 바른 표기]` 목록 |
| `outputs[]` | 만들 영상. `cuts`에 적은 컷만 포함, `rough: true`면 자막 없는 영상도 생성 |
| `overrides` | 이 영상에서만 바꿀 프리셋 값. 예: `{"subtitle_bar": {"font_size": 50}}` |

전체 형식은 `schema/project.schema.json`, 예시는 `templates/project.json`

직접 고쳐도 되는 파일: `project.json`, `02_subtitle/transcript.json`의 `text`와 `speaker_role`, `03_edit/cuts.json`

## 8. 명령 모음

| 명령 | 하는 일 |
|---|---|
| `new` | 프로젝트 생성. 영상이 여러 개면 `ep1=a.mp4 ep2=b.mp4` |
| `import` | 다른 도구로 만든 전사, 컷, 자막 가져오기 |
| `probe` | 해상도와 길이 다시 읽기 |
| `transcribe` | 전사 |
| `plan` | 긴 무음을 뺀 컷 제안 |
| `subtitle` | 컷에 맞춰 자막 생성 |
| `qa` | 자막 규격과 영상 길이 검사 |
| `render` | 영상 생성 |
| `studio` | 검수 화면 열기 |
| `run` | 전사부터 렌더까지 실행 |
| `status` | 진행 상태와 다음 단계 확인 |
| `presets`, `models` | 프리셋 목록, 모델 내려받기 |

- 이미 있는 전사, 컷, 자막을 다시 만들 때만 `--force`. 직접 고친 내용이 사라지므로 주의
- 자세한 옵션은 `python -m edit_kit <명령> --help`

## 9. 폴더 구성

| 위치 | 내용 |
|---|---|
| `edit_kit/` | 편집 단계별 코드 |
| `mcp_server.py` | MCP 서버 |
| `presets/`, `schema/`, `templates/` | 화면 모양, 설정 형식, 예시 |
| `skills/edit-any-video/` | AI용 작업 순서와 자막 교정 기준 |
| `config/` | MCP 연결 예시 |
| `tools/` | 자막 나누기, 자막 그림, 자막 검사, 검수 화면 |
| `tests/` | `python -m pytest tests` |

영상, 모델, `.env`는 Git에 올리지 않음

## 10. 확인한 범위와 한계

- 전사부터 렌더까지 실행해 본 환경은 Linux CPU뿐. Windows, macOS, faster-whisper, GPU 인코더는 미확인
- 처리 시간(4코어 CPU): 80초 영상을 전사부터 완성까지 62초, 16분 영상의 렌더만 6분 11초
- `plan`은 무음만 제거. 하이라이트 선별은 하지 않음
- 자동 검사는 자막 형식만 확인. 전사 내용이 맞는지는 판단하지 못함
- sherpa-onnx는 단어별 시간을 주지 않아 자막 시간이 조금 어긋날 수 있음. 80초 구간에서 faster-whisper와 비교한 차이는 중앙값 0.2초
- 검수 화면에서 문장을 나누거나 합치고 시간을 바꾸는 기능은 없음
- 세로 영상(쇼츠) 프리셋 없음
- 검수 화면에서 내보내는 FCPXML은 24fps 고정
