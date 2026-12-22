"""Local E5 inference and the small, precomputed catalog index."""

from collections import Counter
from functools import lru_cache
from math import log
from pathlib import Path
import os
import re
import sqlite3

import httpx

from .db import DB

MODEL_DIR = DB.parent / "e5"
INDEX_PATH = DB.parent / "semantic_index.npz"
INDEX_VERSION = "multilingual-e5-small-761b726-cases-v2"


@lru_cache(maxsize=1)
def encoder():
    import onnxruntime as ort
    from tokenizers import Tokenizer

    tokenizer = Tokenizer.from_file(str(MODEL_DIR / "tokenizer.json"))
    tokenizer.enable_truncation(max_length=384)
    tokenizer.enable_padding(pad_id=1, pad_token="<pad>")
    options = ort.SessionOptions()
    options.intra_op_num_threads = min(4, os.cpu_count() or 1)
    options.inter_op_num_threads = 1
    session = ort.InferenceSession(
        str(MODEL_DIR / "model.onnx"), options, providers=["CPUExecutionProvider"]
    )
    return tokenizer, session


def encode(texts, prefix):
    import numpy as np

    tokenizer, session = encoder()
    tokens = tokenizer.encode_batch([f"{prefix}: {text}" for text in texts])
    inputs = {
        "input_ids": np.asarray([item.ids for item in tokens], dtype=np.int64),
        "attention_mask": np.asarray(
            [item.attention_mask for item in tokens], dtype=np.int64
        ),
        "token_type_ids": np.asarray(
            [item.type_ids for item in tokens], dtype=np.int64
        ),
    }
    hidden = session.run(
        None, {item.name: inputs[item.name] for item in session.get_inputs()}
    )[0]
    mask = inputs["attention_mask"][..., None]
    pooled = (hidden * mask).sum(axis=1) / mask.sum(axis=1)
    return (pooled / np.linalg.norm(pooled, axis=1, keepdims=True)).astype(np.float32)


@lru_cache(maxsize=2)
def read_index(path: Path, _modified: int, version=INDEX_VERSION):
    import numpy as np

    with np.load(path, allow_pickle=False) as data:
        if data["version"].item() != version:
            raise ValueError("Index version mismatch")
        return dict(data)


def get_index():
    if not all(
        (MODEL_DIR / name).is_file() for name in ("model.onnx", "tokenizer.json")
    ):
        return None
    try:
        return read_index(INDEX_PATH, INDEX_PATH.stat().st_mtime_ns)
    except (ImportError, OSError, ValueError, KeyError):
        return None


def select_scores(values, ids, threshold, *, limit, margin):
    if len(values) == 0:
        return {}
    floor = max(threshold, float(values.max()) - margin)
    ranked = sorted(zip(ids, values), key=lambda pair: (-pair[1], pair[0]))
    return {doc: float(score) for doc, score in ranked[:limit] if score >= floor}


def chinese_bigrams(text):
    return {
        word[i : i + 2]
        for word in re.findall(r"[\u4e00-\u9fff]+", text)
        for i in range(len(word) - 1)
    }


def rank_query(
    query, candidates, index, vector, threshold=0.855, limit=20, margin=0.035
):
    selected = [i for i, doc in enumerate(index["ids"]) if doc in candidates]
    if not selected:
        return {}
    scores = index["summary"][selected] @ vector
    # An evidence question can match a short evidence field more directly than the case summary.
    evidence_scores = index["evidence"][selected] @ vector
    scores = scores + (evidence_scores - scores).clip(min=0) * 0.65
    # Give specific shared words a small bonus while keeping semantic-only matches eligible.
    tokens = chinese_bigrams(query)
    overlaps = [tokens & chinese_bigrams(candidates[index["ids"][i]]) for i in selected]
    frequency = Counter(token for overlap in overlaps for token in overlap)
    scores += [
        min(
            0.03,
            sum(
                min(0.006, 0.002 * log((len(selected) + 1) / (frequency[t] + 1)))
                for t in overlap
            ),
        )
        for overlap in overlaps
    ]
    return select_scores(
        scores, index["ids"][selected].tolist(), threshold, limit=limit, margin=margin
    )


def qwen_index():
    from .external_embeddings import INDEX_PATH as path, load_config

    try:
        config = load_config()
        return config, read_index(path, path.stat().st_mtime_ns, config.version)
    except (OSError, ValueError, KeyError):
        return None


@lru_cache(maxsize=256)
def qwen_query(config, query):
    from .external_embeddings import query_input, request

    with httpx.Client(timeout=5) as client:
        return request(client, config, [query_input(query)])[0][0]


def local_search(query, candidates):
    index = get_index()
    if index is None:
        return None
    try:
        vector = encode([query], "query")[0]
    except (ImportError, OSError):
        return None
    return rank_query(query, candidates, index, vector)


def rank_fusion(local, remote, remote_weight=1.25):
    """Combine rank positions. The cosine scales differ by model."""
    totals = {}
    for ranking, weight in ((local, 1.0), (remote, remote_weight)):
        for rank, doc in enumerate(ranking, 1):
            totals[doc] = totals.get(doc, 0) + weight / (8 + rank)
    return dict(sorted(totals.items(), key=lambda item: (-item[1], item[0]))[:20])


def fuse_queries(query, local, remote):
    # When Qwen has a clear lead, only admit nearby results for a specific
    # incident query. Evidence questions retain E5 coverage.
    evidence = bool(re.search("证据|摄像|监控|录像|录音|证言|取证", query))
    if evidence:
        return rank_fusion(local, remote, remote_weight=0.45)
    peak = next(iter(remote.values()), 0)
    if peak >= 0.55:
        shortlisted = {
            doc: value for doc, value in remote.items() if value >= peak - 0.095
        }
        corroborating = {
            doc: value for doc, value in local.items() if doc in shortlisted
        }
        return rank_fusion(corroborating, shortlisted)
    return rank_fusion(local, remote)


def search(query, candidates):
    if not candidates:
        return {}
    provider = os.getenv("CASE_SEARCH_PROVIDER")
    remote = qwen_index() if provider in ("qwen", "fusion") else None
    if remote:
        from .external_embeddings import cached_query

        config, index = remote
        try:
            vector = cached_query(config, query)
            if vector is None and (
                provider == "qwen" or os.getenv("CASE_SEARCH_ALLOW_REMOTE") == "1"
            ):
                vector = qwen_query(config, query)
            if vector is not None:
                ranking = rank_query(
                    query, candidates, index, vector, threshold=0.48, margin=0.1
                )
                if provider == "qwen":
                    return ranking
                return fuse_queries(
                    query, local_search(query, candidates) or {}, ranking
                )
        except (httpx.HTTPError, sqlite3.Error, ValueError, KeyError, TypeError):
            pass
    return local_search(query, candidates)


def neighbors(doc_id, candidates, mode, limit):
    provider = os.getenv("CASE_SEARCH_PROVIDER")
    remote = qwen_index() if provider in ("qwen", "fusion") else None
    local = neighbors_in(get_index(), doc_id, candidates, mode, limit)
    if not remote:
        return local
    related = neighbors_in(remote[1], doc_id, candidates, mode, limit, qwen=True)
    if provider == "qwen":
        return related if related is not None else local
    if mode == "method" and related:
        # A method match should also be supported by the overall case context.
        # Compare with the whole filtered catalog before intersecting the lists.
        context = (
            neighbors_in(
                remote[1], doc_id, candidates, "summary", 12, qwen=True, margin=0.07
            )
            or {}
        )
        related = {doc: score for doc, score in related.items() if doc in context}
        local = {doc: score for doc, score in (local or {}).items() if doc in related}
    if local is None and related is None:
        return None
    return dict(list(rank_fusion(local or {}, related or {}).items())[:limit])


def neighbors_in(index, doc_id, candidates, mode, limit, *, qwen=False, margin=None):
    if index is None:
        return None
    source = next((i for i, doc in enumerate(index["ids"]) if doc == doc_id), None)
    if source is None:
        return None
    vectors = (
        index["method"]
        if mode == "method" and index["has_method"][source]
        else index["summary"]
    )
    selected = [
        i
        for i, doc in enumerate(index["ids"])
        if doc in candidates and (vectors is index["summary"] or index["has_method"][i])
    ]
    scores = vectors[selected] @ vectors[source]
    return select_scores(
        scores,
        index["ids"][selected].tolist(),
        0.55 if qwen else 0.855,
        limit=limit,
        margin=margin if margin is not None else 0.10 if qwen else 0.04,
    )
