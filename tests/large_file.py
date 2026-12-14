"""Opt-in 1 GiB boundary test. Use a dedicated migrated DB and several GiB of free disk."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from uuid import uuid4

import requests
from flask import Flask, Response, request
from smoke import app, db, token, serve, CompletedJobs, controller
from service.file_limits import FILE_LIMIT, IO_CHUNK


class Multipart:
    def __init__(self, size, filename="numbers.bin"):
        self.size=size
        self.header=f'--large\r\nContent-Disposition: form-data; name="file"; filename="{filename}"\r\nContent-Type: application/octet-stream\r\n\r\n'.encode('ascii')
        self.footer=b'\r\n--large--\r\n'
        self.digest=hashlib.sha256()

    def __len__(self):
        return len(self.header)+self.size+len(self.footer)

    def __iter__(self):
        yield self.header
        block=b'\x01'+bytes(IO_CHUNK-1)
        for start in range(0,self.size,IO_CHUNK):
            chunk=block[:min(IO_CHUNK,self.size-start)]
            self.digest.update(chunk)
            yield chunk
        yield self.footer


peer=Flask("large-file-fixture")


@peer.post("/model")
def model():
    def event(delta,reason=None):
        return "data: "+json.dumps({"id":"fixture","object":"chat.completion.chunk","model":"test-model",
            "choices":[{"index":0,"delta":delta,"finish_reason":reason}]})+"\n\n"
    if request.json["messages"][-1]["role"]=="user":
        command="""python - <<'END'
from pathlib import Path
total=0
with open("numbers.bin","rb") as src, open("copy.bin","wb") as dst:
    while block:=src.read(1024*1024):
        total+=block.count(b'\\x01')
        dst.write(block)
Path("count.txt").write_text(str(total))
END"""
        tool={"index":0,"id":"count","type":"function","function":{"name":"bash","arguments":json.dumps({"command":command})}}
        body=event({"role":"assistant","tool_calls":[tool]})+event({},"tool_calls")
    else:
        body=event({"role":"assistant","content":"Done"})+event({},"stop")
    return Response(body+"data: [DONE]\n\n",mimetype="text/event-stream")


def main():
    with tempfile.TemporaryDirectory() as temp, requests.Session() as client:
        os.environ.update(BLOB_ROOT=temp,WORKSPACE_ROOT=temp,MODEL_URL=serve(peer)+"/model")
        host=serve(app)
        client.auth=("alice","pw")
        client.headers.update(Origin=os.environ["PUBLIC_ORIGIN"],Accept="application/json")
        exact=Multipart(FILE_LIMIT)
        url=host+"/storage/personal/files"
        headers={"Content-Type":"multipart/form-data; boundary=large"}
        reply=client.post(url,data=exact,headers=headers)
        reply.raise_for_status()
        sid=reply.json()["storage"]
        assert client.post(url,data=Multipart(FILE_LIMIT+1, "oversized.bin"),headers=headers).status_code==413
        page=client.post(host+"/sessions",data={"storage":sid}).url
        assert client.post(page,data={"key":str(uuid4()),"prompt":"Count unit values in numbers.bin and save a copy."}).ok
        with db() as c: rid=c.execute("SELECT id FROM claim_analysis()").fetchone()["id"]
        os.environ.update(RUN_URL=host+"/internal/"+str(rid),RUN_TOKEN=token(rid))
        subprocess.run([sys.executable,"-m","service.worker"],check=True)
        controller.tick(None,CompletedJobs())
        download=host+"/storage/"+sid+"/download"
        assert client.get(download,params={"path":"count.txt"}).content==b"1024"
        with client.get(download,params={"path":"copy.bin"},stream=True) as reply:
            reply.raise_for_status()
            assert int(reply.headers["Content-Length"])==FILE_LIMIT
            digest=hashlib.sha256()
            for block in reply.iter_content(IO_CHUNK): digest.update(block)
            assert digest.digest()==exact.digest.digest()
        print("PASS 1 GiB upload, over-limit rejection, worker analysis and full-size output checksum")


if __name__=="__main__":
    main()
