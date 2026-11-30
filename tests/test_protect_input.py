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


# ---------------------------------------------------------------- external media roots


def run_hook_in(project: Path, tool: str, tool_input: dict) -> int:
    payload = json.dumps({"tool_name": tool, "tool_input": tool_input, "cwd": str(project)})
    env = dict(os.environ, CLAUDE_PROJECT_DIR=str(project))
    return subprocess.run(
        [sys.executable, str(HOOK)], input=payload, text=True, capture_output=True, env=env
    ).returncode


@pytest.fixture
def ext_project(tmp_path):
    """A project whose cache/media_roots.txt lists footage outside the project."""
    project = tmp_path / "proj"
    (project / "cache").mkdir(parents=True)
    footage = tmp_path / "Footage" / "Día 1"
    footage.mkdir(parents=True)
    single = tmp_path / "Desktop" / "clip.mp4"
    (project / "cache" / "media_roots.txt").write_text(
        f"# comment\n{footage}\n{single}\n", encoding="utf-8"
    )
    return project, footage, single


def git_bash(p: Path) -> str:
    s = p.as_posix()
    return f"/{s[0].lower()}{s[2:]}" if s[1] == ":" else s


def test_blocks_writes_to_external_roots(ext_project):
    project, footage, single = ext_project
    blocked = [
        ("Write", {"file_path": str(footage / "new.mp4")}),
        ("Edit", {"file_path": str(single)}),
        ("Bash", {"command": f'rm "{footage.as_posix()}/a.mp4"'}),
        ("Bash", {"command": f'rm "{git_bash(footage)}/a.mp4"'}),
        ("Bash", {"command": f'ffmpeg -i output/x.mp4 "{footage / "out.mp4"}"'}),
        ("Bash", {"command": f'echo hi > "{footage.as_posix()}/a.txt"'}),
        ("PowerShell", {"command": f'Remove-Item "{single}"'}),
        ("PowerShell", {"command": f'Move-Item "{footage / "a.mp4"}" output/'}),
    ]
    for tool, ti in blocked:
        assert run_hook_in(project, tool, ti) == 2, (tool, ti)


def test_allows_reads_of_external_roots(ext_project):
    project, footage, single = ext_project
    allowed = [
        ("Bash", {"command": f'ffprobe "{single}"'}),
        ("Bash", {"command": f'ffmpeg -i "{footage.as_posix()}/a.mp4" output/b.wav'}),
        ("Bash", {"command": f'python -m vedit silence "{footage}"'}),
        ("Write", {"file_path": str(single.parent / "other.txt")}),  # only the file itself is protected
        ("Write", {"file_path": str(project / "output" / "a.fcpxml")}),
    ]
    for tool, ti in allowed:
        assert run_hook_in(project, tool, ti) == 0, (tool, ti)
