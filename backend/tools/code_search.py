"""
backend/tools/code_search.py

The tools Angizo's code agent (tools/code_agent.py) uses to look at the project, instead of
retrieving chunks up front:

    search_code(text)          where a word, name or phrase appears: file, line and the line itself
    read_file(path, start, end) the lines of a file, numbered
    find_symbol(name)          where a function, class or variable is defined

All three are read-only and stay inside the project folder. Files named .env* are never
read or searched (they hold secrets), and binary files are skipped.

search_code uses `git grep` (fast, exact, and it skips what .gitignore skips), with a plain
Python walk for folders that aren't git repositories. find_symbol asks VS Code's language
servers when the window can answer (tools/editor_bridge.py), and otherwise matches the
usual definition forms (def, class, function, const ... =) in Python, JavaScript and
TypeScript.
"""

import os
import re
import subprocess
from pathlib import Path
from typing import Optional

MAX_MATCHES = 25
MAX_LINE_CHARS = 200
MAX_READ_LINES = 120
SKIP_DIRS = {".git", ".venv", "venv", "node_modules", "out", "dist", "build", "__pycache__", ".next", ".vscode"}
TEXT_EXTS = {".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".json", ".md", ".html", ".css", ".sql", ".sh",
             ".ps1", ".toml", ".yaml", ".yml", ".txt", ".java", ".go", ".rs", ".c", ".cpp", ".h", ".rb", ".php"}


def _secret(path: str) -> bool:
    name = Path(path).name.lower()
    return name.startswith(".env") or name.endswith(".env")


def safe_path(root: str, path: str) -> Optional[Path]:
    """`path` inside the project, or None if it points outside it or at a secrets file."""
    if not path:
        return None
    base = Path(root).resolve()
    target = (base / path.replace("\\", "/").lstrip("/")).resolve()
    if base != target and base not in target.parents:
        return None
    if _secret(str(target)):
        return None
    return target


def _rel(root: str, path: str) -> str:
    return Path(path).resolve().relative_to(Path(root).resolve()).as_posix()


# ── list_files ───────────────────────────────────────────────────────────────

def _git_files(root: str, rel_dir: str) -> Optional[list[str]]:
    try:
        out = subprocess.run(
            ["git", "ls-files", "--cached", "--others", "--exclude-standard", "--", rel_dir or "."],
            cwd=root, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if out.returncode != 0:
        return None
    files = []
    for raw in out.stdout.splitlines():
        rel = raw.strip().replace("\\", "/")
        if not rel or _secret(rel):
            continue
        parts = set(Path(rel).parts[:-1])
        if parts & SKIP_DIRS:
            continue
        if (Path(root) / rel).is_file():
            files.append(rel)
    return files


def list_files(root: str, directory: str = "", max_files: int = 100) -> list[str]:
    """Project-relative file paths under `directory` (root-level files first, skipping secrets and SKIP_DIRS)."""
    if not root or not os.path.isdir(root):
        return []
    rel_dir = (directory or "").strip().strip("`'\"").replace("\\", "/").lstrip("/")
    rel_dir = rel_dir[2:] if rel_dir.startswith("./") else rel_dir
    rel_dir = "" if rel_dir in ("", ".") else rel_dir.rstrip("/")
    target = safe_path(root, rel_dir) if rel_dir else Path(root).resolve()
    if target is None or not target.is_dir():
        return []
    found = _git_files(root, rel_dir)
    if found is None:
        found = []
        for folder, dirs, files in os.walk(target):
            dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
            for name in files:
                if _secret(name):
                    continue
                found.append(_rel(root, os.path.join(folder, name)))
    found = sorted(set(found), key=lambda p: (p.count("/"), p.lower()))
    return found[:max_files]


# ── search_code ──────────────────────────────────────────────────────────────

CODE_EXTS = {".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".java", ".go", ".rs", ".c", ".cpp", ".h",
             ".rb", ".php"}
DOC_EXTS = {".md", ".txt", ".rst"}
PER_FILE = 3  # lines shown per file, so one file can't fill the list


def rank(path: str) -> int:
    """Where a file's matches go in the list: source code, then tests, then config, then docs."""
    p = path.lower()
    ext = Path(p).suffix
    if ext in DOC_EXTS:
        return 3
    if ext in CODE_EXTS:
        return 1 if ("test" in Path(p).name or "/tests/" in "/" + p or "/test/" in "/" + p) else 0
    return 2


def search_code(root: str, text: str, max_matches: int = MAX_MATCHES) -> list[dict]:
    """Lines containing `text` (case-insensitive, literal), as {"file", "line", "text"}: source code
    first, then tests, config and docs, at most PER_FILE lines per file."""
    return search_any(root, [text], max_matches)


_DEFINES = re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?"
                      r"(?:def|class|function|const|let|var|interface|type|enum)\b")


def _words(text: str) -> str:
    """"build_greeting", "buildGreeting" and "build-greeting" all as "buildgreeting"."""
    return re.sub(r"[^a-z0-9]", "", text.lower())


def relevance(path: str, terms: list[str], lines: list[dict]) -> float:
    """How likely a file is to be the answer: its name matches a term, it defines one, and it
    matches many of the terms, not just one many times."""
    name = _words(Path(path).stem)
    score = 0.0
    for term in terms:
        w = _words(term)
        if w and (w in name or (len(name) >= 4 and name in w)):
            score += 6
    matched_terms = {m["term"] for m in lines}
    score += 3 * len(matched_terms)
    score += 2 * min(3, sum(1 for m in lines if _DEFINES.match(m["text"])))
    score += min(10, len(lines)) * 0.2
    return score


def search_any(root: str, texts: list[str], max_matches: int = MAX_MATCHES) -> list[dict]:
    """Lines containing any of `texts`: source code first, then tests, config and docs; within
    each, the most relevant files first (relevance()); at most PER_FILE lines per file, with
    definitions first."""
    if not root or not os.path.isdir(root):
        return []
    terms = [t.strip() for t in texts if t and t.strip()][:5]
    by_file: dict[str, list[dict]] = {}
    seen = set()
    for text in terms:
        matches = _git_grep(root, text)
        if matches is None:
            matches = _walk_grep(root, text)
        for m in matches:
            key = (m["file"], m["line"])
            if key not in seen:
                seen.add(key)
                by_file.setdefault(m["file"], []).append({**m, "term": text})
    order = sorted(by_file, key=lambda f: (rank(f), -relevance(f, terms, by_file[f]), f))
    shown = []
    for f in order:
        lines = sorted(by_file[f], key=lambda m: (not _DEFINES.match(m["text"]), m["line"]))[:PER_FILE]
        shown += [{k: v for k, v in m.items() if k != "term"} for m in lines]
    return shown[:max_matches]


def other_files(root: str, texts: list[str], shown: list[dict]) -> list[str]:
    """Files that also matched but didn't make the list, most relevant first (so the model knows they exist)."""
    listed = {m["file"] for m in shown}
    ordered = []
    for m in search_any(root, texts, max_matches=10_000):
        if m["file"] not in listed and m["file"] not in ordered:
            ordered.append(m["file"])
    return ordered


def _git_grep(root: str, text: str) -> Optional[list[dict]]:
    try:
        out = subprocess.run(
            ["git", "grep", "-n", "-I", "-i", "-F", "--untracked", "--exclude-standard", "-e", text,
             "--", ".", ":(exclude,glob)**/.env*", ":(exclude,glob)**/node_modules/**"],
            cwd=root, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if out.returncode not in (0, 1):  # 1: nothing found; anything else: not a git repo, or git failed
        return None
    found = []
    for raw in out.stdout.splitlines():
        parts = raw.split(":", 2)
        if len(parts) != 3 or not parts[1].isdigit() or _secret(parts[0]):
            continue
        found.append({"file": parts[0], "line": int(parts[1]), "text": parts[2].strip()[:MAX_LINE_CHARS]})
    return found


def _walk_grep(root: str, text: str) -> list[dict]:
    needle = text.lower()
    found = []
    for folder, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for name in files:
            path = os.path.join(folder, name)
            if Path(name).suffix.lower() not in TEXT_EXTS or _secret(name):
                continue
            try:
                with open(path, encoding="utf-8", errors="replace") as f:
                    for number, line in enumerate(f, 1):
                        if needle in line.lower():
                            found.append({"file": _rel(root, path), "line": number,
                                          "text": line.strip()[:MAX_LINE_CHARS]})
                            if len(found) >= MAX_MATCHES * 4:
                                return found
            except OSError:
                continue
    return found


# ── read_file ────────────────────────────────────────────────────────────────

# Letters that look Latin but aren't (models sometimes write them in paths): Cyrillic and Greek
_LOOKALIKES = str.maketrans("аеорсухіјѕАВЕКМНОРСТХІЈЅοΟαΑ", "aeopcyxijsABEKMHOPCTXIJSoOaA")


def resolve_path(root: str, path: str) -> tuple[Optional[str], str]:
    """The project-relative path `path` most likely means, and a note when it had to be guessed.
    Fixes look-alike letters, and a path that doesn't exist when exactly one file has that name."""
    path = (path or "").strip().strip("`'\"").replace("\\", "/").translate(_LOOKALIKES)
    path = path[2:] if path.startswith("./") else path
    target = safe_path(root, path)
    if target is not None and target.is_file():
        return _rel(root, str(target)), ""
    name = Path(path).name
    if not name:
        return None, ""
    candidates = []
    for folder, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        if name in files and not _secret(name):
            candidates.append(_rel(root, os.path.join(folder, name)))
    if len(candidates) == 1:
        return candidates[0], f"(no file at {path}; reading {candidates[0]}, the only {name})"
    if candidates:
        return None, f"{path} does not exist; files named {name}: {', '.join(sorted(candidates)[:8])}"
    return None, ""

def read_file(root: str, path: str, start: int = 1, end: Optional[int] = None) -> dict:
    """Lines start..end of a file (1-based, at most MAX_READ_LINES), numbered."""
    if safe_path(root, (path or "").replace("\\", "/").translate(_LOOKALIKES)) is None:
        return {"error": f"{path} is outside the project or is a secrets file"}
    resolved, note = resolve_path(root, path)
    if resolved is None:
        return {"error": note or f"{path} does not exist"}
    target = safe_path(root, resolved)
    try:
        with open(target, "rb") as f:
            head = f.read(4096)
        if b"\0" in head:
            return {"error": f"{path} is a binary file"}
        lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as e:
        return {"error": str(e)}
    start = max(1, int(start or 1))
    end = min(len(lines), int(end) if end else start + MAX_READ_LINES - 1, start + MAX_READ_LINES - 1)
    numbered = "\n".join(f"{n}: {lines[n - 1]}" for n in range(start, end + 1))
    return {"file": _rel(root, str(target)), "start": start, "end": end, "total_lines": len(lines),
            "text": numbered, "note": note}


# ── find_symbol ──────────────────────────────────────────────────────────────

_DEFINITION = (
    r"^\s*(?:async\s+)?def\s+{n}\b",                                  # Python function
    r"^\s*(?:export\s+)?(?:default\s+)?(?:abstract\s+)?class\s+{n}\b",  # Python / JS / TS class
    r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s*\*?\s*{n}\b",  # JS/TS function
    r"^\s*(?:export\s+)?(?:const|let|var)\s+{n}\s*[=:]",              # JS/TS variable
    r"^\s*(?:export\s+)?(?:interface|type|enum)\s+{n}\b",             # TS types
    r"^\s*(?:public\s+|private\s+|protected\s+|static\s+|readonly\s+|async\s+|get\s+|set\s+)*{n}\s*\(.*\)\s*(?::[^=]*)?\{{",  # method
    r"^{n}\s*(?::[^=]+)?=",                                           # Python module-level name
)


def find_symbol_by_pattern(root: str, name: str) -> list[dict]:
    """Definitions of `name` found by their usual forms (no language server needed)."""
    name = (name or "").strip().split(".")[-1]
    if not re.fullmatch(r"[A-Za-z_$][\w$]*", name):
        return []
    patterns = [re.compile(p.format(n=re.escape(name))) for p in _DEFINITION]
    found = []
    for match in search_code(root, name, max_matches=400):
        if any(p.search(match["text"]) for p in patterns):
            found.append({**match, "how": "definition pattern"})
    return found[:10]
