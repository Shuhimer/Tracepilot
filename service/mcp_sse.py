"""Legacy MCP HTTP+SSE sessions. The web relay owns destination URLs and credentials."""
from .i18n import tr
import json
import os
import time
from urllib.parse import urljoin, urlsplit

import requests
from flask import Response, abort, jsonify, request
from itsdangerous import BadSignature, URLSafeSerializer
from urllib3.exceptions import HTTPError

from .connections import EndpointBlocked, endpoint_request
from . import mcp_tools
from .mcp_http import headers_for, refuse, stream_chunks, visible_tools


def events(stream, deadline=None, limit=1024*1024):
    pending=bytearray()
    data=[]
    size=0
    kind="message"
    for chunk in stream_chunks(stream):
        if deadline and time.monotonic()>deadline: raise TimeoutError("SSE timeout")
        pending.extend(chunk)
        while b"\n" in pending:
            line,_,rest=pending.partition(b"\n")
            pending=bytearray(rest)
            line=line.rstrip(b"\r")
            if not line:
                if data: yield kind,b"\n".join(data).decode()
                kind,data,size="message",[],0
            elif line.startswith(b":"):
                yield "heartbeat",""
            elif line.startswith(b"event:"):
                kind=line[6:].strip().decode()
            elif line.startswith(b"data:"):
                value=line[5:].removeprefix(b" ")
                size+=len(value)+1
                if size>limit: raise ValueError("SSE event too large")
                data.append(value)
        if len(pending)>limit: raise ValueError("SSE line too large")


def destination(base, advertised):
    url=urljoin(base,advertised)
    src,dst=urlsplit(base),urlsplit(url)
    if (src.scheme,src.hostname,src.port or (443 if src.scheme=="https" else 80))!=(dst.scheme,dst.hostname,dst.port or (443 if dst.scheme=="https" else 80)) or dst.username is not None or dst.fragment:
        raise ValueError("Invalid SSE endpoint")
    return url


def listen(peer,timeout):
    headers={**headers_for(peer),"Accept":"text/event-stream"}
    stream=endpoint_request(peer,"GET",peer["config"]["url"],headers=headers,stream=True,timeout=(5,timeout))
    if stream.status_code!=200 or stream.headers.get("Content-Type","").split(";")[0].strip()!="text/event-stream":
        stream.close()
        raise ValueError("Expected SSE stream")
    return stream


def probe(config,personal):
    peer={**config,"personal":personal}
    try:
        with listen(peer,15) as stream:
            incoming=events(stream,time.monotonic()+25)
            endpoint=destination(config["config"]["url"],next(data for kind,data in incoming if kind=="endpoint"))
            def send(method,params,identifier=None):
                payload={"jsonrpc":"2.0","method":method,"params":params}
                if identifier is not None: payload["id"]=identifier
                with endpoint_request(peer,"POST",endpoint,headers=headers_for(peer),json=payload,stream=True,timeout=(5,10)) as res:
                    if not 200<=res.status_code<300: raise ValueError("MCP POST failed")
                if identifier is not None:
                    for kind,data in incoming:
                        if kind=="message":
                            msg=json.loads(data)
                            if msg.get("id")==identifier and msg.get("jsonrpc")=="2.0" and "method" not in msg: return msg["result"]
                    raise ValueError("Missing MCP reply")
            init=send("initialize",{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"TracePilot","version":"1"}},1)
            if not init["protocolVersion"] or "tools" not in init["capabilities"]: raise ValueError("Missing tools")
            send("notifications/initialized",{})
            tools=send("tools/list",{},2)["tools"]
            if not isinstance(tools,list): raise ValueError("Invalid tools")
        return True,tr('Connection test succeeded'),mcp_tools.describe(tools)
    except EndpointBlocked as exc:
        return False,exc.explanation(),None
    except (OSError,requests.RequestException,HTTPError,ValueError,TypeError,AttributeError,KeyError,StopIteration):
        return False,tr('SSE connection or tool listing failed. Check the SSE URL and credentials.'),None


def relay(peer,rid,server):
    signer=URLSafeSerializer(os.environ["WORKER_SECRET"],salt=f"legacy-mcp/{rid}/{server}")
    try:
        if request.method=="POST":
            try: url=signer.loads(request.args.get("channel",""))
            except BadSignature: abort(403)
            message,answer=refuse(rid,server)
            if answer: return jsonify(answer)
            with endpoint_request(peer,"POST",url,headers=headers_for(peer),json=message,stream=True,timeout=(5,60)) as res:
                return "",res.status_code if res.status_code<300 or res.status_code>=400 else 502
        if request.method!="GET": abort(405)
        stream=listen(peer,90)
    except (OSError,ValueError,requests.RequestException): abort(502)

    def messages():
        with stream:
            for kind,data in events(stream):
                if kind=="endpoint": data=signer.dumps(destination(peer["config"]["url"],data))
                elif kind not in ("heartbeat","message"): continue
                elif kind=="message" and '"tools"' in data:
                    message=json.loads(data)
                    if isinstance(message,dict) and "result" in message:
                        message["result"]=visible_tools(message["result"],server)
                        data=json.dumps(message)
                yield (json.dumps({"event":kind,"data":data})+"\n").encode()
    response=Response(messages(),content_type="application/x-ndjson",headers={"X-Accel-Buffering":"no"})
    response.call_on_close(stream.close)
    return response
