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


def apply_defaults(c,owner,storage,labels,initial,personal):
    """Personal choice, then project setting, then the connection's own setting."""
    base=dict(initial)
    if storage:
        project=c.execute("SELECT connections FROM project_preference WHERE storage_id=%s",(storage,)).fetchone()
        if project and project["connections"] is not None:
            base.update({key:key in project["connections"] for key in base if key not in personal})
    chosen=base.copy()
    if storage:
        for row in c.execute("""SELECT connection_id,enabled FROM connection_preference
                WHERE owner_id=%s AND storage_id=%s""",(owner,storage)):
            if row["connection_id"] in chosen: chosen[row["connection_id"]]=row["enabled"]
    return base,{group:[key for key in labels[group] if chosen.get(key)] for group in ("servers","agents")}


def save_defaults(c,owner,storage,settings):
    """Remember a selection for new chats without freezing unchanged project settings."""
    _,defaults=available(c,owner,storage)
    selected={*settings["servers"],*settings["agents"]}
    for key,enabled in defaults["connection_base"].items():
        if (key in selected)==enabled:
            c.execute("DELETE FROM connection_preference WHERE owner_id=%s AND storage_id=%s AND connection_id=%s",
                      (owner,storage,key))
        else:
            c.execute("""INSERT INTO connection_preference VALUES (%s,%s,%s,%s)
                ON CONFLICT(owner_id,storage_id,connection_id) DO UPDATE SET enabled=excluded.enabled""",
                (owner,storage,key,not enabled))


def project_connections(c,storage):
    """Shared connections and project roles whose default a project can set."""
    options={key:entry.get("label",key) for entries in (servers,agents) for key,entry in entries.items()}
    options.update({row["id"]:row["label"] for row in c.execute("""SELECT id,label FROM runtime_connection
        WHERE owner_id IS NULL AND kind IN ('servers','agents')
        UNION ALL SELECT id,name FROM project_agent WHERE storage_id=%s ORDER BY 2""",(storage,))})
    return options


def available(c,owner,storage=None):
    from . import mcp_oauth
    labels=choices()
    labels["agent_names"]=labels["agents"].copy()
    labels["connection_names"]={**labels["servers"],**labels["agents"]}
    labels["skills"]=enabled_labels(c,owner,storage)
    defaults={"model":os.environ.get("MODEL_ID",tr('Default model')),"servers":[],"agents":[],"skills":list(labels["skills"])}
    initial={key:entry.get("new_chats",True) is not False
             for entries in (servers,agents) for key,entry in entries.items()}
    personal=set()
    rows=c.execute("""SELECT id,kind,label,is_default,new_chats,owner_id FROM runtime_connection
        WHERE owner_id IS NULL OR owner_id=%s ORDER BY label,id""",(owner,)).fetchall()
    logins=mcp_oauth.states(c,owner)
    labels["logins"]={key:row["state"] for key,row in logins.items()}
    for row in rows:
        group=row["kind"]
        labels[group][row["id"]]=row["label"]+(tr(' · Personal') if row["owner_id"] else tr(' · Shared'))
        labels["connection_names"][row["id"]]=row["label"]
        if group=="agents": labels["agent_names"][row["id"]]=row["label"]
        if group!="models":
            # An unconnected sign-in would only fail, so it is never selected by default.
            initial[row["id"]]=row["new_chats"] and logins.get(row["id"],{}).get("state")!="missing"
            if row["owner_id"]: personal.add(row["id"])
        elif row["is_default"]: defaults["model"]=row["label"]
    allowed = organization_resources(c, owner)
    if storage:
        for role in c.execute("""SELECT p.id,p.name,p.model FROM project_agent p JOIN workspace_access w
                ON w.storage_id=p.storage_id WHERE p.storage_id=%s AND w.member_id=%s
                AND w.role IN ('owner','admin','editor') ORDER BY p.name""",(storage,owner)):
            if "models" in allowed and (role["model"] or "@default") not in allowed["models"]:
                continue
            labels["agents"][role["id"]]=role["name"]+" · "+tr("Project team")
            labels["agent_names"][role["id"]]=labels["connection_names"][role["id"]]=role["name"]
            initial[role["id"]]=True
    for category in ("models", "servers", "agents", "packages"):
        if category not in allowed:
            continue
        permitted = set(allowed[category])
        labels[category] = {key: label for key, label in labels[category].items() if key in permitted}
        if category == "models":
            default = next((r["id"] for r in rows if r["kind"] == "models" and r["is_default"]), "@default")
            labels["default_allowed"] = default in permitted
        elif category == "agents":
            labels["agent_names"] = {key: label for key, label in labels["agent_names"].items()
                                     if key in permitted}
    initial={key:value for key,value in initial.items() if key in labels["servers"] or key in labels["agents"]}
    defaults["connection_base"],chosen=apply_defaults(c,owner,storage,labels,initial,personal)
    defaults.update(chosen)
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
        # The display name lets the model match an @mcp mention to its server.
        config.setdefault("description",item.get("label",key))
        blocked=[row["name"] for row in c.execute("""SELECT name FROM connection_tool
            WHERE connection_id=%s AND permission='block'""",(key,))] if c is not None else []
        if config.get("url"):
            mcp[key]={"type":"sse" if config.get("type")=="sse" else "http","exposure":config.get("exposure","direct"),
                      "description":config["description"]}
        elif item.get("token"): config["env"]={"MCP_TOKEN":credential(item)}
        mcp.setdefault(key,config)
        if blocked: mcp[key]["toolExposure"]={name:"hidden" for name in blocked}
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
