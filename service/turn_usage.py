"""Expose reported turn totals and structured activity without copying credentials."""


def _agent_state(events, index, run_status, label):
    # Explicit @agent dispatch records a labeled result. The Pi a2a_message
    # extension emits unstructured tool output, so only acknowledge a reply.
    following = events[index + 1] if index + 1 < len(events) else None
    if following and following["kind"] in ("output", "tool_error"):
        body = following["body"]
        if label is not None:
            prefix = label + " · "
            if not body.startswith(prefix):
                return "unknown"
            body = body[len(prefix):]
        if following["kind"] == "tool_error":
            return "failed"
        if label is not None and body in ("submitted", "working", "completed", "input-required", "auth-required"):
            return body
        return "received"
    if following is None and run_status == "running":
        return "pending"
    return "unknown"


def _activity(run):
    events = run.get("events") or []
    agents = []
    compactions = 0
    for index, event in enumerate(events):
        body = event["body"]
        if event["kind"] == "status" and body == "compacting":
            compactions += 1
        # Adjacent tool events may be merged for rendering. Do not attribute
        # results when concurrent tools make the association ambiguous.
        if event["kind"] != "tool" or "\n" in body:
            continue
        if body.startswith("A2A · "):
            label = body[len("A2A · "):]
        elif body.strip() == "a2a_message":
            label = None
        else:
            continue
        agents.append(_agent_state(events, index, run["status"], label))
    run["agent_states"] = agents
    run["compaction_starts"] = compactions


def add_turn_usage(c, runs):
    """Use the page's already-authorized run IDs, never a second chat lookup."""
    if not runs:
        return
    rows = c.execute("""SELECT run_id, count(*) AS calls,
            sum(prompt_tokens) AS prompt_tokens, sum(output_tokens) AS output_tokens,
            sum(cached_tokens) AS cached_tokens,
            count(prompt_tokens) NOT IN (0,count(*)) OR count(output_tokens) NOT IN (0,count(*))
                OR count(cached_tokens) NOT IN (0,count(*)) AS partial
        FROM model_call_usage WHERE run_id=ANY(%s::uuid[]) GROUP BY run_id
        HAVING count(prompt_tokens)+count(cached_tokens)+count(output_tokens)>0""",
        ([run["id"] for run in runs],))
    usage = {row["run_id"]: row for row in rows}
    for run in runs:
        run["token_usage"] = usage.get(run["id"])
        _activity(run)
