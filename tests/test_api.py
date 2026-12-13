"""Exercise the packaged app with an isolated key and the Week 1 artifact."""
import hashlib
import importlib.util
import json
import secrets
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
PAYLOAD = dict(amount=2667.70, oldbalanceOrg=18983.07, newbalanceOrig=0.0,
               oldbalanceDest=5474.90, newbalanceDest=8142.60)


@pytest.fixture
def service(tmp_path, monkeypatch):
    key = secrets.token_urlsafe(32)
    monkeypatch.setenv("API_KEY_HASH", hashlib.sha256(key.encode()).hexdigest())
    shutil.copy(ROOT / "api/app.py", tmp_path)
    shutil.copy(ROOT / "models/week1_baseline_model.joblib", tmp_path)
    spec = importlib.util.spec_from_file_location("scoring_app", tmp_path / "app.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    with TestClient(module.app) as client:
        yield module, client, {"X-API-Key": key}


def test_health_and_access_control(service):
    module, client, headers = service
    assert client.get("/health").json() == {"status": "ok"}
    for invalid in ({}, {"X-API-Key": "invalid"}):
        assert client.post("/predict", json=PAYLOAD, headers=invalid).status_code == 401
    module.API_KEY_HASH = None
    assert client.post("/predict", json=PAYLOAD, headers=headers).status_code == 401


def test_prediction_contract_and_log(service, capsys):
    module, client, headers = service
    config = json.loads((ROOT / "data/deployment_config.json").read_text())
    assert module.MODEL_FEATURES == config["model_features"] == list(module.model.feature_names_in_)
    response = client.post("/predict", json=PAYLOAD, headers=headers)
    assert response.status_code == 200
    assert response.json() == {"isFraud": True, "fraud_probability": 0.91}
    output = capsys.readouterr().out
    assert headers["X-API-Key"] not in output
    log = json.loads(output)
    assert log["request_id"] and log["latency_ms"] >= 0
    assert log["fraud_probability"] == 0.91


def test_missing_features_rejected(service):
    _, client, headers = service
    assert client.post("/predict", json={"amount": 1}, headers=headers).status_code == 422
