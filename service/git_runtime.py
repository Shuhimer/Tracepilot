"""Mount the connected repository into repo/ of a run, with working git commands.

Repository data stays outside the workspace, and files that nobody changed are removed again at the end,
so only the work of the run is saved."""
import hashlib
import json
import logging
import os
from pathlib import Path
import shutil
import subprocess
from urllib.parse import urlsplit

FILES = "git-files.json"
CHECKOUT_BYTES = 1024**3


def configure(home, env, connection, url):
    """Point Git at the web service for every address of the repository."""
    base = url + "/git/repo.git"
    config = Path(home) / ".gitconfig"

    def option(name, value, *flags):
        subprocess.run(["git", "config", "--file", str(config), *flags, name, value], env=env, check=True, timeout=10)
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
    env.update(GIT_CONFIG_GLOBAL=str(config), GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0")


def instruction(connection, mounted):
    text = f"\nThis workspace is connected to the Git repository {connection['name']}, branch {connection['branch']}. "
    if not mounted:
        return text + ("It could not be mounted into this run, so repo/ holds only the files that were changed in the workspace. "
                       "Tell the user when a task needs the other files.\n")
    text += ("Its files are mounted in repo/ of the workspace, with their history, and ordinary git commands work there. "
             "Changed and new files in repo/ are saved to the workspace after the run and hide the version of the repository; "
             "commits, branches and deletions of unchanged files are not saved. Only this repository is reachable. ")
    if connection["push"]:
        return text + ("The user can propose saved changes on the change proposals page. Only when the user asks to send changes to the repository, commit them "
                       "on a new branch and run git push origin HEAD. This creates a change proposal, up to 20 text files, that another person has to approve "
                       "in TracePilot. Tell the user this and give the link from the output. Never claim that the branch exists or that anything was merged.\n")
    return text + "The connection is read-only, so git push is refused.\n"


def digest(path):
    with open(path, "rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def room(connection, home, repo):
    """Refuse a repository that would use up the storage of the run."""
    temporary = int(os.environ.get("TRACEPILOT_TEMPORARY_MIB") or 512) * 1024**2
    if connection.get("bytes", 0) > min(temporary * .4, shutil.disk_usage(home).free / 2):
        raise OSError("not enough temporary storage for its history")
    return min(CHECKOUT_BYTES, shutil.disk_usage(repo).free / 2)


def mount(home, root, env, connection, url, deferred=()):
    """Check out the repository around files that are already in the workspace. Returns whether it is there."""
    home, repo, branch = Path(home), Path(root, "repo"), connection["branch"]
    data, wanted, written = home / "repository", [], {}
    created = not repo.exists()
    initializing = False
    try:
        configure(home, env, connection, url)
        if repo.is_symlink() or repo.exists() and not repo.is_dir() or os.path.lexists(repo / ".git"):
            raise OSError("repo/ is used by other files")
        existing = {path.relative_to(repo).as_posix() for path in repo.rglob("*") if not path.is_dir()} if repo.exists() else set()

        def git(*args, body=None, check=True):
            return subprocess.run(["git", "-C", str(repo), *args], input=body, check=check, env=env, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, timeout=300).stdout
        repo.mkdir(parents=True, exist_ok=True)
        limit = room(connection, home, repo)
        initializing = True
        git("init", "-q", "--separate-git-dir", str(data))
        git("remote", "add", "origin", connection["urls"][0])
        git("fetch", "-q", "origin")
        git("symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/" + branch)
        git("update-ref", "refs/heads/" + branch, "refs/remotes/origin/" + branch)
        git("symbolic-ref", "HEAD", "refs/heads/" + branch)
        git("branch", "-q", "--set-upstream-to", "origin/" + branch)
        sizes = [line.split(None, 4)[3] for line in git("ls-tree", "-r", "-l", "-z", "HEAD").split(b"\0")[:-1]]
        if sum(int(size) for size in sizes if size != b"-") > limit:
            raise OSError("not enough storage for its files")
        git("read-tree", "HEAD")
        tracked = git("ls-files", "-z").decode(errors="surrogateescape").split("\0")[:-1]
        # Large files that the run has not downloaded look unchanged and are not created here.
        absent = {name.removeprefix("repo/") for name in deferred if name.startswith("repo/")} & set(tracked)
        if absent:
            git("update-index", "-z", "--skip-worktree", "--stdin", body="\0".join(absent).encode(errors="surrogateescape"))
        skipped = existing | absent | set(connection["deleted"])
        wanted = [name for name in tracked if name not in skipped]
        # A file that cannot be created, such as one below a file of the workspace, does not prevent the others.
        git("checkout-index", "-q", "-z", "--stdin", body="\0".join(wanted).encode(errors="surrogateescape"), check=False)
        git("update-index", "-q", "--refresh", check=False)
        for name in wanted:
            path = repo / name
            if path.is_file() and not path.is_symlink():
                info = path.stat()
                written[name] = [digest(path), info.st_size, info.st_mtime_ns]
        (home / FILES).write_text(json.dumps(written))
        return True
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        logging.warning("The connected repository could not be mounted: %s %s", error, (getattr(error, "stderr", None) or b"").decode(errors="replace")[-500:])
        # Leave only what was there before.
        for name in wanted:
            if (repo / name).is_file() or (repo / name).is_symlink():
                (repo / name).unlink()
        if initializing:
            shutil.rmtree(data, ignore_errors=True)
        if created and repo.is_dir() and not repo.is_symlink():
            shutil.rmtree(repo, ignore_errors=True)
        elif initializing and (repo / ".git").is_file():
            (repo / ".git").unlink()
        return False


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
    keep = {root / folder for folder in folders} if (Path(home) / FILES).exists() else None
    for path in sorted((path for path in root.glob("repo/**/") if path.is_dir() and not path.is_symlink()), reverse=True):
        if keep is not None and path not in keep and not any(path.iterdir()):
            path.rmdir()
