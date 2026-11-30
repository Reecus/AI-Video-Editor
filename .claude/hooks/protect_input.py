"""PreToolUse hook: block any write, move or delete under the project's input/ folder.

Claude Code passes the tool call as JSON on stdin. Exit code 2 blocks the call
and the stderr message is shown to Claude. Exit code 0 lets it through.

File tools (Write/Edit/NotebookEdit) are checked exactly by path.
Shell tools (Bash/PowerShell) are checked heuristically: a command is blocked
when it mentions input/ AND either uses a modifying verb, redirects output
into input/, or is an ffmpeg call whose output file (last argument) is in input/.
Read-only commands such as `ffprobe input/x.mp4` or
`ffmpeg -i input/x.mp4 output/y.mp4` pass.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import sys
from pathlib import Path

FILE_TOOLS = {"Write", "Edit", "MultiEdit", "NotebookEdit"}
SHELL_TOOLS = {"Bash", "PowerShell"}

# Commands that modify, move or delete files. Matched in command position only
# (start of a segment, or after xargs / -exec / sudo), so that arguments like
# ffmpeg's "-c copy" don't trigger it.
MODIFYING_VERBS = re.compile(
    r"(?i)(?:^\s*(?:&\s*)?|(?:xargs|-exec|sudo)\s+)("
    r"rm|rmdir|del|erase|rd|mv|move|ren|rename|cp|copy|touch|truncate|tee|"
    r"attrib|icacls|takeown|"
    r"remove-item|move-item|rename-item|copy-item|set-content|add-content|"
    r"clear-content|out-file|new-item|set-itemproperty|set-acl|"
    r"ri|rm|mi|rni|cpi|sc|ac|ni"
    r")(?:\.exe)?(?![\w-])|(?<![\w-])-delete(?![\w-])"
)
SED_INPLACE = re.compile(r"(?<![\w-])sed\s+(-\w*i|--in-place)")
REDIRECT = re.compile(r"(?<![0-9&])>{1,2}\s*([\"']?)([^\s\"';|&]+)\1")


def project_dir(data: dict) -> Path:
    return Path(os.environ.get("CLAUDE_PROJECT_DIR") or data.get("cwd") or ".").resolve()


def is_under(path_str: str, base: Path, cwd: Path) -> bool:
    try:
        p = Path(path_str.strip("\"'"))
        if not p.is_absolute():
            p = cwd / p
        p = p.resolve()
    except (OSError, ValueError):
        return False
    return p == base or base in p.parents


def mentions_input(command: str, input_dir: Path) -> bool:
    text = command.replace("\\", "/").lower()
    abs_input = str(input_dir).replace("\\", "/").lower()
    if abs_input in text:
        return True
    return re.search(r"(^|[\s\"'=(/])(\./)?input(/|\s|\"|'|$)", text) is not None


def split_segments(command: str) -> list[str]:
    return [s for s in re.split(r"&&|\|\||;|\||\n", command) if s.strip()]


def ffmpeg_writes_input(segment: str, input_dir: Path, cwd: Path) -> bool:
    try:
        tokens = shlex.split(segment, posix=False)
    except ValueError:
        tokens = segment.split()
    if not tokens:
        return False
    exe = Path(tokens[0].strip("\"'&")).name.lower()
    if exe not in {"ffmpeg", "ffmpeg.exe"}:
        return False
    return is_under(tokens[-1], input_dir, cwd)


def check_shell(command: str, input_dir: Path, cwd: Path) -> str | None:
    if not mentions_input(command, input_dir):
        return None
    for match in REDIRECT.finditer(command):
        if is_under(match.group(2), input_dir, cwd):
            return f"output redirect into input/ ({match.group(2)})"
    for segment in split_segments(command):
        if not mentions_input(segment, input_dir):
            continue
        verb = MODIFYING_VERBS.search(segment) or SED_INPLACE.search(segment)
        if verb:
            return f"modifying command '{verb.group(0).strip(' &')}' touches input/"
        if ffmpeg_writes_input(segment, input_dir, cwd):
            return "ffmpeg output file is inside input/"
    return None


def main() -> int:
    try:
        data = json.load(sys.stdin)
    except json.JSONDecodeError:
        print("protect_input: could not parse hook input", file=sys.stderr)
        return 2  # fail closed

    tool = data.get("tool_name", "")
    tool_input = data.get("tool_input") or {}
    root = project_dir(data)
    input_dir = (root / "input").resolve()
    cwd = Path(data.get("cwd") or root)

    reason = None
    if tool in FILE_TOOLS:
        target = tool_input.get("file_path") or tool_input.get("notebook_path") or ""
        if target and is_under(target, input_dir, cwd):
            reason = f"{tool} targets {target}"
    elif tool in SHELL_TOOLS:
        reason = check_shell(tool_input.get("command", ""), input_dir, cwd)

    if reason:
        print(
            f"BLOCKED: input/ is read-only (original media). {reason}. "
            "Write results to output/, cache/, transcripts/ or edit_plans/ instead. "
            "If the user really wants to change input/, they must do it themselves.",
            file=sys.stderr,
        )
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
