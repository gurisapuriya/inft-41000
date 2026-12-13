import hashlib
import hmac
import json
import time
import uuid
from datetime import datetime, timezone
import os
from pathlib import Path

import joblib
import pandas as pd
from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel

MODEL_FEATURES = ["amount", "oldbalanceOrg", "newbalanceOrig", "oldbalanceDest", "newbalanceDest"]
MODEL_PATH = Path(__file__).parent / "week1_baseline_model.joblib"
API_KEY_HASH = os.environ.get("API_KEY_HASH")

app = FastAPI(title="FraudGuard Scoring API")
model = joblib.load(MODEL_PATH)


class Transaction(BaseModel):
    amount: float
    oldbalanceOrg: float
    newbalanceOrig: float
    oldbalanceDest: float
    newbalanceDest: float


def verify_api_key(x_api_key: str | None = Header(default=None)):
    if not API_KEY_HASH or not x_api_key or not hmac.compare_digest(
        hashlib.sha256(x_api_key.encode()).hexdigest(), API_KEY_HASH
    ):
        raise HTTPException(status_code=401, detail="Invalid API key")


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/predict")
def predict(transaction: Transaction, _authorized: None = Depends(verify_api_key)):
    start = time.perf_counter()
    row = pd.DataFrame([transaction.model_dump()])[MODEL_FEATURES]
    fraud_probability = float(model.predict_proba(row)[0, 1])
    print(json.dumps({
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "level": "INFO",
        "message": "prediction served",
        "request_id": uuid.uuid4().hex,
        "fraud_probability": fraud_probability,
        "latency_ms": round((time.perf_counter() - start) * 1000, 2),
    }), flush=True)
    return {
        "isFraud": bool(fraud_probability >= 0.5),
        "fraud_probability": round(fraud_probability, 4),
    }
