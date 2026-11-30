"""Tests for the PreToolUse hook that keeps input/ read-only."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HOOK = ROOT / ".claude" / "hooks" / "protect_input.py"
P = str(ROOT)


def run_hook(tool: str, tool_input: dict) -> int:
    payload = json.dumps({"tool_name": tool, "tool_input": tool_input, "cwd": P})
    env = dict(os.environ, CLAUDE_PROJECT_DIR=P)
    return subprocess.run(
        [sys.executable, str(HOOK)], input=payload, text=True, capture_output=True, env=env
    ).returncode


BLOCKED = [
    ("Write", {"file_path": str(ROOT / "input" / "a.mp4")}),
    ("Edit", {"file_path": "input/sub/notes.txt"}),
    ("Edit", {"file_path": str(ROOT / "INPUT" / "x.txt").lower()}),
    ("Bash", {"command": "ffmpeg -i output/x.mp4 input/raw.mp4"}),
    ("Bash", {"command": "rm -rf input/"}),
    ("Bash", {"command": "echo hi > input/a.txt"}),
    ("Bash", {"command": "sed -i s/a/b/ input/list.txt"}),
    ("Bash", {"command": "find input -name '*.tmp' -delete"}),
    ("Bash", {"command": "cp output/a.mp4 ../AI-Video-Editor/input/"}),
    ("PowerShell", {"command": f"Remove-Item -Recurse {ROOT / 'input' / 'clip.mp4'}"}),
    ("PowerShell", {"command": r"Move-Item .\input\a.mp4 .\output\ "}),
    ("PowerShell", {"command": "Get-Content a.txt | Out-File input/a.txt"}),
]

ALLOWED = [
    ("Write", {"file_path": str(ROOT / "output" / "a.fcpxml")}),
    ("Write", {"file_path": str(ROOT / "docs" / "input_notes.md")}),
    ("Read", {"file_path": str(ROOT / "input" / "a.mp4")}),
    ("Bash", {"command": "ffprobe -v error input/raw.mp4"}),
    ("Bash", {"command": "ffmpeg -i input/raw.mp4 -c copy output/x.mp4"}),
    ("Bash", {"command": "python -m vedit probe input/"}),
    ("Bash", {"command": "ls input/ 2>&1"}),
    ("Bash", {"command": "rm output/old.fcpxml"}),
    ("PowerShell", {"command": "Get-ChildItem input"}),
    ("PowerShell", {"command": "ffmpeg -hide_banner -i input/a.mp4 -c:v copy -an output/b.mp4"}),
]


@pytest.mark.parametrize("tool,tool_input", BLOCKED)
def test_blocks_writes_to_input(tool, tool_input):
    assert run_hook(tool, tool_input) == 2


@pytest.mark.parametrize("tool,tool_input", ALLOWED)
def test_allows_everything_else(tool, tool_input):
    assert run_hook(tool, tool_input) == 0


def test_bad_json_fails_closed():
    r = subprocess.run([sys.executable, str(HOOK)], input="not json", text=True, capture_output=True)
    assert r.returncode == 2
