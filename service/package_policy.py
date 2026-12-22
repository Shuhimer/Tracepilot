"""Guard ordinary package commands in a disposable run. This is not a sandbox."""
import os
from pathlib import Path
import shutil
import sys


def guard_pip(policy):
    args = sys.argv[1:]
    if any(arg.split("=")[0] == "--python" for arg in args):
        sys.exit("Runtime pip policy disallows changing interpreters")
    if policy == "blocked":
        # Permit diagnostics only. Avoid guessing where an option's value ends.
        if args and args[0] not in {
            "--version", "-V", "--help", "-h", "help", "list", "show", "freeze",
            "check", "inspect", "debug", "config", "cache",
        }:
            sys.exit("Package installation blocked by runtime pip policy")
        return
    for index, arg in enumerate(args):
        flag, sep, value = arg.partition("=")
        if not sep and index + 1 < len(args):
            value = args[index + 1]
        if flag == "--no-binary" or (flag == "--only-binary" and value != ":all:"):
            sys.exit("Runtime pip policy requires wheels only")

    # --only-binary controls candidate selection but pip still builds direct
    # sources, even inside nested requirements. Check before metadata/build
    # hooks run. Fail closed if the bundled pip changes this internal API.
    from pip._internal.operations.prepare import RequirementPreparer
    prepare = RequirementPreparer.prepare_linked_requirement

    def wheel_only(self, req, *args, **kwargs):
        if not req.link.is_wheel:
            sys.exit("Runtime pip policy requires wheels only")
        return prepare(self, req, *args, **kwargs)

    def no_editable(*args, **kwargs):
        sys.exit("Runtime pip policy requires wheels only")

    RequirementPreparer.prepare_linked_requirement = wheel_only
    RequirementPreparer.prepare_editable_requirement = no_editable


def run_npm(policy, command, executable):
    args = sys.argv[1:]
    options = args[:args.index("--")] if "--" in args else args
    if policy == "blocked" and args not in (["--version"], ["-v"], ["--help"], ["-h"]):
        if command == "npx" or (args and args[0] not in {
            "help", "version", "config", "get",
            "list", "ls", "explain", "root", "prefix", "run", "run-script", "test",
            "start", "stop", "restart",
        }):
            sys.exit("Package installation blocked by runtime npm policy")
    for index, arg in enumerate(options):
        flag = arg.lower().replace("_", "-")
        if ((flag == "--ignore-scripts" and options[index + 1:index + 2] == ["false"]) or
                flag.startswith("--no-ignore-scripts") or
                (flag.startswith("--ignore-scripts=") and flag != "--ignore-scripts=true")):
            sys.exit("Runtime npm policy requires --ignore-scripts")
    os.execv(executable, [executable, "--ignore-scripts", *args])


def apply(env, directory):
    """Install guards only in this run's venv. Leave standard commands unchanged."""
    pip = env.get("TRACEPILOT_PIP_POLICY", "standard")
    npm = env.get("TRACEPILOT_NPM_POLICY", "standard")
    if not {pip, npm} <= {"standard", "safe", "blocked"}:
        raise ValueError("Unknown runtime package policy")
    venv = Path(directory) / "venv"
    bin_dir = venv / "bin"
    loader = f"import runpy; policy = runpy.run_path({str(Path(__file__).resolve())!r})\n"
    if pip != "standard":
        env.pop("PIP_NO_BINARY", None)
        env.pop("PIP_PYTHON", None)
        env["PIP_ONLY_BINARY"] = ":all:"
        if pip == "blocked":
            env.pop("PIP_FIND_LINKS", None)
            env["PIP_NO_INDEX"] = "1"
        site = venv / "lib" / ("python%d.%d" % sys.version_info[:2]) / "site-packages"
        # Keep pip's launcher and version-specific aliases working. All enter
        # through the same guarded python -m pip, including the restore helper.
        main = site / "pip" / "__main__.py"
        main.write_text(loader + f"policy['guard_pip']({pip!r})\n" + main.read_text())
        for name in ("pip", "pip3", "pip%d.%d" % sys.version_info[:2]):
            script = bin_dir / name
            script.write_text('#!/bin/sh\nexec "$(dirname "$0")/python" -m pip "$@"\n')
            script.chmod(0o755)
    if npm != "standard":
        for key in list(env):
            if key.lower().replace("-", "_") in {"npm_config_ignore_scripts", "npm_config_no_ignore_scripts"} or (
                    npm == "blocked" and key.lower() == "npm_config_offline"):
                del env[key]
        env["NPM_CONFIG_IGNORE_SCRIPTS"] = "true"
        if npm == "blocked":
            env["NPM_CONFIG_OFFLINE"] = "true"
        for name in ("npm", "npx"):
            executable = shutil.which(name, path=env["PATH"])
            if executable:
                script = bin_dir / name
                script.write_text(f"#!{sys.executable}\n" + loader +
                                  f"policy['run_npm']({npm!r}, {name!r}, {executable!r})\n")
                script.chmod(0o755)
