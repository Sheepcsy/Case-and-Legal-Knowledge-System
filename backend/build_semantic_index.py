"""Build or rebuild the case index using only the local SQLite snapshot."""

import argparse
from contextlib import closing
import json
import sqlite3
from tempfile import NamedTemporaryFile
from pathlib import Path

import numpy as np
import httpx

from .db import connect
from .semantic_search import INDEX_PATH, INDEX_VERSION, encode


def catalog_rows():
    with closing(connect()) as con:
        return con.execute("""
            SELECT l.id,l.title,l.summary,l.topic,l.learning_question,c.mo_description,c.mo_tags,c.evidence
            FROM learning_catalog l LEFT JOIN catalog c ON c.id=l.id ORDER BY l.id
        """).fetchall()


def build(rows=None, embed=encode, index_path=INDEX_PATH, version=INDEX_VERSION):
    if rows is None:
        rows = catalog_rows()
    passages = [
        "。".join(
            filter(
                None,
                [
                    row["title"],
                    row["summary"],
                    row["mo_description"],
                    row["topic"],
                    row["learning_question"],
                    *json.loads(row["evidence"] or "[]"),
                ],
            )
        )
        for row in rows
    ]
    methods = [
        (i, row["mo_description"] or "、".join(json.loads(row["mo_tags"] or "[]")))
        for i, row in enumerate(rows)
        if row["mo_description"] or json.loads(row["mo_tags"] or "[]")
    ]
    evidence_texts = [
        (i, "。".join(json.loads(row["evidence"] or "[]")))
        for i, row in enumerate(rows)
        if json.loads(row["evidence"] or "[]")
    ]
    vectors = []
    for start in range(0, len(passages), 12):
        vectors.append(embed(passages[start : start + 12], "passage"))
        if start % 60 == 0:
            print(f"已编码 {min(start + 12, len(rows))}/{len(rows)}", flush=True)
    summary = np.concatenate(vectors)
    method = np.zeros_like(summary)
    has_method = np.zeros(len(rows), dtype=np.bool_)
    for start in range(0, len(methods), 12):
        ids, texts = zip(*methods[start : start + 12])
        method[list(ids)] = embed(list(texts), "passage")
        has_method[list(ids)] = True
    evidence = np.zeros_like(summary)
    for start in range(0, len(evidence_texts), 12):
        ids, texts = zip(*evidence_texts[start : start + 12])
        evidence[list(ids)] = embed(list(texts), "passage")
    with NamedTemporaryFile(dir=index_path.parent, delete=False) as tmp:
        temp_path = Path(tmp.name)
    try:
        with temp_path.open("wb") as stream:
            np.savez(
                stream,
                version=version,
                ids=[row["id"] for row in rows],
                summary=summary,
                method=method,
                has_method=has_method,
                evidence=evidence,
            )
        temp_path.replace(index_path)
    finally:
        temp_path.unlink(missing_ok=True)
    print(f"索引写入 {len(rows)} 份文书、{len(methods)} 份手法向量")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--qwen", action="store_true")
    parser.add_argument("--allow-paid", action="store_true")
    parser.add_argument("--max-requests", type=int, default=60, choices=range(0, 61))
    args = parser.parse_args()
    if not args.qwen:
        build()
        return
    from .external_embeddings import BatchEncoder, INDEX_PATH as QWEN_PATH, load_config

    rows = catalog_rows()
    print(
        f"硅基流动 Qwen 向量索引，{len(rows)} 份；只发送既有摘要、标题、手法、专题、证据和学习问题。",
        flush=True,
    )
    if not args.allow_paid:
        print("仅预览，未发送请求。")
        return
    config = load_config()
    with (
        httpx.Client(timeout=35) as client,
        closing(sqlite3.connect(QWEN_PATH.with_suffix(".sqlite3"))) as cache,
    ):
        remote = BatchEncoder(config, client, cache, args.max_requests)
        try:
            build(rows, remote, QWEN_PATH, config.version)
        finally:
            print(
                f"本次请求 {remote.requests} 次，服务返回用量 {remote.tokens} tokens",
                flush=True,
            )


if __name__ == "__main__":
    main()
