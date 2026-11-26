"""Operator-configured models and worker resources. Only labels reach the browser."""
import json
import os

models = json.loads(os.getenv("MODELS_JSON", "{}"))
packages = json.loads(os.getenv("PI_PACKAGES_JSON", "{}"))
servers = json.loads(os.getenv("MCP_SERVERS_JSON", "{}"))


for entry in servers.values():
    config=entry["config"]
    if not isinstance(config.get("command"),str) or "url" in config or config.get("type","stdio")!="stdio":
        raise ValueError("MCP_SERVERS_JSON requires a worker-local stdio command")


def choices():
    return {group:{key:entry.get("label",key) for key,entry in entries.items()}
            for group,entries in (("models",models),("packages",packages),("servers",servers))}


def model(settings):
    key = settings.get("model")
    if key:
        entry = models[key]
        return entry["id"],entry["url"],os.environ[entry["key_env"]]
    return os.environ["MODEL_ID"],os.environ["MODEL_URL"],os.environ["MODEL_KEY"]


def worker_settings(settings):
    chosen = settings.get("packages",[])
    return {"model":model(settings)[0],
            "packages":[packages[key]["path"] for key in chosen],
            "servers":{key:servers[key]["config"] for key in settings.get("servers",[])}}
