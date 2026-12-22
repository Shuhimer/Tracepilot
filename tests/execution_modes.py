"""Real Pi against a local fixture, plus version-bound owner approvals."""
from io import BytesIO
import os
import subprocess
import sys
from tempfile import TemporaryDirectory
from uuid import uuid4

from flask import request

os.environ["A2A_AGENTS_JSON"]='{"collaborator":{"label":"Test","url":"http://127.0.0.1/example"}}'
from pi_recovery import FinishedJob, app, db, local_server, model_stream, provider, token, controller

observed=[]


@provider.post("/plan")
def mock_plan():
    observed.append(request.get_json())
    return model_stream("- [ ] Inspect the data\n- [ ] Summarize results")


def main():
    client=app.test_client()
    auth=("recovery","fixture")

    def post(url,**data):
        return client.post(url,data=data,auth=auth,headers={"Origin":"https://test"})

    with local_server(provider) as mock, local_server(app) as host:
        os.environ["MODEL_URL"]=mock+"/plan"
        storage=post("/storage",name="Test lab").location.split("/")[-1]
        for filename in ("keep","remove","outdated"):
            assert post(f"/storage/{storage}/files",file=(BytesIO(b"original"),filename)).status_code==302
        sid=uuid4()
        session=f"/sessions/{sid}"
        params=dict(storage=storage,key=str(sid),prompt="Analyze @agent:collaborator",execution_mode="plan",
                    agents="collaborator",allow_connections="1")
        assert post("/sessions",**params).status_code==302
        with db() as c:
            run=c.execute("SELECT * FROM claim_analysis()").fetchone()
            assert run["execution_mode"]=="plan" and not run["external_approved"]
            assert not run["tool_settings"]["agents"]
        rid=run["id"]
        headers={"Authorization":"Bearer "+token(rid)}
        internal=f"/internal/{rid}"
        for method,sub in [("PUT","file?path=keep"),("GET","file?path=keep"),("DELETE","file?path=keep"),
                           ("POST","a2a"),("POST","mcp/test"),("PUT","preview?path=note.md")]:
            assert client.open(f"{internal}/{sub}",method=method,headers=headers,json={}).status_code==403
        with TemporaryDirectory() as folder:
            proc=subprocess.run([sys.executable,"-m","service.worker"],timeout=90,capture_output=True,text=True,
                env={**os.environ,"WORKSPACE_ROOT":folder,"RUN_URL":host+internal,"RUN_TOKEN":token(rid)})
            assert proc.returncode==0,proc.stderr
        assert len(observed)==1 and not observed[0].get("tools")
        assert "preparing a plan" in str(observed[0]["messages"])
        controller.reconcile(None,FinishedJob("Complete"),rid)
        approve=f"{session}/approve/{rid}"
        page=client.get(session,auth=auth).data
        assert b"Approve and run" in page and b"Tasks reported by the agent" in page
        assert post(approve).status_code==303
        assert post(approve,allow_connections="1").status_code==303
        with db() as c:
            assert c.execute("SELECT count(*) AS n FROM analysis_run").fetchone()["n"]==2
            execution=c.execute("SELECT * FROM claim_analysis()").fetchone()
            assert execution["execution_mode"]=="review" and execution["approved_plan"]==rid
            assert not execution["external_approved"] and not execution["tool_settings"]["agents"]
        review=execution["id"]
        prefix=f"/internal/{review}"
        headers={"Authorization":"Bearer "+token(review)}
        assert client.get(prefix+"/input",headers=headers).status_code==200
        assert client.post(prefix+"/a2a",headers=headers,json={}).status_code==403
        for path in ("keep","remove","outdated"):
            assert client.delete(prefix+"/file?path="+path,headers=headers).status_code==204
        assert client.post(prefix+"/result",headers=headers,json={"answer":"review","transcript":"fixture"}).status_code==204
        controller.reconcile(None,FinishedJob("Complete"),review)
        page=client.get(session,auth=auth).data
        assert b"Proposed file changes" in page and b"Apply selected" in page
        decide=f"/runs/{review}/changes"
        with db() as c:
            assert c.execute("SELECT count(*) AS n FROM workspace_file").fetchone()["n"]==3
            c.execute("UPDATE workspace_file SET blob=gen_random_uuid() WHERE path='outdated'")
        assert b"cannot be applied" in client.get(session,auth=auth).data
        assert post(decide,path=["remove","outdated"],decision="apply").status_code==303
        assert post(decide,path="keep",decision="discard").status_code==303
        assert post(decide,path="keep",decision="apply").status_code==409
        assert post(decide,decision="apply").status_code==400
        with db() as c:
            assert {x["path"] for x in c.execute("SELECT path FROM workspace_file")}=={"keep","outdated"}
            assert c.execute("SELECT count(*) AS n FROM workspace_audit WHERE action LIKE 'changes_%'").fetchone()["n"]==2
        assert post(f"/runs/{review}/files/restore",path="remove").status_code==303
        assert post(session,key=str(uuid4()),prompt="next",execution_mode="review",allow_connections="1").status_code==302
        with db() as c:
            assert {x["path"] for x in c.execute("SELECT path FROM workspace_file")}=={"keep","outdated","remove"}
            later=c.execute("SELECT * FROM claim_analysis()").fetchone()
            assert later["external_approved"] and later["tool_settings"]["agents"]==["collaborator"]
        with db() as c:
            # A proposal from an earlier turn must not authorize the new context.
            old=c.execute("""INSERT INTO analysis_run(session_id,storage_id,request_key,prompt,status,answer)
                 VALUES (%s,%s,%s,'older plan','succeeded','do this') RETURNING id""",
                 (sid,storage,uuid4())).fetchone()["id"]
            c.execute("UPDATE analysis_run SET execution_mode='plan',created_at=now()-interval '1 hour' WHERE id=%s",(old,))
        assert post(f"{session}/approve/{old}").status_code==409
        assert post(session,key=str(uuid4()),prompt="invalid",execution_mode="unrecognized").status_code==400
    print("Tool-free planning, approval idempotence, external grant and conditional file decisions passed.")


if __name__=="__main__":
    main()
