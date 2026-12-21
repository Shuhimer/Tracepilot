"""Exercise a two-person review on an isolated mirror and local destination."""
from io import BytesIO
import json
import os
from pathlib import Path
from subprocess import check_output, run
import sys
from tempfile import TemporaryDirectory

from smoke import app, db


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
        form={"action":"propose","path":"repo/"+path,"revision":base,"blob":str(blob)}
        assert post(url,form).status_code==303
        with db() as c:
            pid=str(c.execute("SELECT id FROM git_proposal").fetchone()["id"])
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
        print("Two-person approval and isolated branch publication passed.")


if __name__=="__main__":
    main()
