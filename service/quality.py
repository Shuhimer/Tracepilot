"""Answer ratings, samples with known results and comparisons of two settings."""
from io import BytesIO
import base64
import json
from pathlib import Path
import re
from statistics import median
from uuid import uuid4

from flask import abort, current_app, g, redirect, render_template, request, url_for
from psycopg.types.json import Jsonb

from . import blobs, catalog, run_modes, skill_files
from .authorization import require_site_admin
from .db import db
from .i18n import get_language, tr

SCALES = {"만": 10**4, "억": 10**8, "천": 10**3, "万": 10**4, "億": 10**8, "千": 10**3,
          "k": 10**3, "m": 10**6, "b": 10**9, "thousand": 10**3, "million": 10**6, "billion": 10**9}
NUMBER = re.compile(r"(?<![\w.,])([-+−]?)[₩$€¥]?(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?(?:\s?(만|억|천|万|億|千|thousand|million|billion|[kmb])(?![a-z]))?", re.I)
EXPECTED = re.compile(r"([-+]?[\d,]*\.?\d+)\s*%?(?:\s*±\s*([\d.]+)\s*(%?))?")


def numbers(text):
    for match in NUMBER.finditer(text):
        value = float(match[2].replace(",", "") + (match[3] or ""))
        yield (-value if match[1] in ("-", "−") else value) * SCALES.get((match[4] or "").lower(), 1)


LARGE = re.compile(r"(?:([\d,.]+)\s*[억億]\s*)?([\d,]+)\s*[만万]\s*([\d,]+)?")


def compound(text):
    """Amounts such as 1억 2,000만 or 430만 5,000."""
    for high, middle, low in LARGE.findall(text):
        try:
            yield (float(high.replace(",", "") or 0) * 10**8 + float(middle.replace(",", "") or 0) * 10**4
                   + float(low.replace(",", "") or 0))
        except ValueError:
            continue


def grade(expected, answer):
    """Every line must appear: a number within its tolerance, or a text without regard to case."""
    answer = answer or ""
    plain = " ".join(re.sub(r"[*_`]", "", answer).casefold().split())
    found = [*numbers(re.sub(r"[*_`]", "", answer)), *compound(re.sub(r"[*_`]", "", answer))]
    missing = []
    for line in filter(None, (part.strip() for part in expected.splitlines())):
        match = EXPECTED.fullmatch(line)
        if match:
            value = float(match[1].replace(",", ""))
            decimals = len(match[1].partition(".")[2])
            # "37.5" also accepts 37.54, but a whole number must match exactly.
            tolerance = float(match[2]) if match[2] else 0.499 * 10 ** -decimals if decimals else 0
            if match[3]:
                tolerance = abs(value) * tolerance / 100
            # A decrease may be written as "fell by 5%".
            if any(abs(number-value) <= tolerance + 1e-9 or value < 0 and abs(number+value) <= tolerance + 1e-9 for number in found):
                continue
        elif " ".join(line.casefold().split()) in plain:
            continue
        missing.append(line)
    return missing


def expected_field(value):
    value = "\n".join(line.strip() for line in value.splitlines() if line.strip())
    if not value or len(value) > 2000 or "\0" in value:
        abort(400, description=tr("Enter at least one expected value."))
    return value


def place_files(c, storage, bundle, folder=""):
    """Copy sample files into a new workspace that this transaction created."""
    for item in skill_files.contents(c, bundle):
        data, key = base64.b64decode(item["content"]), uuid4()
        path = folder + item["path"]
        try:
            blobs.put(storage, key, BytesIO(data))
        except Exception:
            current_app.logger.exception("Could not copy a sample file")
            raise
        c.execute("INSERT INTO workspace_blob_name VALUES (%s,%s,%s)", (storage, key, path))
        c.execute("INSERT INTO workspace_file VALUES (%s,%s,%s,NULL,%s)", (storage, path, key, len(data)))


def workspace(c, name):
    return c.execute("INSERT INTO personal_storage(owner_id,name) VALUES (%s,%s) RETURNING id", (g.owner, name[:100])).fetchone()["id"]


OUTCOME = """SELECT r.status,r.answer,r.failure_reason,extract(epoch FROM r.finished_at-r.started_at)::integer AS seconds,
    (SELECT count(*) FROM model_call_usage u WHERE u.run_id=r.id) AS calls,
    (SELECT CASE WHEN count(*)=count(p.model_id) THEN sum((greatest(0,u.prompt_tokens-coalesce(u.cached_tokens,0))*p.input_rate
        +least(u.prompt_tokens,coalesce(u.cached_tokens,0))*p.cached_rate+u.output_tokens*p.output_rate)*0.000001)::float END
        FROM model_call_usage u LEFT JOIN model_price p USING (model_id) WHERE u.run_id=r.id) AS cost
    FROM analysis_run r WHERE r.id=%s"""


def collect(c, evaluation):
    """Keep each finished outcome, so the comparison remains after its chats expire."""
    rows = c.execute("""SELECT * FROM quality_result WHERE evaluation_id=%s ORDER BY position,side""", (evaluation,)).fetchall()
    for row in rows:
        if row["outcome"]:
            continue
        run = c.execute(OUTCOME, (row["run_id"],)).fetchone() if row["run_id"] else None
        if run is None:
            row["outcome"] = {"status": "missing", "missing": []}
        elif run["status"] in ("queued", "running"):
            row["outcome"] = {"status": run["status"]}
            continue
        else:
            missing = grade(row["expected"], run["answer"]) if run["status"] == "succeeded" else []
            row["outcome"] = {**run, "answer": (run["answer"] or "")[:4000], "missing": missing,
                              "correct": run["status"] == "succeeded" and not missing}
        c.execute("UPDATE quality_result SET outcome=%s WHERE evaluation_id=%s AND position=%s AND side=%s AND outcome IS NULL",
                  (Jsonb(row["outcome"]), evaluation, row["position"], row["side"]))
    return rows


def totals(rows):
    result = []
    for side in (0, 1):
        done = [row["outcome"] for row in rows if row["side"] == side and row["outcome"]["status"] in ("succeeded", "failed", "canceled")]
        seconds = [item["seconds"] for item in done if item.get("seconds") is not None]
        costs = [item.get("cost") for item in done]
        result.append({"done": len(done), "correct": sum(item["correct"] for item in done),
                       "failed": sum(item["status"] != "succeeded" for item in done),
                       "seconds": round(median(seconds)) if seconds else None,
                       "cost": sum(costs) if costs and None not in costs else None})
    return result


def options(c):
    rows = c.execute("SELECT id,label FROM runtime_connection WHERE kind='models' AND owner_id IS NULL ORDER BY label").fetchall()
    return {"models": {**catalog.choices()["models"], **{row["id"]: row["label"] for row in rows}},
            "profiles": {row["id"]: row["name"] for row in c.execute("SELECT id,name FROM runtime_profile WHERE NOT restricted ORDER BY name")},
            "skills": {str(row["id"]): f"{row['title'] or row['name']} v{row['version']}" for row in c.execute(
                "SELECT id,name,title,version FROM skill_release WHERE state='approved' ORDER BY name")}}


def side_settings(choices, prefix):
    value = {key: request.form.get(prefix + key, "") for key in ("model", "effort", "profile", "skill")}
    for key, group in (("model", "models"), ("profile", "profiles"), ("skill", "skills")):
        if value[key] and value[key] not in choices[group]:
            abort(400)
        value[key + "_label"] = choices[group].get(value[key], "")
    value["instructions"] = request.form.get(prefix + "instructions", "").strip()
    if value["effort"] not in ("", "low", "medium", "high") or len(value["instructions"]) > 3000 or "\0" in value["instructions"]:
        abort(400)
    return value


def start(c):
    from .conversation_routes import submit_analysis
    choices = options(c)
    sides = [side_settings(choices, prefix) for prefix in ("a_", "b_")]
    if sides[0] == sides[1]:
        abort(400, description=tr("Change at least one setting to compare."))
    chosen = set(request.form.getlist("sample"))
    samples = [row for row in c.execute("SELECT * FROM quality_sample ORDER BY name,id").fetchall() if str(row["id"]) in chosen]
    if not 1 <= len(samples) <= 30:
        abort(400, description=tr("Select 1 to 30 samples."))
    name = request.form["name"].strip()
    if not 1 <= len(name) <= 80 or not name.isprintable():
        abort(400)
    evaluation = c.execute("INSERT INTO quality_evaluation(created_by,name,sides) VALUES (%s,%s,%s) RETURNING id",
                           (g.owner, name, Jsonb(sides))).fetchone()["id"]
    for index, side in enumerate(sides):
        # One workspace for each side: its instructions and skill apply as in a real project.
        space = workspace(c, f"{tr('Quality')} · {name} · {'AB'[index]}")
        if side["instructions"]:
            c.execute("INSERT INTO project_preference(storage_id,body) VALUES (%s,%s)", (space, side["instructions"]))
        if side["skill"]:
            c.execute("""INSERT INTO project_skill(storage_id,release_id,name,applied)
                SELECT %s,id,name,true FROM skill_release WHERE id::text=%s""", (space, side["skill"]))
        for position, sample in enumerate(samples):
            folder = f"sample-{position+1}/"
            place_files(c, space, sample["bundle"], folder)
            key = uuid4()
            names = c.execute("SELECT name FROM project_skill WHERE storage_id=%s", (space,)).fetchall()
            c.execute("INSERT INTO analysis_session(id,owner_id,storage_id,title,tool_settings) VALUES (%s,%s,%s,%s,%s)",
                      (key, g.owner, space, sample["name"], Jsonb({"model": side["model"], "reasoning_effort": side["effort"],
                       "language": get_language(), "packages": [], "servers": [], "agents": [], "skills": [row["name"] for row in names],
                       **({"runtime_profile": side["profile"]} if side["profile"] else {})})))
            run_modes.select_mode(c, "review")
            submit_analysis(c, key, key, sample["prompt"] + (f"\n\n@{folder.rstrip('/')}" if sample["bundle"] else ""))
            c.execute("""INSERT INTO quality_result(evaluation_id,position,side,name,expected,run_id)
                SELECT %s,%s,%s,%s,%s,id FROM analysis_run WHERE session_id=%s""",
                (evaluation, position, index, sample["name"], sample["expected"], key))
    return evaluation


def add_defaults(c):
    language = get_language()
    for item in json.loads(Path(__file__).with_name("quality_samples.json").read_text()):
        files = [skill_files.checked(path, text.encode()) for path, text in sorted(item["files"].items())]
        c.execute("INSERT INTO quality_sample(name,prompt,expected,bundle) VALUES (%s,%s,%s,%s) ON CONFLICT(name) DO NOTHING",
                  (item["name"].get(language, item["name"]["en"]), item["prompt"].get(language, item["prompt"]["en"]),
                   item["expected"], skill_files.save_bundle(c, files)))


def init_app(app):
    @app.post("/runs/<uuid:rid>/rating")
    def rate_answer(rid):
        helpful = request.form["rating"] == "helpful"
        reason = None if helpful else request.form.get("reason", "other")
        note = request.form.get("note", "").strip()
        if request.form["rating"] not in ("helpful", "wrong") or len(note) > 1000 or "\0" in note or reason not in (
                None, "number", "missing", "misunderstood", "format", "other"):
            abort(400)
        with db() as c:
            run = c.execute("""SELECT r.session_id FROM analysis_run r JOIN authorized_session a ON a.id=r.session_id
                WHERE r.id=%s AND a.owner_id=%s AND a.expires_at>now() AND r.status='succeeded' AND NOT r.inherited
                AND NOT r.access_revoked""", (rid, g.owner)).fetchone()
            if not run:
                abort(404)
            c.execute("""INSERT INTO answer_rating(run_id,helpful,reason,note,shared) VALUES (%s,%s,%s,%s,%s)
                ON CONFLICT(run_id) DO UPDATE SET helpful=excluded.helpful,reason=excluded.reason,note=excluded.note,
                    shared=excluded.shared,updated_at=now()""", (rid, helpful, reason, "" if helpful else note,
                    not helpful and "shared" in request.form))
        return redirect(url_for("conversation", sid=run["session_id"], _anchor=f"run-{rid}"), 303)

    @app.route("/admin/quality", methods=["GET", "POST"])
    def admin_quality():
        require_site_admin()
        with db() as c:
            if request.method == "POST":
                action = request.form["action"]
                if action == "defaults":
                    add_defaults(c)
                elif action == "delete":
                    c.execute("DELETE FROM quality_sample WHERE id::text=%s", (request.form["id"],))
                elif action == "dismiss":
                    c.execute("UPDATE answer_rating SET shared=false WHERE run_id::text=%s", (request.form["id"],))
                elif action == "save":
                    name, prompt = request.form["name"].strip(), request.form["prompt"].strip()
                    if not 1 <= len(name) <= 100 or not name.isprintable() or not 1 <= len(prompt) <= 8000 or "\0" in prompt or prompt.startswith("/"):
                        abort(400, description=tr("Enter a request without a leading slash command."))
                    bundle = skill_files.from_uploads(c, request.files.getlist("files"))
                    if not c.execute("""INSERT INTO quality_sample(name,prompt,expected,bundle) VALUES (%s,%s,%s,%s)
                            ON CONFLICT(name) DO NOTHING RETURNING id""", (name, prompt, expected_field(request.form["expected"]), bundle)).fetchone():
                        abort(409, description=tr("A sample with this name already exists."))
                    c.execute("UPDATE answer_rating SET shared=false WHERE run_id::text=%s", (request.form.get("source", ""),))
                elif action == "evaluate":
                    evaluation = start(c)
                    return redirect(url_for("show_evaluation", eid=evaluation), 303)
                else:
                    abort(400)
                return redirect(url_for("admin_quality"), 303)
            ratings = c.execute("""SELECT coalesce(u.model,'—') AS model,count(*) AS total,count(*) FILTER (WHERE q.helpful) AS helpful
                FROM answer_rating q LEFT JOIN LATERAL (SELECT model_id AS model FROM model_call_usage
                    WHERE run_id=q.run_id ORDER BY call_number DESC LIMIT 1) u ON true
                WHERE q.updated_at>now()-interval '90 days' GROUP BY 1 ORDER BY 2 DESC""").fetchall()
            candidates = c.execute("""SELECT q.run_id,q.reason,q.note,q.updated_at,r.prompt,r.answer FROM answer_rating q
                JOIN analysis_run r ON r.id=q.run_id WHERE q.shared ORDER BY q.updated_at DESC LIMIT 50""").fetchall()
            source = next((row for row in candidates if str(row["run_id"]) == request.args.get("from")), None)
            samples = c.execute("""SELECT q.*,(SELECT array_agg(f->>'path') FROM jsonb_array_elements(b.files) f) AS files
                FROM quality_sample q LEFT JOIN skill_bundle b ON b.digest=q.bundle ORDER BY q.name""").fetchall()
            evaluations = c.execute("SELECT id,name,created_at,created_by FROM quality_evaluation ORDER BY created_at DESC LIMIT 50").fetchall()
            return render_template("quality.html", ratings=ratings, candidates=candidates, samples=samples, source=source,
                                   evaluations=evaluations, choices=options(c), reasons=reasons())

    @app.get("/admin/quality/<uuid:eid>")
    def show_evaluation(eid):
        require_site_admin()
        with db() as c:
            evaluation = c.execute("SELECT * FROM quality_evaluation WHERE id=%s", (eid,)).fetchone()
            if not evaluation:
                abort(404)
            rows = collect(c, eid)
        pairs = {}
        for row in rows:
            pairs.setdefault(row["position"], {"name": row["name"], "expected": row["expected"], "sides": [None, None]})["sides"][row["side"]] = row["outcome"]
        waiting = sum(row["outcome"]["status"] in ("queued", "running") for row in rows)
        return render_template("quality_result.html", evaluation=evaluation, pairs=list(pairs.values()), totals=totals(rows), waiting=waiting)

    app.jinja_env.globals["rating_reasons"] = reasons


def reasons():
    return {"number": tr("A number is wrong"), "missing": tr("Something is missing"), "misunderstood": tr("It misunderstood the request"),
            "format": tr("The format is not usable"), "other": tr("Other")}
