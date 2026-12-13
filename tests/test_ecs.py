"""Check the submitted cloud evidence offline, without making AWS requests."""
import csv
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_hosted_prediction_and_auth():
    report = json.loads((ROOT / "data/ecs_evidence.json").read_text())
    assert report["auth_tests"] == {"missing_key": 401, "invalid_key": 401, "valid_key": 200}
    assert report["health_status"] == 200
    assert report["metric_filter_verified"]
    assert report["prediction"]["fraud_probability"] == report["matched_log_sample"][0]["fraud_probability"]
    assert report["scaling"]["minTaskCount"] == 1
    assert report["scaling"]["maxTaskCount"] == 3
    assert report["service_removed"] and report["teardown_confirmed"]


def test_cloud_report_matches_locust():
    report = json.loads((ROOT / "data/ecs_evidence.json").read_text())
    with (ROOT / "loadtest/ecs_stats.csv").open() as output:
        prediction = next(r for r in csv.DictReader(output) if r["Name"] == "/predict")
    for name, value in report["locust"].items():
        assert float(prediction[name]) == value
    assert report["locust"]["Request Count"] > 0
    assert report["burst"]["n_total"] == 25
    assert [stage["user_count"] for stage in report["ramp"]] == [2, 5, 10]


def test_cleanup_rejects_unrelated_resources():
    import importlib.util
    import pytest

    spec = importlib.util.spec_from_file_location("ecs_lab", ROOT / "scripts/ecs_lab.py")
    lab_module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(lab_module)
    # No session or clients are created. Validation runs before any AWS action.
    lab = object.__new__(lab_module.Lab)
    lab.region, lab.account = "us-east-2", "example"
    for field in ("service", "secret", "repository", "cluster", "execution", "infra", "log_group"):
        lab.state = {"name": "fraudguard-abcdef12", "region": lab.region, field: "unrelated"}
        with pytest.raises(ValueError, match="Unexpected"):
            lab.teardown()
