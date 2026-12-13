"""One short-lived FraudGuard ECS Express Mode lab. Uses the active AWS profile."""
import argparse
import csv
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError
import requests

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
STATE = DATA / "ecs_session.local.json"
REPORT = DATA / "ecs_evidence.json"
PAYMENT = {"amount": 2667.70, "oldbalanceOrg": 18983.07, "newbalanceOrig": 0.0,
           "oldbalanceDest": 5474.90, "newbalanceDest": 8142.60}
SCALING = {"minTaskCount": 1, "maxTaskCount": 3, "autoScalingMetric": "AVERAGE_CPU",
           "autoScalingTargetValue": 50}


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def write(path, obj):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, indent=2) + "\n")
    tmp.replace(path)


def call_until(fn, seconds, delay=10):
    deadline = time.monotonic() + seconds
    while True:
        result = fn()
        if result:
            return result
        if time.monotonic() >= deadline:
            raise TimeoutError(fn.__name__)
        time.sleep(delay)


class Lab:
    def __init__(self):
        conf = json.loads((DATA / "aws_config.json").read_text())
        self.region = conf["region"]
        self.account = conf["account_id"]
        self.session = boto3.Session(region_name=self.region)
        ident = self.client("sts").get_caller_identity()
        if ident["Account"] != self.account or ":assumed-role/" not in ident["Arn"]:
            raise RuntimeError("Use a temporary role for the Week 3 project.")
        self.ecs = self.client("ecs")
        self.iam = self.client("iam")
        self.logs = self.client("logs")
        self.ecr = self.client("ecr")
        self.sm = self.client("secretsmanager")
        self.cw = self.client("cloudwatch")
        self.elb = self.client("elbv2")
        self.state = json.loads(STATE.read_text()) if STATE.exists() else {}
        if self.state and self.state["account"] != self.account:
            raise RuntimeError("Project mismatch.")
        self.report = json.loads(REPORT.read_text()) if REPORT.exists() else {}

    def client(self, name):
        return self.session.client(name, config=Config(connect_timeout=6, read_timeout=45,
                                                       retries={"max_attempts": 3}))

    def record(self, **values):
        self.state.update(values)
        write(STATE, self.state)

    def evidence(self, **values):
        self.report.update(values)
        write(REPORT, self.report)

    @property
    def name(self):
        return self.state["name"]

    def role(self, kind, principal, policy):
        name = f"{self.name}-{kind}"
        trust = {"Version": "2012-10-17", "Statement": [
            {"Effect": "Allow", "Principal": {"Service": principal}, "Action": "sts:AssumeRole"}]}
        result = self.iam.create_role(RoleName=name, AssumeRolePolicyDocument=json.dumps(trust))
        self.record(**{kind: name})
        self.iam.attach_role_policy(RoleName=name, PolicyArn="arn:aws:iam::aws:policy/service-role/" + policy)
        return result["Role"]["Arn"]

    def provision(self):
        if self.state:
            raise RuntimeError("A previous lab session exists. Inspect it before starting again.")
        if self.region != "us-east-2":
            raise RuntimeError("Expected the course project in Ohio.")
        key = (DATA / "api_key.local").read_text().strip()
        digest = hashlib.sha256(key.encode()).hexdigest()
        if not key or digest != json.loads((DATA / "security_config.json").read_text())["api_key_hash"]:
            raise ValueError("Run Week 6 first.")
        if "Depends(verify_api_key)" not in (ROOT / "api/app.py").read_text():
            raise ValueError("Only the authenticated app may be deployed.")
        name = "fraudguard-" + secrets.token_hex(4)
        subprocess.run(["docker", "build", "--platform", "linux/arm64", "--provenance=false",
                        "-t", name, "api"], cwd=ROOT, check=True, timeout=240)
        self.record(account=self.account, name=name, region=self.region, started=now())
        self.report = {}
        self.evidence(started=self.state["started"], region=self.region, target="Amazon ECS Express Mode",
                      teardown_confirmed=False)
        print("Creating private ECR repository", flush=True)
        repo = self.ecr.create_repository(repositoryName=name, imageTagMutability="IMMUTABLE")["repository"]
        self.record(repository=repo["repositoryName"])
        self.upload_and_start(digest)

    def upload_and_start(self, digest):
        name = self.name
        repo = self.ecr.describe_repositories(repositoryNames=[name])["repositories"][0]
        uri = repo["repositoryUri"]
        registry = uri.split("/")[0]
        if registry != f"{self.account}.dkr.ecr.{self.region}.amazonaws.com":
            raise ValueError("Unexpected ECR registry")
        token = self.ecr.get_authorization_token()["authorizationData"][0]["authorizationToken"]
        with tempfile.TemporaryDirectory() as folder:
            config = Path(folder) / "config.json"
            config.write_text(json.dumps({"auths": {registry: {"auth": token}}}))
            config.chmod(0o600)
            subprocess.run(["docker", "tag", name, uri + ":lab"], check=True)
            host = subprocess.check_output(["docker", "context", "inspect", "--format",
                                            "{{.Endpoints.docker.Host}}"], text=True).strip()
            if not host.startswith("unix://"):
                raise ValueError("Expected a local Docker engine")
            subprocess.run(["docker", "--host", host, "--config", folder, "push", uri + ":lab"],
                           check=True, timeout=360, stdout=subprocess.DEVNULL)
        image = self.ecr.describe_images(repositoryName=name, imageIds=[{"imageTag": "lab"}])["imageDetails"][0]
        self.evidence(ecr_digest=image["imageDigest"], image_bytes=image["imageSizeInBytes"])
        print("Image verified. Creating the temporary secret and ECS roles", flush=True)
        secret = self.sm.create_secret(Name=name + "-key-hash", SecretString=digest)["ARN"]
        self.record(secret=secret)
        execution = self.role("execution", "ecs-tasks.amazonaws.com", "AmazonECSTaskExecutionRolePolicy")
        self.iam.put_role_policy(RoleName=self.state["execution"], PolicyName="ReadFraudGuardDigest",
                                 PolicyDocument=json.dumps({"Version": "2012-10-17", "Statement": [
                                     {"Effect": "Allow", "Action": "secretsmanager:GetSecretValue",
                                      "Resource": secret}]}))
        infra = self.role("infra", "ecs.amazonaws.com", "AmazonECSInfrastructureRoleforExpressGatewayServices")
        group = f"/ecs/{name}"
        self.logs.create_log_group(logGroupName=group)
        self.record(log_group=group)
        self.logs.put_retention_policy(logGroupName=group, retentionInDays=1)
        pattern = "{ $.fraud_probability > 0.9 }"
        self.logs.put_metric_filter(logGroupName=group, filterName="HighConfidence", filterPattern=pattern,
            metricTransformations=[{"metricName": "HighConfidence", "metricNamespace": "FraudGuard/" + name,
                                    "metricValue": "1"}])
        self.evidence(metric_filter=pattern, secret_source="Secrets Manager via ECS task execution role")
        cluster = self.ecs.create_cluster(clusterName=name)["cluster"]["clusterArn"]
        self.record(cluster=cluster)
        time.sleep(12)
        print("Starting ECS Express Mode", flush=True)
        result = self.ecs.create_express_gateway_service(
            serviceName=name, cluster=cluster, executionRoleArn=execution, infrastructureRoleArn=infra,
            cpu="256", memory="512", cpuArchitecture="ARM64", healthCheckPath="/health",
            primaryContainer={"image": uri + ":lab", "containerPort": 8000,
                              "secrets": [{"name": "API_KEY_HASH", "valueFrom": secret}],
                              "awsLogsConfiguration": {"logGroup": group, "logStreamPrefix": "api"}},
            scalingTarget=SCALING)
        self.record(service=result["service"]["serviceArn"])
        print("ECS accepted the service", flush=True)

    def service(self):
        return self.ecs.describe_express_gateway_service(serviceArn=self.state["service"])["service"]

    def ready(self):
        # Avoid a cached negative DNS response while AWS creates the hostname.
        if self.sample()["runningCount"] < 1:
            print("Waiting for a running Fargate task", flush=True)
            return None
        details = self.service()
        for config in details.get("activeConfigurations", []):
            task = config.get("taskDefinitionArn")
            if task and task != self.state.get("task"):
                self.record(task=task)
            for path in config.get("ingressPaths", []):
                if path.get("accessType") != "PUBLIC":
                    continue
                url = path["endpoint"].rstrip("/")
                if not url.startswith("https://"):
                    url = "https://" + url
                parts = urlsplit(url)
                if not (parts.hostname or "").endswith(f".ecs.{self.region}.on.aws"):
                    raise ValueError("Unexpected ECS hostname")
                try:
                    response = requests.get(url + "/health", timeout=6, allow_redirects=False)
                    if response.status_code == 200 and response.json() == {"status": "ok"}:
                        self.evidence(scaling=config["scalingTarget"], cpu_units=config["cpu"],
                                      memory_mib=config["memory"], architecture=config["cpuArchitecture"],
                                      health_status=200, healthy_at=now())
                        return url
                except requests.RequestException:
                    pass
        print("Waiting for HTTPS health check", details.get("status", {}).get("statusCode"), flush=True)
        return None

    def sample(self):
        service = self.ecs.describe_services(cluster=self.name, services=[self.name])["services"][0]
        stats = {k: service[k] for k in ("desiredCount", "runningCount", "pendingCount")}
        return {"time": now(), **stats}

    def test(self):
        from concurrent.futures import ThreadPoolExecutor
        import numpy as np
        url = call_until(self.ready, 900, 15)
        key = (DATA / "api_key.local").read_text().strip()
        headers = {"X-API-Key": key}
        def post(h):
            return requests.post(url + "/predict", json=PAYMENT, headers=h, timeout=10, allow_redirects=False)
        missing, wrong, valid = post({}), post({"X-API-Key": "invalid"}), post(headers)
        if (missing.status_code, wrong.status_code, valid.status_code) != (401, 401, 200):
            raise RuntimeError("Authentication check failed. Skipping load tests.")
        if valid.json() != {"isFraud": True, "fraud_probability": 0.91}:
            raise RuntimeError("Hosted prediction differs from the Week 5 contract.")
        self.evidence(auth_tests={"missing_key": missing.status_code, "invalid_key": wrong.status_code,
                                  "valid_key": valid.status_code}, prediction=valid.json())
        print("Live auth checks and prediction passed", flush=True)

        def timed(_):
            start = time.perf_counter()
            try:
                response = post(headers)
                if response.status_code == 200 and response.json() == valid.json():
                    return time.perf_counter() - start
            except requests.RequestException:
                pass
            return None

        samples = [self.sample()]
        with ThreadPoolExecutor(max_workers=10) as executor:
            times = list(executor.map(timed, range(25)))
        good = [v for v in times if v is not None]
        burst = {"n_total": len(times), "n_success": len(good), "success_rate": len(good)/len(times),
                 "avg_latency_s": float(np.mean(good)) if good else None,
                 "p95_latency_s": float(np.percentile(good, 95)) if good else None}
        samples.append(self.sample())
        self.evidence(burst=burst, task_samples=samples)
        print("Burst", burst, flush=True)
        if not good:
            raise RuntimeError("No successful burst requests")
        ramp = []
        for workers in (2, 5, 10):
            count = passed = 0
            start = time.perf_counter()
            with ThreadPoolExecutor(max_workers=workers) as executor:
                while time.perf_counter() - start < 5:
                    results = list(executor.map(timed, range(workers)))
                    passed += sum(t is not None for t in results)
                    count += len(results)
            elapsed = time.perf_counter() - start
            ramp.append({"user_count": workers, "duration_s": elapsed, "n_requests": count,
                         "n_success": passed, "rps": count/elapsed})
        samples.append(self.sample())
        self.evidence(ramp=ramp, task_samples=samples)
        print("Ramp", ramp, flush=True)
        env = {k: v for k, v in os.environ.items() if not k.startswith("AWS_")}
        env["FRAUDGUARD_API_KEY"] = key
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder) / "ecs"
            args = [sys.executable, "-m", "locust", "-f", "loadtest/locustfile.py", "--host", url,
                    "--users", "50", "--spawn-rate", "5", "--run-time", "1m", "--headless", "--csv", str(base)]
            with subprocess.Popen(args, cwd=ROOT, env=env, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL) as runner:
                start = time.monotonic()
                while runner.poll() is None:
                    if time.monotonic() - start > 100:
                        runner.terminate()
                        raise TimeoutError("Locust timeout")
                    samples.append(self.sample())
                    self.evidence(task_samples=samples)
                    time.sleep(10)
            if runner.returncode not in (0, 1):
                raise RuntimeError(f"Locust failed to run (exit {runner.returncode})")
            for suffix in ("stats", "stats_history"):
                f = base.with_name("ecs_" + suffix + ".csv")
                (ROOT / "loadtest" / f.name).write_text(f.read_text())
            with (ROOT / "loadtest/ecs_stats.csv").open() as f:
                stats = next(row for row in csv.DictReader(f) if row["Name"] == "/predict")
            self.evidence(locust={k: float(stats[k]) for k in ("Request Count", "Failure Count",
                          "Requests/s", "Median Response Time", "95%", "99%")}, load_ended=now())
            print("Locust", self.report["locust"], flush=True)

    def capture_metrics(self):
        revision = self.service()["activeConfigurations"][0]["serviceRevisionArn"]
        managed = self.ecs.describe_service_revisions(
            serviceRevisionArns=[revision])["serviceRevisions"][0]["ecsManagedResources"]
        arn = managed["ingressPaths"][0]["loadBalancer"]["arn"]
        start = datetime.fromisoformat(self.state["started"])
        metrics = {}
        for metric in ("RequestCount", "HTTPCode_Target_2XX_Count", "HTTPCode_Target_4XX_Count",
                       "HTTPCode_Target_5XX_Count", "HTTPCode_ELB_5XX_Count", "HTTPCode_ELB_4XX_Count",
                       "TargetResponseTime"):
            stat = "Average" if metric == "TargetResponseTime" else "Sum"
            results = self.cw.get_metric_statistics(
                Namespace="AWS/ApplicationELB", MetricName=metric,
                Dimensions=[{"Name": "LoadBalancer", "Value": arn.split("loadbalancer/")[1]}],
                StartTime=start, EndTime=datetime.now(timezone.utc), Period=60, Statistics=[stat])["Datapoints"]
            metrics[metric] = {p["Timestamp"].astimezone(timezone.utc).isoformat(): p[stat]
                               for p in sorted(results, key=lambda x: x["Timestamp"])}
        activity = self.client("application-autoscaling").describe_scaling_activities(
            ServiceNamespace="ecs", ResourceId=f"service/{self.name}/{self.name}",
            ScalableDimension="ecs:service:DesiredCount")["ScalingActivities"]
        entries = [dict(time=e["StartTime"].isoformat(), description=e["Description"], status=e["StatusCode"])
                   for e in activity]
        self.evidence(alb_minute_metrics=metrics, scaling_activity=entries, alb_observed_at=now())
        print("Load balancer requests observed", sum(metrics["RequestCount"].values()), flush=True)
        return sum(metrics["RequestCount"].values()) >= self.report["locust"]["Request Count"]

    def observe(self):
        info = self.ecs.describe_services(cluster=self.name, services=[self.name])["services"][0]
        self.record(task=info.get("taskDefinition") or self.state.get("task"))
        group = self.state["log_group"]
        records = self.logs.filter_log_events(logGroupName=group,
                 filterPattern=self.report["metric_filter"], limit=5)["events"]
        filters = self.logs.describe_metric_filters(logGroupName=group)["metricFilters"]
        measures = []
        start = datetime.fromisoformat(self.state["started"])
        for name in ("CPUUtilization", "MemoryUtilization"):
            points = self.cw.get_metric_statistics(Namespace="AWS/ECS", MetricName=name,
                Dimensions=[{"Name":"ClusterName","Value":self.name},{"Name":"ServiceName","Value":self.name}],
                StartTime=start, EndTime=datetime.now(timezone.utc), Period=60, Statistics=["Average"])["Datapoints"]
            if points:
                measures.append({"metric":name, "peak_minute_average":max(p["Average"] for p in points)})
        custom = self.cw.get_metric_statistics(Namespace="FraudGuard/"+self.name, MetricName="HighConfidence",
                StartTime=start, EndTime=datetime.now(timezone.utc), Period=60, Statistics=["Sum"])["Datapoints"]
        if custom:
            measures.append({"metric":"HighConfidence","sum":sum(p["Sum"] for p in custom)})
        samples = self.report["task_samples"] + [self.sample()]
        self.evidence(task_samples=samples, cloudwatch_metrics=measures,
                      metric_filter_verified=any(f["filterName"] == "HighConfidence" for f in filters),
                      matched_log_sample=[json.loads(r["message"]) for r in records[:1]], observed_at=now())
        print("CloudWatch", measures, "matching log events sampled", len(records), flush=True)
        return bool(records and custom and len(measures) == 3)

    def teardown(self):
        """Only remove the isolated resources recorded by provision() in this account."""
        if not self.state:
            return
        name = self.name
        if not re.fullmatch(r"fraudguard-[0-9a-f]{8}", name) or self.region != self.state["region"]:
            raise RuntimeError("Unexpected lab state")
        prefix = f"arn:aws:ecs:{self.region}:{self.account}:"
        expected = {"cluster": prefix + "cluster/" + name, "repository": name,
                    "log_group": "/ecs/" + name, "execution": name + "-execution",
                    "infra": name + "-infra"}
        for key, value in expected.items():
            if key in self.state and self.state[key] != value:
                raise ValueError(f"Unexpected {key} identifier")
        secret_prefix = f"arn:aws:secretsmanager:{self.region}:{self.account}:secret:{name}-key-hash-"
        if "secret" in self.state and not self.state["secret"].startswith(secret_prefix):
            raise ValueError("Unexpected secret identifier")

        def optional(fn, **kwargs):
            try:
                return fn(**kwargs)
            except ClientError as exc:
                if exc.response["Error"]["Code"] not in {
                    "ServiceNotFoundException", "ClusterNotFoundException", "ResourceNotFoundException",
                    "RepositoryNotFoundException", "NoSuchEntity", "LoadBalancerNotFound",
                    "TargetGroupNotFound", "ResourceNotFound"}:
                    raise
                return None

        # A connection failure can occur after AWS accepts a create request.
        if "cluster" in self.state and "service" not in self.state:
            existing = optional(self.ecs.describe_services, cluster=name, services=[name])
            for svc in (existing or {}).get("services", []):
                self.record(service=svc["serviceArn"])
        if "service" in self.state:
            arn = self.state["service"]
            if arn != prefix + f"service/{name}/{name}":
                raise ValueError("Unexpected service ARN")
            if not self.state.get("deleting"):
                details = optional(self.ecs.describe_express_gateway_service, serviceArn=arn)
                configs = (details or {}).get("service", {}).get("activeConfigurations", [])
                if configs:
                    revision = self.ecs.describe_service_revisions(
                        serviceRevisionArns=[configs[0]["serviceRevisionArn"]])["serviceRevisions"][0]
                    paths = revision.get("ecsManagedResources", {}).get("ingressPaths", [])
                    self.record(targets=[t["arn"] for path in paths for t in path.get("targetGroups", []) if "arn" in t],
                                balancers=[path["loadBalancer"]["arn"] for path in paths
                                           if path.get("loadBalancer", {}).get("arn")])
                response = optional(self.ecs.describe_services, cluster=name, services=[name])
                for service in (response or {}).get("services", []):
                    self.record(task=service.get("taskDefinition") or self.state.get("task"))
                    for attached in service.get("loadBalancers", []) if not self.state.get("targets") else []:
                        group = attached.get("targetGroupArn")
                        if group:
                            target = optional(self.elb.describe_target_groups, TargetGroupArns=[group])
                            if target:
                                self.record(targets=[group], balancers=target["TargetGroups"][0]["LoadBalancerArns"])
                print("Removing ECS Express service and managed infrastructure", flush=True)
                optional(self.ecs.delete_express_gateway_service, serviceArn=arn)
                self.record(deleting=True)

            def drained():
                status = optional(self.ecs.describe_services, cluster=name, services=[name])
                for svc in (status or {}).get("services", []):
                    if svc["status"] != "INACTIVE" or svc["runningCount"] or svc["pendingCount"]:
                        return False
                for lb in self.state.get("balancers", []):
                    if optional(self.elb.describe_load_balancers, LoadBalancerArns=[lb]):
                        return False
                for group in self.state.get("targets", []):
                    if optional(self.elb.describe_target_groups, TargetGroupArns=[group]):
                        return False
                return True
            call_until(drained, 1800, 15)
            self.evidence(service_removed=True, infrastructure_removed_at=now())

        if "cluster" in self.state:
            clusters = self.ecs.describe_clusters(clusters=[name])["clusters"]
            if clusters and clusters[0]["status"] == "ACTIVE":
                optional(self.ecs.delete_cluster, cluster=name)
        if "repository" in self.state:
            optional(self.ecr.delete_repository, repositoryName=name, force=True)
        if "secret" in self.state:
            secret = self.state["secret"]
            optional(self.sm.delete_secret, SecretId=secret, ForceDeleteWithoutRecovery=True)
        if "log_group" in self.state:
            optional(self.logs.delete_log_group, logGroupName=self.state["log_group"])
        for kind, policy in (("execution", "AmazonECSTaskExecutionRolePolicy"),
                             ("infra", "AmazonECSInfrastructureRoleforExpressGatewayServices")):
            if kind not in self.state:
                continue
            role = self.state[kind]
            if kind == "execution":
                optional(self.iam.delete_role_policy, RoleName=role, PolicyName="ReadFraudGuardDigest")
            optional(self.iam.detach_role_policy, RoleName=role,
                     PolicyArn="arn:aws:iam::aws:policy/service-role/" + policy)
            optional(self.iam.delete_role, RoleName=role)

        def verified():
            if optional(self.ecr.describe_repositories, repositoryNames=[name]):
                return False
            if "secret" in self.state and optional(self.sm.describe_secret, SecretId=self.state["secret"]):
                return False
            if any(optional(self.iam.get_role, RoleName=name + "-" + k) for k in ("execution", "infra")):
                return False
            if self.logs.describe_log_groups(logGroupNamePrefix="/ecs/" + name)["logGroups"]:
                return False
            return not any(c["status"] != "INACTIVE" for c in self.ecs.describe_clusters(clusters=[name])["clusters"])
        call_until(verified, 600, 10)
        self.evidence(teardown_confirmed=True, cleanup_verified_at=now(),
                      cleanup_checks=["service and tasks", "attached load balancer and target group",
                                      "cluster", "ECR", "secret", "log group", "two lab roles"])
        STATE.unlink()
        print("Lab cleanup verified", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["run", "cleanup"])
    args = parser.parse_args()
    lab = Lab()
    if args.action == "cleanup":
        lab.teardown()
    else:
        if lab.state:
            raise SystemExit("Previous run still recorded. Check before cleanup.")
        try:
            lab.provision()
            lab.test()
            call_until(lab.capture_metrics, 180, 15)
            call_until(lab.observe, 180, 20)
        finally:
            lab.teardown()
