"""Look for secrets in the files git would publish. Prints file:line and pattern name, never values.

Run with no arguments to scan the project, or name files to scan just those. Exit code 1 means
something was found. TOOL_KEY and DASHBOARD_KEY are compared only if set in this process's
environment; .env is never read.
"""
import os
import re
import sys
from fnmatch import fnmatch
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# Never opened, whatever .gitignore says.
NEVER_READ = (".env", ".env.*", "key.txt", "*.db", "*.db-*")
SKIP_DIRS = {".git", ".venv", "__pycache__", ".pytest_cache"}
OWN_KEYS = ("TOOL_KEY", "DASHBOARD_KEY")
PATTERNS = {
    "razorpay-key": r"rzp_(?:test|live)_[A-Za-z0-9]{8,}",
    "long-hex-token": r"(?<![A-Za-z0-9])[0-9a-fA-F]{32,}(?![A-Za-z0-9])",
    # Upper case, lower case and a digit, so that long names and paths are not reported.
    "long-base64-token": r"(?<![A-Za-z0-9+_-])(?=[A-Za-z0-9+_-]*[a-z])(?=[A-Za-z0-9+_-]*[A-Z])"
                         r"(?=[A-Za-z0-9+_-]*[0-9])[A-Za-z0-9+_-]{32,}={0,2}",
    "uuid-style-token": r"\b[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}\b",
    "authorization-value": r"(?i:authorization|x-api-key)[\"']?\s*[:=]\s*[\"']?"
                           r"(?:(?:Basic|Bearer|Token|Api-Key)\s+[A-Za-z0-9._+/=-]{8,}"
                           r"|(?=[A-Za-z._+/=-]*\d)[A-Za-z0-9._+/=-]{16,})",
    "ngrok-authtoken": r"(?i:authtoken)[\s:=\"']+[A-Za-z0-9_]{20,}|\b2[A-Za-z0-9]{26}_[A-Za-z0-9]{21}\b",
}


def ignore_rules(root: Path) -> list[str]:
    path = root / ".gitignore"
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    return [line.strip() for line in lines if line.strip() and not line.startswith("#")]


def is_ignored(relative: Path, rules: list[str]) -> bool:
    """Enough of .gitignore's rules for this project: names, folders, * and ! exceptions."""
    ignored = False
    for rule in rules:
        wanted = not rule.startswith("!")
        pattern = rule.lstrip("!")
        if pattern.endswith("/"):
            folder = pattern.rstrip("/")
            parents = [p.as_posix() for p in relative.parents][:-1]
            matched = any(folder in (p, p.rsplit("/", 1)[-1]) for p in parents)
        else:
            matched = fnmatch(relative.name, pattern) or fnmatch(relative.as_posix(), pattern)
        if matched:
            ignored = wanted
    return ignored


def never_read(name: str) -> bool:
    return any(fnmatch(name.lower(), pattern) for pattern in NEVER_READ)


def project_files(root: Path):
    rules = ignore_rules(root)
    for folder, folders, names in os.walk(root):
        folders[:] = sorted(f for f in folders if f not in SKIP_DIRS)
        for name in sorted(names):
            path = Path(folder) / name
            if not never_read(name) and not is_ignored(path.relative_to(root), rules):
                yield path


def scan(path: Path) -> list[tuple[int, str]]:
    """(line number, pattern name) for each match. The matched text is never returned."""
    data = path.read_bytes()
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):  # Windows PowerShell saves UTF-16
        text = data.decode("utf-16", errors="replace")
    elif b"\0" in data:
        return []
    else:
        text = data.decode("utf-8", errors="replace")
    own = {name: os.environ.get(name, "") for name in OWN_KEYS}
    found = []
    for number, line in enumerate(text.splitlines(), 1):
        found += [(number, name) for name, pattern in PATTERNS.items() if re.search(pattern, line)]
        found += [(number, f"your-{name}") for name, value in own.items()
                  if len(value) >= 6 and value in line]
    return found


def main(arguments: list[str]) -> int:
    if arguments:
        files = [Path(a).resolve() for a in arguments]
        for path in [f for f in files if never_read(f.name)]:
            print(f"skipped (never read): {path.name}")
        files = [f for f in files if not never_read(f.name)]
    else:
        files = list(project_files(ROOT))
    count = 0
    for path in files:
        shown = path.relative_to(ROOT).as_posix() if path.is_relative_to(ROOT) else path.name
        for line, name in scan(path):
            print(f"{shown}:{line}  {name}")
            count += 1
    unset = [name for name in OWN_KEYS if not os.environ.get(name)]
    if unset:
        print(f"Note: {', '.join(unset)} not set in this environment, so not searched for.")
    print(f"Scanned {len(files)} files: {count} finding(s).")
    return 1 if count else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
