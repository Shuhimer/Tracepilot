"""OpenAPI description of the integration API. tests/api_answers.py compares it with the routes."""


def ref(name):
    return {"$ref": "#/components/schemas/" + name}


def obj(required=(), **properties):
    return {"type": "object", "properties": properties, **({"required": list(required)} if required else {})}


def items(schema, cursor):
    return obj(("items", cursor), items={"type": "array", "items": schema}, **{cursor: {"type": ["string", "null"]}})


TEXT, UUID, TIME = {"type": "string"}, {"type": "string", "format": "uuid"}, {"type": ["string", "null"], "format": "date-time"}
STATUS = {"type": "string", "enum": ["queued", "running", "succeeded", "failed", "canceled"]}
ERRORS = {"400": "Invalid request", "401": "Missing, expired or revoked token", "403": "The token lacks this permission",
          "404": "Not found, or the feature is off", "409": "Conflict with the current state",
          "429": "Request or stream limit reached. Wait for the seconds in Retry-After."}
SCHEMAS = {
    "Workspace": obj(id=UUID, name=TEXT, role={"type": "string", "enum": ["owner", "admin", "editor", "viewer"]}),
    "Run": obj(("id", "session_id", "status"), id=UUID, workspace_id=UUID, session_id=UUID, status=STATUS,
               created_at=TIME, started_at=TIME, finished_at=TIME),
    "RunStatus": obj(("id", "session_id", "status"), id=UUID, session_id=UUID, status=STATUS,
                     cancel_requested={"type": "boolean"}, wait_reason={"type": ["string", "null"]},
                     started={"type": "boolean"}, worker_ready={"type": "boolean"}, executing={"type": "boolean"},
                     finalizing={"type": "boolean"}, replayed={"type": "boolean"}),
    "Answer": obj(("id", "session_id", "status", "answer"), id=UUID, session_id=UUID, status=STATUS,
                  answer={"type": ["string", "null"], "description": "Markdown, or null until the run finishes"},
                  failure_reason={"type": ["string", "null"]},
                  question={"oneOf": [{"type": "null"}, obj(text=TEXT, options={"type": "array", "items": TEXT})]},
                  finished_at=TIME),
    "File": obj(path=TEXT, action=TEXT, size_bytes={"type": ["integer", "null"]},
                state={"type": "string", "enum": ["current", "changed", "missing", "deleted"]}, url={"type": ["string", "null"]}),
    "Publication": obj(id=UUID, workspace_id=UUID, title=TEXT, report={"type": "object"}),
}


def operation(summary, result, *, scope=None, ok="200", body=None, query=(), media="application/json"):
    value = {"summary": summary, "responses": {
        code: {"description": "Success", "content": {media: {"schema": result}}} for code in ok.split()}}
    value["responses"].update({code: {"description": text} for code, text in ERRORS.items()})
    value["responses"]["429"]["headers"] = {"Retry-After": {"schema": {"type": "integer"}}}
    if scope:
        value["description"] = f"Token permission: {scope}"
    if body:
        value["requestBody"] = {"required": True, "content": body}
    if query:
        value["parameters"] = [{"name": name, "in": "query", "schema": schema, "required": name == "path"} for name, schema in query]
    return value


def json_body(schema):
    return {"application/json": {"schema": schema}}


LIMIT = ("limit", {"type": "integer", "minimum": 1, "maximum": 100, "default": 50})
KEY = {**UUID, "description": "Repeat the same value to retry without creating a duplicate"}
PATHS = {
    "/workspaces": {"get": operation("Workspaces of the token", obj(items={"type": "array", "items": ref("Workspace")}))},
    "/sessions": {"post": operation("Create a chat", obj(("id",), id=UUID, replayed={"type": "boolean"}), scope="chats", ok="200 201",
                                    body=json_body(obj(("request_key",), request_key=KEY, title={**TEXT, "maxLength": 100})))},
    "/sessions/{sid}/runs": {"post": operation("Start a run in a chat", ref("RunStatus"), scope="run", ok="200 202",
        body=json_body(obj(("request_key", "prompt"), request_key=KEY, prompt={**TEXT, "maxLength": 16000})))},
    "/workflows/{wid}/runs": {"post": operation("Start a saved schedule now", ref("RunStatus"), scope="workflow", ok="200 202",
                                                body=json_body(obj(("request_key",), request_key=KEY)))},
    "/runs": {"get": operation("Own runs, newest first", items(ref("Run"), "next_before"), query=(LIMIT, ("before", UUID)))},
    "/runs/{rid}": {"get": operation("One run with its progress", {"allOf": [ref("Run"), ref("RunStatus")]})},
    "/runs/{rid}/answer": {"get": operation("Answer of a run", ref("Answer"), scope="answers")},
    "/runs/{rid}/events": {"get": operation("Status changes for about 8 seconds", TEXT, media="text/event-stream")},
    "/streams/runs/{rid}": {"get": operation("Status changes for up to 10 minutes with a stream server, otherwise about 8 seconds",
                                             TEXT, media="text/event-stream")},
    "/runs/{rid}/cancel": {"post": operation("Request cancellation", ref("RunStatus"), scope="run")},
    "/runs/{rid}/files": {"get": operation("Output files", items(ref("File"), "next_after"), scope="files", query=(LIMIT, ("after", TEXT)))},
    "/runs/{rid}/files/download": {"get": operation("Download an output file", {"type": "string", "format": "binary"}, scope="files",
                                                    query=(("path", TEXT),), media="application/octet-stream")},
    "/files": {"post": operation("Upload one new file", obj(path=TEXT, size_bytes={"type": "integer"}), scope="upload", ok="201",
        body={"multipart/form-data": {"schema": obj(("file",), file={"type": "string", "format": "binary"})}})},
    "/publications": {"get": operation("Reports published by the token owner", items(ref("Publication"), "next_after"),
                                       scope="reports", query=(LIMIT, ("after", UUID)))},
    "/publications/{pid}": {"get": operation("One published report", ref("Publication"), scope="reports")},
}


def document(origin):
    paths = {}
    for path, methods in PATHS.items():
        names = [part[1:-1] for part in path.split("/") if part.startswith("{")]
        paths[path] = {**({"parameters": [{"name": name, "in": "path", "required": True, "schema": UUID} for name in names]} if names else {}),
                       **methods}
    return {"openapi": "3.1.0", "info": {"title": "TracePilot integration API", "version": "1"},
            "servers": [{"url": origin + "/api/v1"}], "security": [{"token": []}], "paths": paths,
            "components": {"schemas": SCHEMAS, "securitySchemes": {"token": {"type": "http", "scheme": "bearer"}}}}
