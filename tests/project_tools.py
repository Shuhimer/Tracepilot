"""Exercise two-person skill review, workspace defaults and a local Git mirror."""
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from uuid import uuid4

from smoke import app, db, token


def main():
    os.environ["MODEL_URL"]="http://127.0.0.1:9000/v1"
    client = app.test_client()

    def call(path, data=None, actor="alice"):
        return client.open(path, method="GET" if data is None else "POST",
                           auth=(actor,"pw"), headers={"Origin":"https://test"}, data=data)

    with db() as c:
        sid=c.execute("INSERT INTO personal_storage(owner_id) VALUES ('alice') RETURNING id").fetchone()["id"]
        c.execute("""INSERT INTO runtime_profile(id,name,cpu_millis,memory_mib,temporary_mib,timeout_seconds)
                     VALUES ('tiny','Tiny',250,512,1024,300)""")
    project=f"/storage/{sid}/preferences"
    assert call(project).status_code==200
    assert call(project,{"profile":"tiny","instructions":"Project guide"},"bob").status_code==404
    assert call(project,{"profile":"tiny","instructions":"Project guide"}).status_code==303
    library="/settings/library"
    assert call(library).status_code==200
    assert call(library,{"action":"instructions","instructions":"My guide"}).status_code==303
    with db() as c:
        chat=c.execute("INSERT INTO analysis_session(owner_id,storage_id) VALUES ('alice',%s) RETURNING id",(sid,)).fetchone()["id"]
        c.execute("SELECT submit_analysis('alice',%s,%s,'test')",(chat,uuid4()))
        run=c.execute("SELECT * FROM claim_analysis()").fetchone()
        assert run["runtime_profile_snapshot"]["id"]=="tiny"
    rid=run["id"]
    task=client.get(f"/internal/{rid}/input",headers={"Authorization":"Bearer "+token(rid)}).get_json()
    assert task["instructions"]=={"personal":"My guide","project":"Project guide"}
    with db() as c:
        c.execute("UPDATE analysis_run SET status='succeeded' WHERE id=%s",(rid,))
    assert call("/settings/skills",{"action":"save","name":"analysis","description":"guide","body":"draft one"}).status_code==302
    assert call(library,{"action":"propose","name":"analysis"}).status_code==303
    assert b"draft one" not in call(library,actor="bob").data
    assert call("/admin/skills").status_code==403
    assert b"draft one" in call("/admin/skills",actor="operator").data
    with db() as c:
        release=str(c.execute("SELECT id FROM skill_release").fetchone()["id"])
        c.execute("UPDATE personal_skill SET body='post-review change'")
    form={"release":release,"action":"install"}
    assert call(library,form,"bob").status_code==409
    assert call("/admin/skills",dict(form,action="approve"),"operator").status_code==303
    assert call(library,form,"bob").status_code==303
    with db() as c:
        assert c.execute("SELECT body,enabled FROM personal_skill WHERE owner_id='bob'").fetchone()=={"body":"draft one","enabled":False}
    path=f"/storage/{sid}/git"
    assert call(path).status_code==404
    with TemporaryDirectory() as folder:
        def git(*args):
            return subprocess.check_output(["git","-C",folder,"-c","user.name=Fixture",
                    "-c","user.email=test@example.org",*args]).decode().strip()
        git("init","-q")
        name="샘플 파일.md"
        target=Path(folder)/name
        target.write_text("first line\n")
        (Path(folder)/"link").symlink_to(name)
        git("add",".")
        git("commit","-qm","initial")
        os.environ["TRACEPILOT_GIT_MIRRORS"]=json.dumps({str(sid):folder+"/.git"})
        assert call(path,actor="bob").status_code==404
        page=call(path)
        assert name in page.text and 'repo/link' not in page.text
        form={"revision":git("rev-parse","HEAD"),"path":"repo/"+name}
        assert call(path,dict(form,path="../x")).status_code==400
        assert call(path,form).status_code==303
        assert call(path,form).status_code==409
        target.write_text("second line\n")
        git("commit","-qam","update")
        assert call(path,form).status_code==409
        diff=call(path+"?path=repo/"+name)
        assert "-second line" in diff.text and "+first line" in diff.text
    print("Skill review, instructions, profile and local Git integration passed.")


if __name__=="__main__":
    main()
