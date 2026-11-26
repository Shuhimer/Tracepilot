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


def form_config(form, kind, personal, previous):
    if kind=="servers":
        cmd=form.get("command","").strip()
        try: args=json.loads(form.get("args","").strip() or "[]")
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
        if kind=="models":
            model=form.get("model_id","").strip()
            if not model: abort(400,description="모델 ID가 필요합니다.")
            config["id"]=model
    token=form.get("token","")
    if token and kind=="servers" and not personal: abort(400,description="공용 stdio 명령은 사용자 워커에서 실행되므로 공용 비밀을 전달할 수 없습니다.")
    if token: config["token"]=cipher().encrypt(token.encode()).decode()
    elif previous.get("token") and not form.get("clear_token"): config["token"]=previous["token"]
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
    if not entry.get("personal"):
        return requests.post(url,allow_redirects=False,**kwargs)
    if urlsplit(url).scheme!="https": raise requests.ConnectionError("HTTPS required")
    with requests.Session() as session:
        session.trust_env=False
        session.mount("https://",PublicHTTPS())
        return session.post(url,allow_redirects=False,**kwargs)
