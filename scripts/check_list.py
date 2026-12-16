"""Is every point of the checklist ticked in a pull request? Used by .github/workflows/checks.yml.

The points are the ones in .github/pull_request_template.md; the pull request's text comes in
the BODY environment variable. What each point means is in CONTRIBUTING.md.
"""
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BOX = re.compile(r"^\s*[-*] \[([ xX])\] \*\*([^*]+?):?\*\*", re.M)


def points():
    with open(os.path.join(ROOT, ".github", "pull_request_template.md"), encoding="utf-8") as f:
        return [name for _, name in BOX.findall(f.read())]


def open_points(body):
    """The points that are missing from the text or not ticked."""
    ticked = {name for mark, name in BOX.findall(body or "") if mark != " "}
    return [p for p in points() if p not in ticked]


if __name__ == "__main__":
    left = open_points(os.environ.get("BODY", ""))
    for p in left:
        print(f"Not ticked: {p}")
    print("See CONTRIBUTING.md for what to check." if left else "Every point is ticked.")
    sys.exit(1 if left else 0)
