"""Explicit delegation, name resolution, deduplication and file namespace."""
import os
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
    print("Two explicit agents, duplicate mentions and disabled target checks passed.")


if __name__ == "__main__":
    main()
