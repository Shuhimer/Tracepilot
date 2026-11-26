"""Operator-configured models and worker resources. Only labels reach the browser."""
import json
import os
from urllib.parse import urlsplit

models = json.loads(os.getenv("MODELS_JSON", "{}"))
packages = json.loads(os.getenv("PI_PACKAGES_JSON", "{}"))
servers = json.loads(os.getenv("MCP_SERVERS_JSON", "{}"))


agents = json.loads(os.getenv("A2A_AGENTS_JSON", "{}"))
for entry in agents.values():
    url=urlsplit(entry["url"])
    if url.scheme not in ("http","https") or not url.hostname or url.username or url.password:
        raise ValueError("A2A agents require a configured HTTP(S) JSON-RPC endpoint")
    if entry.get("key_env") and not os.getenv(entry["key_env"]):
        raise ValueError("Missing A2A credential environment variable")

for entry in servers.values():
    config=entry["config"]
    if not isinstance(config.get("command"),str) or "url" in config or config.get("type","stdio")!="stdio":
        raise ValueError("MCP_SERVERS_JSON requires a worker-local stdio command")


def choices():
    return {group:{key:entry.get("label",key) for key,entry in entries.items()}
            for group,entries in (("models",models),("packages",packages),("servers",servers),("agents",agents))}


def model(settings):
    key = settings.get("model")
    if key:
        entry = models[key]
        return entry["id"],entry["url"],os.environ[entry["key_env"]]
    return os.environ["MODEL_ID"],os.environ["MODEL_URL"],os.environ["MODEL_KEY"]


def worker_settings(settings):
    chosen = settings.get("packages",[])
    return {"model":model(settings)[0],
            "agents":{key:agents[key].get("label",key) for key in settings.get("agents",[])},
            "packages":[packages[key]["path"] for key in chosen],
            "servers":{key:servers[key]["config"] for key in settings.get("servers",[])}}
