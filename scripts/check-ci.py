"""Fail when a test script is missing from CI, misspelled or run twice."""
from collections import Counter
import json
from pathlib import Path
import re

import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"


def main():
    jobs = yaml.safe_load((WORKFLOWS / "checks.yml").read_text())["jobs"]
    script = next(step["run"] for step in jobs["fast"]["steps"] if "for test in " in step.get("run", ""))
    fast = script.split("for test in ", 1)[1].split("; do", 1)[0].split()
    suites = jobs["integration"]["strategy"]["matrix"]["include"]
    regular = fast + [test for suite in suites for test in suite["tests"].split()]
    # Include both choices of the opt-in nightly matrix.
    extended = yaml.safe_load((WORKFLOWS / "extended.yml").read_text())["jobs"]["extended"]
    choices = re.findall(r"'(\[.*?\])'", extended["strategy"]["matrix"]["test"])
    public, offline = map(json.loads, choices)
    if offline != ["large_file"] or not set(offline) <= set(public):
        raise SystemExit("Unexpected offline matrix for extended checks")
    counts = Counter(regular + public)
    files = {path.stem for path in (ROOT / "tests").glob("*.py")}
    missing = sorted(files - counts.keys())
    unknown = sorted(counts.keys() - files)
    duplicates = sorted(name for name, count in counts.items() if count > 1)
    if missing or unknown or duplicates:
        raise SystemExit(f"Missing {missing}, unknown {unknown}, repeated {duplicates}")
    print(f"CI includes {len(regular)} regular and {len(public)} extended test scripts.")


if __name__ == "__main__":
    main()
