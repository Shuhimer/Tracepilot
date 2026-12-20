"""Observe OpenAI streaming usage without retaining prompts or delaying forwarding."""
import json
import time


class StreamUsage:
    def __init__(self):
        self.started = time.monotonic()
        self.first_output_ms = self.prompt_tokens = self.cached_tokens = self.output_tokens = None
        self.json_body = False
        self.pending = bytearray()
        self.skipping = False

    def feed(self, chunk):
        # OpenAI emits one JSON object per data line. Bound incomplete lines.
        parts = chunk.split(b"\n")
        for index, part in enumerate(parts):
            if not self.skipping:
                self.pending.extend(part)
                if len(self.pending) > 1024 * 1024:
                    self.pending.clear()
                    self.skipping = True
            if index < len(parts) - 1:
                if not self.skipping and self.pending.startswith(b"data:"):
                    self.observe(self.pending[5:].strip())
                self.pending.clear()
                self.skipping = False

    def feed_json(self, chunk):
        """Observe non-streaming JSON without buffering an unbounded response."""
        self.json_body = True
        if not self.skipping:
            self.pending.extend(chunk)
            if len(self.pending) > 1024 * 1024:
                self.pending.clear()
                self.skipping = True

    def finish(self):
        if not self.skipping and self.pending:
            if self.json_body:
                self.observe(self.pending)
            elif self.pending.startswith(b"data:"):
                self.observe(self.pending[5:].strip())
        self.pending.clear()

    def observe(self, data):
        try:
            event = json.loads(data)
        except (ValueError, UnicodeError, RecursionError):
            return
        if not isinstance(event, dict):
            return
        choices = event.get("choices")
        if self.first_output_ms is None and isinstance(choices, list):
            for choice in choices:
                delta = choice.get("delta") if isinstance(choice, dict) else None
                if isinstance(delta, dict) and any(delta.get(k) for k in
                        ("content", "reasoning", "reasoning_content", "tool_calls", "function_call")):
                    self.first_output_ms = round((time.monotonic() - self.started) * 1000)
                    break
        usage = event.get("usage")
        if isinstance(usage, dict):
            details = usage.get("prompt_tokens_details")
            counts = (details.get("cached_tokens") if isinstance(details, dict) else None,
                      usage.get("prompt_cache_hit_tokens"), usage.get("cached_tokens"))
            for field, candidates in (("prompt_tokens", [usage.get("prompt_tokens"), usage.get("input_tokens")]),
                                      ("output_tokens", [usage.get("completion_tokens"), usage.get("output_tokens")]),
                                      ("cached_tokens", counts)):
                for count in candidates:
                    if type(count) is int and 0 <= count < 2**63:
                        setattr(self, field, count)
                        break
