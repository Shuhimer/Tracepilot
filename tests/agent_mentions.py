"""Explicit delegation, name resolution, deduplication and file namespace."""
import io
import json
import os
from urllib.error import HTTPError
from unittest.mock import patch

with patch.dict(os.environ, RUN_URL="http://test", RUN_TOKEN="test"):
    from service.worker import delegated_prompt, RunFailure


def main():
    agents = {"a":"검토 담당", "b":"分析"}
    sent = []
    def dispatch(path, body):
        if path == "/a2a":
            sent.append(body["agent"])
            return b'{"state":"completed","text":"reviewed"}'
    with patch("service.worker.call", side_effect=dispatch):
        prompt = '@"경로 @agent:unknown.csv" @agent:"검토 담당" @agent:分析 @agent:a 확인'
        assert delegated_prompt(prompt, agents).count('"text": "reviewed"') == 2
        assert sent == ["a","b"]
        try:
            delegated_prompt("@agent:a @agent:disabled", agents)
        except RunFailure:
            pass
        else:
            raise AssertionError("disabled agent accepted")
        assert sent == ["a","b"]
    events = []
    def failing(path, body):
        if path != "/a2a":
            events.append(body)
            return b""
        if body["agent"] == "a":
            raise HTTPError("http://test", status, "", {}, io.BytesIO(json.dumps({"message":"Key refused"}).encode()))
        return b'{"state":"completed","text":"reviewed"}'
    with patch("service.worker.call", side_effect=failing):
        status = 502
        answer = delegated_prompt("@agent:a @agent:b", agents)
        assert "Key refused" in answer and "reviewed" in answer
        assert {"kind":"tool_error","body":"검토 담당 · Key refused"} in events
        status = 429
        try:
            delegated_prompt("@agent:a", agents)
        except RunFailure as error:
            assert "Key refused" in str(error)
        else:
            raise AssertionError("a stopped run continued")
    print("Two explicit agents, duplicate mentions and disabled target checks passed.")


if __name__ == "__main__":
    main()
