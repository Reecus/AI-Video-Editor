"""PreToolUse hook: block any write, move or delete of original media.

Protected locations:
  - the project's input/ folder
  - every original-media file or folder vedit has used, listed in
    cache/media_roots.txt (written by vedit; footage usually lives outside
    the project, e.g. D:/Footage/...)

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
# Redirect target: "quoted path with spaces", 'quoted', or a bare word.
REDIRECT = re.compile(r"(?<![0-9&])>{1,2}\s*(?:\"([^\"]+)\"|'([^']+)'|([^\s\"';|&]+))")


def project_dir(data: dict) -> Path:
    return Path(os.environ.get("CLAUDE_PROJECT_DIR") or data.get("cwd") or ".").resolve()


GIT_BASH_DRIVE = re.compile(r"^/([a-zA-Z])(/|$)")


def load_media_roots(root: Path) -> list[Path]:
    f = root / "cache" / "media_roots.txt"
    try:
        lines = f.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    return [Path(l.strip()) for l in lines if l.strip() and not l.lstrip().startswith("#")]


def to_native(path_str: str) -> str:
    """Git Bash style /e/Footage -> E:/Footage (on Windows)."""
    s = path_str.strip("\"'")
    if os.name == "nt" and (m := GIT_BASH_DRIVE.match(s)):
        s = f"{m.group(1).upper()}:/{s[m.end():]}"
    return s


def is_under(path_str: str, base: Path, cwd: Path) -> bool:
    try:
        p = Path(to_native(path_str))
        if not p.is_absolute():
            p = cwd / p
        p = p.resolve()
    except (OSError, ValueError):
        return False
    return p == base or base in p.parents


def path_variants(base: Path) -> set[str]:
    """Lower-case spellings of an absolute path as it may appear in a command."""
    s = str(base).replace("\\", "/").lower().rstrip("/")
    out = {s}
    if len(s) > 1 and s[1] == ":":
        out.add(f"/{s[0]}{s[2:]}")  # Git Bash: /e/footage
    return out


def mentions(command: str, base: Path, input_dir: Path) -> bool:
    text = command.replace("\\", "/").lower()
    if any(v in text for v in path_variants(base)):
        return True
    if base == input_dir:  # relative spellings: input/, ./input
        return re.search(r"(^|[\s\"'=(/])(\./)?input(/|\s|\"|'|$)", text) is not None
    return False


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


def label(base: Path, input_dir: Path) -> str:
    return "input/" if base == input_dir else str(base)


def check_shell(command: str, protected: list[Path], input_dir: Path, cwd: Path) -> str | None:
    for base in protected:
        if not mentions(command, base, input_dir):
            continue
        name = label(base, input_dir)
        for match in REDIRECT.finditer(command):
            target = next(g for g in match.groups() if g)
            if is_under(target, base, cwd):
                return f"output redirect into {name} ({target})"
        for segment in split_segments(command):
            if not mentions(segment, base, input_dir):
                continue
            verb = MODIFYING_VERBS.search(segment) or SED_INPLACE.search(segment)
            if verb:
                return f"modifying command '{verb.group(0).strip(' &')}' touches {name}"
            if ffmpeg_writes_input(segment, base, cwd):
                return f"ffmpeg output file is inside {name}"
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
    protected = [input_dir] + load_media_roots(root)
    cwd = Path(data.get("cwd") or root)

    reason = None
    if tool in FILE_TOOLS:
        target = tool_input.get("file_path") or tool_input.get("notebook_path") or ""
        for base in protected:
            if target and is_under(target, base, cwd):
                reason = f"{tool} targets {target} (protected: {label(base, input_dir)})"
                break
    elif tool in SHELL_TOOLS:
        reason = check_shell(tool_input.get("command", ""), protected, input_dir, cwd)

    if reason:
        print(
            f"BLOCKED: original media is read-only (input/ and cache/media_roots.txt). {reason}. "
            "Write results to output/, cache/, transcripts/ or edit_plans/ instead. "
            "If the user really wants to change original media, they must do it themselves.",
            file=sys.stderr,
        )
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
