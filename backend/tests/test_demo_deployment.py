import sys
from pathlib import Path
from dataclasses import replace
import pytest
from app.config import Settings, validate_synthetic_demo
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
from demo_deploy import assert_private, assert_revision, ENV, SECRETS, RUNTIME, smoke, rollout

def config():
    return Settings(api_key="fixture", access_code="x"*24, state_backend="memory", fhir_backend="local",
                    use_vertex=False, local_dev=False, live_diagnostics=False, test_sms_enabled=False,
                    test_sms_account="", test_sms_token="", test_sms_sender="", test_sms_recipient="",
                    fhir_store_path="", fhir_validate_abdm=False, admin_access_code="", anm_access_code="")

def test_demo_config():
    validate_synthetic_demo(config(), "vaaniseva-demo", True)
    for changes in ({"state_backend":"firestore"},{"fhir_backend":"gcp"},{"test_sms_enabled":True},
                    {"use_vertex":True},{"admin_access_code":"x"},{"access_code":""},{"api_key":None}):
        with pytest.raises(RuntimeError):
            validate_synthetic_demo(replace(config(), **changes), "vaaniseva-demo", True)
    with pytest.raises(RuntimeError):
        validate_synthetic_demo(config(), "vaaniseva-demo", False)
    with pytest.raises(RuntimeError):
        validate_synthetic_demo(config(), "vaaniseva", True)

def test_private_gate():
    assert_private({}, {"bindings":[]})
    for member in ("allUsers","allAuthenticatedUsers"):
        with pytest.raises(ValueError):
            assert_private({}, {"bindings":[{"members":[member]}]})
    with pytest.raises(ValueError):
        assert_private({"metadata":{"annotations":{"run.googleapis.com/invoker-iam-disabled":"true"}}}, {})

def test_revision_isolation():
    sha = "a"*40
    env = [{"name":k,"value":v} for k,v in {**ENV,"APP_BUILD_SHA":sha}.items()]
    env += [{"name":k,"valueFrom":{"secretKeyRef":{"name":v,"key":"latest"}}} for k,v in SECRETS.items()]
    rev = {"spec":{"serviceAccountName":RUNTIME,"containers":[{"env":env}]}}
    assert_revision(rev, sha)
    env.append({"name":"TEST_SMS_TOKEN","value":"fixture"})
    with pytest.raises(ValueError):
        assert_revision(rev, sha)

def test_public_or_wrong_image_refused():
    with pytest.raises(ValueError):
        smoke("https://fixture.run.app", "a"*40, "token", call=lambda *a:(200,b"{}"), sleep=lambda _:None)
    with pytest.raises(ValueError):
        rollout("a"*40, "production-image", "demo-1-1", "token", run=lambda *a:pytest.fail("Cloud called"))
