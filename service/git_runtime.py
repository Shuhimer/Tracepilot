"""Git inside a run. The first git command checks the connected repository out into repo/ of the workspace.

Repository data stays outside the workspace, and files that nobody changed are removed again at the end,
so only the work of the run is saved. Works without other modules: the git command starts it as a script."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
from urllib.parse import urlsplit

STATE = "git-connection.json"
FILES = "git-files.json"


def install(home, root, env, connection, url, deferred=()):
    """Prepare the environment of the agent. Returns whether Git can be used."""
    home, real = Path(home), shutil.which("git", path=env.get("PATH"))
    if not real:
        return False
    base = url + "/git/repo.git"
    config = home / ".gitconfig"

    def option(name, value, *flags):
        subprocess.run([real, "config", "--file", str(config), *flags, name, value], check=True, timeout=10)
    # The credential stays in the environment. It ends with the run and only opens this repository.
    server = urlsplit(url)
    option(f"credential.{server.scheme}://{server.netloc}.helper", '!f() { test "$1" = get && echo username=run && echo "password=$RUN_TOKEN"; }; f')
    for address in connection["urls"]:
        option(f"url.{base}.insteadOf", address, "--add")
    # A push in one piece has a known size.
    for name, value in (("http.postBuffer", str(16 * 1024 * 1024)), ("user.name", "TracePilot"), ("user.email", "agent@tracepilot.invalid"),
                        ("push.default", "current"), ("advice.detachedHead", "false"), ("init.defaultBranch", connection["branch"]),
                        ("safe.directory", "*"), ("core.fileMode", "false"), ("gc.auto", "0")):
        option(name, value)
    (home / STATE).write_text(json.dumps({"git": real, "root": str(root), "branch": connection["branch"], "url": connection["urls"][0],
                                          "deleted": connection["deleted"], "deferred": [name for name in deferred if name.startswith("repo/")]}))
    if not os.path.lexists(Path(root, "repo")):
        Path(root, "repo").mkdir(parents=True)
    tools = home / "git-bin"
    tools.mkdir()
    command = tools / "git"
    command.write_text(f"""#!/bin/sh
test -e {shlex.quote(str(home / FILES))} || {shlex.quote(sys.executable)} -I {shlex.quote(str(Path(__file__).resolve()))} {shlex.quote(str(home))} >&2
exec {shlex.quote(real)} "$@"
""")
    command.chmod(0o755)
    env.update(GIT_CONFIG_GLOBAL=str(config), GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0", PATH=str(tools) + os.pathsep + env["PATH"])
    return True


def instruction(connection):
    text = (f"\nThis workspace is connected to the Git repository {connection['name']}, branch {connection['branch']}. "
            "Change to repo/ of the workspace and use ordinary git commands there. The first one, such as git status, checks out the files with their history. "
            "Changed and new files in repo/ are saved to the workspace after the run; commits, branches and deletions are not. Only this repository is reachable. ")
    if connection["push"]:
        return text + ("When the user wants changes in the repository, commit them on a new branch and run git push origin HEAD. This creates a change proposal, "
                       "up to 20 text files, that another person has to approve in TracePilot. Tell the user this and give the link from the output. "
                       "Never claim that the branch exists or that anything was merged.\n")
    return text + "It is read-only, so git push is refused.\n"


def digest(path):
    with open(path, "rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def prepare(home):
    """Check out the repository around files that are already in the workspace."""
    home = Path(home)
    with open(home / "git.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if (home / FILES).exists():
            return
        state = json.loads((home / STATE).read_text())
        repo, data, branch, written = Path(state["root"], "repo"), home / "repository", state["branch"], {}
        try:
            if repo.is_symlink() or repo.exists() and not repo.is_dir() or (repo / ".git").exists():
                raise OSError("repo/ is used by other files")
            existing = {path.relative_to(repo).as_posix() for path in repo.rglob("*") if not path.is_dir()} if repo.exists() else set()

            def git(*args, body=None):
                return subprocess.run([state["git"], "-C", str(repo), *args], input=body, check=True, stdout=subprocess.PIPE, timeout=600).stdout
            repo.mkdir(exist_ok=True)
            git("init", "-q", "--separate-git-dir", str(data))
            git("remote", "add", "origin", state["url"])
            git("fetch", "-q", "origin")
            git("symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/" + branch)
            git("update-ref", "refs/heads/" + branch, "refs/remotes/origin/" + branch)
            git("symbolic-ref", "HEAD", "refs/heads/" + branch)
            git("branch", "-q", "--set-upstream-to", "origin/" + branch)
            git("read-tree", "HEAD")
            tracked = git("ls-files", "-z").decode(errors="surrogateescape").split("\0")[:-1]
            # Large files that the run has not downloaded look unchanged and are not created here.
            absent = {name.removeprefix("repo/") for name in state["deferred"]} & set(tracked)
            if absent:
                git("update-index", "-z", "--skip-worktree", "--stdin", body="\0".join(absent).encode(errors="surrogateescape"))
            skipped = existing | absent | set(state["deleted"])
            wanted = [name for name in tracked if name not in skipped]
            git("checkout-index", "-q", "-z", "--stdin", body="\0".join(wanted).encode(errors="surrogateescape"))
            git("update-index", "-q", "--refresh") if not (existing or state["deleted"]) else subprocess.run(
                [state["git"], "-C", str(repo), "update-index", "-q", "--refresh"], stdout=subprocess.DEVNULL, timeout=600)
            for name in wanted:
                path = repo / name
                if path.is_file() and not path.is_symlink():
                    info = path.stat()
                    written[name] = [digest(path), info.st_size, info.st_mtime_ns]
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            print(f"The connected repository could not be checked out: {error}", file=sys.stderr)
        (home / FILES).write_text(json.dumps(written))


def untouched(home, root):
    """Files from the repository that still have their content, by workspace path."""
    try:
        written = json.loads((Path(home) / FILES).read_text())
    except (OSError, ValueError):
        return {}
    result = {}
    for name, (value, size, modified) in written.items():
        path = Path(root, "repo", name)
        if not path.is_file() or path.is_symlink():
            continue
        info = path.stat()
        # Git also trusts an unchanged time and size. This runs after every tool call.
        if (info.st_size, info.st_mtime_ns) == (size, modified) or info.st_size == size and digest(path) == value:
            result["repo/" + name] = bytes.fromhex(value)
    return result


def tidy(home, root, original, folders=()):
    """Leave only the work of the run in the workspace."""
    root = Path(root)
    for name in untouched(home, root).keys() - original.keys():
        (root / name).unlink()
    # Repository data does not belong among the files, wherever it was created.
    for path in list(root.rglob(".git")):
        name = path.relative_to(root).as_posix()
        if name in original or any(other.startswith(name + "/") for other in original):
            continue
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path, ignore_errors=True)
        else:
            path.unlink(missing_ok=True)
    keep = {root / folder for folder in folders} if (Path(home) / STATE).exists() else None
    for path in sorted((path for path in root.glob("repo/**/") if path.is_dir() and not path.is_symlink()), reverse=True):
        if keep is not None and path not in keep and not any(path.iterdir()):
            path.rmdir()


if __name__ == "__main__":
    prepare(sys.argv[1])
