"""A2A v0.3 JSON-RPC client for probes and run-scoped Pi tool calls."""
import json
import time
from uuid import uuid4

import requests
from urllib3.exceptions import HTTPError

from .connections import auth_headers, post
from .mcp_sse import events


class AgentError(Exception):
    pass


def parts(item):
    values=item["parts"]
    if not isinstance(values,list): raise ValueError()
    return "\n".join(p["text"] for p in values if p.get("kind")=="text" and isinstance(p.get("text"),str))


def send(peer,message):
    streaming=peer.get("transport")=="stream"
    capability=peer.get("capability")
    if capability:
        if streaming: raise AgentError("Capability 호출은 단일 응답에서 사용할 수 있습니다.")
        argument=peer.get("message_argument")
        message=json.dumps({"capability":capability,"arguments":{argument:message} if argument else {}},ensure_ascii=False)
    identifier=str(uuid4())
    payload={"jsonrpc":"2.0","id":identifier,"method":"message/stream" if streaming else "message/send",
             "params":{"message":{"kind":"message","role":"user","messageId":str(uuid4()),"parts":[{"kind":"text","text":message}]},
                       "configuration":{"blocking":not streaming}}}
    headers={**auth_headers(peer),"Accept":"text/event-stream" if streaming else "application/json"}
    try:
        with post(peer,peer["url"],json=payload,headers=headers,stream=True,timeout=(5,50)) as response:
            if response.status_code!=200: raise AgentError(f"A2A 서버가 HTTP {response.status_code}을 반환했습니다.")
            deadline=time.monotonic()+50
            if streaming:
                if response.headers.get("Content-Type","").split(";")[0].strip()!="text/event-stream":
                    raise AgentError("A2A 서버의 SSE 응답을 확인하세요.")
                messages=(data for kind,data in events(response,deadline) if kind=="message")
            else:
                raw=bytearray()
                for chunk in response.iter_content(8192):
                    raw.extend(chunk)
                    if len(raw)>512000 or time.monotonic()>deadline: raise ValueError()
                messages=[raw]
            artifacts={}
            status={}
            size=0
            for data in messages:
                size+=len(data)
                if size>512000: raise ValueError()
                rpc=json.loads(data)
                if rpc["jsonrpc"]!="2.0" or rpc["id"]!=identifier: raise ValueError()
                if "error" in rpc: raise AgentError("A2A 서버가 메시지 요청을 거부했습니다.")
                result=rpc["result"]
                if capability and isinstance(result,(dict,list)) and not (isinstance(result,dict) and "kind" in result):
                    return {"text":json.dumps(result,ensure_ascii=False,separators=(",",":"))[:32000],"state":None}
                kind=result["kind"]
                if kind=="message": return {"text":parts(result)[:32000],"state":None}
                if kind=="task":
                    status=result["status"]
                    artifacts={a.get("artifactId",str(i)):parts(a) for i,a in enumerate(result.get("artifacts",[]))}
                elif kind=="artifact-update" and streaming:
                    artifact=result["artifact"]
                    key=artifact["artifactId"]
                    artifacts[key]=(artifacts.get(key,"") if result.get("append") else "")+parts(artifact)
                    continue
                elif kind=="status-update" and streaming: status=result["status"]
                else: raise ValueError()
                state=status["state"]
                if state in ("failed","rejected","canceled"): raise AgentError("상대 에이전트가 작업을 완료하지 못했습니다.")
                if state not in ("submitted","working","completed","input-required","auth-required"): raise ValueError()
                if not streaming or result.get("final") or state in ("completed","input-required","auth-required"):
                    texts=list(artifacts.values())
                    if status.get("message"): texts.append(parts(status["message"]))
                    return {"text":"\n".join(filter(None,texts))[:32000],"state":state}
            raise AgentError("A2A 응답이 완료되기 전에 연결이 종료되었습니다.")
    except (requests.RequestException,OSError,HTTPError) as exc:
        raise AgentError("A2A 서버에 연결하지 못했습니다. 주소와 네트워크를 확인하세요.") from exc
    except (ValueError,TypeError,KeyError,AttributeError) as exc:
        raise AgentError("A2A 응답 형식 또는 크기를 확인하세요.") from exc
