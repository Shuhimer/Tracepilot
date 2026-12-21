"""Operator-configured models and worker resources. Only labels reach the browser."""
from .i18n import tr
import json
import os
from .connections import AUTH_HEADERS,credential
from .user_skills import enabled_labels
from urllib.parse import urlsplit

models = json.loads(os.getenv("MODELS_JSON", "{}"))
packages = json.loads(os.getenv("PI_PACKAGES_JSON", "{}"))
servers = json.loads(os.getenv("MCP_SERVERS_JSON", "{}"))


agents = json.loads(os.getenv("A2A_AGENTS_JSON", "{}"))
for entry in agents.values():
    if entry.get("transport","jsonrpc") not in ("jsonrpc","stream") or entry.get("auth_header","Authorization") not in AUTH_HEADERS:
        raise ValueError("Invalid A2A transport or authentication header")
    url=urlsplit(entry["url"])
    if url.scheme not in ("http","https") or not url.hostname or url.username or url.password:
        raise ValueError("A2A agents require a configured HTTP(S) JSON-RPC endpoint")
    if entry.get("key_env") and not os.getenv(entry["key_env"]):
        raise ValueError("Missing A2A credential environment variable")

for entry in servers.values():
    config=entry["config"]
    if config.get("url") and config.get("type","http") in ("http","streamable-http","sse"):
        dest=urlsplit(config["url"])
        if dest.scheme not in ("https","http") or not dest.hostname or dest.username or dest.password or "command" in config:
            raise ValueError("Invalid MCP HTTP endpoint")
        continue
    if not isinstance(config.get("command"),str) or "url" in config or config.get("type","stdio")!="stdio":
        raise ValueError("MCP_SERVERS_JSON requires a worker-local stdio command")


def choices():
    return {group:{key:entry.get("label",key) for key,entry in entries.items()}
            for group,entries in (("models",models),("packages",packages),("servers",servers),("agents",agents))}


def organization_resources(c, owner):
    row = c.execute("""SELECT q.allowed FROM organization_member m
                       JOIN organization_quota q ON q.id=m.organization_id
                       WHERE m.owner_id=%s""", (owner,)).fetchone()
    return row["allowed"] if row else {}


def available(c,owner,storage=None):
    labels=choices()
    labels["agent_names"]=labels["agents"].copy()
    labels["skills"]=enabled_labels(c,owner)
    defaults={"model":os.environ.get("MODEL_ID",tr('Default model')),"servers":[],"agents":[],"skills":list(labels["skills"])}
    rows=c.execute("""SELECT id,kind,label,is_default,owner_id FROM runtime_connection
        WHERE owner_id IS NULL OR owner_id=%s ORDER BY label,id""",(owner,)).fetchall()
    for row in rows:
        group=row["kind"]
        labels[group][row["id"]]=row["label"]+(tr(' · Personal') if row["owner_id"] else tr(' · Shared'))
        if group=="agents": labels["agent_names"][row["id"]]=row["label"]
        if row["is_default"]:
            if group=="models": defaults["model"]=row["label"]
            else: defaults[group].append(row["id"])
    allowed = organization_resources(c, owner)
    if storage:
        for role in c.execute("""SELECT p.id,p.name,p.model FROM project_agent p JOIN workspace_access w
                ON w.storage_id=p.storage_id WHERE p.storage_id=%s AND w.member_id=%s
                AND w.role IN ('owner','admin','editor') ORDER BY p.name""",(storage,owner)):
            if "models" in allowed and (role["model"] or "@default") not in allowed["models"]:
                continue
            labels["agents"][role["id"]]=role["name"]+" · "+tr("Project team")
            labels["agent_names"][role["id"]]=role["name"]
    for category in ("models", "servers", "agents", "packages"):
        if category not in allowed:
            continue
        permitted = set(allowed[category])
        labels[category] = {key: label for key, label in labels[category].items() if key in permitted}
        if category == "models":
            default = next((r["id"] for r in rows if r["kind"] == "models" and r["is_default"]), "@default")
            labels["default_allowed"] = default in permitted
        elif category in ("servers", "agents"):
            defaults[category] = [key for key in defaults[category] if key in permitted]
            if category == "agents":
                labels["agent_names"] = {key: label for key, label in labels["agent_names"].items()
                                         if key in permitted}
    return labels,defaults


def entry(settings,group,key):
    saved=settings.get("connections",{})
    return saved[key] if key in saved else group[key]


def model(settings):
    key=settings.get("model")
    if key:
        item=entry(settings,models,key)
        return item["id"],item["url"],credential(item)
    return os.environ["MODEL_ID"],os.environ["MODEL_URL"],os.environ["MODEL_KEY"]


def worker_settings(settings, c=None):
    mcp={}
    for key in settings.get("servers",[]):
        item=entry(settings,servers,key)
        config=dict(item["config"])
        if config.get("url"):
            mcp[key]={"type":"sse" if config.get("type")=="sse" else "http","exposure":config.get("exposure","direct")}
            continue
        if item.get("token"): config["env"]={"MCP_TOKEN":credential(item)}
        mcp[key]=config
    key=settings.get("model")
    vision=(entry(settings,models,key).get("image_input") is True if key
            else os.getenv("MODEL_IMAGE_INPUT","").lower()=="true")
    if not key and c is not None:
        override = c.execute("SELECT model_image_input FROM system_settings WHERE singleton").fetchone()["model_image_input"]
        if override is not None:
            vision = override
    skills=settings.get("skill_snapshot",[{
        "name":"workspace-reports",
        "description":"Create downloadable HTML or Markdown reports and interactive report previews in the web workspace.",
    }])
    selected_agents={}
    for agent in settings.get("agents",[]):
        role=settings.get("project_roles",{}).get(agent)
        if role:
            selected_agents[agent]=role["label"]
        elif agent in agents or agent in settings.get("connections",{}):
            selected_agents[agent]=entry(settings,agents,agent).get("label",agent)
    return {"model":model(settings)[0],"image_input":vision,"language":settings.get("language", "en"),
            "agents":selected_agents,
            "packages":[packages[key]["path"] for key in settings.get("packages",[])],"servers":mcp,
            "skills":skills}
