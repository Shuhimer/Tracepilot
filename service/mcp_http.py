"""Streamable HTTP transport between a run-scoped Pi client and its selected MCP server."""
from .i18n import tr
import json
import os
import time
from urllib3.exceptions import HTTPError as TransportError

import requests
from flask import Response, abort, request
from itsdangerous import BadSignature, URLSafeSerializer

from .connections import EndpointBlocked, auth_headers, endpoint_request


def headers_for(peer):
    return {"Accept":"application/json, text/event-stream",**auth_headers(peer)}


def stream_chunks(response):
    # read1 returns available bytes even for a persistent, non-chunked SSE response.
    while chunk:=response.raw.read1(16384,decode_content=True):
        yield chunk


def relay(peer,rid,server):
    headers=headers_for(peer)
    for name in ("Accept","Content-Type","MCP-Protocol-Version","Last-Event-ID"):
        if name in request.headers: headers[name]=request.headers[name]
    signer=URLSafeSerializer(os.environ["WORKER_SECRET"],salt=f"mcp-session/{rid}/{server}")
    if "Mcp-Session-Id" in request.headers:
        try: headers["Mcp-Session-Id"]=signer.loads(request.headers["Mcp-Session-Id"])
        except BadSignature: abort(404)
    try:
        upstream=endpoint_request(peer,request.method,peer["config"]["url"],headers=headers,
                                  data=request.get_data() if request.method=="POST" else None,stream=True,timeout=(5,90))
    except requests.RequestException: abort(502)
    content_type=upstream.headers.get("Content-Type","application/json")
    if 300<=upstream.status_code<400:
        upstream.close()
        abort(502)
    response=Response(stream_chunks(upstream),status=upstream.status_code,content_type=content_type)
    response.call_on_close(upstream.close)
    if "Mcp-Session-Id" in upstream.headers:
        response.headers["Mcp-Session-Id"]=signer.dumps(upstream.headers["Mcp-Session-Id"])
    response.headers["X-Accel-Buffering"]="no"
    return response


def reply(response,identifier):
    # A POST may return one JSON response or an SSE stream interleaving notifications.
    event_stream=response.headers.get("Content-Type","").split(";")[0].strip()=="text/event-stream"
    buffer=bytearray()
    data=[]
    total=0
    deadline=time.monotonic()+20
    for chunk in stream_chunks(response):
        if time.monotonic()>deadline: raise ValueError("response timed out")
        total+=len(chunk)
        if total>1024*1024: raise ValueError("response too large")
        buffer.extend(chunk)
        while event_stream and b"\n" in buffer:
            line,_,rest=buffer.partition(b"\n")
            buffer=bytearray(rest)
            line=line.rstrip(b"\r")
            if line.startswith(b"data:"): data.append(line[5:].lstrip(b" "))
            elif not line and data:
                msg=json.loads(b"\n".join(data))
                data.clear()
                if msg.get("id")==identifier and msg.get("jsonrpc")=="2.0" and "method" not in msg: return msg["result"]
    if not event_stream:
        msg=json.loads(buffer)
        if msg.get("id")==identifier and msg.get("jsonrpc")=="2.0" and "method" not in msg: return msg["result"]
    raise ValueError("Missing JSON-RPC reply")


def probe(config,personal):
    peer={**config,"personal":personal}
    url=config["config"]["url"]
    headers=headers_for(peer)
    def send(method,params,identifier=None):
        message={"jsonrpc":"2.0","method":method}
        if params is not None: message["params"]=params
        if identifier is not None: message["id"]=identifier
        with endpoint_request(peer,"POST",url,headers=headers,json=message,timeout=(5,15),stream=True) as response:
            if response.status_code!=(202 if identifier is None else 200):
                raise ValueError(f"HTTP {response.status_code}")
            if method=="initialize" and "Mcp-Session-Id" in response.headers:
                headers["Mcp-Session-Id"]=response.headers["Mcp-Session-Id"]
            return reply(response,identifier) if identifier is not None else None
    try:
        init=send("initialize",{"protocolVersion":"2025-11-25","capabilities":{},
                  "clientInfo":{"name":"TracePilot","version":"1"}},1)
        if init["protocolVersion"] not in ("2025-03-26","2025-06-18","2025-11-25") or "tools" not in init["capabilities"]:
            raise ValueError("Unsupported capabilities")
        headers["MCP-Protocol-Version"]=init["protocolVersion"]
        send("notifications/initialized",None)
        if not isinstance(send("tools/list",{},2)["tools"],list): raise ValueError("Invalid tools")
        return True,tr('Connection test succeeded')
    except EndpointBlocked as exc:
        return False,exc.explanation()
    except (requests.RequestException,TransportError,OSError,ValueError,TypeError,KeyError,AttributeError):
        return False,tr('MCP initialization or tool listing failed. Check the URL, credentials, and Streamable HTTP support.')
    finally:
        if "Mcp-Session-Id" in headers:
            try:
                with endpoint_request(peer,"DELETE",url,headers=headers,stream=True,timeout=(3,5)): pass
            except (requests.RequestException,OSError): pass
