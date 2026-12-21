"""Frozen range requests, duplicate copies and cache telemetry in a disposable DB."""
from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from time import monotonic
from unittest.mock import patch
from uuid import uuid4

from branches import session, run
from smoke import app, db, serve, token
from service import blobs, input_store, operations, run_files


def main():
    os.environ.update(MODEL_URL="http://unused.invalid", TRACEPILOT_DEFER_INPUT_MIB="1")
    shared, other = uuid4(), uuid4()
    body = b"a" * (1024**2 + 1)
    deferred = b"1234567890" + b"b" * 1024**2
    with db() as c:
        storage = c.execute("INSERT INTO personal_storage(owner_id) VALUES ('alice') RETURNING id").fetchone()["id"]
        for path, blob, size in [("q/a.csv",shared,len(body)), ("q/b.csv",shared,len(body)),
                                 ("data/다른 자료",other,len(deferred))]:
            c.execute("INSERT INTO workspace_file VALUES (%s,%s,%s,NULL,%s)",(storage,path,blob,size))
    rid = run(storage, session(storage), 'Review @"q"')
    with db() as c:
        for i, (tokens, cached) in enumerate(((100,75),(50,0),(500,None))):
            c.execute("""INSERT INTO model_call_usage(run_id,call_number,model_connection,model_id,
                           prompt_tokens,cached_tokens,first_output_ms) VALUES (%s,%s,'c','model',%s,%s,80)""",
                      (rid,i+1,tokens,cached))
    client=app.test_client()
    prefix=f"/internal/{rid}"
    url=serve(app)+prefix
    auth={"Authorization":"Bearer " + token(rid)}
    task=client.get(prefix+"/input",headers=auth).json
    plan=task["input_plan"]
    assert plan["copies"] == {"q/b.csv":"q/a.csv"}
    assert plan["deferred"] == {"data/다른 자료":len(deferred)}
    lone=[{"path":"한글 파일.txt","blob":other,"size_bytes":len(deferred)}]
    assert run_files.input_plan(lone, "@bad")[0]["deferred"]=={}
    assert run_files.input_plan(lone, '@"한글 파일.txt"')[0]["deferred"]=={}
    assert run_files.input_plan(lone, "everything")[0]["deferred"]=={}
    with tempfile.TemporaryDirectory() as directory:
        root=Path(directory)
        manifest=root/"list.json"
        manifest.write_text(json.dumps(plan["deferred"]))
        env=dict(os.environ, RUN_URL=url, RUN_TOKEN=token(rid), TRACEPILOT_INPUT_LIST=str(manifest))
        def read(*args):
            return subprocess.check_output([sys.executable,input_store.__file__,*args],env=env)
        with patch.dict(os.environ,S3_BUCKET="bucket"), patch.object(blobs,"s3") as get_client:
            def get_object(Bucket, Key, Range=None):
                assert Bucket=="bucket"
                if Range:
                    assert Range=="bytes=2-5" and Key==f"spaces/{storage}/{other}"
                    return dict(ContentLength=4,Body=BytesIO(b"3456"),ContentRange=f"bytes 2-5/{len(deferred)}")
                assert Key==f"spaces/{storage}/{shared}"
                return dict(ContentLength=len(body),Body=BytesIO(body))
            get_client.return_value.get_object.side_effect=get_object
            start=monotonic()
            versions=input_store.materialize(task,root,url,auth)
            elapsed=monotonic()-start
            assert get_client.return_value.get_object.call_count==1
            assert versions["q/a.csv"]==versions["q/b.csv"]
            assert not (root/"data/다른 자료").exists()
            (root/"q/a.csv").write_bytes(b"changed")
            assert (root/"q/b.csv").read_bytes()==body
            assert json.loads(read("list"))==plan["deferred"]
            assert read("cat","--offset","2","--length","4","data/다른 자료")==b"3456"
            print(f"Fixture {len(body)*2+len(deferred)} bytes, one initial object GET for {len(body)} bytes, "
                  f"one 4-byte range, local materialization {elapsed:.3f} s.")
        blobs.put(storage,other,BytesIO(deferred))
        assert read("cat","--offset","2","--length","4","data/다른 자료")==b"3456"
        assert read("cat","data/다른 자료")==deferred
        def get(header):
            return client.get(prefix+"/file",query_string={"path":"data/다른 자료"},headers=header)
        assert get({"Range":"bytes=0-1"}).status_code==403
        for invalid in ("bytes=-1","bytes=1-0","bytes=1-1000000000","bytes=0-1,2-3"):
            assert get(dict(auth,Range=invalid)).status_code==416
        assert client.get(prefix+"/input",headers=auth).json["input_plan"]==plan
        with db() as c:
            perf=operations.efficiency(c)
            assert perf["plans"]==1 and perf["fetched"]==len(body) and perf["local"]==len(body)
            assert perf["deferred"]==len(deferred)
            assert perf["ratio"]==0.5 and perf["calls"]==3 and perf["measured"]==2
            assert "tracepilot_prompt_cache_ratio_24h 0.5" in operations.prometheus(c)
            c.execute("UPDATE analysis_run SET cancel_requested=true WHERE id=%s",(rid,))
        assert get(dict(auth,Range="bytes=0-1")).status_code==404
        page=client.get("/admin/operations",auth=("operator","pw"))
        assert page.status_code==200 and "50.0%" in page.text and "다른 자료" not in page.text
    print("Runtime inputs, bounded reads, local reuse and cache observations passed.")


if __name__=="__main__":
    main()
