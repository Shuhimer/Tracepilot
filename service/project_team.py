"""Workspace-scoped roles. Keep credentials and model requests on the web side."""
import json

from flask import abort, g, redirect, render_template, request, url_for
import requests

from . import catalog, connections
from .a2a_client import AgentError
from .i18n import tr
from .authorization import accessible_storage, permits, audit
from .db import db
from .model_usage import StreamUsage


def shared_models(c):
    options = {key:value.get("label",key) for key,value in catalog.models.items()}
    options.update({r["id"]:r["label"] for r in c.execute(
        "SELECT id,label FROM runtime_connection WHERE kind='models' AND owner_id IS NULL")})
    return options


def init_app(app):
    @app.route("/storage/<uuid:sid>/team",methods=["GET","POST"])
    def project_team(sid):
        with db() as c:
            store=accessible_storage(c,sid,edit=True,lock=request.method=="POST")
            manager=permits(store["role"],"manage")
            models=shared_models(c)
            if request.method=="POST":
                action=request.form["action"]
                if not manager and action!="install":
                    abort(403)
                if action=="add":
                    name=request.form["name"].strip()
                    instructions=request.form["instructions"].strip()
                    model=request.form["model"]
                    if not (0<len(name)<=50 and name.isprintable() and 0<len(instructions)<=4000
                            and "\x00" not in instructions and (not model or model in models)):
                        abort(400)
                    if c.execute("SELECT count(*) n FROM project_agent WHERE storage_id=%s",(sid,)).fetchone()["n"]>=16:
                        abort(409)
                    created=c.execute("""INSERT INTO project_agent(storage_id,name,instructions,model)
                        VALUES(%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING id""",
                        (sid,name,instructions,model)).fetchone()
                    if not created:
                        abort(409)
                    audit(c,sid,"project_role_added",created["id"],name=name)
                elif action=="remove":
                    removed=c.execute("DELETE FROM project_agent WHERE storage_id=%s AND id=%s RETURNING name",
                                      (sid,request.form["id"])).fetchone()
                    if not removed:
                        abort(404)
                    audit(c,sid,"project_role_removed",request.form["id"],name=removed["name"])
                elif action=="pin":
                    c.execute("""INSERT INTO project_skill SELECT %s,id FROM skill_release
                        WHERE id::text=%s AND state='approved' ON CONFLICT DO NOTHING""",(sid,request.form["id"]))
                elif action=="unpin":
                    c.execute("DELETE FROM project_skill WHERE storage_id=%s AND release_id::text=%s",
                              (sid,request.form["id"]))
                elif action=="install":
                    if not c.execute("""INSERT INTO personal_skill(owner_id,name,description,body,enabled)
                        SELECT %s,r.name,r.description,r.body,false FROM skill_release r
                        JOIN project_skill p ON r.id=p.release_id WHERE p.storage_id=%s AND r.id::text=%s
                        AND r.state='approved' ON CONFLICT DO NOTHING RETURNING name""",
                        (g.owner,sid,request.form["id"])).fetchone():
                        abort(409)
                    return redirect(url_for("manage_skills"),303)
                else:
                    abort(400)
                return redirect(url_for("project_team",sid=sid),303)
            roles=c.execute("SELECT * FROM project_agent WHERE storage_id=%s ORDER BY name",(sid,)).fetchall()
            skills=c.execute("""SELECT r.*,p.release_id IS NOT NULL AS pinned FROM skill_release r
                LEFT JOIN project_skill p ON r.id=p.release_id AND p.storage_id=%s
                WHERE state='approved' AND (%s OR p.release_id IS NOT NULL) ORDER BY name""",(sid,manager)).fetchall()
        return render_template("project_team.html",store=store,roles=roles,skills=skills,models=models,manager=manager)


def prepare(c,rid,target,role,number):
    # Recheck after dequeue. Removing a role or its shared model blocks further calls.
    row=c.execute("""SELECT s.owner_id FROM analysis_run r JOIN analysis_session s ON s.id=r.session_id
        JOIN project_agent p ON p.storage_id=s.storage_id WHERE r.id=%s AND p.id=%s""",(rid,target)).fetchone()
    if not row:
        abort(403)
    policy=catalog.organization_resources(c,row["owner_id"])
    key=role["model"]
    if ("models" in policy and (key or "@default") not in policy["models"] or
        "agents" in policy and target not in policy["agents"]):
        abort(403)
    saved=c.execute("""SELECT config FROM runtime_connection WHERE id=%s AND owner_id IS NULL
        AND kind='models'""",(key,)).fetchone()
    if key and not saved and key not in catalog.models:
        abort(403)
    model,url,secret=catalog.model({"model":key,"connections":{key:saved["config"]} if saved else {}})
    c.execute("""INSERT INTO model_call_usage(run_id,call_number,model_connection,model_id)
        VALUES (%s,%s,%s,%s)""",(rid,number,key or "default",model))
    return model,url,secret


def delegate(rid,number,selected,role,message):
    model,url,secret=selected
    payload={"model":model,"messages":[{"role":"system","content":role["instructions"]},
             {"role":"user","content":message}],"stream":False}
    headers={"Authorization":"Bearer "+secret} if secret else {}
    try:
        with connections.post({},url,headers=headers,json=payload,stream=True,timeout=(5,40)) as response:
            if response.status_code in (401,403):
                raise AgentError(tr("The role's model refused the request. Ask an administrator to check the model connection."),"auth")
            if response.status_code==429:
                raise AgentError(tr("The role's model reached its request limit. Try again later."),"limit")
            if response.status_code!=200:
                raise AgentError(tr("The model server returned HTTP {code}. ").format(code=response.status_code).strip(),"http")
            data=bytearray()
            for part in response.iter_content(32768):
                data.extend(part)
                if len(data)>1048576:
                    raise ValueError()
        result=json.loads(data)["choices"][0]["message"]["content"]
        if not isinstance(result,str):
            raise ValueError()
    except requests.Timeout as error:
        raise AgentError(tr("The role's model did not answer in time. Ask for a smaller task or try again later."),"timeout") from error
    except (requests.RequestException,OSError) as error:
        raise AgentError(tr("Unable to connect to the role's model."),"unreachable") from error
    except (ValueError,KeyError,IndexError,TypeError,RecursionError) as error:
        raise AgentError(tr("The role's model returned an invalid or oversized response."),"format") from error
    usage=StreamUsage()
    usage.observe(data)
    with db() as c:
        c.execute("""UPDATE model_call_usage SET prompt_tokens=%s,cached_tokens=%s,output_tokens=%s
            WHERE run_id=%s AND call_number=%s""",
            (usage.prompt_tokens,usage.cached_tokens,usage.output_tokens,rid,number))
    return {"state":"completed","text":result[:16000]}
