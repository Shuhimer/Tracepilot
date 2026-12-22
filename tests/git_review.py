"""Exercise a two-person review on an isolated mirror and local destination."""
from io import BytesIO
import json
import os
import re
from pathlib import Path
from subprocess import check_output, run
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

from smoke import app, db
from service import git_connections, git_sender
from service.git_sender import push


def main():
    client=app.test_client()
    def post(path,data,user="alice"):
        return client.post(path,headers={"Origin":"https://test"},data=data,auth=(user,"pw"))
    root=post("/storage",{"name":"Repo"}).location
    sid=root.split("/")[-1]
    assert post(root+"/sharing",{"member":"bob","role":"admin"}).status_code==302
    with TemporaryDirectory() as folder:
        def git(*args):
            return check_output(["git","-C",folder,"-c","user.name=Test","-c","user.email=test@example.org",*args]).decode().strip()
        git("init","-q")
        path="분석 자료.md"
        (Path(folder)/path).write_text("original\n")
        (Path(folder)/"old.txt").write_text("old\n")
        git("add",".")
        git("commit","-qm","base")
        base=git("rev-parse","HEAD")
        dest=folder+"/remote.git"
        git("clone","--bare","-q",folder,dest)
        os.environ.update(TRACEPILOT_GIT_MIRRORS=json.dumps({sid:folder+"/.git"}),
                          TRACEPILOT_GIT_DESTINATION=dest)
        url=root+"/changes"
        assert client.get(url,auth=("alice","pw")).status_code==404
        os.environ["TRACEPILOT_GIT_REVIEW"]="true"
        assert post(root+"/files",{"file":(BytesIO(b"updated\n"),"repo/"+path)}).status_code==302
        with db() as c:
            blob=c.execute("SELECT blob FROM workspace_file WHERE storage_id=%s",(sid,)).fetchone()["blob"]
        def files():
            """Choices offered on the page, by path."""
            page=client.get(url,auth=("alice","pw")).text
            return {value.split(":",1)[1]:value for value in re.findall(r'name="change" value="([^"]+)"',page)}
        form={"action":"propose","title":"Update notes","revision":base,"change":[f"{blob}:repo/{path}"]}
        assert post(url,dict(form,revision="0"*40)).status_code==409
        assert post(url,dict(form,change=["x:repo/"+path])).status_code==409
        assert post(url,form).status_code==303
        assert post(url,form).status_code==409
        def proposal():
            with db() as c:
                return c.execute("SELECT * FROM git_proposal ORDER BY created_at DESC LIMIT 1").fetchone()
        pid=str(proposal()["id"])
        def publish():
            return run([sys.executable,"scripts/publish-change.py",sid,pid],capture_output=True,text=True)
        assert publish().returncode!=0
        decision={"action":"approve","id":pid}
        assert post(url,decision).status_code==403
        assert "updated" in client.get(url+"?review="+pid,auth=("bob","pw")).text
        assert post(url,decision,"bob").status_code==303
        result=publish()
        assert result.returncode==0,result.stderr
        assert git("--git-dir",dest,"show","tracepilot/"+pid+":"+path)=="updated"
        assert git("--git-dir",dest,"rev-parse","HEAD")==base
        assert publish().returncode!=0

        # One commit updates, adds and deletes files. Only imported files can be deleted.
        assert post(root+"/git",{"revision":base,"path":"repo/old.txt"}).status_code==303
        assert post(root+"/files",{"file":(BytesIO(b"print(1)\n"),"repo/new/tool.py")}).status_code==302
        assert post(root+"/files",{"file":(BytesIO(b"on: push\n"),"repo/.github/run.yml")}).status_code==302
        with db() as c:
            c.execute("DELETE FROM workspace_file WHERE path='repo/old.txt'")
        offered=files()
        assert set(offered)=={"repo/"+path,"repo/new/tool.py","repo/old.txt"},offered
        assert offered["repo/old.txt"].startswith("deleted:")
        assert post(url,dict(form,title="Three files",change=list(offered.values()))).status_code==303
        pid=str(proposal()["id"])
        assert post(url,{"action":"approve","id":pid},"bob").status_code==303
        os.environ["TRACEPILOT_GIT_DESTINATIONS"]=json.dumps({sid:folder+"/missing.git"})
        assert git_sender.send_one() is False
        row=proposal()
        assert row["state"]=="approved" and row["problem"]=="remote" and row["sending_until"] is None
        assert git_sender.send_one() is None  # waits before the next attempt
        # A later change of an unrelated file in the mirror does not stop the proposal.
        (Path(folder)/"other.txt").write_text("other")
        git("add","other.txt")
        git("commit","-qm","unrelated")
        os.environ["TRACEPILOT_GIT_DESTINATIONS"]=json.dumps({sid:dest})
        def ready():
            with db() as c:
                c.execute("UPDATE git_proposal SET available_at=now()")
        ready()
        # The process stops after the push, before it can record the result.
        with patch.object(git_sender,"push",side_effect=lambda *a: (push(*a),(_ for _ in ()).throw(KeyboardInterrupt))[0]):
            try:
                git_sender.send_one()
            except KeyboardInterrupt:
                pass
        branch="tracepilot/"+pid
        commit=git("--git-dir",dest,"rev-parse",branch)
        assert proposal()["state"]=="approved"
        assert post(url,{"action":"reject","id":pid},"bob").status_code==409
        with db() as c:
            c.execute("UPDATE git_proposal SET sending_until=now(),available_at=now()")
        assert git_sender.send_one() is True
        row=proposal()
        assert row["state"]=="sent" and row["commit_id"]==commit
        assert set(git("--git-dir",dest,"-c","core.quotePath=false","diff","--name-status",base,branch).splitlines())=={"M\t"+path,"A\tnew/tool.py","D\told.txt"}
        assert git("--git-dir",dest,"log","-1","--format=%s",branch)=="Three files"
        assert git("--git-dir",dest,"rev-parse",branch+"^")==base

        # A foreign branch or a reviewer without access ends the attempts. The reviewer can try again.
        base2=git("rev-parse","HEAD")
        assert post(url,dict(form,revision=base2,change=[files()["repo/new/tool.py"]])).status_code==303
        pid=str(proposal()["id"])
        assert post(url,{"action":"approve","id":pid},"bob").status_code==303
        git("--git-dir",dest,"branch","tracepilot/"+pid,base)
        assert git_sender.send_one() is False and proposal()["problem"]=="branch" and proposal()["state"]=="failed"
        git("--git-dir",dest,"branch","-D","tracepilot/"+pid)
        assert post(url,{"action":"retry","id":pid},"bob").status_code==303
        with db() as c:
            c.execute("UPDATE workspace_share SET role='editor' WHERE member_id='bob'")
        assert git_sender.send_one() is False and proposal()["problem"]=="access"
        assert git("--git-dir",dest,"branch","--list","tracepilot/"+pid)==""
        # Ending a connection also invalidates failed proposals, even with identical files.
        with db() as c:
            c.execute("UPDATE workspace_share SET role='admin' WHERE member_id='bob'")
            git_connections.end_proposals(c,sid)
        assert proposal()["problem"]=="changed"
        assert 'value="retry"' not in client.get(url+"?review="+pid,auth=("bob","pw")).text
        assert post(url,{"action":"retry","id":pid},"bob").status_code==409
        # A proposed file that changed in the mirror cannot be approved.
        assert post(url,{"action":"reject","id":pid},"bob").status_code==303
        assert post(url,dict(form,revision=base2,change=[files()["repo/"+path]])).status_code==303
        (Path(folder)/path).write_text("moved on\n")
        git("commit","-qam","conflict")
        assert post(url,{"action":"approve","id":str(proposal()["id"])},"bob").status_code==409
        print("Two-person approval, multi-file commits, safe repetition and branch isolation passed.")


if __name__=="__main__":
    main()
