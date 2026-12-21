"""Publish one approved proposal to a new branch via a separate operator identity."""
import argparse
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from uuid import UUID

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from service.account_status import configured, status, ACTIVE
from service.git_review import change, enabled, mirror
from service.db import db


def publish(sid,proposal,remote):
    repo=mirror(sid)
    if not enabled() or not repo or not (remote.startswith(("https://","ssh://")) or Path(remote).is_absolute()):
        raise ValueError
    with db() as c:
        row=c.execute("""SELECT p.*,s.name FROM git_proposal p
            JOIN personal_storage s ON p.storage_id=s.id
            JOIN workspace_file f ON f.storage_id=p.storage_id AND f.path=p.path AND f.blob=p.blob
            JOIN workspace_access a ON a.storage_id=p.storage_id AND a.member_id=p.author
            JOIN workspace_access r ON r.storage_id=p.storage_id AND r.member_id=p.reviewer
            WHERE p.id=%s AND p.storage_id=%s AND p.state='approved' AND p.author<>p.reviewer
            AND a.role IN ('owner','admin','editor') AND r.role IN ('owner','admin')
            FOR UPDATE OF s,p""",(proposal,sid)).fetchone()
        if not row or (configured() and any(status(row[k])!=ACTIVE for k in ("author","reviewer"))):
            raise ValueError
        path=row["path"].removeprefix("repo/")
        revision=row["revision"]
        data,_=change(repo,sid,row["path"],revision,row["blob"])
        with TemporaryDirectory() as temp:
            env=dict(os.environ,GIT_TERMINAL_PROMPT="0",GIT_INDEX_FILE=temp+"/index",
                     GIT_AUTHOR_NAME="TracePilot",GIT_COMMITTER_NAME="TracePilot",
                     GIT_AUTHOR_EMAIL="review@tracepilot.invalid",GIT_COMMITTER_EMAIL="review@tracepilot.invalid",
                     GIT_ALLOW_PROTOCOL="file:ssh:https")
            def run(*args,body=None):
                return subprocess.run(["git","-c","core.hooksPath=/dev/null",*args],cwd=temp,
                    input=body,env=env,timeout=45,check=True,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL).stdout.decode().strip()
            run("init","--bare","--object-format="+("sha256" if len(revision)==64 else "sha1"))
            env["GIT_ALTERNATE_OBJECT_DIRECTORIES"]=str(Path(repo).resolve()/"objects")
            run("read-tree",revision)
            mode=run("ls-tree",revision,"--",":(literal)"+path).split()[0]
            if mode not in ("100644","100755"):
                raise ValueError
            obj=run("hash-object","-w","--stdin",body=data)
            run("update-index","--cacheinfo",mode,obj,path)
            commit=run("commit-tree",run("write-tree"),"-p",revision,"-m",f"Reviewed workspace change {proposal}")
            ref="refs/heads/tracepilot/"+str(proposal)
            run("push","--force-with-lease="+ref+":",remote,commit+":"+ref)
        c.execute("UPDATE git_proposal SET state='sent',commit_id=%s WHERE id=%s",(commit,proposal))
        c.execute("""INSERT INTO workspace_audit(storage_id,workspace_name,actor,action,target,detail)
            VALUES (%s,%s,%s,'git_sent',%s,jsonb_build_object('commit',%s::text))""",
            (sid,row["name"],row["reviewer"],str(proposal),commit))
    print(ref,commit)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workspace",type=UUID)
    parser.add_argument("proposal",type=UUID)
    args=parser.parse_args()
    try:
        publish(args.workspace,args.proposal,os.environ["TRACEPILOT_GIT_DESTINATION"])
    except (ValueError,KeyError,OSError,subprocess.SubprocessError):
        parser.error("Publication stopped. Check approval, access, versions and operator Git configuration.")
