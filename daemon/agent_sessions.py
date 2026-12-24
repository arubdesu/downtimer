"""When a coding agent last worked in a directory, read from the agent's own record on disk.

Claude Code keeps one directory per launch directory under `~/.claude/projects`, named after it
with every `/`, `.` and `_` turned into `-`, and one `.jsonl` transcript per session inside it,
appended to as the session runs. The name cannot be decoded: `work_repos` and `work-repos`
encode alike, and `osquery-extension-bump` reads as a subdirectory of `osquery-extension`. So the
launch directory is taken from the `cwd` key of the first transcript line that has one, which
every transcript on this computer had within its first six lines (1.6-1.9KB read per file),
and the session's time is the transcript's mtime.

Only those two facts are read. A transcript is the operator's private record of their work: a
line is parsed only when it contains `"cwd"`, only that key is kept, and nothing else is retained,
logged or written anywhere. Only the launch directory counts, never a directory the session moved
to later: a session launched in a parent of several repos says nothing about which one it worked
in, and reading where it moved would mean reading the whole transcript.

A record that cannot be read is not activity. An unreadable projects directory answers None, so
the caller can say nothing was read, and an unreadable transcript is skipped.
"""

import json
import os
from typing import Dict, Mapping, Optional

# Typed as str rather than its literal: tests/host_guard.py points it somewhere that cannot exist.
CLAUDE_PROJECTS_DIR: str = "~/.claude/projects"
TRANSCRIPT_SUFFIX = ".jsonl"
# Lines read per transcript looking for `cwd`. Every transcript here had one by line six; a file
# without one in this many is skipped rather than read further.
CWD_LINES_READ = 20
SOURCE = "agent-session"


def launch_dirs(projects_dir: str) -> Optional[Dict[str, float]]:
    """Each session's launch directory mapped to the newest transcript mtime launched there.

    None when the projects directory cannot be listed. A missing directory is the same answer as
    an unreadable one: nothing was read, so nothing is activity.
    """
    root = os.path.expanduser(projects_dir)
    try:
        project_names = sorted(os.listdir(root))
    except OSError:
        return None
    newest: Dict[str, float] = {}
    for project_name in project_names:
        project_dir = os.path.join(root, project_name)
        try:
            with os.scandir(project_dir) as entries:
                transcripts = [
                    entry.path for entry in entries if entry.name.endswith(TRANSCRIPT_SUFFIX)
                ]
        except OSError:
            continue  # a file beside the project directories, or one that cannot be listed
        for transcript in transcripts:
            try:
                modified = os.stat(transcript).st_mtime
            except OSError:
                continue
            launched = launch_dir(transcript)
            if launched and modified > newest.get(launched, 0.0):
                newest[launched] = modified
    return newest


def launch_dir(transcript: str) -> str:
    """The `cwd` of the first line in `transcript` that has one, or "" for none."""
    try:
        with open(transcript, "rb") as handle:
            for line_number, raw_line in enumerate(handle):
                if line_number >= CWD_LINES_READ:
                    break
                if b'"cwd"' not in raw_line:
                    continue
                try:
                    parsed = json.loads(raw_line)
                except ValueError:
                    continue
                launched = parsed.get("cwd") if isinstance(parsed, dict) else None
                if isinstance(launched, str) and launched:
                    return os.path.normpath(launched)
    except OSError:
        return ""
    return ""


def newest_session(sessions: Optional[Mapping[str, float]], repo_path: str) -> Optional[float]:
    """The newest session mtime launched at `repo_path` or inside it, or None for none.

    A session launched in a parent directory does not count, and neither does one launched in a
    sibling whose name starts with this one's: `osquery-extension-bump` is another checkout.
    """
    if not sessions:
        return None
    root = os.path.normpath(repo_path)
    # A list comprehension of the mtimes of sessions launched at or under the repo.
    inside = [
        modified
        for launched, modified in sessions.items()
        if launched == root or launched.startswith(root + os.sep)
    ]
    return max(inside) if inside else None
