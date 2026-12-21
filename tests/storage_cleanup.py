"""Run on a dedicated migrated DB with Chromium. All test objects are disposable."""
import base64
from datetime import datetime, timezone
from io import BytesIO
import os
import json
import re
from pathlib import Path
import tempfile
from unittest.mock import patch
from uuid import uuid4

from botocore.stub import Stubber
from playwright.sync_api import sync_playwright
from psycopg.types.json import Jsonb
from smoke import app, db, serve
from service import blobs


def check_s3():
    sid, blob = uuid4(), uuid4()
    prefix = f"spaces/{sid}/"
    params = {"Bucket":"fixture","Prefix":prefix}
    with patch.dict(os.environ, S3_BUCKET="fixture", AWS_ACCESS_KEY_ID="fixture", AWS_SECRET_ACCESS_KEY="fixture", AWS_DEFAULT_REGION="us-east-1"), Stubber(blobs.s3()) as stub:
        stub.add_response("list_objects_v2",{"IsTruncated":True,"NextContinuationToken":"next",
                          "Contents":[]},params)
        now = datetime.now(timezone.utc)
        stub.add_response("list_objects_v2",{"IsTruncated":False,"Contents":[{"Key":prefix+str(blob),
                          "Size":7,"LastModified":now}]},{**params,"ContinuationToken":"next"})
        stub.add_response("delete_object",{},{"Bucket":"fixture","Key":prefix+str(blob)})
        assert list(blobs.inventory(sid))==[(blob,7,now)]
        blobs.remove(sid,blob)
        stub.assert_no_pending_responses()


def main():
    check_s3()
    host=serve(app)
    os.environ["PUBLIC_ORIGIN"]=host
    client=app.test_client()
    def headers(user):
        return {"Origin":host,"Authorization":"Basic "+base64.b64encode((user+":pw").encode()).decode()}
    alice=headers("alice")
    with tempfile.TemporaryDirectory() as root, sync_playwright() as pw:
        os.environ["BLOB_ROOT"]=root
        loc=client.post("/storage",headers=alice,data={"name":"정리 테스트"}).location
        sid=loc.split("/")[-1]
        cleanup=loc+"/cleanup"
        for body in [b"old",b"new"]:
            versions = client.post(loc + "/files/check", headers=alice, json={"paths": ["자료.csv"]}).json["conflicts"]
            assert client.post(loc+"/files",headers=alice,data={"replacements": json.dumps(versions), "file":(BytesIO(body),"자료.csv")}).status_code==302
        objects=Path(root)/"spaces"/sid
        old=next(p for p in objects.iterdir() if p.read_bytes()==b"old")
        extra=objects/str(uuid4())
        extra.write_bytes(b"orphan")
        assert client.get(cleanup,headers=headers("operator")).status_code==404
        browser=pw.chromium.launch(executable_path=os.getenv("CHROMIUM_PATH"),args=["--no-sandbox"])
        page=browser.new_page(http_credentials={"username":"alice","password":"pw"}, locale="ko")
        page.goto(host+loc)
        page.locator("#content").get_by_text("워크스페이스 설정",exact=True).click()
        page.get_by_role("link",name="미참조 파일 정리").click()
        boxes=page.locator('[name=selected]')
        boxes.first.wait_for()
        assert boxes.count()==2 and not page.get_by_role("button",name="선택한 파일 삭제").is_enabled()
        approval=page.get_by_label("선택한 파일 버전을 삭제하는 데 동의합니다.")
        old_box=page.get_by_role("checkbox",name=re.compile(str(old.name)))
        proof=old_box.get_attribute("value")
        assert client.post(cleanup,headers=alice,data={"selected":proof}).status_code==400
        assert client.post(cleanup,headers=headers("bob"),data={"selected":proof,"confirm":"delete"}).status_code==404
        assert old.exists()
        session=client.post("/sessions",headers=alice,data={"storage":sid}).location.split("/")[-1]
        with db() as c:
            c.execute("""INSERT INTO analysis_run(storage_id,session_id,request_key,prompt,status,interaction)
                         VALUES (%s,%s,%s,'test','succeeded',%s)""",
                      (sid,session,uuid4(),Jsonb({"images":[{"path":"자료.csv","blob":old.name}]})))
        old_box.check()
        page.get_by_role("checkbox",name=re.compile(extra.name)).check()
        approval.check()
        page.get_by_role("button",name="선택한 파일 삭제").click()
        page.get_by_role("status").filter(has_text="현재 사용 중인 1개 보존").wait_for()
        assert old.exists() and not extra.exists()
        assert client.get(loc+"/download?path=자료.csv",headers=alice).data==b"new"
        assert page.locator('[name=selected]').count()==0
        browser.close()
    print("Owner consent, stale approval, chat image retention, PVC deletion and S3 API checks passed.")


if __name__=="__main__":
    main()
