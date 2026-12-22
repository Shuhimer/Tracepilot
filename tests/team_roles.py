"""Project roles use shared models, record usage, obey access and run in parallel."""
import json
import os
from threading import Barrier
from unittest.mock import patch, MagicMock
from uuid import uuid4

from smoke import app, db, token
from service import catalog


def main():
    os.environ.update(MODEL_URL="http://127.0.0.1:1111",RUN_URL="http://fixture",RUN_TOKEN="test")
    from service.worker import delegated_prompt
    client=app.test_client()
    def post(path,data,user="alice"):
        return client.post(path,auth=(user,"pw"),headers={"Origin":"https://test"},data=data)
    root=post("/storage",{"name":"Review"}).location
    sid=root.split("/")[-1]
    assert post(root+"/sharing",{"member":"bob","role":"editor"}).status_code==302
    team=root+"/team"
    assert client.get(team,auth=("bob","pw")).status_code==200
    role={"action":"add","name":"planner","instructions":"Plan tasks","model":""}
    assert post(team,role,"bob").status_code==403
    assert post(team,dict(role,model="unknown")).status_code==400
    assert post(team,role).status_code==303
    assert post(team,dict(role,name="reviewer")).status_code==303
    with db() as c:
        labels,_=catalog.available(c,"bob",sid)
        agents={k:v for k,v in labels["agent_names"].items() if k.startswith("project-")}
        assert set(agents.values())=={"planner","reviewer"}
        release=c.execute("""INSERT INTO skill_release(author,name,description,body,state,version)
            VALUES ('alice','weekly','Reports','Write a report','approved',1) RETURNING id""").fetchone()["id"]
    assert post(team,{"action":"pin","id":str(release)}).status_code==303
    assert post(team,{"action":"install","id":str(release)},"bob").status_code==303
    path=post("/sessions",{"storage":sid},"bob").location
    assert post(path,{"key":str(uuid4()),"prompt":"@agent:planner test"},"bob").status_code==302
    with db() as c:
        run=c.execute("SELECT * FROM claim_analysis()").fetchone()
        assert sorted(run["tool_settings"]["project_roles"])==sorted(agents)
        assert c.execute("SELECT enabled FROM personal_skill WHERE owner_id='bob'").fetchone()["enabled"] is False
    rid=run["id"]
    endpoint=f"/internal/{rid}/a2a"
    headers={"Authorization":"Bearer "+token(rid)}
    payload={"agent":next(iter(agents)),"message":"help"}
    result=MagicMock()
    result.status_code=200
    result.iter_content.return_value=[b'{"choices":[{"message":{"content":"ok"}}],"usage":{"prompt_tokens":16,"completion_tokens":2}}']
    result.__enter__.return_value=result
    with patch("service.connections.post",return_value=result) as send:
        response=client.post(endpoint,json=payload,headers=headers)
        assert response.status_code==200 and response.json["text"]=="ok"
        assert send.call_args.kwargs["json"]["messages"][0]["content"].startswith("Plan tasks\n")
    with db() as c:
        assert c.execute("SELECT output_tokens FROM model_call_usage WHERE run_id=%s",(rid,)).fetchone()["output_tokens"]==2
    assert post(team,{"action":"remove","id":payload["agent"]}).status_code==303
    assert client.post(endpoint,json=payload,headers=headers).status_code==403
    barrier=Barrier(2,timeout=5)
    def dispatch(path,data):
        if path=="/a2a":
            barrier.wait()
            return json.dumps({"state":"completed","text":data["agent"]}).encode()
    with patch("service.worker.call",side_effect=dispatch):
        out=delegated_prompt("@agent:planner @agent:reviewer review",agents)
        assert all(key in out for key in agents)
    from service.turn_usage import _activity
    summary={"events":[{"kind":kind,"body":body} for kind,body in [
        ("tool","A2A · planner"),("tool","A2A · reviewer"),
        ("tool_error","reviewer · HTTP 502"),("output","planner · completed")]],"status":"succeeded"}
    _activity(summary)
    assert summary["agent_states"]==["completed","failed"]
    print("Project delegation, parallel fan-out, authorization, usage and reviewed skills passed.")


if __name__=="__main__":
    main()
