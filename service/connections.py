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


MCP_AUTH_HEADERS=("Authorization","X-API-Key","Api-Key","X-Auth-Token","Private-Token")


def mcp_json_fields(form):
    try:
        cfg=json.loads(form["mcp_json"])
        if not isinstance(cfg,dict): raise ValueError()
        transport=cfg["type"]
        allowed={"type","exposure"} | ({"command","args"} if transport=="stdio" else {"url","authHeader"})
        if set(cfg)-allowed: raise ValueError()
        fields=form.copy()
        for key in ("command","argument","args","url","auth_header","exposure"):
            fields.poplist(key)
        if transport=="streamable-http": transport="http"
        if transport not in ("stdio","http","sse"): raise ValueError()
        fields["transport"]=transport
        for key,target in (("command","command"),("url","url"),("authHeader","auth_header"),("exposure","exposure")):
            if key in cfg:
                if not isinstance(cfg[key],str): raise ValueError()
                fields[target]=cfg[key]
        fields["args"]=json.dumps(cfg.get("args",[]))
        return fields
    except (ValueError,KeyError,TypeError):
        abort(400,description="MCP JSON의 전송 방식과 필드를 확인하세요. 인증키 값은 별도 입력란을 사용하세요.")


def form_config(form, kind, personal, previous):
    if kind=="servers" and "mcp_json" in form: form=mcp_json_fields(form)
    transport=form.get("transport","stdio")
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
        if kind=="models":
            model=form.get("model_id","").strip()
            if not model: abort(400,description="모델 ID가 필요합니다.")
            config["id"]=model
            if form.get("image_input"): config["image_input"]=True
    if kind=="servers":
        exposure=form.get("exposure","direct")
        if exposure not in ("direct","deferred","codemode"): abort(400)
        config["config"]["exposure"]=exposure
        header=form.get("auth_header","Authorization")
        if header not in MCP_AUTH_HEADERS: abort(400)
        if not stdio and header!="Authorization": config["auth_header"]=header
    token=form.get("token","")
    if kind=="servers" and ("\n" in token or "\r" in token): abort(400)
    if token and stdio and not personal: abort(400,description="공용 stdio 명령은 사용자 워커에서 실행되므로 공용 비밀을 전달할 수 없습니다.")
    if token: config["token"]=cipher().encrypt(token.encode()).decode()
    elif previous.get("token") and not form.get("clear_token") and (kind!="servers" or bool(previous["config"].get("url"))==(not stdio)): config["token"]=previous["token"]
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
    from uuid import uuid4
    identifier=str(uuid4())
    if kind=="models":
        content="Reply OK."
        if config.get("image_input"):
            pixel="iVBORw0KGgoAAAANSUhEUgAAACAAAAAgCAIAAAD8GO2jAAAAKUlEQVR4nO3NMQEAAAjDMEA50jHBvlRA07UVbbJ7AAAAAAAAAAAA8NcBn4kAwO7os6MAAAAASUVORK5CYII="
            content=[{"type":"text","text":content},{"type":"image_url","image_url":{"url":"data:image/png;base64,"+pixel}}]
        payload={"model":config["id"],"messages":[{"role":"user","content":content}]}
    else:
        payload={"jsonrpc":"2.0","id":identifier,"method":"message/send","params":{
            "message":{"kind":"message","role":"user","messageId":identifier,"parts":[{"kind":"text","text":"Connection test. Reply OK."}]},
            "configuration":{"blocking":True}}}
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
        if kind=="models":
            ok=isinstance(result["choices"][0]["message"],dict) and result["choices"][0]["message"].get("role")=="assistant"
        else:
            reply=result["result"]
            ok=result.get("jsonrpc")=="2.0" and result.get("id")==identifier and (
                reply.get("kind")=="message" and isinstance(reply.get("parts"),list) or
                reply.get("kind")=="task" and reply.get("status",{}).get("state") in ("completed","working","submitted","input-required"))
        if ok: return True,"연결 테스트 성공"
    except (OSError,requests.RequestException):
        return False,"연결할 수 없습니다. 네트워크와 서버 주소를 확인하세요."
    except (KeyError,IndexError,ValueError,TypeError,AttributeError):
        pass
    return False,"서비스 응답 형식이 연결 유형과 일치하지 않습니다."
