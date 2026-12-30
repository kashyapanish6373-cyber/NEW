"""Query encoder for the supplied vectors: BAAI/bge-m3 at the recorded revision.

Loaded once by a small local service (python -m munshi.encoder), because worker processes are
short-lived. Encoded questions are kept on disk. If neither is available, search says so and
falls back to keywords instead of using an incompatible model.
"""
import json
import os
import sqlite3

import numpy as np

from .config import DATA, ENCODER_PORT, RUNTIME, jsonl


def _db():
    RUNTIME.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(RUNTIME / "query_vectors.sqlite", timeout=20)
    db.execute("create table if not exists q(text text primary key, v blob)")
    return db


def _supplied(query):
    rows = jsonl(DATA / "rag/query_examples.jsonl")
    for i, r in enumerate(rows):
        if r["query"] == query:
            return np.load(DATA / "rag/query_embeddings.npy", allow_pickle=False)[i]
    return None


def encode(query):
    query = " ".join(query.split())
    vector = _supplied(query)
    if vector is not None:
        return vector / np.linalg.norm(vector), "supplied query vector"
    db = _db()
    try:
        row = db.execute("select v from q where text=?", (query,)).fetchone()
        if row:
            return np.frombuffer(row[0], dtype=np.float32), "saved query vector"
        if os.environ.get("MUNSHI_NO_ENCODER") == "1":
            return None, "encoder switched off"
        import httpx
        try:
            reply = httpx.post(f"http://127.0.0.1:{ENCODER_PORT}/encode", json={"text": query}, timeout=60)
            reply.raise_for_status()
            vector = np.array(reply.json()["vector"], dtype=np.float32)
        except (httpx.HTTPError, ValueError, KeyError):
            return None, "encoder not running"
        db.execute("insert or replace into q values(?,?)", (query, vector.tobytes()))
        db.commit()
        return vector, "bge-m3"
    finally:
        db.close()


class Encoder:
    def __init__(self):
        # Use the pinned files already on this computer. Without this, the loader also fetches a second 2 GB copy from another revision.
        if os.environ.get("MUNSHI_ENCODER_DOWNLOAD") != "1":
            os.environ["HF_HUB_OFFLINE"] = "1"
        os.environ["DISABLE_SAFETENSORS_CONVERSION"] = "1"
        import torch
        from transformers import AutoModel, AutoTokenizer
        s = json.loads((DATA / "rag/encoder.json").read_text(encoding="utf-8"))
        args = {"revision": s["compatible_query_encoder_revision"]}
        self.torch = torch
        self.tokenizer = AutoTokenizer.from_pretrained(s["model_id"], **args)
        self.model = AutoModel.from_pretrained(s["model_id"], use_safetensors=False, **args).eval()

    def __call__(self, text):
        with self.torch.inference_mode():
            batch = self.tokenizer([text], return_tensors="pt", truncation=True, max_length=512)
            vector = self.model(**batch).last_hidden_state[:, 0]
            return self.torch.nn.functional.normalize(vector, dim=1)[0].float().numpy()


def main():
    import uvicorn
    from fastapi import Body, FastAPI
    try:
        encoder, app = Encoder(), FastAPI()
    except OSError:
        raise SystemExit("The bge-m3 encoder is not on this computer. To download it once (about 2.3 GB), set MUNSHI_ENCODER_DOWNLOAD=1 and run this again. Without it, search uses keywords only and says so.") from None

    @app.get("/health")
    def health():
        return {"ok": True}

    @app.post("/encode")
    def run(body: dict = Body(...)):
        return {"vector": [float(x) for x in encoder(str(body["text"])[:4000])]}

    print("encoder ready", flush=True)
    uvicorn.run(app, host="127.0.0.1", port=ENCODER_PORT, log_level="warning")


if __name__ == "__main__":
    main()
