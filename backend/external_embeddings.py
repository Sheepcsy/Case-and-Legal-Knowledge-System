"""Opt-in Qwen embedding provider. Credentials never appear in diagnostics."""

from dataclasses import dataclass, field
import hashlib
from pathlib import Path
import sqlite3
from urllib.parse import urlsplit

import numpy as np

from .db import DB, ROOT

INDEX_PATH = DB.parent / "qwen_semantic_index.npz"
MODEL = "Qwen/Qwen3-Embedding-8B"
QUERY_INSTRUCTION = (
    "Instruct: Retrieve court cases that match the core incident, roles, "
    "and evidentiary issue described in the query.\nQuery:"
)
CACHE_PATH = INDEX_PATH.with_suffix(".sqlite3")


def query_input(text):
    return QUERY_INSTRUCTION + text


def cache_key(config, text):
    return hashlib.sha256((config.version + "\0" + text).encode()).hexdigest()


def cached_query(config, text):
    if not CACHE_PATH.is_file():
        return None
    from contextlib import closing

    with closing(sqlite3.connect(CACHE_PATH.as_uri() + "?mode=ro", uri=True)) as cache:
        row = cache.execute(
            "SELECT vector FROM vectors WHERE key=?",
            (cache_key(config, query_input(text)),),
        ).fetchone()
    if row is None:
        return None
    vector = np.frombuffer(row[0], dtype=np.float32)
    return vector if vector.shape == (4096,) and np.isfinite(vector).all() else None


@dataclass(frozen=True)
class Config:
    endpoint: str
    model: str
    key: str = field(repr=False)

    @property
    def version(self):
        return f"{self.endpoint}|{self.model}|cases-v2|query-instruction-v1"


def load_config(path: Path = ROOT / "embedding_api.txt"):
    values = {}
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        key, separator, value = line.partition(
            "=" if "=" in line.split(":", 1)[0] else ":"
        )
        if separator:
            values[key.strip().lower()] = value.strip().strip("'\"")
    base = values.get("base_url", "").rstrip("/")
    url = urlsplit(base)
    if (
        (url.scheme, url.netloc, url.path)
        not in {
            ("https", "api.siliconflow.cn", "/v1"),
            ("https", "api.siliconflow.cn", "/v1/embeddings"),
        }
        or url.query
        or url.fragment
    ):
        raise ValueError("向量服务地址必须是配置中的硅基流动 HTTPS 接口")
    if values.get("embedding_model") != MODEL or not values.get("api_key"):
        raise ValueError("请检查本地向量模型名和密钥配置")
    if not base.endswith("/embeddings"):
        base += "/embeddings"
    return Config(base, MODEL, values["api_key"])


def request(client, config, texts):
    response = client.post(
        config.endpoint,
        json={"model": config.model, "input": texts, "encoding_format": "float"},
        headers={"Authorization": "Bearer " + config.key},
    )
    response.raise_for_status()
    result = response.json()
    entries = sorted(result["data"], key=lambda item: item["index"])
    if [item["index"] for item in entries] != list(range(len(texts))):
        raise ValueError("向量响应的输入序号不完整")
    vectors = np.asarray([item["embedding"] for item in entries], dtype=np.float32)
    if vectors.shape != (len(texts), 4096) or not np.isfinite(vectors).all():
        raise ValueError("向量响应的维度或数值无效")
    norms = np.linalg.norm(vectors, axis=1, keepdims=True)
    if (norms == 0).any():
        raise ValueError("向量服务返回了零向量")
    return vectors / norms, int(result.get("usage", {}).get("total_tokens", 0))


class BatchEncoder:
    def __init__(self, config, client, cache: sqlite3.Connection, max_requests):
        self.config = config
        self.client = client
        self.cache = cache
        self.limit = max_requests
        self.requests = 0
        self.tokens = 0
        cache.execute(
            "CREATE TABLE IF NOT EXISTS vectors (key TEXT PRIMARY KEY, vector BLOB)"
        )

    def __call__(self, texts, prefix):
        inputs = [query_input(text) if prefix == "query" else text for text in texts]
        keys = [cache_key(self.config, text) for text in inputs]
        found = {}
        missing = {}
        for key, text in zip(keys, inputs):
            if key in found or key in missing:
                continue
            row = self.cache.execute(
                "SELECT vector FROM vectors WHERE key=?", (key,)
            ).fetchone()
            if row:
                found[key] = np.frombuffer(row[0], dtype=np.float32)
            else:
                missing[key] = text
        if missing:
            if self.requests >= self.limit:
                raise RuntimeError("已达到本次请求上限，已完成的向量可在下次运行时复用")
            self.requests += 1
            vectors, tokens = request(self.client, self.config, list(missing.values()))
            self.tokens += tokens
            with self.cache:
                self.cache.executemany(
                    "INSERT OR REPLACE INTO vectors VALUES (?,?)",
                    [(key, vector.tobytes()) for key, vector in zip(missing, vectors)],
                )
            found.update(zip(missing, vectors))
        return np.stack([found[key] for key in keys])
