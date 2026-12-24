"""어떤 영상이든 같은 구성으로 편집하는 키트. 사용법은 README.md."""

import sys
from pathlib import Path

KIT_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = KIT_ROOT
TOOLS_DIR = KIT_ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))


class KitError(Exception):
    """사용자가 고칠 수 있는 오류. CLI와 MCP가 메시지만 보여 준다."""
