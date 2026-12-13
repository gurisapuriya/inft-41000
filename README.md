# FraudGuard · INFT 41000

A fraud scoring pilot using synthetic payment records. The ten notebooks follow a random forest from its first evaluation through a simulated production incident. **The pilot remains a no-go for production.** The capstone candidate catches more fraud on the independent holdout, but both measured fairness gaps widen on the incident window.

## Evidence

| Week | Result | Files |
|---|---|---|
| 1–2 | Baseline, readiness review and environment recommendation | [Baseline](Notebooks/Week01.ipynb) · [Decision](Notebooks/Week02.ipynb) |
| 3 | Verified IAM identity, created the zero-spend budget, and checked an S3 round trip byte for byte | [Architecture](data/architecture.png) · [Notebook](Notebooks/Week03.ipynb) |
| 4 | Added seven features to 200,000 rows and verified the feature object in S3 | [Pipeline](Notebooks/Week04.ipynb) |
| 5 | Tested the local Docker API and verified the hosted prediction over HTTPS | [Screenshot](evidence/week05-predict.jpg) · [Notebook](Notebooks/Week05.ipynb) |
| 6 | Tested valid and invalid keys with Secrets Manager and a scoped ECS execution role | [API](api/app.py) · [Notebook](Notebooks/Week06.ipynb) |
| 7 | Compared customer tiers, SHAP and permutation importance | [Model card](Notebooks/Week07.ipynb) · [Report](data/fairness_report.json) |
| 8 | Compared the Docker and ECS runs at 50 users | [ECS CSV](loadtest/ecs_stats.csv) · [Local CSV](loadtest/local_stats.csv) · [Notebook](Notebooks/Week08.ipynb) |
| 9 | Registered two MLflow versions, ran CI and verified a CloudWatch metric filter | [MLOps report](data/mlops_report.json) · [Notebook](Notebooks/Week09.ipynb) |
| 10 | Diagnosed simulated drift, a fourfold traffic increase and a customer complaint | [Incident report](data/capstone_report.json) · [Notebook](Notebooks/Week10.ipynb) |

## Live deployment · December 13, 2026

[AWS closed App Runner to new customers](https://docs.aws.amazon.com/apprunner/latest/dg/apprunner-availability-change.html). This course adaptation used **Amazon ECS Express Mode in Ohio**. The authenticated API ran on Fargate behind an HTTPS Application Load Balancer. Weeks 5, 6, 8 and 9 used one temporary deployment. The original unauthenticated app ran only on loopback.

| Check | Observed result |
|---|---|
| Hosted prediction | HTTP 200, fraud probability 0.91. Missing and invalid credentials each returned HTTP 401. |
| Image and credentials | Private ECR image, ARM64, 0.25 vCPU, 512 MiB. The task execution role could retrieve the lab secret containing the API key digest. |
| Burst and ramp | 25/25 burst and 188/188 staged predictions passed. Burst p95 was 1.23 seconds. |
| Locust | 1,025/1,026 requests succeeded at 17.18 requests/s. Median latency was 1.5 seconds. The 95th percentile was 2.2 seconds. |
| Scaling | The policy allowed 1–3 tasks at a 50% CPU target. One task remained running throughout the samples. Peak one-minute mean CPU reached 88%. |
| Monitoring | CloudWatch counted 1,269 log events with probability above 0.9. This includes the repeated synthetic test payment. |
| Teardown | Verified the service, load balancer, target groups, task, cluster, repository, secret, log group and lab IAM roles were removed. |

![Latency during the hosted test](evidence/week08-ecs.png)

The hosted median exceeded the 200 ms classroom target. One load balancer 5xx appeared in the last load-test minute, but the telemetry cannot attribute the Locust failure to a specific request. The locally cached ECS DNS lookup failed initially. The test resolved the ECS hostname through the associated load balancer in-process with TLS verification enabled. [Recorded AWS observations](data/ecs_evidence.json) · [Locust history](loadtest/ecs_stats_history.csv)

**Billing.** The free plan stayed in place. Cost Explorer estimated $0.00 for December 1–13 when checked during teardown. Recent usage can post later. The zero-spend email alert and the private Week 3–4 S3 objects remain. The stored Week 8 projections use illustrative classroom rates. They do not measure the AWS bill.

## Optional cloud replay

The [lab script](scripts/ecs_lab.py) provisions real AWS resources, runs the tests and tears down the isolated deployment. It can consume AWS credits. Reviewing the saved evidence requires no AWS credentials.

1. Use the local setup below. Run Weeks 3–6 in order to regenerate the Git-ignored local config, key and model copy. Check that the final app requires authentication.
2. Sign in to the same project using a temporary role with permissions for the lab. Keep the Week 3 IAM profile separate. For this login method, install `python -m pip install awscrt` and run `aws login --profile fraudguard-lab --region us-east-2` with a dedicated profile.
3. With Docker Desktop running, use `AWS_PROFILE=fraudguard-lab python scripts/ecs_lab.py run` from the project root. Allow time for the load balancer to start and drain. Each new run replaces its evidence files.
4. If interrupted, retain the ignored `data/ecs_session.local.json` and run `AWS_PROFILE=fraudguard-lab python scripts/ecs_lab.py cleanup` with the same project. Verify cleanup, then run `aws logout --profile fraudguard-lab`.

The committed notebooks interpret the recorded deployment. A repeat run may produce different values. Week 10 retains the original ten-request concurrency assumption for the capacity exercise. The live service used CPU-based tracking.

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

For a notebook replay, use the project kernel and run in order. Weeks 3 and 4 write to AWS. They recreate the excluded AWS and pipeline config files. Week 5 writes the initial unauthenticated app. Run Week 6 afterward to restore the secured app and generate the private local test key. Week 8 reads the captured ECS test results. Keep the raw key and config files local. The training notebooks use the five original features required by the saved forest.

To recreate the MLflow records, run `python register_model.py` twice and then `MLFLOW_ALLOW_FILE_STORE=true mlflow ui --backend-store-uri file:./mlruns --host 127.0.0.1 --port 5051`. The two registry versions reproduce the baseline. The capstone's separate candidate is evaluated in memory.
