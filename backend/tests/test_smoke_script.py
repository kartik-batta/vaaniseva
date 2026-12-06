import sys
from pathlib import Path

from google.genai import types

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import live_smoke  # noqa: E402
from app.store import Store  # noqa: E402
from app.tools import ToolRouter  # noqa: E402


class Session:
    """Turn 1: tool call then speech, then turn_complete. Turn 2 must not be read."""

    def __init__(self):
        self.sent = []
        self.cycles = [[
            types.LiveServerMessage(server_content=types.LiveServerContent(
                input_transcription=types.Transcription(text="Priya Devi, MCP 4471"))),
            types.LiveServerMessage(tool_call=types.LiveServerToolCall(function_calls=[
                types.FunctionCall(id="1", name="get_beneficiary_history", args={"query": "4471"})])),
            types.LiveServerMessage(server_content=types.LiveServerContent(model_turn=types.Content(
                role="model", parts=[types.Part(inline_data=types.Blob(data=b"\x01\x00" * 100,
                                                                       mime_type="audio/pcm"))]))),
            types.LiveServerMessage(server_content=types.LiveServerContent(turn_complete=True)),
        ], [types.LiveServerMessage(server_content=types.LiveServerContent(
            output_transcription=types.Transcription(text="LEAK")))]]

    async def send_realtime_input(self, **kw):
        self.sent.append(kw)

    async def send_tool_response(self, function_responses):
        self.sent.append(function_responses)

    async def receive(self):
        for m in self.cycles.pop(0):
            yield m


async def test_run_turn_answers_tools_and_stops_after_speech(tmp_path):
    s = Session()
    router = ToolRouter(Store(tmp_path))
    out = await live_smoke.run_turn(s, router, lambda: s.send_realtime_input(text="hi"), timeout=2)
    assert not out["timed_out"]
    assert out["tools"] == [{"name": "get_beneficiary_history", "args": {"query": "4471"}, "ok": True}]
    assert out["first_audio_ms"] is not None and out["audio_bytes"] == 200
    assert "LEAK" not in out["agent_text"] and len(s.cycles) == 1


def test_summary_table_renders():
    text = live_smoke.summarize([{"model": "gemini-x", "works": False, "connect_errors": ["full: 1008 no access"]}])
    assert "gemini-x" in text and "1008" in text
