"""A2A v0.3 JSON-RPC client for probes and run-scoped Pi tool calls."""
from .i18n import tr
import base64
import json
import time
from urllib.parse import urljoin, urlsplit
from uuid import uuid4

import requests
from urllib3.exceptions import HTTPError, ReadTimeoutError

from .connections import AUTH_HEADERS, EndpointBlocked, auth_headers, endpoint_request, origin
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


MAX_FILES = 5 * 1024 * 1024
MAX_REPLY = 8 * 1024 * 1024
OPEN = ("submitted","working")


def parts(item, files):
    """Collect text, and files that the agent sent inline. Addresses are listed, never fetched."""
    values=item["parts"]
    if not isinstance(values,list): raise ValueError()
    texts=[]
    for part in values:
        if part.get("kind")=="text" and isinstance(part.get("text"),str): texts.append(part["text"])
        elif part.get("kind")=="data": texts.append(json.dumps(part.get("data"),ensure_ascii=False))
        elif part.get("kind")=="file" and isinstance(part.get("file"),dict):
            entry=part["file"]
            name=str(entry.get("name") or "file")[:200]
            if isinstance(entry.get("bytes"),str):
                files[name]=entry["bytes"]
                if sum(map(len,files.values()))>MAX_FILES*4//3+16: raise ValueError()
                base64.b64decode(entry["bytes"],validate=True)
            elif isinstance(entry.get("uri"),str): texts.append(f"{name}: {entry['uri'][:2000]}")
    return "\n".join(texts)


def send(peer,message,*,context=None,task=None,attachments=()):
    streaming=peer.get("transport")=="stream"
    capability=peer.get("capability")
    if capability:
        if streaming: raise AgentError(tr('Capability calls require a single response.'))
        argument=peer.get("message_argument")
        message=json.dumps({"capability":capability,"arguments":{argument:message} if argument else {}},ensure_ascii=False)
        context=task=None
        attachments=()
    body={"kind":"message","role":"user","messageId":str(uuid4()),"parts":[{"kind":"text","text":message}]
          +[{"kind":"file","file":{"name":name,"mimeType":mime,"bytes":data}} for name,mime,data in attachments]}
    if context: body["contextId"]=context
    if task: body["taskId"]=task
    # Do not hold the request for a long task. Its state is polled instead.
    return exchange(peer,"message/stream" if streaming else "message/send",
                    {"message":body,"configuration":{"blocking":bool(capability)}},streaming,capability)


def check(peer,task):
    return exchange(peer,"tasks/get",{"id":task},False,None)


def exchange(peer,method,params,streaming,capability):
    identifier=str(uuid4())
    payload={"jsonrpc":"2.0","id":identifier,"method":method,"params":params}
    headers={**auth_headers(peer),"Accept":"text/event-stream" if streaming else "application/json"}
    known={}

    def result_of(text,state):
        return {"text":text[:32000],"state":state,**known,"files":[{"name":name,"bytes":data} for name,data in files.items()]}
    files={}
    try:
        with endpoint_request(peer,"POST",peer["url"],json=payload,headers=headers,stream=True,timeout=(5,50)) as response:
            if response.status_code!=200: raise http_error(response.status_code)
            deadline=time.monotonic()+50
            if streaming:
                if response.headers.get("Content-Type","").split(";")[0].strip()!="text/event-stream":
                    raise AgentError(tr('Check the A2A server SSE response.'))
                messages=(data for kind,data in events(response,deadline,limit=MAX_REPLY) if kind=="message")
            else:
                raw=bytearray()
                for chunk in response.iter_content(65536):
                    raw.extend(chunk)
                    if time.monotonic()>deadline: raise requests.Timeout()
                    if len(raw)>MAX_REPLY: raise ValueError()
                messages=[raw]
            artifacts={}
            status={}
            size=0
            for data in messages:
                size+=len(data)
                if size>MAX_REPLY: raise ValueError()
                rpc=json.loads(data)
                if rpc["jsonrpc"]!="2.0" or rpc["id"]!=identifier: raise ValueError()
                if "error" in rpc:
                    if isinstance(rpc["error"],dict) and rpc["error"].get("code")==-32001:
                        raise AgentError(tr("The remote agent no longer has this task. Send the request again."),"unknown-task")
                    raise AgentError(tr('The A2A server rejected the message request.'),"rejected")
                result=rpc["result"]
                if capability and isinstance(result,(dict,list)) and not (isinstance(result,dict) and "kind" in result):
                    return {"text":json.dumps(result,ensure_ascii=False,separators=(",",":"))[:32000],"state":None}
                kind=result["kind"]
                for key,value in (("context",result.get("contextId")),("task",result.get("id") if kind=="task" else result.get("taskId"))):
                    if isinstance(value,str) and 0<len(value)<=500: known[key]=value
                if kind=="message":
                    known.pop("task",None)
                    return result_of(parts(result,files),None)
                if kind=="task":
                    status=result["status"]
                    artifacts={a.get("artifactId",str(i)):parts(a,files) for i,a in enumerate(result.get("artifacts") or [])}
                elif kind=="artifact-update" and streaming:
                    artifact=result["artifact"]
                    key=artifact["artifactId"]
                    artifacts[key]=(artifacts.get(key,"") if result.get("append") else "")+parts(artifact,files)
                    continue
                elif kind=="status-update" and streaming: status=result["status"]
                else: raise ValueError()
                state=status["state"]
                if state in ("failed","rejected","canceled"): raise AgentError(tr('The remote agent could not complete the task.'),"rejected")
                if state not in (*OPEN,"completed","input-required","auth-required"): raise ValueError()
                if not streaming or result.get("final") or state in ("completed","input-required","auth-required"):
                    texts=list(artifacts.values())
                    if status.get("message"): texts.append(parts(status["message"],files))
                    return result_of("\n".join(filter(None,texts)),state)
            if known.get("task"): return result_of("","working")
            raise AgentError(tr('The connection closed before the A2A response completed.'))
    except EndpointBlocked as exc:
        raise AgentError(exc.explanation(),"blocked") from exc
    except (requests.Timeout,TimeoutError,ReadTimeoutError) as exc:
        # The task goes on remotely; its result is fetched by its ID.
        if known.get("task"): return result_of("","working")
        raise AgentError(tr('The agent did not answer in time. Ask for a smaller task or try again later.'),"timeout") from exc
    except (requests.RequestException,OSError,HTTPError) as exc:
        if known.get("task"): return result_of("","working")
        raise AgentError(tr('Unable to connect to the A2A server. Check the address and network.'),"unreachable") from exc
    except (ValueError,TypeError,KeyError,AttributeError) as exc:
        raise AgentError(tr('Check the A2A response format and size.')) from exc


def read_card(peer,address):
    """Fill the connection form from an agent card. The user still tests and saves it."""
    if not urlsplit(address).path.endswith(".json"):
        base=address.rstrip("/")
        candidates=[urljoin(address,"/.well-known/agent-card.json"),base+"/.well-known/agent-card.json",urljoin(address,"/.well-known/agent.json")]
    else: candidates=[address]
    try:
        for candidate in dict.fromkeys(candidates):
            with endpoint_request(peer,"GET",candidate,headers={"Accept":"application/json"},stream=True,timeout=(5,10)) as response:
                if response.status_code!=200: continue
                raw=response.raw.read(256*1024+1,decode_content=True)
            if len(raw)>256*1024: raise ValueError()
            return card_fields(json.loads(raw))
    except EndpointBlocked as exc: raise AgentError(exc.explanation(),"blocked") from exc
    except (requests.RequestException,OSError,HTTPError,ValueError,TypeError,KeyError,AttributeError) as exc:
        raise AgentError(tr("The agent card could not be read. Enter the settings yourself.")) from exc
    raise AgentError(tr("No agent card was found at this address."))


def card_fields(card):
    options=[{"url":card.get("url"),"transport":card.get("preferredTransport","JSONRPC")},*(card.get("additionalInterfaces") or [])]
    url=next(option["url"] for option in options if option.get("transport")=="JSONRPC" and isinstance(option.get("url"),str))
    origin(url)
    header,note=None,""
    for scheme in (card.get("securitySchemes") or {}).values():
        if scheme.get("type")=="http" and scheme.get("scheme","").lower()=="bearer": header="Authorization"
        elif scheme.get("type")=="apiKey" and scheme.get("in")=="header":
            header=next((name for name in AUTH_HEADERS if name.lower()==str(scheme.get("name")).lower()),None)
        if header: break
    if card.get("securitySchemes") and not header:
        note=tr("This agent uses a sign-in method that TracePilot does not support.")
    skills=[str(skill["name"])[:80] for skill in card.get("skills") or [] if isinstance(skill,dict) and skill.get("name")][:12]
    return {"label":str(card["name"])[:100],"description":str(card.get("description") or "")[:300],"url":url,
            "transport":"stream" if (card.get("capabilities") or {}).get("streaming") is True else "jsonrpc",
            "auth_header":header or "Authorization","needs_key":bool(header),"skills":skills,"note":note}
