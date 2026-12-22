"""Adapt a run-scoped legacy MCP relay to Pi's stdio transport."""
import json
import os
import sys
import threading
import urllib.parse
import urllib.request


def main():
    url=os.environ["RUN_URL"]+"/mcp/"+urllib.parse.quote(sys.argv[1],safe="")
    auth={"Authorization":"Bearer "+os.environ["RUN_TOKEN"]}
    with urllib.request.urlopen(urllib.request.Request(url,headers=auth),timeout=100) as stream:
        channel=next(item for line in stream if (item:=json.loads(line))["event"]!="heartbeat")
        if channel["event"]!="endpoint": raise ValueError("Missing SSE channel")
        post_url=url+"?"+urllib.parse.urlencode({"channel":channel["data"]})
        lock=threading.Lock()
        def show(message):
            with lock: print(json.dumps(message),flush=True)
        def send():
            try:
                for line in sys.stdin.buffer:
                    req=urllib.request.Request(post_url,data=line,headers={**auth,"Content-Type":"application/json"})
                    with urllib.request.urlopen(req,timeout=65) as response:
                        answer=response.read()
                    # TracePilot answers a call that it does not forward.
                    if answer: show(json.loads(answer))
            except OSError:
                os._exit(1)
            os._exit(0)
        threading.Thread(target=send,daemon=True).start()
        for line in stream:
            event=json.loads(line)
            if event["event"]=="message":
                show(json.loads(event["data"]))


if __name__=="__main__":
    main()
