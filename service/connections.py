"""Saved connections and transport for user-supplied HTTP(S) endpoints."""
from .i18n import tr
from .connection_policy import permissions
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
from urllib3 import HTTPConnectionPool, HTTPSConnectionPool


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
    if peer.get("auth")=="oauth":
        # The saved token is the client secret here. Only the user's own access token is sent.
        return {"Authorization":"Bearer "+peer["access"]} if peer.get("access") else {}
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
        allowed={"type","exposure"} | ({"command","args"} if transport=="stdio" else {"url","authHeader","clientId","scopes"})
        if agent: allowed={"type","url","authHeader","capability","messageArgument"}
        if set(cfg)-allowed: raise ValueError()
        fields=form.copy()
        for key in ("command","argument","args","url","auth_header","exposure","capability","message_argument","oauth_client_id","oauth_scopes"):
            fields.poplist(key)
        if transport=="streamable-http": transport="http"
        if transport not in (("jsonrpc","stream") if agent else ("stdio","http","sse")): raise ValueError()
        fields["transport"]=transport
        for key,target in (("command","command"),("url","url"),("authHeader","auth_header"),("exposure","exposure"),("clientId","oauth_client_id"),("scopes","oauth_scopes"),("capability","capability"),("messageArgument","message_argument")):
            if key in cfg:
                if not isinstance(cfg[key],str): raise ValueError()
                fields[target]=cfg[key]
        fields["args"]=json.dumps(cfg.get("args",[]))
        return fields
    except (ValueError,KeyError,TypeError):
        abort(400,description=tr('Check the JSON transport and fields. Enter the credential in its separate field.'))


def origin(url, *, bare=False):
    target=urlsplit(url)
    if (target.scheme not in ("http","https") or not target.hostname or target.username is not None
            or target.port==0 or target.netloc.endswith(":") or "#" in url
            or any(c in target.netloc for c in "*%\\") or any(c.isspace() for c in target.netloc)
            or (bare and (target.path or "?" in url or not url.isprintable()))):
        raise ValueError("Invalid HTTP origin")
    host=target.hostname
    authority=f"[{host}]" if ":" in host else host
    if target.port is not None: authority+=f":{target.port}"
    if authority!=target.netloc.lower(): raise ValueError("Invalid HTTP authority")
    return target.scheme,host,target.port or (443 if target.scheme=="https" else 80)


def form_config(form, kind, personal, previous, *, connection=None):
    if (kind=="servers" and "mcp_json" in form) or (kind=="agents" and "a2a_json" in form):
        form=connection_json_fields(form,kind)
    transport=form.get("transport","jsonrpc" if kind=="agents" else "stdio")
    if kind=="agents" and transport not in ("jsonrpc","stream"): abort(400)
    if kind=="servers" and transport not in ("stdio","http","sse"): abort(400)
    stdio=kind=="servers" and transport=="stdio"
    if stdio:
        cmd=form.get("command","").strip()
        try: args=form.getlist("argument") if "argument" in form else json.loads(form.get("args","").strip() or "[]")
        except ValueError: abort(400,description=tr('Enter MCP arguments as a JSON array of strings.'))
        if not cmd or not isinstance(args,list) or not all(isinstance(a,str) for a in args): abort(400)
        config={"config":{"command":cmd,"args":args,"exposure":"direct"}}
    else:
        url=form.get("url","").strip()
        try:
            destination=origin(url)
            if personal and kind=="models" and destination[0]!="https": raise ValueError()
        except ValueError:
            if kind!="models" or not personal:
                abort(400,description=tr('Enter an HTTP or HTTPS endpoint without embedded credentials or a fragment.'))
            abort(400,description=tr('Check the endpoint address. Personal models require a public HTTPS address.'))
        config={"url":url}
        if kind=="servers": config={"config":{"type":transport,"url":url,"exposure":"direct"}}
        if kind=="agents":
            if transport=="stream": config["transport"]=transport
            capability=form.get("capability","").strip()
            argument=form.get("message_argument","").strip()
            if (capability and transport!="jsonrpc") or (argument and not capability) or max(len(capability),len(argument))>128:
                abort(400,description=tr('Capability calls require a single response and a name of at most 128 characters.'))
            if capability: config["capability"]=capability
            if argument: config["message_argument"]=argument
        if kind=="models":
            model=form.get("model_id","").strip()
            if not model: abort(400,description=tr('A model ID is required.'))
            config["id"]=model
            if form.get("image_input"): config["image_input"]=True
    if kind=="servers":
        exposure=form.get("exposure","direct")
        if exposure not in ("direct","deferred","codemode"): abort(400)
        config["config"]["exposure"]=exposure
    if kind in ("servers","agents"):
        header=form.get("auth_header","Authorization")
        if header=="OAuth" and kind=="servers" and not stdio:
            client,scopes=(form.get(name,"").strip() for name in ("oauth_client_id","oauth_scopes"))
            if not all(value.isascii() and value.isprintable() and len(value)<=500 for value in (client,scopes)): abort(400)
            config["auth"]="oauth"
            config["oauth"]={key:value for key,value in (("client_id",client),("scopes",scopes)) if value}
            header="Authorization"
        if header not in AUTH_HEADERS: abort(400)
        if not stdio and header!="Authorization": config["auth_header"]=header
    token=form.get("token","")
    if kind in ("servers","agents") and ("\n" in token or "\r" in token): abort(400)
    if token and stdio and not personal: abort(400,description=tr('Shared stdio commands run in user workers, so shared secrets cannot be passed to them.'))
    if token: config["token"]=cipher().encrypt(token.encode()).decode()
    elif previous.get("token") and not form.get("clear_token"):
        old_target=previous.get("config",previous)
        new_target=config.get("config",config)
        fields=("url","command","args")
        if any(old_target.get(k)!=new_target.get(k) for k in fields) or previous.get("auth_header")!=config.get("auth_header") or previous.get("auth")!=config.get("auth"):
            abort(400,description=tr('To change the destination or authentication header, re-enter the credential or choose to remove the saved token.'))
        config["token"]=previous["token"]
    if personal and not stdio and destination[0]=="http":
        http, _, credentials = permissions(destination, connection)
        if not http:
            abort(400,description=tr('Personal HTTP connections are disabled. Use HTTPS.'))
        if config.get("token") and not credentials:
            abort(400,description=tr('Use HTTPS for credentials unless an administrator has approved this HTTP origin.'))
    return config


EMBEDDED_IPV4=(ipaddress.ip_network("::/96"),ipaddress.ip_network("64:ff9b::/96"))


def public_address(ip):
    """A routable unicast address whose embedded IPv4 address, if any, is public too.

    IPv4-compatible (::/96) and NAT64 (64:ff9b::/96) addresses look global to the
    standard library, but a NAT64 gateway delivers them to the embedded IPv4 address,
    for example 64:ff9b::a9fe:a9fe to the link-local metadata address."""
    if not ip.is_global or ip.is_multicast:
        return False
    if ip.version==6:
        if ip.ipv4_mapped is not None:
            return public_address(ip.ipv4_mapped)
        if any(ip in network for network in EMBEDDED_IPV4):
            return public_address(ipaddress.IPv4Address(int(ip)&0xFFFFFFFF))
        if ip.is_site_local or ip.sixtofour is not None: return False
    return not ip.is_reserved


PRIVATE_NETWORKS=tuple(map(ipaddress.ip_network,("10.0.0.0/8","172.16.0.0/12","192.168.0.0/16","fc00::/7")))


class EndpointBlocked(requests.ConnectionError):
    def explanation(self):
        return tr('This address is blocked. For a private service, ask the administrator to check the allowed scheme, host and port.')


def allowed_address(ip, private):
    return public_address(ip) or (private and any(ip in network for network in PRIVATE_NETWORKS))


def resolve_address(host, port, private):
    try:
        records = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise requests.ConnectionError("Endpoint DNS lookup failed") from exc
    ips = [ipaddress.ip_address(record[4][0]) for record in records]
    if not ips or not all(allowed_address(ip, private) for ip in ips):
        raise EndpointBlocked("Personal endpoint requires a public IP")
    return str(ips[0])


class PinnedEndpoint(requests.adapters.HTTPAdapter):
    """Use the validated IP for the connection while verifying TLS for the hostname."""
    def __init__(self,destination,private,credentials):
        super().__init__()
        self.destination=destination
        self.private=private
        self.credentials=credentials

    def get_connection_with_tls_context(self, request, verify, proxies=None, cert=None):
        if origin(request.url)!=self.destination: raise requests.ConnectionError("Endpoint origin changed")
        scheme,host,port=self.destination
        if scheme=="http" and not self.credentials and any(name in request.headers for name in AUTH_HEADERS):
            raise requests.ConnectionError("HTTPS required for credentials")
        ip=resolve_address(host,port,self.private)
        request.headers["Host"]=urlsplit(request.url).netloc
        if scheme=="http": return HTTPConnectionPool(ip,port)
        return HTTPSConnectionPool(ip,port,assert_hostname=host,server_hostname=host)


def post(entry, url, **kwargs):
    return endpoint_request(entry,"POST",url,model=True,**kwargs)


def endpoint_request(entry,method,url,*,model=False,**kwargs):
    if not entry.get("personal"):
        return requests.request(method,url,allow_redirects=False,**kwargs)
    try: destination=origin(url)
    except ValueError as exc: raise requests.ConnectionError("Invalid endpoint") from exc
    http, private, credentials = (False,False,False) if model else permissions(destination)
    if destination[0]=="http" and (not http or (not credentials and (entry.get("token") or entry.get("key_env") or entry.get("access")))):
        raise EndpointBlocked("HTTPS required")
    with requests.Session() as session:
        session.trust_env=False
        adapter=PinnedEndpoint(destination,private,credentials)
        session.mount("https://",adapter)
        session.mount("http://",adapter)
        return session.request(method,url,allow_redirects=False,**kwargs)


def same_config(a,b):
    return ({k:v for k,v in a.items() if k!="token"}=={k:v for k,v in b.items() if k!="token"}
            and hmac.compare_digest(credential(a).encode(),credential(b).encode()))


def test_http(kind,config,personal):
    if kind=="agents":
        from .a2a_client import AgentError,send
        try: result=send({**config,"personal":personal},"Connection test. Reply OK.")
        except AgentError as error: return False,str(error)
        if result["state"]=="auth-required": return False,tr('The remote agent requires additional authentication.')
        return True,tr('Connection test succeeded')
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
                return False,tr("The service returned HTTP {code}. Check the address and credentials.").format(code=upstream.status_code)
            raw=bytearray()
            for chunk in upstream.iter_content(8192):
                raw.extend(chunk)
                if len(raw)>512000: return False,tr('The test response is too large.')
            result=json.loads(raw)
        ok=result["choices"][0]["message"].get("role")=="assistant"
        if ok: return True,tr('Connection test succeeded')
    except (OSError,requests.RequestException):
        return False,tr('Unable to connect. Check the network and server address.')
    except (KeyError,IndexError,ValueError,TypeError,AttributeError):
        pass
    return False,tr('The service response format does not match the connection type.')
