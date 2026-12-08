"""Fail when a branch removes text that a browser journey still looks for.

The Playwright journeys in frontend/e2e find elements by visible text,
accessible names, regex fragments and class names. `make check` runs them only
with --browser (Docker), and the production journeys run only on main after
merging, so a renamed heading or button used to surface as a failed CI run or a
broken main.

This compares every frontend/src file the branch changed since it left
origin/main (committed, staged, unstaged, untracked or deleted) with the
journeys. A journey string counts only when the branch removed text containing
it and it no longer appears anywhere in frontend/src, so strings that come from
fixtures or the backend never match.

    python3 dev/journey_text.py
"""

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCES = "frontend/src/"
JOURNEYS = ROOT / "frontend" / "e2e"
SUFFIXES = (".ts", ".tsx")
QUOTED = re.compile(r"""(["'`])((?:(?!\1)[^\\\n]|\\.){3,300})\1""")
JSX_TEXT = re.compile(r">([^<>{}\n]*[A-Za-z][^<>{}\n]*)<")
PLACEHOLDER = re.compile(r"\$\{[^}]*\}")
CLASS_TOKEN = re.compile(r"(?<![\w-])\.([a-z][a-z0-9]*(?:-[a-z0-9]+)+)")
LOOKUP = re.compile(
    r"getBy\w+\(|locator\(|filter\(|toHave\w*\(|toContainText\(|hasText|name:"
)
REGEX = re.compile(r"(?<![\w)\]])/((?:\\.|[^/\n\\])+)/[dgimsuvy]*")
REGEX_SYNTAX = re.compile(r"\\.|[.^$*+?()\[\]{}|]")
ABSENCE = re.compile(r"\.not\.|toHaveCount\(0\)|toBeHidden\(|toBeDetached\(")
MOCKED = re.compile(r"const MOCKED_SPECS = /\(([^)]*)\)")
SHORTEST = 3


def texts(source):
    """Every quoted string, template fragment and JSX text in a source."""
    found = set()
    for match in QUOTED.finditer(source):
        value = match.group(2)
        found.update(part.strip() for part in PLACEHOLDER.split(value))
    found.update(match.group(1).strip() for match in JSX_TEXT.finditer(source))
    return {text for text in found if len(text) >= SHORTEST}


def git(*args):
    result = subprocess.run(
        ["git", *args], cwd=ROOT, capture_output=True, text=True, check=False
    )
    return result.stdout if result.returncode == 0 else ""


def base_revision():
    return git("merge-base", "origin/main", "HEAD").strip() or "HEAD"


def committed(revision, path):
    return git("show", f"{revision}:{path}")


def current_sources():
    """All of frontend/src as one string, to ask whether a text still exists.

    Unit tests count: they often quote text the app composes from parts.
    """
    return "\n".join(
        path.read_text(errors="replace")
        for path in (ROOT / SOURCES).rglob("*")
        if path.is_file() and path.suffix in SUFFIXES
    )


def production_specs():
    """Journeys outside the route-mocked project run only on main."""
    config = (ROOT / "frontend" / "playwright.config.ts").read_text()
    match = MOCKED.search(config)
    mocked = set(match.group(1).split("|")) if match else set()

    def is_production(path):
        name = path.rsplit("/", 1)[-1]
        return name.endswith(".spec.ts") and name.removesuffix(".spec.ts") not in mocked

    return is_production


def wanted(line):
    """The strings, regex fragments and class names a journey line needs to find.

    A line that asserts absence (`.not.`, `toHaveCount(0)`) needs nothing.
    """
    if ABSENCE.search(line):
        return
    for match in REGEX.finditer(line):
        for fragment in REGEX_SYNTAX.split(match.group(1)):
            if len(fragment.strip()) >= 8:
                yield fragment.strip(), False
    if not LOOKUP.search(line):
        return
    for match in QUOTED.finditer(line):
        value = match.group(2)
        if "${" in value:
            continue
        classes = CLASS_TOKEN.findall(value)
        if classes:
            yield from ((name, True) for name in classes)
        else:
            yield value, False


def broken(removed, sources):
    """Journey lines whose string the change removed and frontend/src lacks."""
    if not removed:
        return []
    hits = []
    for spec in sorted(JOURNEYS.rglob("*.ts")):
        for number, line in enumerate(spec.read_text().splitlines(), 1):
            for value, is_class in wanted(line):
                if value in sources:
                    continue
                if is_class:
                    lost = any(value in text.split() for text in removed)
                else:
                    lost = len(value) >= SHORTEST and any(
                        value == text or (len(value) >= 8 and value in text)
                        for text in removed
                    )
                if lost:
                    hits.append((spec.relative_to(ROOT).as_posix(), number, value))
    return hits


def report(hits):
    is_production = production_specs()
    lines = [
        f"- {path}:{number} looks for {value!r}"
        + (" (production journey: runs only on main)" if is_production(path) else "")
        for path, number, value in hits
    ]
    return (
        "These browser journeys look for text that this change removed and that no "
        "longer appears anywhere in frontend/src:\n"
        + "\n".join(lines)
        + "\nUpdate each journey in the same change, or keep the text. "
        "Run the route-mocked ones with `make check ARGS=--browser` (needs Docker). "
        "Pull requests do not run the production journeys, so add the `full-ci` "
        "label when one is listed."
    )


def removed_by_branch():
    base = base_revision()
    changed = set(git("diff", "--name-only", base).split())
    changed |= set(git("ls-files", "--others", "--exclude-standard").split())
    removed = set()
    for path in changed:
        if not (
            path.startswith(SOURCES) and path.endswith(SUFFIXES)
        ) or path.startswith(f"{SOURCES}Tests/"):
            continue
        file = ROOT / path
        now = file.read_text(errors="replace") if file.exists() else ""
        removed |= texts(committed(base, path)) - texts(now)
    return removed


def main():
    hits = broken(removed_by_branch(), current_sources())
    if hits:
        print(report(hits), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
