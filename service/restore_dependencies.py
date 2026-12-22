"""Restore declared dependencies into this run's disposable environment."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys


def restore_python(requirements):
    requirements = Path(requirements).resolve(strict=True)
    # Requirements files can change pip options or include arbitrary other files.
    # Keep this helper restricted to individual, single-line requirements.
    for number, line in enumerate(requirements.read_text(encoding="utf-8").splitlines(), 1):
        value = line.strip()
        if value and not value.startswith("#") and (
            value.startswith(("-", ".", "/")) or value.endswith("\\")
            or "@" in value or "://" in value or value.lower().endswith((".whl", ".zip", ".tar.gz", ".tgz"))
        ):
            raise ValueError(f"Unsupported requirements directive on line {number}")
    subprocess.run([sys.executable, "-m", "pip", "install", "--no-input", "--only-binary=:all:", "-r", str(requirements)], check=True)


def restore_npm(project, runtime):
    project = Path(project).resolve(strict=True)
    target = runtime / "npm-project"
    target.mkdir(mode=0o700, exist_ok=True)
    for filename in ("package.json", "package-lock.json"):
        source = project / filename
        if not source.is_file():
            raise ValueError(f"{filename} is required")
        shutil.copyfile(source, target / filename)
    subprocess.run(["npm", "ci", "--ignore-scripts", "--no-audit", "--no-fund", "--prefix", str(target)], check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    selection = parser.add_mutually_exclusive_group(required=True)
    selection.add_argument("--python", metavar="REQUIREMENTS")
    selection.add_argument("--npm", metavar="PROJECT_DIRECTORY")
    args = parser.parse_args()
    manager = "pip" if args.python else "npm"
    if os.environ.get(f"TRACEPILOT_{manager.upper()}_POLICY") == "blocked":
        parser.error(f"Package installation blocked by runtime {manager} policy")
    if args.python:
        if not os.environ.get("VIRTUAL_ENV"):
            parser.error("an active runtime virtual environment is required")
        restore_python(args.python)
    else:
        runtime = os.environ.get("TRACEPILOT_RUNTIME_DIR")
        if not runtime:
            parser.error("TRACEPILOT_RUNTIME_DIR is required")
        restore_npm(args.npm, Path(runtime))


if __name__ == "__main__":
    main()
