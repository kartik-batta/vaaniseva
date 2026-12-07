"""Loopback-only deterministic fixture for CI. Never import into production."""
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
if os.environ.get("K_SERVICE"):
    raise RuntimeError("test fixture cannot run in Cloud Run")
os.environ.update(APP_LOCAL_DEV="true", GEMINI_API_KEY="fixture-only", STATE_BACKEND="memory",
                  FHIR_BACKEND="local", TEST_SMS_ENABLED="false", ACCESS_CODE="",
                  FRONTEND_DIST=str(ROOT / "frontend" / "dist"))
sys.path.insert(0, str(ROOT / "backend"))
from app import main

payloads = [
    {"transcript":"Priya Devi MCP 4471, no danger signs", "beneficiary_query":"4471","visit_type":"anc",
     "gestational_weeks":30,"bp_systolic":150,"bp_diastolic":100,"hb_g_dl":7.2,"weight_kg":56,"danger_signs":[]},
    {"transcript":"Lakshmi baby MCP 7730, vera danger signs illai", "beneficiary_query":"7730","visit_type":"hbnc",
     "newborn_age_days":7,"newborn_weight_g":2500,"temperature_c":36.9,"breastfeeding_ok":True,"newborn_danger_signs":[]},
]
calls = 0

async def generate(**kw):
    global calls
    if calls >= len(payloads):
        raise AssertionError("unexpected extra extraction")
    result = payloads[calls]
    calls += 1
    return SimpleNamespace(text=json.dumps(result))

main.offline_notes.generate = generate

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(main.app, host="127.0.0.1", port=8765)
