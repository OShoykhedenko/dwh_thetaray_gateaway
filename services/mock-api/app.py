from flask import Flask, request, jsonify
import random
import time
import os

app = Flask(__name__)

@app.get("/health")
def health():
    return "ok", 200

@app.post("/api/v1/ingest")
def ingest():
    payload = request.get_json(force=True) or {}
    items = payload.get("items", [])

    # occasionally simulate a 500 error
    fail_rate = float(os.getenv("MOCK_FAIL_RATE", "0.1"))
    if random.random() < fail_rate:
        return jsonify({"error": "temporary failure"}), 500

    results = []
    for it in items:
        status = "flagged" if random.random() < 0.2 else "ok"
        results.append({
            "record_key": it.get("record_key"),
            "status": status,
            "id": random.randint(1000, 9999),
        })

    time.sleep(0.05)
    return jsonify({"results": results}), 200

if __name__ == "__main__":
    port = int(os.getenv("PORT", "8080"))
    app.run(host="0.0.0.0", port=port)