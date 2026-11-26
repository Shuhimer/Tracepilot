"""Check an MCP stdio handshake inside an isolated, disposable worker."""
import json
import os
import subprocess
import tempfile
import urllib.request


def handshake(config,directory):
    env={"PATH":os.environ["PATH"],"HOME":directory,"TMPDIR":directory,**config.get("env",{})}
    with subprocess.Popen([config["command"],*config["args"]],cwd=directory,env=env,
                          stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL) as process:
        def send(message):
            process.stdin.write(json.dumps({"jsonrpc":"2.0",**message}).encode()+b"\n")
            process.stdin.flush()
        def receive(identifier):
            for _ in range(100):
                line=process.stdout.readline(512001)
                if not line or len(line)>512000: raise ValueError("Invalid MCP response")
                item=json.loads(line)
                if item.get("id")==identifier and item.get("jsonrpc")=="2.0": return item["result"]
            raise ValueError("Missing MCP response")
        try:
            send({"method":"initialize","id":1,"params":{"protocolVersion":"2025-06-18","capabilities":{},
                                                        "clientInfo":{"name":"TracePilot","version":"1"}}})
            response=receive(1)
            if not response.get("protocolVersion") or "tools" not in response["capabilities"]: raise ValueError("No tools capability")
            send({"method":"notifications/initialized"})
            send({"method":"tools/list","id":2,"params":{}})
            if not isinstance(receive(2)["tools"],list): raise ValueError("Invalid tool list")
        finally:
            process.kill()


if __name__=="__main__":
    req=urllib.request.Request(os.environ["RUN_URL"]+"/probe",headers={"Authorization":"Bearer "+os.environ["RUN_TOKEN"]})
    with urllib.request.urlopen(req,timeout=10) as response:
        config=json.load(response)
    with tempfile.TemporaryDirectory() as directory:
        handshake(config,directory)
