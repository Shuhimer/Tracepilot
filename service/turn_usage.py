"""Expose reported turn totals and structured activity without copying credentials."""
import re

from .i18n import tr


def _agent_state(events, index, run_status, label):
    # Explicit @agent dispatch records a labeled result. The Pi a2a_message
    # extension emits unstructured tool output, so only acknowledge a reply.
    following = events[index + 1] if index + 1 < len(events) else None
    if label is not None:
        # Parallel roles can finish in a different order. Only correlate a
        # labelled response inside this batch of explicit delegations.
        following = None
        for offset in range(index+1,min(index+65,len(events))):
            other=events[offset]
            if other["kind"]=="tool" and other["body"].startswith("A2A · "):
                if other["body"]=="A2A · "+label:
                    return "unknown"
                continue
            if other["kind"] not in ("output","tool_error"):
                break
            if other["body"].startswith(label+" · "):
                following=other
                break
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


def describe(body):
    """A tool event as a plain-language title and the exact detail."""
    head, _, rest = body.partition("\n")
    if head.startswith("MCP · "):
        return head, rest
    if head.startswith("A2A · ") or head.startswith("a2a_message"):
        label = head.partition(" · ")[2]
        return tr("Ask an agent") + (" · " + label if label else ""), ""
    name, _, detail = body.partition(" ")
    titles = {"bash": tr("Run a command"), "read": tr("Read a file"), "write": tr("Write a file"),
              "edit": tr("Edit a file"), "grep": tr("Search files"), "find": tr("Search files"), "ls": tr("Search files")}
    return titles.get(name, name), detail


def present(run):
    """Split a finished run into its answer and the work that led to it."""
    events = run.get("events") or []
    external = steps = 0
    for event in events:
        if event["kind"] == "tool":
            event["title"], event["detail"] = describe(event["body"])
            steps += 1
            external += event["body"].startswith(("MCP · ", "A2A · ", "a2a_message"))
    run.update(step_count=steps, external_count=external, current_step=None)
    if run["status"] in ("queued", "running"):
        run["process"], run["final"] = events, []
        last = events[-1] if events else None
        if last and run["status"] == "running":
            run["current_step"] = (last["title"] if last["kind"] == "tool" else
                                   tr("Writing the answer") if last["kind"] == "text" else
                                   tr("Deciding the next step") if last["kind"] in ("output", "tool_error") else None)
        return
    split = len(events)
    while split and events[split - 1]["kind"] == "text":
        split -= 1
    run["process"], run["final"] = events[:split], events[split:]


def _activity(run):
    events = run.get("events") or []
    agents = []
    labels = []
    compactions = 0
    compact_results = []
    context = None
    # Keep raw commands and arbitrary outputs in the existing transcript. The
    # activity panel exposes a bounded summary with no command arguments.
    steps = []
    for index, event in enumerate(events):
        body = event["body"]
        kind = event["kind"]
        if kind == "activity":
            match = re.fullmatch(r"context ([0-9]{1,12}) ([1-9][0-9]{0,11})", body)
            if match:
                tokens, window = map(int, match.groups())
                context = dict(tokens=tokens, window=window, percent=round(tokens * 100 / window, 1))
            match = re.fullmatch(r"elapsed ([0-9]{1,9})", body)
            if match and index and events[index - 1]["kind"] in ("output", "tool_error"):
                events[index - 1]["seconds"] = int(match[1]) / 1000
            match = re.fullmatch(r"compact (completed|failed|aborted) ([0-9]{0,12})", body)
            if match:
                compact_results.append((match[1], int(match[2]) if match[2] else None))
                steps.append(("compact_" + match[1], compact_results[-1][1]))
            continue
        if kind == "status" and body in ("compacting", "retrying"):
            if body == "compacting":
                compactions += 1
            steps.append((body, ""))
        if kind != "tool":
            continue
        tool = re.match(r"[a-zA-Z0-9_.:-]{1,64}(?:\s|$)", body)
        name = tool[0].strip() if tool else ""
        # Adjacent tool events may be merged for rendering. Do not attribute
        # results when concurrent tools make the association ambiguous.
        if "\n" not in body and (body.startswith("A2A · ") or body.strip() == "a2a_message"
                                 or body.startswith("a2a_message · ")):
            label = body.partition(" · ")[2][:128]
            agents.append(_agent_state(events, index, run["status"], label if name == "A2A" else None))
            labels.append(label)
            steps.append(("agent", len(agents)-1))
        else:
            steps.append(("tool", name))
    run.update(agent_states=agents, agent_labels=labels, compaction_starts=compactions,
               compact_results=compact_results, context_usage=context,
               activity_steps=steps[-30:], earlier_steps=max(len(steps)-30, 0))
    if any(e["kind"] == "activity" for e in events):
        run["events"] = [e for e in events if e["kind"] != "activity"]
    present(run)
    start = run.get("created_at")
    run["timeline"] = []
    if start and not run.get("inherited"):
        for key, name in (("created_at","queued"), ("started_at","preparing"),
                          ("worker_started_at","worker"), ("execution_started_at","executing"),
                          ("finalizing_at","finalizing"), ("finished_at",run["status"])):
            if run.get(key):
                elapsed = max(0, int((run[key]-start).total_seconds()))
                run["timeline"].append((name, f"{elapsed // 60}:{elapsed % 60:02d}"))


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
