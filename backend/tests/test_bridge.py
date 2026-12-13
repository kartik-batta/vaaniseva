"""Exercises the Live bridge end-to-end with a scripted fake Gemini session."""
import asyncio
import json
from types import SimpleNamespace as NS

from google.genai import types

from app.config import Settings
from app.live_bridge import LiveBridge, build_config
from app.store import Store
from app.tools import ToolRouter


class FakeWS:
    def __init__(self, incoming):
        self.incoming = list(incoming)
        self.sent_text, self.sent_bytes = [], []

    async def receive(self):
        await asyncio.sleep(0.01)
        if self.incoming:
            return self.incoming.pop(0)
        await asyncio.sleep(0.3)
        return {"type": "websocket.disconnect"}

    async def send_text(self, t):
        self.sent_text.append(json.loads(t))

    async def send_bytes(self, b):
        self.sent_bytes.append(b)


def fc(name, args, i):
    return types.FunctionCall(id=f"c{i}", name=name, args=args)


def msg(**kw):
    return types.LiveServerMessage(**kw)


def turn(script_calls=None, audio=False, user=None, interrupted=False, output=None, complete=False):
    sc = {}
    if user:
        sc["input_transcription"] = types.Transcription(text=user, finished=True)
    if audio:
        sc["model_turn"] = types.Content(role="model", parts=[types.Part(inline_data=types.Blob(
            data=b"\x00\x01" * 240, mime_type="audio/pcm;rate=24000"))])
    if output is not None:
        sc["output_transcription"] = types.Transcription(text=output)
    if complete:
        sc["turn_complete"] = True
    if interrupted:
        sc["interrupted"] = True
    out = []
    if sc:
        out.append(msg(server_content=types.LiveServerContent(**sc)))
    if script_calls:
        out.append(msg(tool_call=types.LiveServerToolCall(function_calls=script_calls)))
    return out


class FakeSession:
    def __init__(self, turns):
        self.turns = turns
        self.sent_audio = 0
        self.tool_responses = []

    async def send_realtime_input(self, **kw):
        if kw.get("audio") is not None:
            self.sent_audio += 1

    async def send_tool_response(self, function_responses):
        self.tool_responses.extend(function_responses)

    async def receive(self):
        if not self.turns:
            await asyncio.sleep(1)
            return
        for m in self.turns.pop(0):
            yield m


class FakeCM:
    def __init__(self, session):
        self.session = session

    async def __aenter__(self):
        return self.session

    async def __aexit__(self, *a):
        return False


def test_config_builds_with_sdk_types():
    cfg = build_config(Settings(api_key="x", thinking_level="MINIMAL"))
    assert cfg.tools[0].function_declarations[0].name == "get_beneficiary_history"
    assert build_config(Settings(api_key="x"), safe=True).context_window_compression is None


async def test_full_visit_through_bridge(tmp_path):
    store = Store(tmp_path)
    router = ToolRouter(store, visit_id="v-bridge")
    usage = types.UsageMetadata(prompt_token_count=1000, response_token_count=200,
                                prompt_tokens_details=[types.ModalityTokenCount(modality="AUDIO", token_count=800),
                                                       types.ModalityTokenCount(modality="TEXT", token_count=200)],
                                response_tokens_details=[types.ModalityTokenCount(modality="AUDIO", token_count=200)])
    turns = [
        turn([fc("get_beneficiary_history", {"query": "Priya Devi"}, 1)], user="Priya Devi, MCP 4471"),
        turn(complete=True),
        turn([fc("update_visit", {"gestational_weeks": 30, "bp_systolic": 150, "bp_diastolic": 100,
                                  "hb_g_dl": 7.2, "weight_kg": 56, "oedema": True, "danger_signs": []}, 2)], audio=True, user="no danger signs"),
        turn(user="ruko", interrupted=True),
        turn([fc("begin_readback", {}, 5)]),
        turn(audio=True, output="Priya Devi, MCP 4471, anc. diastolic BP 100; systolic BP 150; "
                                "danger signs none; pregnancy weeks 30; Hb grams per deciliter 7.2; oedema yes; "
                                "weight kg 56. Say confirm save or haan save karo.", complete=True),
        turn([fc("save_visit", {"confirmed": True}, 3)], user="haan save karo"),
        turn([fc("book_referral", {"facility": "PHC", "urgency": "today", "reason": "BP 150/100"}, 4)]),
        [msg(usage_metadata=usage)],
    ]
    session = FakeSession(turns)
    ws = FakeWS([{"type": "websocket.receive", "bytes": b"\x00" * 640},
                 {"type": "websocket.receive", "text": json.dumps({"type": "metric", "turn": 1, "ttfa_ms": 640})}])
    bridge = LiveBridge(ws, router, store, Settings(api_key="x"), connect=lambda cfg: FakeCM(session))
    await asyncio.wait_for(bridge.run(), timeout=5)

    kinds = [m["type"] for m in ws.sent_text]
    assert kinds[0] == "ready" and "interrupted" in kinds and "usage" in kinds
    assert ws.sent_bytes, "agent audio forwarded to the browser"
    assert session.sent_audio == 1
    names = [r.name for r in session.tool_responses]
    assert names == ["get_beneficiary_history", "update_visit", "begin_readback", "save_visit", "book_referral"]
    assert all(r.response["ok"] for r in session.tool_responses)
    assert store.visits and store.visits[0]["risk_level"] == "high"
    assert store.turn_metrics[-1]["ttfa_ms"] == 640
    usage_evt = [m for m in ws.sent_text if m["type"] == "usage"][0]
    assert usage_evt["session_cost_rs"] > 0


async def test_lookup_waits_for_late_final_transcript(tmp_path):
    store = Store(tmp_path)
    router = ToolRouter(store, visit_id="late")
    session = FakeSession([])
    bridge = LiveBridge(FakeWS([]), router, store, Settings(api_key="x"), connect=lambda cfg: FakeCM(session))
    await bridge.handle(msg(server_content=types.LiveServerContent(
        input_transcription=types.Transcription(text="Priya Devi MCP ", finished=False))), session)
    await bridge.handle(msg(tool_call=types.LiveServerToolCall(
        function_calls=[fc("get_beneficiary_history", {"query":"Priya Devi MCP 4471"}, 1)])), session)
    assert not session.tool_responses and not router.identity_verified
    await bridge.handle(msg(server_content=types.LiveServerContent(
        input_transcription=types.Transcription(text="4471", finished=True))), session)
    assert session.tool_responses[0].response["identity_verified"] is True
    assert router.identity_verified and not store.visits


async def test_missing_final_transcript_never_verifies(tmp_path, monkeypatch):
    import app.live_bridge as lb
    monkeypatch.setattr(lb, "IDENTITY_TRANSCRIPT_WAIT_S", .01)
    store = Store(tmp_path)
    router = ToolRouter(store, visit_id="missing")
    session = FakeSession([])
    bridge = LiveBridge(FakeWS([]), router, store, Settings(api_key="x"), connect=lambda cfg: FakeCM(session))
    await bridge.handle(msg(server_content=types.LiveServerContent(
        input_transcription=types.Transcription(text="Priya Devi MCP 4471"))), session)
    await bridge.handle(msg(tool_call=types.LiveServerToolCall(
        function_calls=[fc("get_beneficiary_history", {"query":"Priya Devi MCP 4471"}, 1)])), session)
    await asyncio.sleep(.05)
    assert session.tool_responses[0].response["identity_verified"] is False
    assert not router.identity_verified and not store.visits


async def test_pending_lookup_does_not_cross_turn_boundary(tmp_path):
    store = Store(tmp_path)
    router = ToolRouter(store, visit_id="boundary")
    session = FakeSession([])
    bridge = LiveBridge(FakeWS([]), router, store, Settings(api_key="x"), connect=lambda cfg: FakeCM(session))
    await bridge.handle(msg(tool_call=types.LiveServerToolCall(
        function_calls=[fc("get_beneficiary_history", {"query":"Priya Devi MCP 4471"}, 1)])), session)
    await bridge.handle(msg(server_content=types.LiveServerContent(turn_complete=True)), session)
    await bridge.handle(msg(server_content=types.LiveServerContent(
        input_transcription=types.Transcription(text="Priya Devi MCP 4471", finished=True))), session)
    assert len(session.tool_responses)==1
    assert not session.tool_responses[0].response["identity_verified"]
    assert not router.identity_verified


async def test_late_conflicting_card_refused(tmp_path):
    store = Store(tmp_path)
    router = ToolRouter(store, visit_id="conflict")
    session = FakeSession([])
    bridge = LiveBridge(FakeWS([]), router, store, Settings(api_key="x"), connect=lambda cfg: FakeCM(session))
    await bridge.handle(msg(server_content=types.LiveServerContent(
        input_transcription=types.Transcription(text="Priya Devi MCP ", finished=False))), session)
    await bridge.handle(msg(tool_call=types.LiveServerToolCall(
        function_calls=[fc("get_beneficiary_history", {"query":"Priya Devi MCP 4471"}, 1)])), session)
    await bridge.handle(msg(server_content=types.LiveServerContent(
        input_transcription=types.Transcription(text="5102", finished=True))), session)
    assert not session.tool_responses[0].response["ok"]
    assert not router.identity_verified and not store.visits


async def test_pending_lookup_cancellation(tmp_path):
    store = Store(tmp_path)
    router = ToolRouter(store, visit_id="cancel")
    session = FakeSession([])
    bridge = LiveBridge(FakeWS([]), router, store, Settings(api_key="x"), connect=lambda cfg: FakeCM(session))
    await bridge.handle(msg(tool_call=types.LiveServerToolCall(
        function_calls=[fc("get_beneficiary_history", {"query":"Priya Devi MCP 4471"}, 1)])), session)
    await bridge.handle(msg(tool_call_cancellation=types.LiveServerToolCallCancellation(ids=["c1"])), session)
    await bridge.handle(msg(server_content=types.LiveServerContent(
        input_transcription=types.Transcription(text="Priya Devi MCP 4471", finished=True))), session)
    assert not session.tool_responses and not router.identity_verified


async def test_review_identity_without_provider_final(tmp_path, monkeypatch):
    import app.live_bridge as lb
    monkeypatch.setattr(lb, "IDENTITY_TRANSCRIPT_WAIT_S", .01)
    store = Store(tmp_path)
    router = ToolRouter(store, visit_id="review")
    session = FakeSession([])
    ws = FakeWS([])
    bridge = LiveBridge(ws, router, store, Settings(api_key="x"), connect=lambda cfg: FakeCM(session))
    await bridge.handle(msg(server_content=types.LiveServerContent(
        input_transcription=types.Transcription(text="Priya Devi ka visit hai MCP card 4471."))), session)
    await bridge.handle(msg(tool_call=types.LiveServerToolCall(
        function_calls=[fc("get_beneficiary_history", {"query":"Priya Devi MCP 4471"}, 1)])), session)
    await asyncio.sleep(.05)
    assert not router.identity_verified and not store.visits
    offers = [e for e in ws.sent_text if e["type"]=="identity_review_offer"]
    assert offers[-1]["text"]=="Priya Devi ka visit hai MCP card 4471."
    await bridge.handle(msg(server_content=types.LiveServerContent(turn_complete=True)),session)
    ws.incoming=[{"type":"websocket.receive","text":json.dumps({"type":"review_identity","text":offers[-1]["text"],
                    "revision":router.revision_token()})},{"type":"websocket.disconnect"}]
    await bridge._uplink(session)
    result=next(e for e in ws.sent_text if e["type"]=="identity_review_result")
    assert result["result"]["ok"] and result["visit"]["identity_source"]=="user_review"
    assert router.identity_verified and not router.identity_input_complete and not store.visits
    # Verified identity permits subsequent measurements, even with no final transcript;
    # it does not permit a model-only save.
    await bridge.handle(msg(tool_call=types.LiveServerToolCall(
        function_calls=[fc("get_beneficiary_history", {"query":"Priya Devi MCP 4471"}, 2)])),session)
    assert session.tool_responses[-1].response["identity_verified"]
    result=await router.call("update_visit",{"gestational_weeks":30,"bp_systolic":150,"bp_diastolic":100,
        "hb_g_dl":7.2,"weight_kg":60,"danger_signs":[]})
    assert result["ok"] and router.state()["complete"]
    assert not (await router.call("save_visit",{"confirmed":True}))["ok"]
    assert not store.visits


async def test_review_identity_rejects_wrong_partial_and_stale(tmp_path):
    store=Store(tmp_path)
    router=ToolRouter(store,visit_id="review-refuse")
    rev=router.revision_token()
    for text in ("Priya Devi","4471","Priya Devi MCP 5102","Priya Devi MCP 4471 5102",
                 "Priya Devi Meena Kumari MCP 4471","",None,True):
        assert not (await router.review_identity(text,rev))["ok"]
        assert not router.identity_verified
    assert not (await router.review_identity("Priya Devi MCP 4471","stale"))["ok"]
    assert not (await router.call("review_identity",{"text":"Priya Devi MCP 4471","revision":rev}))["ok"]
    assert not store.visits
    assert (await router.review_identity("प्रिया देवी MCP ४४७१",rev))["ok"]
    assert not (await router.review_identity("Meena Kumari MCP 5102",router.revision_token()))["ok"]
    assert router.beneficiary["id"]=="ben-4471" and router.identity_source=="user_review"
    assert not store.visits


async def test_user_review_does_not_cross_pending_lookup(tmp_path):
    store=Store(tmp_path)
    router=ToolRouter(store,visit_id="pending-review")
    session=FakeSession([])
    ws=FakeWS([])
    bridge=LiveBridge(ws,router,store,Settings(api_key="x"),connect=lambda cfg:FakeCM(session))
    await bridge.handle(msg(tool_call=types.LiveServerToolCall(
        function_calls=[fc("get_beneficiary_history",{"query":"Meena Kumari MCP 5102"},1)])),session)
    ws.incoming=[{"type":"websocket.receive","text":json.dumps({"type":"review_identity","text":"Priya Devi MCP 4471",
                   "revision":router.revision_token()})},{"type":"websocket.disconnect"}]
    await bridge._uplink(session)
    assert len(session.tool_responses)==1 and not session.tool_responses[0].response["ok"]
    assert bridge.pending_identity is None and router.beneficiary["id"]=="ben-4471"
    assert router.identity_source=="user_review" and not store.visits


from app.transcription import InputLifecycle, interaction_done

def test_model_aware_completion_contract():
    x=InputLifecycle("gemini-3.8-live")
    assert x.classify("Priya Devi MCP 4471",None)=="partial"  # no fresh audio
    x.reset()
    x.audio()
    assert x.classify("Priya Devi MCP 4471",None)=="final"
    assert x.classify("correction",None)=="invalid"
    x.reset()
    x.audio()
    assert x.classify("Priya Devi",False)=="partial"
    assert x.classify(" MCP 4471",None)=="partial"
    assert x.classify("",True)=="final"
    y=InputLifecycle("unknown-live")
    y.audio()
    assert y.classify("confirm save",None)=="partial"

def test_intermediate_completion_not_idle():
    assert not interaction_done(NS(turn_complete=True,interaction_status="IN_PROGRESS"))
    assert interaction_done(NS(turn_complete=True,interaction_status="IDLE"))
    assert interaction_done(NS(turn_complete=True))

async def test_single_final_event_identity_and_revision_bound_save(tmp_path):
    store=Store(tmp_path)
    router=ToolRouter(store,visit_id="single-final")
    session=FakeSession([])
    bridge=LiveBridge(FakeWS([]),router,store,Settings(api_key="x",model="gemini-3.8-live"),connect=lambda cfg:FakeCM(session))
    # Late final event after lookup: actual audio had been forwarded.
    bridge.input_lifecycle.audio()
    await bridge.handle(msg(tool_call=types.LiveServerToolCall(
        function_calls=[fc("get_beneficiary_history",{"query":"Priya Devi MCP 4471"},1)])),session)
    await bridge.handle(msg(server_content=types.LiveServerContent(
        input_transcription=types.Transcription(text="Priya Devi MCP 4471"))),session)
    assert router.identity_verified and not store.visits
    await bridge.handle(msg(server_content=types.LiveServerContent(turn_complete=True)),session)
    await router.call("update_visit",{"gestational_weeks":30,"bp_systolic":150,"bp_diastolic":100,
        "hb_g_dl":7.2,"weight_kg":60,"danger_signs":[]})
    readback=await router.call("begin_readback",{})
    assert readback["ok"]
    for m in turn(audio=True,output=readback["text"],complete=True):
        await bridge.handle(m,session)
    assert router.confirmation.phase=="awaiting_confirmation"
    bridge.input_lifecycle.audio()
    await bridge.handle(msg(server_content=types.LiveServerContent(
        input_transcription=types.Transcription(text="confirm save"))),session)
    await bridge.handle(msg(tool_call=types.LiveServerToolCall(
        function_calls=[fc("save_visit",{"confirmed":True},2)])),session)
    assert session.tool_responses[-1].response["ok"] and len(store.visits)==1

async def test_ambiguous_single_final_revokes_save_permission(tmp_path):
    store=Store(tmp_path)
    router=ToolRouter(store,visit_id="ambiguous-final")
    assert (await router.review_identity("Priya Devi MCP 4471",router.revision_token()))["ok"]
    await router.call("update_visit",{"gestational_weeks":30,"bp_systolic":150,"bp_diastolic":100,
        "hb_g_dl":7.2,"weight_kg":60,"danger_signs":[]})
    rb=await router.call("begin_readback",{})
    router.on_agent_audio()
    router.on_agent_text(rb["text"])
    router.on_turn_complete()
    session=FakeSession([])
    bridge=LiveBridge(FakeWS([]),router,store,Settings(api_key="x",model="gemini-3.8-live"),connect=lambda cfg:FakeCM(session))
    bridge.input_lifecycle.audio()
    for text in ("confirm save","no wait"):
        await bridge.handle(msg(server_content=types.LiveServerContent(
            input_transcription=types.Transcription(text=text))),session)
    assert not (await router.call("save_visit",{"confirmed":True}))["ok"]
    assert not store.visits


async def test_probe_counts_are_local_opt_in_and_content_free(tmp_path):
    store=Store(tmp_path)
    router=ToolRouter(store,visit_id="diag")
    session=FakeSession([])
    incoming=[{"type":"websocket.receive","bytes":b"\x01\x00"*320},
              {"type":"websocket.receive","bytes":b"\x00"*640},
              {"type":"websocket.receive","text":json.dumps({"type":"audio_end"})},
              {"type":"websocket.receive","text":json.dumps({"type":"probe_snapshot"})},
              {"type":"websocket.disconnect"}]
    ws=FakeWS(incoming)
    bridge=LiveBridge(ws,router,store,Settings(api_key="x",local_dev=True,live_diagnostics=True),connect=lambda cfg:FakeCM(session))
    await bridge.handle(msg(server_content=types.LiveServerContent(input_transcription=types.Transcription(text="private-example",finished=False))),session)
    await bridge._uplink(session)
    counts=next(e["counts"] for e in ws.sent_text if e["type"]=="probe_snapshot")
    assert counts["audio_frames_received"]==counts["audio_frames_forwarded"]==2
    assert counts["audio_bytes_forwarded"]==1280 and counts["nonzero_audio_frames_received"]==1
    assert counts["audio_end_forwarded"]==1 and counts["provider_input_transcription_events"]==1
    assert counts["input_finished_false"]==1 and counts["adapter_partial"]==1
    assert "private-example" not in json.dumps(counts)
    for local,enabled in ((True,False),(False,True),(False,False)):
        ws=FakeWS(incoming)
        bridge=LiveBridge(ws,router,store,Settings(api_key="x",local_dev=local,live_diagnostics=enabled),connect=lambda cfg:FakeCM(session))
        await bridge._uplink(session)
        assert bridge.diagnostics is None
        assert not any(e["type"]=="probe_snapshot" for e in ws.sent_text)


async def _ready_readback_bridge(tmp_path):
    store = Store(tmp_path)
    router = ToolRouter(store, visit_id="duplicate-readback")
    assert (await router.review_identity("Priya Devi MCP 4471", router.revision_token()))["ok"]
    assert (await router.call("update_visit", {
        "gestational_weeks": 30, "bp_systolic": 150, "bp_diastolic": 100,
        "hb_g_dl": 7.2, "weight_kg": 56, "danger_signs": [],
    }))["complete"]
    session = FakeSession([])
    bridge = LiveBridge(FakeWS([]), router, store,
                        Settings(api_key="x", model="gemini-3.8-live"),
                        connect=lambda cfg: FakeCM(session))
    rb = await router.call("begin_readback", {})
    assert rb["ok"]
    for m in turn(audio=True, output=rb["text"], complete=True):
        await bridge.handle(m, session)
    assert router.confirmation.phase == "awaiting_confirmation"
    return bridge, router, session, store


async def test_empty_duplicate_readback_completion_preserves_revision(tmp_path):
    bridge, router, session, store = await _ready_readback_bridge(tmp_path)
    revision = router.revision_token()
    for _ in range(2):
        await bridge.handle(msg(server_content=types.LiveServerContent(turn_complete=True)), session)
    assert router.confirmation.phase == "awaiting_confirmation"
    assert not (await router.call("save_visit", {"confirmed": True}))["ok"]
    bridge.input_lifecycle.audio()
    await bridge.handle(msg(server_content=types.LiveServerContent(
        input_transcription=types.Transcription(text="confirm save"))), session)
    await bridge.handle(msg(tool_call=types.LiveServerToolCall(
        function_calls=[fc("save_visit", {"confirmed": True}, 9)])), session)
    assert session.tool_responses[-1].response["ok"]
    assert len(store.visits) == 1
    assert router.saved_visit["confirmed_revision"] == revision
    assert router.saved_visit["slots"]["bp_systolic"] == 150


async def test_new_interaction_completion_revokes_readback(tmp_path):
    bridge, router, session, store = await _ready_readback_bridge(tmp_path)
    for m in turn(user="not yet", complete=False):
        await bridge.handle(m, session)
    await bridge.handle(msg(server_content=types.LiveServerContent(turn_complete=True)), session)
    assert router.confirmation.phase == "draft"
    assert not (await router.call("save_visit", {"confirmed": True}))["ok"]
    assert not store.visits


async def test_interruption_and_changed_revision_not_resurrected(tmp_path):
    bridge, router, session, store = await _ready_readback_bridge(tmp_path)
    for m in turn(interrupted=True):
        await bridge.handle(m, session)
    await bridge.handle(msg(server_content=types.LiveServerContent(turn_complete=True)), session)
    assert router.confirmation.phase == "draft"
    rb = await router.call("begin_readback", {})
    for m in turn(audio=True, output=rb["text"], complete=True):
        await bridge.handle(m, session)
    await router.call("update_visit", {"weight_kg": 57})
    await bridge.handle(msg(server_content=types.LiveServerContent(turn_complete=True)), session)
    router.on_user_text("confirm save")
    assert not (await router.call("save_visit", {"confirmed": True}))["ok"]
    assert not store.visits


async def test_readback_rejection_diagnostics_are_content_free(tmp_path, caplog):
    import logging
    caplog.set_level(logging.INFO, logger="vaaniseva.live")
    bridge, router, session, store = await _ready_readback_bridge(tmp_path)
    # Opt in only for this isolated synthetic bridge.
    from collections import Counter
    bridge.diagnostics = Counter()
    rb = await router.call("begin_readback", {})
    for m in turn(audio=True, output=rb["text"].replace("weight kg 56", "weight kg 57"),
                  complete=True):
        await bridge.handle(m, session)
    assert router.confirmation.phase == "draft"
    assert bridge.diagnostics["readback_transcript_mismatch"] == 1
    assert bridge.diagnostics["readback_rejected"] == 1
    assert not bridge.diagnostics["readback_missing_audio"]
    lines = [r.getMessage() for r in caplog.records
             if r.getMessage().startswith("synthetic_readback_event ")]
    events = [json.loads(line.split(" ", 1)[1]) for line in lines]
    completion = next(e for e in events if e["event"] == "completion_attempt")
    assert completion["audio_seen"] and not completion["exact_match"]
    assert completion["first_difference"] >= 0
    assert all(set(e) == {"event", "provider_message", "phase", "audio_seen",
                          "expected_tokens", "observed_tokens", "first_difference",
                          "exact_match"} for e in events)
    assert "Priya" not in " ".join(lines) and "weight" not in " ".join(lines)
    assert not store.visits


async def test_empty_completion_diagnostic_does_not_authorize_readback(tmp_path):
    from collections import Counter
    bridge, router, session, store = await _ready_readback_bridge(tmp_path)
    bridge.diagnostics = Counter()
    assert (await router.call("begin_readback", {}))["ok"]
    await bridge.handle(msg(server_content=types.LiveServerContent(turn_complete=True)), session)
    assert bridge.diagnostics["readback_missing_audio"] == 1
    assert bridge.diagnostics["readback_empty_transcript"] == 1
    assert bridge.diagnostics["readback_transcript_mismatch"] == 1
    assert router.confirmation.phase == "draft"
    router.on_user_text("confirm save")
    assert not (await router.call("save_visit", {"confirmed": True}))["ok"]
    assert not store.visits


async def test_live_negative_screening_requires_explicit_final_report(tmp_path):
    store = Store(tmp_path)
    router = ToolRouter(store, visit_id="screening-evidence")
    assert (await router.review_identity("Priya Devi MCP 4471", router.revision_token()))["ok"]
    session = FakeSession([])
    bridge = LiveBridge(FakeWS([]), router, store, Settings(api_key="x"),
                        connect=lambda cfg: FakeCM(session))
    fields = {"gestational_weeks": 30, "bp_systolic": 140, "bp_diastolic": 90,
              "hb_g_dl": 7.2, "weight_kg": 56, "danger_signs": []}
    for m in turn([fc("update_visit", fields, 1)], user="BP 140/90 Hb 7.2 weight 56"):
        await bridge.handle(m, session)
    result = session.tool_responses[-1].response
    assert result["ok"] and result["withheld_fields"] == ["danger_signs"]
    assert router.draft["bp_systolic"] == 140
    assert "danger_signs" not in router.draft
    assert not router.state()["complete"]
    assert not (await router.call("begin_readback", {}))["ok"]
    await bridge.handle(msg(server_content=types.LiveServerContent(turn_complete=True)), session)
    for m in turn([fc("update_visit", {"danger_signs": []}, 2)], user="koi danger sign nahi hai"):
        await bridge.handle(m, session)
    assert router.draft["danger_signs"] == []
    assert router.state()["screening_status"] == "reported_none"
    assert router.state()["complete"] and not store.visits


async def test_live_negative_screening_cannot_erase_positive_report(tmp_path):
    store = Store(tmp_path)
    router = ToolRouter(store, visit_id="screening-correction")
    assert (await router.review_identity("Priya Devi MCP 4471", router.revision_token()))["ok"]
    router.on_user_text("severe headache")
    assert (await router.call_live("update_visit", {"danger_signs": ["severe_headache"]}))["ok"]
    router.on_turn_complete()
    for text, final in (("no danger signs", False), ("no", True),
                        ("severe headache and no other danger signs", True)):
        router.on_user_text(text, final=final)
        result = await router.call_live("update_visit", {"danger_signs": []})
        assert result["withheld_fields"] == ["danger_signs"]
        assert router.draft["danger_signs"] == ["severe_headache"]
        router.on_turn_complete()
    assert not store.visits


def test_explicit_negative_screening_multilingual_and_ambiguous():
    from app.confirmation import explicit_negative_screening
    for text in ("No danger signs.", "koi danger sign nahi hai", "कोई डेंजर साइन नहीं है"):
        assert explicit_negative_screening(text, "anc")
    assert explicit_negative_screening("danger signs edhuvum illa", "hbnc")
    for text in ("no", "no other danger signs", "no danger signs?", "BP 140/90",
                 "severe headache and no danger signs", "no danger signs but bleeding"):
        assert not explicit_negative_screening(text, "anc")


async def _start_provider_readback(tmp_path, model="gemini-3.8-live"):
    store = Store(tmp_path)
    router = ToolRouter(store, visit_id="provider-readback")
    assert (await router.review_identity("Priya Devi MCP 4471", router.revision_token()))["ok"]
    assert (await router.call("update_visit", {
        "gestational_weeks": 30, "bp_systolic": 150, "bp_diastolic": 100,
        "hb_g_dl": 7.2, "weight_kg": 56, "danger_signs": [],
    }))["complete"]
    session = FakeSession([])
    bridge = LiveBridge(FakeWS([]), router, store, Settings(api_key="x", model=model),
                        connect=lambda cfg: FakeCM(session))
    for m in turn([fc("begin_readback", {}, 10)]):
        await bridge.handle(m, session)
    assert session.tool_responses[-1].response["ok"]
    return bridge, router, session, store, session.tool_responses[-1].response["text"]


async def test_tool_boundary_before_readback_audio(tmp_path):
    bridge, router, session, store, expected = await _start_provider_readback(tmp_path)
    try:
        await bridge.handle(msg(server_content=types.LiveServerContent(turn_complete=True)), session)
        assert router.confirmation.phase == "readback"
        assert not router.confirmation.audio_seen
        assert not (await router.call("save_visit", {"confirmed": True}))["ok"]
        for m in turn(audio=True, output=expected):
            await bridge.handle(m, session)
        assert router.confirmation.phase == "readback"
        await bridge.handle(msg(server_content=types.LiveServerContent(turn_complete=True)), session)
        assert router.confirmation.phase == "awaiting_confirmation"
        bridge.input_lifecycle.audio()
        await bridge.handle(msg(server_content=types.LiveServerContent(
            input_transcription=types.Transcription(text="confirm save"))), session)
        for m in turn([fc("save_visit", {"confirmed": True}, 11)]):
            await bridge.handle(m, session)
        assert session.tool_responses[-1].response["ok"]
        assert len(store.visits) == 1
        assert router.saved_visit["confirmed_revision"] == router.revision_token()
    finally:
        bridge._clear_readback_output()


async def test_second_empty_boundary_fails_closed(tmp_path):
    bridge, router, session, store, expected = await _start_provider_readback(tmp_path)
    try:
        for _ in range(2):
            await bridge.handle(msg(server_content=types.LiveServerContent(turn_complete=True)), session)
        assert router.confirmation.phase == "draft"
        for m in turn(audio=True, output=expected, complete=True):
            await bridge.handle(m, session)
        router.on_user_text("confirm save")
        assert not (await router.call("save_visit", {"confirmed": True}))["ok"]
        assert not store.visits
    finally:
        bridge._clear_readback_output()


async def test_readback_output_timeout_rejects_late_audio(tmp_path, monkeypatch):
    import app.live_bridge as lb
    monkeypatch.setattr(lb, "READBACK_OUTPUT_TIMEOUT_S", 0.01)
    bridge, router, session, store, expected = await _start_provider_readback(tmp_path)
    try:
        await bridge.handle(msg(server_content=types.LiveServerContent(turn_complete=True)), session)
        await asyncio.sleep(0.05)
        assert router.confirmation.phase == "draft"
        for m in turn(audio=True, output=expected, complete=True):
            await bridge.handle(m, session)
        router.on_user_text("confirm save")
        assert not (await router.call("save_visit", {"confirmed": True}))["ok"]
        assert not store.visits
    finally:
        bridge._clear_readback_output()


async def test_deferred_boundary_interruption_revokes_readback(tmp_path):
    bridge, router, session, store, expected = await _start_provider_readback(tmp_path)
    try:
        await bridge.handle(msg(server_content=types.LiveServerContent(turn_complete=True)), session)
        for m in turn(interrupted=True):
            await bridge.handle(m, session)
        for m in turn(audio=True, output=expected, complete=True):
            await bridge.handle(m, session)
        assert router.confirmation.phase == "draft"
        router.on_user_text("confirm save")
        assert not (await router.call("save_visit", {"confirmed": True}))["ok"]
        assert not store.visits
    finally:
        bridge._clear_readback_output()


async def test_exact_readback_waits_for_delayed_real_boundary(tmp_path):
    bridge, router, session, store, expected = await _start_provider_readback(tmp_path)
    try:
        await bridge.handle(msg(server_content=types.LiveServerContent(turn_complete=True)), session)
        for m in turn(audio=True, output=expected):
            await bridge.handle(m, session)
        await bridge.handle(msg(server_content=types.LiveServerContent(generation_complete=True)), session)
        assert router.confirmation.phase == "readback"
        assert router.confirmation.audio_seen
        assert not (await router.call("save_visit", {"confirmed":True}))["ok"]
        await bridge.handle(msg(server_content=types.LiveServerContent(turn_complete=True)), session)
        assert router.confirmation.phase == "awaiting_confirmation"
        assert not (await router.call("save_visit", {"confirmed":True}))["ok"]
        assert not store.visits
    finally:
        bridge._clear_readback_output()


async def test_user_input_at_readback_boundary_revokes_permission(tmp_path):
    bridge, router, session, store, expected = await _start_provider_readback(tmp_path)
    try:
        await bridge.handle(msg(server_content=types.LiveServerContent(turn_complete=True)), session)
        for m in turn(audio=True, output=expected):
            await bridge.handle(m, session)
        await bridge.handle(msg(server_content=types.LiveServerContent(
            turn_complete=True, input_transcription=types.Transcription(text="no wait"))), session)
        assert router.confirmation.phase == "draft"
        router.on_user_text("confirm save")
        assert not (await router.call("save_visit", {"confirmed":True}))["ok"]
        assert not store.visits
    finally:
        bridge._clear_readback_output()


def test_negative_screening_after_measurement_only_sentence():
    from app.confirmation import explicit_negative_screening
    assert explicit_negative_screening("BP 110/70, Hb 11.5, weight 50 kilo. Koi danger sign nahi hai.", "anc")
    assert not explicit_negative_screening("Severe headache. Koi danger sign nahi hai.", "anc")
    assert not explicit_negative_screening("BP 110/70? No danger signs.", "anc")
    assert not explicit_negative_screening("BP 110/70. No other danger signs.", "anc")


async def test_invalid_maternal_weight_cannot_be_saved(tmp_path):
    store = Store(tmp_path)
    router = ToolRouter(store, visit_id="invalid-weight")
    assert (await router.review_identity("Priya Devi MCP 4471", router.revision_token()))["ok"]
    result = await router.call("update_visit", {
        "gestational_weeks":30,"bp_systolic":140,"bp_diastolic":90,
        "hb_g_dl":7.2,"weight_kg":7,"danger_signs":[]})
    assert not result["complete"] and "Repeat the maternal weight" in result["next_step"]
    assert not (await router.call("begin_readback", {}))["ok"]
    assert not (await router.call("save_visit", {"confirmed":True}))["ok"]
    assert not store.visits


def test_tanglish_negative_requires_complete_measurement_report():
    from app.confirmation import explicit_negative_screening
    for report in (
        "Baby-ku ezhu naal aachu, weight 2400 grams, temperature 36.9, breastfeeding nalla irukku. Vera danger signs illai.",
        "Baby ku 7 naal aachu. Weight 2400 grams, temperature 36.9, breastfeeding nalla irukku. Vera danger signs illa.",
    ):
        assert explicit_negative_screening(report, "hbnc")
        assert not explicit_negative_screening(report, "anc")
        assert not explicit_negative_screening("Convulsions. " + report, "hbnc")
    assert not explicit_negative_screening("Vera danger signs illa", "hbnc")


async def test_live_screening_omitted_array_can_use_explicit_final_report(tmp_path):
    store = Store(tmp_path)
    router = ToolRouter(store, visit_id="explicit-screening")
    assert (await router.review_identity("Lakshmi MCP 7730", router.revision_token()))["ok"]
    report = "Baby ku 7 naal aachu. Weight 2400 grams, temperature 36.9, breastfeeding nalla irukku. Vera danger signs illa."
    fields = {"newborn_age_days":7,"newborn_weight_g":2400,"temperature_c":36.9,"breastfeeding_ok":True}
    router.on_user_text(report, final=False)
    await router.call_live("update_visit", fields)
    assert router.state()["screening_status"] == "unknown"
    router.on_turn_complete()
    router.on_user_text(report)
    result = await router.call_live("update_visit", fields)
    assert result["complete"] and router.draft["newborn_danger_signs"] == []
    assert not store.visits


async def test_barge_in_keeps_only_fresh_audio_marker(tmp_path):
    bridge, router, session, store, expected = await _start_provider_readback(tmp_path)
    try:
        for m in turn(audio=True, output=expected):
            await bridge.handle(m, session)
        bridge.audio_during_agent_output = True
        for m in turn(interrupted=True):
            await bridge.handle(m, session)
        assert bridge.input_lifecycle.audio_seen
        assert not router.identity_input_complete
        assert router.confirmation.phase == "draft"
        await bridge.handle(msg(server_content=types.LiveServerContent(
            input_transcription=types.Transcription(text="confirm save"))), session)
        assert router.identity_input_complete
        assert not (await router.call("save_visit", {"confirmed":True}))["ok"]
        assert not store.visits
    finally:
        bridge._clear_readback_output()


async def test_non_audio_payload_does_not_establish_readback(tmp_path):
    bridge, router, session, store, expected = await _start_provider_readback(tmp_path)
    try:
        await bridge.handle(msg(server_content=types.LiveServerContent(
            output_transcription=types.Transcription(text=expected),
            model_turn=types.Content(role="model", parts=[types.Part(inline_data=types.Blob(
                data=b"not-audio", mime_type="application/octet-stream"))]),
            turn_complete=True)), session)
        assert router.confirmation.phase == "draft"
        router.on_user_text("confirm save")
        assert not (await router.call("save_visit", {"confirmed":True}))["ok"]
    finally:
        bridge._clear_readback_output()
