"""Tests for Claude as a provider (src/anthropic_api.py, api "anthropic" in
src/agent.py) and the Claude quick setup (src/quick_setup.py).

Run from the repo root:  python -m unittest discover -s tests

The translation tests need no SDK. The end-to-end one sends a real request
through the `anthropic` SDK into a mock transport (nothing leaves the machine)
and answers it with a canned Messages API stream; skipped where the SDK isn't
installed.
"""

import json
import os
import sys
import unittest
from types import SimpleNamespace

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def ev(**kw):
    return kw


CANNED = [
    ev(type="message_start", message={"usage": {"input_tokens": 100, "cache_read_input_tokens": 900,
                                                "cache_creation_input_tokens": 50, "output_tokens": 1}}),
    ev(type="content_block_start", index=0, content_block={"type": "thinking", "thinking": "", "signature": ""}),
    ev(type="content_block_delta", index=0, delta={"type": "thinking_delta", "thinking": "Weather: "}),
    ev(type="content_block_delta", index=0, delta={"type": "thinking_delta", "thinking": "look it up."}),
    ev(type="content_block_delta", index=0, delta={"type": "signature_delta", "signature": "sig-1"}),
    ev(type="content_block_stop", index=0),
    ev(type="content_block_start", index=1, content_block={"type": "text", "text": ""}),
    ev(type="content_block_delta", index=1, delta={"type": "text_delta", "text": "Checking."}),
    ev(type="content_block_stop", index=1),
    ev(type="content_block_start", index=2, content_block={"type": "tool_use", "id": "toolu_1", "name": "web_search", "input": {}}),
    ev(type="content_block_delta", index=2, delta={"type": "input_json_delta", "partial_json": '{"query": '}),
    ev(type="content_block_delta", index=2, delta={"type": "input_json_delta", "partial_json": '"weather"}'}),
    ev(type="content_block_stop", index=2),
    ev(type="message_delta", delta={"stop_reason": "tool_use"}, usage={"output_tokens": 40}),
    ev(type="message_stop"),
]


class TestTranslation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            import src.anthropic_api as a
        except Exception as e:                               # pragma: no cover
            raise unittest.SkipTest(f"Couldn't import FreeClaw: {e}")
        cls.a = a

    def convo(self):
        return [
            {"role": "system", "content": "You are FreeClaw."},
            {"role": "user", "content": "earlier", "ts": "2026-12-14 09:00"},
            {"role": "assistant", "content": "", "tool_calls": [{"id": "call.old", "function": {"name": "f", "arguments": "{}"}}],
             "reasoning_items": [{"type": "thinking", "thinking": "old", "signature": "s0"}]},
            {"role": "tool", "tool_call_id": "call.old", "content": "done"},
            {"role": "assistant", "content": "Earlier answer."},
            {"role": "system", "content": "A routine ran."},
            {"role": "user", "content": [{"type": "text", "text": "now"},
                                         {"type": "image_url", "image_url": {"url": "data:image/png;base64,QUJD"}}],
             "ts": "2026-12-14 10:00"},
            {"role": "assistant", "content": "Looking.",
             "tool_calls": [{"id": "call_1", "function": {"name": "web_search", "arguments": '{"query": "x"}'}},
                            {"id": "call_2", "function": {"name": "read", "arguments": "not json"}}],
             "reasoning_items": [{"type": "thinking", "thinking": "plan", "signature": "s1"},
                                 {"type": "reasoning", "encrypted_content": "openai-only"}]},
            {"role": "tool", "tool_call_id": "call_1", "content": "sunny"},
            {"role": "tool", "tool_call_id": "call_2", "content": ""},
        ]

    def test_messages(self):
        system, msgs = self.a.to_messages(self.convo())
        self.assertEqual(system, "You are FreeClaw.")
        roles = [m["role"] for m in msgs]
        self.assertEqual(roles, ["user", "assistant", "user", "assistant", "user", "assistant", "user"])
        old = msgs[1]["content"]
        self.assertFalse(any(b["type"] == "thinking" for b in old), "an earlier turn's thinking is left out")
        self.assertEqual(old[0], {"type": "tool_use", "id": "call_old", "name": "f", "input": {}}, "ids made safe")
        self.assertEqual(msgs[2]["content"][0]["tool_use_id"], "call_old")
        note = msgs[4]["content"]
        self.assertIn("[Note from the app]", note[0]["text"], "a later system message becomes a note")
        self.assertEqual(note[1]["text"], "now")
        self.assertEqual(note[2]["source"], {"type": "base64", "media_type": "image/png", "data": "QUJD"})
        cur = msgs[5]["content"]
        self.assertEqual(cur[0], {"type": "thinking", "thinking": "plan", "signature": "s1"}, "this turn's, replayed")
        self.assertEqual(len([b for b in cur if b["type"] in ("thinking", "reasoning")]), 1, "OpenAI's not sent")
        self.assertEqual(cur[1], {"type": "text", "text": "Looking."})
        self.assertEqual(cur[3]["input"], {"_raw": "not json"})
        results = msgs[6]["content"]
        self.assertEqual([b["tool_use_id"] for b in results], ["call_1", "call_2"], "results in one message")
        self.assertEqual(results[1]["content"], "(no output)")

    def test_request(self):
        kwargs = {"model": "claude-sonnet-5-5", "messages": self.convo(), "stream": True,
                  "tools": [{"type": "function", "function": {"name": "web_search", "description": "Search",
                                                               "parameters": {"type": "object", "properties": {}}}},
                            {"type": "function", "function": {"name": "odd", "parameters": None}}]}
        req = self.a.build_request(kwargs)
        self.assertEqual(req["output_config"], {"effort": "low"})
        self.assertEqual(req["thinking"]["type"], "adaptive")
        self.assertEqual(req["thinking"]["block_binding"], {"prefix_mismatch_behavior": "drop_block"})
        self.assertIn(self.a.BLOCK_BINDING_BETA, req["betas"])
        self.assertEqual(req["cache_control"]["type"], "ephemeral")
        self.assertEqual([t["name"] for t in req["tools"]], ["web_search", "odd"])
        self.assertEqual(req["tools"][1]["input_schema"], {"type": "object", "properties": {}})
        self.assertNotIn("temperature", req)
        self.assertEqual(self.a.build_request({**kwargs, "reasoning_effort": "high"})["output_config"]["effort"], "high")
        plain = self.a.build_request(kwargs, extras=False)
        self.assertNotIn("betas", plain)
        self.assertNotIn("block_binding", plain["thinking"])
        self.assertNotIn("extra_body", plain)

    def test_stream(self):
        chunks = list(self.a.translate_stream(iter(CANNED)))
        text = "".join(c.choices[0].delta.content or "" for c in chunks if c.choices)
        thinking = "".join(c.choices[0].delta.reasoning or "" for c in chunks if c.choices)
        calls = [tc for c in chunks if c.choices for tc in (c.choices[0].delta.tool_calls or [])]
        self.assertEqual(text, "Checking.")
        self.assertEqual(thinking, "Weather: look it up.")
        self.assertEqual((calls[0].id, calls[0].function.name), ("toolu_1", "web_search"))
        self.assertEqual("".join(c.function.arguments or "" for c in calls), '{"query": "weather"}')
        last = chunks[-1]
        self.assertEqual(last.choices, [])
        self.assertEqual(last.usage, {"prompt_tokens": 1050, "completion_tokens": 40,
                                      "prompt_tokens_details": {"cached_tokens": 900}})
        self.assertEqual(last.reasoning_items, [{"type": "thinking", "thinking": "Weather: look it up.", "signature": "sig-1"}])

    def test_refusal_and_error(self):
        chunks = list(self.a.translate_stream(iter([ev(type="message_delta", delta={"stop_reason": "refusal"})])))
        self.assertIn("declined", chunks[0].choices[0].delta.content)
        with self.assertRaises(RuntimeError):
            list(self.a.translate_stream(iter([ev(type="error", error={"message": "overloaded"})])))

    def test_retry_without_extras(self):
        sent = []

        class Refused(Exception):
            status_code = 400

        def create(**req):
            sent.append(req)
            if len(sent) == 1:
                raise Refused("Error code: 400 - fallbacks: Extra inputs are not permitted")
            return iter(CANNED)
        client = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(create=create)))
        out = list(self.a.create(client, {"model": "claude-sonnet-5-5", "messages": [{"role": "user", "content": "hi"}],
                                          "stream": True}))
        self.assertEqual(len(sent), 2)
        self.assertNotIn("betas", sent[1])
        self.assertTrue(out)

        def boom(**req):
            raise RuntimeError("Error code: 500")
        client.beta.messages.create = boom
        with self.assertRaises(RuntimeError):
            self.a.create(client, {"model": "m", "messages": [{"role": "user", "content": "hi"}], "stream": True})

    def test_openai_skips_claude_thinking(self):
        import src.responses_api as r
        items = r._messages_to_input([{"role": "assistant", "content": "x", "reasoning_items": [
            {"type": "thinking", "thinking": "t", "signature": "s"}, {"type": "reasoning", "encrypted_content": "e"}]}])
        self.assertEqual([i.get("type") for i in items if i.get("type") in ("thinking", "reasoning")], ["reasoning"])


class TestThroughTheSDK(unittest.TestCase):
    """A real request built and sent by the `anthropic` SDK, caught by a mock
    transport, answered with a canned stream."""

    @classmethod
    def setUpClass(cls):
        try:
            import anthropic
            import httpx2
            import src.anthropic_api as a
        except Exception as e:                               # pragma: no cover
            raise unittest.SkipTest(f"No anthropic SDK here: {e}")
        cls.anthropic, cls.httpx2, cls.a = anthropic, httpx2, a

    def test_round_trip(self):
        seen = {}

        def handler(request):
            seen["url"] = str(request.url)
            seen["headers"] = dict(request.headers)
            seen["body"] = json.loads(request.content)
            sse = "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in CANNED)
            return self.httpx2.Response(200, headers={"content-type": "text/event-stream"}, content=sse.encode())
        client = self.anthropic.Anthropic(api_key="sk-ant-test", base_url="https://api.anthropic.com",
                                          http_client=self.anthropic.DefaultHttpxClient(
                                              transport=self.httpx2.MockTransport(handler)))
        chunks = list(self.a.create(client, {"model": "claude-sonnet-5-5", "stream": True,
                                             "messages": [{"role": "system", "content": "Be brief."},
                                                          {"role": "user", "content": "weather?", "ts": "t"}],
                                             "tools": [{"type": "function", "function": {
                                                 "name": "web_search", "parameters": {"type": "object",
                                                                                      "properties": {"query": {"type": "string"}}}}}],
                                             "reasoning_effort": "high"}))
        body = seen["body"]
        self.assertTrue(seen["url"].endswith("/v1/messages?beta=true") or seen["url"].endswith("/v1/messages"), seen["url"])
        self.assertEqual(body["model"], "claude-sonnet-5-5")
        self.assertEqual(body["system"], "Be brief.")
        self.assertEqual(body["output_config"], {"effort": "high"})
        self.assertEqual(body["thinking"]["block_binding"]["prefix_mismatch_behavior"], "drop_block")
        self.assertEqual(body["fallbacks"], "default", "the extra field reaches the body")
        self.assertTrue(body["stream"])
        self.assertIn(self.a.BLOCK_BINDING_BETA, seen["headers"].get("anthropic-beta", ""))
        self.assertIn(self.a.FALLBACK_BETA, seen["headers"].get("anthropic-beta", ""))
        # (the key goes as x-api-key or, in newer SDKs, in authorization)
        self.assertIn("sk-ant-test", seen["headers"].get("x-api-key", "") + seen["headers"].get("authorization", ""))
        text = "".join(c.choices[0].delta.content or "" for c in chunks if c.choices)
        self.assertEqual(text, "Checking.")
        self.assertEqual(chunks[-1].reasoning_items[0]["signature"], "sig-1")

    def test_client_url(self):
        c = self.a.client_for("k", "https://api.anthropic.com/v1/", timeout=5)
        self.assertEqual(str(c.base_url).rstrip("/"), "https://api.anthropic.com")


class TestClaudeSetup(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            import src.quick_setup as qs
        except Exception as e:                               # pragma: no cover
            raise unittest.SkipTest(f"Couldn't import FreeClaw: {e}")
        cls.qs = qs

    def test_plan(self):
        providers, env, vision = self.qs.plan("claude", "sk-ant-1", [])
        p = providers[0]
        self.assertEqual((p["api"], p["url"], p["model"]), ("anthropic", "https://api.anthropic.com", "claude-sonnet-5-5"))
        self.assertEqual((env["FC_ADVISOR_MODEL"], env["FC_PREMIUM_MODEL"], env["FC_PREMIUM_LABEL"]),
                         ("claude-opus-5-5", "claude-opus-5-5", "Opus"))
        self.assertEqual(vision, "Claude")
        import src.agent as agent
        self.assertIn("anthropic", agent.PROVIDER_APIS)


if __name__ == "__main__":
    unittest.main()
