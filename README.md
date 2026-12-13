# FraudGuard · INFT 41000

A fraud scoring pilot using synthetic payment records. The ten notebooks follow a random forest from its first evaluation through a simulated production incident. **The pilot remains a no-go for production.** The capstone candidate catches more fraud on the independent holdout, but both measured fairness gaps widen on the incident window.

## Evidence

| Week | Result | Files |
|---|---|---|
| 1–2 | Baseline, readiness review and environment recommendation | [Baseline](Notebooks/Week01.ipynb) · [Decision](Notebooks/Week02.ipynb) |
| 3 | Verified IAM identity, created the zero-spend budget, and checked an S3 round trip byte for byte | [Architecture](data/architecture.png) · [Notebook](Notebooks/Week03.ipynb) |
| 4 | Added seven features to 200,000 rows and verified the feature object in S3 | [Pipeline](Notebooks/Week04.ipynb) |
| 5 | Built the Docker API and tested a real local prediction | [Screenshot](evidence/week05-predict.jpg) · [Notebook](Notebooks/Week05.ipynb) |
| 6 | Added key authentication and tested transaction splitting on synthetic data | [API](api/app.py) · [Notebook](Notebooks/Week06.ipynb) |
| 7 | Compared customer tiers, SHAP and permutation importance | [Model card](Notebooks/Week07.ipynb) · [Report](data/fairness_report.json) |
| 8 | Local Docker burst, ramp and Locust tests. All 2,201 Locust requests succeeded with 26 ms p95 latency | [CSV](loadtest/local_stats.csv) · [Notebook](Notebooks/Week08.ipynb) |
| 9 | Registered two baseline versions locally, tested the API and pipeline, added CI, logging and a rollback plan | [MLOps report](data/mlops_report.json) · [Notebook](Notebooks/Week09.ipynb) |
| 10 | Diagnosed simulated drift, a fourfold traffic increase and a customer complaint | [Incident report](data/capstone_report.json) · [Notebook](Notebooks/Week10.ipynb) |

## Cloud scope

The project account allowed S3 in Ohio (`us-east-2`) and denied bucket creation in Virginia. The raw and feature objects remain in the project bucket with all four S3 public-access blocks enabled. AWS Budgets confirmed the zero-spend email alert. Cost Explorer displayed $0.00 for December 1–13, 2026 when checked. Recent usage can appear later.

[AWS closed App Runner to new customers](https://docs.aws.amazon.com/apprunner/latest/dg/apprunner-availability-change.html) before this account was created. The console offered no service creation action. The course CLI user also lacked ECR, App Runner and Secrets Manager access. No plan upgrade, IAM expansion, cloud image push or hosted API deployment occurred.

**Pending coursework** includes the hosted prediction, Secrets Manager and role integration, App Runner scaling metrics, cloud load test, CloudWatch filter and cloud teardown verification. The local test containers were stopped. Both cloud teardown flags remain false. The scaling parameters in Week 10 are a capacity scenario. Confirm the account owner's MFA separately. An eligible course account or instructor-approved replacement is needed for cloud deployment.

## Run locally

Use Python 3.13 from the repository root. The automated tests use the checked-in synthetic model and deployment contract and require no AWS credentials.

```bash
python3.13 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
pytest tests/ -v
```

On a fresh clone copy the baseline into the Docker build context. This example generates a temporary key in memory and publishes only to loopback. After the test, run `docker compose -f api/docker-compose.yml down`.

```bash
cp models/week1_baseline_model.joblib api/
export FRAUDGUARD_API_KEY="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"
export API_KEY_HASH="$(python -c 'import hashlib, os; print(hashlib.sha256(os.environ["FRAUDGUARD_API_KEY"].encode()).hexdigest())')"
docker compose -f api/docker-compose.yml up --build -d
curl --retry 10 --retry-delay 1 --retry-connrefused http://127.0.0.1:8000/health
locust -f loadtest/locustfile.py --host http://127.0.0.1:8000 --users 50 --spawn-rate 5 --run-time 1m --headless
docker compose -f api/docker-compose.yml down
unset FRAUDGUARD_API_KEY API_KEY_HASH
```

For a notebook replay, use the project kernel and run in order. Weeks 3 and 4 write to AWS. They recreate the excluded AWS and pipeline config files. Week 5 writes the initial unauthenticated app. Run Week 6 afterward to restore the secured app and generate the private local test key. For the Week 8 notebook, start the authenticated container with the digest in `data/security_config.json` as API_KEY_HASH. Keep the raw key and config files local. The training notebooks use the five original features required by the saved forest.

To recreate the MLflow records, run `python register_model.py` twice and then `MLFLOW_ALLOW_FILE_STORE=true mlflow ui --backend-store-uri file:./mlruns --host 127.0.0.1 --port 5051`. The two registry versions reproduce the baseline. The capstone's separate candidate is evaluated in memory.
