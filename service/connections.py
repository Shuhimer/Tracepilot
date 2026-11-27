"""Saved connections and transport for user-supplied HTTPS endpoints."""
import base64
import hashlib
import hmac
import ipaddress
import json
import os
import socket
from urllib.parse import urlsplit

import requests
from cryptography.fernet import Fernet
from flask import abort
from urllib3 import HTTPSConnectionPool


def cipher():
    secret=os.environ.get("CONNECTION_SECRET") or os.environ["WORKER_SECRET"]
    key=hmac.digest(secret.encode(), b"tracepilot-connection-credentials-v1", hashlib.sha256)
    return Fernet(base64.urlsafe_b64encode(key))


def credential(entry):
    if entry.get("token"):
        return cipher().decrypt(entry["token"].encode()).decode()
    return os.environ[entry["key_env"]] if entry.get("key_env") else ""


AUTH_HEADERS=("Authorization","X-API-Key","Api-Key","X-Auth-Token","Private-Token")


def auth_headers(peer):
    key=credential(peer)
    if not key: return {}
    name=peer.get("auth_header","Authorization")
    return {name:"Bearer "+key if name=="Authorization" else key}


def connection_json_fields(form,kind):
    agent=kind=="agents"
    try:
        cfg=json.loads(form["a2a_json" if agent else "mcp_json"])
        if not isinstance(cfg,dict): raise ValueError()
        transport=cfg["type"]
        allowed={"type","exposure"} | ({"command","args"} if transport=="stdio" else {"url","authHeader"})
        if agent: allowed={"type","url","authHeader","capability","messageArgument"}
        if set(cfg)-allowed: raise ValueError()
        fields=form.copy()
        for key in ("command","argument","args","url","auth_header","exposure","capability","message_argument"):
            fields.poplist(key)
        if transport=="streamable-http": transport="http"
        if transport not in (("jsonrpc","stream") if agent else ("stdio","http","sse")): raise ValueError()
        fields["transport"]=transport
        for key,target in (("command","command"),("url","url"),("authHeader","auth_header"),("exposure","exposure"),("capability","capability"),("messageArgument","message_argument")):
            if key in cfg:
                if not isinstance(cfg[key],str): raise ValueError()
                fields[target]=cfg[key]
        fields["args"]=json.dumps(cfg.get("args",[]))
        return fields
    except (ValueError,KeyError,TypeError):
        abort(400,description="JSON의 전송 방식과 필드를 확인하세요. 인증키 값은 별도 입력란을 사용하세요.")


def form_config(form, kind, personal, previous):
    if (kind=="servers" and "mcp_json" in form) or (kind=="agents" and "a2a_json" in form):
        form=connection_json_fields(form,kind)
    transport=form.get("transport","jsonrpc" if kind=="agents" else "stdio")
    if kind=="agents" and transport not in ("jsonrpc","stream"): abort(400)
    if kind=="servers" and transport not in ("stdio","http","sse"): abort(400)
    stdio=kind=="servers" and transport=="stdio"
    if stdio:
        cmd=form.get("command","").strip()
        try: args=form.getlist("argument") if "argument" in form else json.loads(form.get("args","").strip() or "[]")
        except ValueError: abort(400,description="MCP 인수는 문자열 JSON 배열로 입력하세요.")
        if not cmd or not isinstance(args,list) or not all(isinstance(a,str) for a in args): abort(400)
        config={"config":{"command":cmd,"args":args,"exposure":"direct"}}
    else:
        url=form.get("url","").strip()
        try:
            target=urlsplit(url)
            valid=target.hostname and (target.port or 443)>0 and not target.username and not target.password
        except ValueError: valid=False
        if not valid or target.scheme not in (("https",) if personal else ("https","http")) or target.fragment:
            abort(400,description="엔드포인트 주소를 확인하세요. 개인 연결에는 공개 HTTPS 주소를 사용합니다.")
        config={"url":url}
        if kind=="servers": config={"config":{"type":transport,"url":url,"exposure":"direct"}}
        if kind=="agents":
            if transport=="stream": config["transport"]=transport
            capability=form.get("capability","").strip()
            argument=form.get("message_argument","").strip()
            if (capability and transport!="jsonrpc") or (argument and not capability) or max(len(capability),len(argument))>128:
                abort(400,description="Capability 호출에는 단일 응답과 128자 이하의 이름을 사용하세요.")
            if capability: config["capability"]=capability
            if argument: config["message_argument"]=argument
        if kind=="models":
            model=form.get("model_id","").strip()
            if not model: abort(400,description="모델 ID가 필요합니다.")
            config["id"]=model
            if form.get("image_input"): config["image_input"]=True
    if kind=="servers":
        exposure=form.get("exposure","direct")
        if exposure not in ("direct","deferred","codemode"): abort(400)
        config["config"]["exposure"]=exposure
    if kind in ("servers","agents"):
        header=form.get("auth_header","Authorization")
        if header not in AUTH_HEADERS: abort(400)
        if not stdio and header!="Authorization": config["auth_header"]=header
    token=form.get("token","")
    if kind in ("servers","agents") and ("\n" in token or "\r" in token): abort(400)
    if token and stdio and not personal: abort(400,description="공용 stdio 명령은 사용자 워커에서 실행되므로 공용 비밀을 전달할 수 없습니다.")
    if token: config["token"]=cipher().encrypt(token.encode()).decode()
    elif previous.get("token") and not form.get("clear_token"):
        old_target=previous.get("config",previous)
        new_target=config.get("config",config)
        fields=("url","command","args")
        if any(old_target.get(k)!=new_target.get(k) for k in fields) or previous.get("auth_header")!=config.get("auth_header"):
            abort(400,description="연결 대상이나 인증 헤더를 변경하려면 인증키를 다시 입력하거나 저장된 토큰 제거를 선택하세요.")
        config["token"]=previous["token"]
    return config


class PublicHTTPS(requests.adapters.HTTPAdapter):
    """Use the validated IP for the connection while verifying TLS for the hostname."""
    def get_connection_with_tls_context(self, request, verify, proxies=None, cert=None):
        dest=urlsplit(request.url)
        host, port=dest.hostname,dest.port or 443
        try: records=socket.getaddrinfo(host,port,type=socket.SOCK_STREAM)
        except OSError as exc: raise requests.ConnectionError("Endpoint DNS lookup failed") from exc
        ips=[ipaddress.ip_address(record[4][0]) for record in records]
        if not ips or any(not ip.is_global or ip.is_multicast for ip in ips):
            raise requests.ConnectionError("Personal endpoint requires a public IP")
        request.headers["Host"]=dest.netloc
        return HTTPSConnectionPool(str(ips[0]),port,assert_hostname=host,server_hostname=host)


def post(entry, url, **kwargs):
    return endpoint_request(entry,"POST",url,**kwargs)


def endpoint_request(entry,method,url,**kwargs):
    if not entry.get("personal"):
        return requests.request(method,url,allow_redirects=False,**kwargs)
    if urlsplit(url).scheme!="https": raise requests.ConnectionError("HTTPS required")
    with requests.Session() as session:
        session.trust_env=False
        session.mount("https://",PublicHTTPS())
        return session.request(method,url,allow_redirects=False,**kwargs)


def same_config(a,b):
    return ({k:v for k,v in a.items() if k!="token"}=={k:v for k,v in b.items() if k!="token"}
            and hmac.compare_digest(credential(a).encode(),credential(b).encode()))


def test_http(kind,config,personal):
    if kind=="agents":
        from .a2a_client import AgentError,send
        try: result=send({**config,"personal":personal},"Connection test. Reply OK.")
        except AgentError as error: return False,str(error)
        if result["state"]=="auth-required": return False,"상대 에이전트가 추가 인증을 요구합니다."
        return True,"연결 테스트 성공"
    content="Reply OK."
    if config.get("image_input"):
        pixel="iVBORw0KGgoAAAANSUhEUgAAACAAAAAgCAIAAAD8GO2jAAAAKUlEQVR4nO3NMQEAAAjDMEA50jHBvlRA07UVbbJ7AAAAAAAAAAAA8NcBn4kAwO7os6MAAAAASUVORK5CYII="
        content=[{"type":"text","text":content},{"type":"image_url","image_url":{"url":"data:image/png;base64,"+pixel}}]
    payload={"model":config["id"],"messages":[{"role":"user","content":content}]}
    key=credential(config)
    headers={"Authorization":"Bearer "+key} if key else {}
    try:
        with post({"personal":personal},config["url"],json=payload,headers=headers,stream=True,timeout=(5,20)) as upstream:
            if upstream.status_code!=200:
                return False,f"서비스가 HTTP {upstream.status_code}을 반환했습니다. 주소와 인증 정보를 확인하세요."
            raw=bytearray()
            for chunk in upstream.iter_content(8192):
                raw.extend(chunk)
                if len(raw)>512000: return False,"테스트 응답이 너무 큽니다."
            result=json.loads(raw)
        ok=result["choices"][0]["message"].get("role")=="assistant"
        if ok: return True,"연결 테스트 성공"
    except (OSError,requests.RequestException):
        return False,"연결할 수 없습니다. 네트워크와 서버 주소를 확인하세요."
    except (KeyError,IndexError,ValueError,TypeError,AttributeError):
        pass
    return False,"서비스 응답 형식이 연결 유형과 일치하지 않습니다."
