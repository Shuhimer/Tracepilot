"""A2A v0.3 JSON-RPC client for probes and run-scoped Pi tool calls."""
from .i18n import tr
import json
import time
from uuid import uuid4

import requests
from urllib3.exceptions import HTTPError, ReadTimeoutError

from .connections import EndpointBlocked, auth_headers, endpoint_request
from .mcp_sse import events


class AgentError(Exception):
    def __init__(self, message, code="failed"):
        super().__init__(message)
        self.code = code


def http_error(status):
    if status in (401,403):
        return AgentError(tr("The agent refused the saved credentials (HTTP {code}). Check the key in the connection settings.").format(code=status),"auth")
    if status==429:
        return AgentError(tr("The agent's request limit was reached. Try again later."),"limit")
    return AgentError(tr("The A2A server returned HTTP {code}.").format(code=status),"http")


def parts(item):
    values=item["parts"]
    if not isinstance(values,list): raise ValueError()
    return "\n".join(p["text"] for p in values if p.get("kind")=="text" and isinstance(p.get("text"),str))


def send(peer,message):
    streaming=peer.get("transport")=="stream"
    capability=peer.get("capability")
    if capability:
        if streaming: raise AgentError(tr('Capability calls require a single response.'))
        argument=peer.get("message_argument")
        message=json.dumps({"capability":capability,"arguments":{argument:message} if argument else {}},ensure_ascii=False)
    identifier=str(uuid4())
    payload={"jsonrpc":"2.0","id":identifier,"method":"message/stream" if streaming else "message/send",
             "params":{"message":{"kind":"message","role":"user","messageId":str(uuid4()),"parts":[{"kind":"text","text":message}]},
                       "configuration":{"blocking":not streaming}}}
    headers={**auth_headers(peer),"Accept":"text/event-stream" if streaming else "application/json"}
    try:
        with endpoint_request(peer,"POST",peer["url"],json=payload,headers=headers,stream=True,timeout=(5,50)) as response:
            if response.status_code!=200: raise http_error(response.status_code)
            deadline=time.monotonic()+50
            if streaming:
                if response.headers.get("Content-Type","").split(";")[0].strip()!="text/event-stream":
                    raise AgentError(tr('Check the A2A server SSE response.'))
                messages=(data for kind,data in events(response,deadline) if kind=="message")
            else:
                raw=bytearray()
                for chunk in response.iter_content(8192):
                    raw.extend(chunk)
                    if time.monotonic()>deadline: raise requests.Timeout()
                    if len(raw)>512000: raise ValueError()
                messages=[raw]
            artifacts={}
            status={}
            size=0
            for data in messages:
                size+=len(data)
                if size>512000: raise ValueError()
                rpc=json.loads(data)
                if rpc["jsonrpc"]!="2.0" or rpc["id"]!=identifier: raise ValueError()
                if "error" in rpc: raise AgentError(tr('The A2A server rejected the message request.'),"rejected")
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
                if state in ("failed","rejected","canceled"): raise AgentError(tr('The remote agent could not complete the task.'),"rejected")
                if state not in ("submitted","working","completed","input-required","auth-required"): raise ValueError()
                if not streaming or result.get("final") or state in ("completed","input-required","auth-required"):
                    texts=list(artifacts.values())
                    if status.get("message"): texts.append(parts(status["message"]))
                    return {"text":"\n".join(filter(None,texts))[:32000],"state":state}
            raise AgentError(tr('The connection closed before the A2A response completed.'))
    except EndpointBlocked as exc:
        raise AgentError(exc.explanation(),"blocked") from exc
    except (requests.Timeout,TimeoutError,ReadTimeoutError) as exc:
        raise AgentError(tr('The agent did not answer in time. Ask for a smaller task or try again later.'),"timeout") from exc
    except (requests.RequestException,OSError,HTTPError) as exc:
        raise AgentError(tr('Unable to connect to the A2A server. Check the address and network.'),"unreachable") from exc
    except (ValueError,TypeError,KeyError,AttributeError) as exc:
        raise AgentError(tr('Check the A2A response format and size.')) from exc
