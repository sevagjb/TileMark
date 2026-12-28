"""The version to release and its text, from CHANGELOG.md. Used by .github/workflows/docker.yml.

    python3 scripts/release_notes.py version         the newest version; nothing while it is "(unreleased)"
    python3 scripts/release_notes.py notes 2.19.1    that version's part of the changelog
    python3 scripts/release_notes.py newest 2.19.1   "yes" when no release is newer than that version, else "no";
                                                     it reads the tags of the releases, one per line
"""
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HEADING = re.compile(r"^## (.+?)[ \t]*$", re.M)


def newest(changelog):
    """The version of the first heading, or "" when it is still marked "(unreleased)"."""
    first = HEADING.search(changelog)
    name = first.group(1) if first else "no heading"
    m = re.fullmatch(r"(\d+\.\d+\.\d+)( \(unreleased\))?", name)
    if not m:
        raise ValueError(f'The first heading of CHANGELOG.md must be "## 1.2.3" or "## 1.2.3 (unreleased)", not: {name}')
    return "" if m.group(2) else m.group(1)


def notes(changelog, version):
    """The part of one version, with its heading."""
    headings = list(HEADING.finditer(changelog))
    for i, h in enumerate(headings):
        if h.group(1) == version:
            end = headings[i + 1].start() if i + 1 < len(headings) else len(changelog)
            return changelog[h.start():end].strip() + "\n"
    raise ValueError(f'CHANGELOG.md has no "## {version}" section')


def is_newest(version, tags):
    """Whether no tag (v1.2.3; anything else is passed over) is of a newer version than this one."""
    def number(v):
        return tuple(int(n) for n in v.split("."))
    released = [number(m.group(1)) for t in tags if (m := re.fullmatch(r"(?:refs/tags/)?v(\d+\.\d+\.\d+)", t.strip()))]
    return all(n <= number(version) for n in released)


if __name__ == "__main__":
    with open(os.path.join(ROOT, "CHANGELOG.md"), encoding="utf-8") as f:
        text = f.read()
    try:
        if sys.argv[1:] == ["version"]:
            print(newest(text))
        elif len(sys.argv) == 3 and sys.argv[1] == "notes":
            print(notes(text, sys.argv[2]), end="")
        elif len(sys.argv) == 3 and sys.argv[1] == "newest":
            print("yes" if is_newest(sys.argv[2], sys.stdin) else "no")
        else:
            sys.exit(__doc__)
    except ValueError as e:
        sys.exit(str(e))
