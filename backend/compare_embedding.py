"""Small fixed comparison of semantic rankings before keyword fusion."""

import argparse
from contextlib import closing
import sqlite3

import httpx

from .db import DB, connect
from .external_embeddings import BatchEncoder, INDEX_PATH, load_config
from .semantic_search import encode, get_index, rank_query, read_index

QUERIES = [
    ("袭警", {"DA 23-0406", "A-14124"}, {"A-14628", "A-14259"}),
    (
        "交警拦车后司机动手打了执法人员",
        {"DA 23-0406", "A-14124"},
        {"A-14628", "A-14259"},
    ),
    ("车偷走之后把号码换掉再卖给别人", {"25-4029", "1574 WDA 2025"}, set()),
    ("现场没拍到冲突，附近摄像头有用吗", {"1-24-0931"}, set()),
    ("店铺摄像头没有覆盖停车场，附近商家的监控拍到了吗", {"1-24-0931"}, set()),
    ("电子签名能不能证明贷款是本人办的", {"2025AP001290"}, set()),
    ("别人冒我的名在网上借钱", {"2025AP001290"}, set()),
]


def compare():
    config = load_config()
    old = get_index()
    new = read_index(INDEX_PATH, INDEX_PATH.stat().st_mtime_ns, config.version)
    if old is None or not set(new["ids"]) == set(old["ids"]):
        raise SystemExit("两套索引的文书范围不同，请先重建索引")
    with closing(connect()) as con:
        rows = con.execute("""
            SELECT l.id,l.title,l.summary,l.case_number,c.evidence
            FROM learning_catalog l LEFT JOIN catalog c ON c.id=l.id
        """).fetchall()
    texts = {
        row["id"]: " ".join(
            filter(None, (row["title"], row["summary"], row["evidence"]))
        )
        for row in rows
    }
    dockets = {
        row["id"]: (row["case_number"] or row["id"][:8]).split("|")[0] for row in rows
    }
    queries = [q for q, _, _ in QUERIES]
    local = encode(queries, "query")
    with (
        httpx.Client(timeout=35) as client,
        closing(sqlite3.connect(INDEX_PATH.with_suffix(".sqlite3"))) as cache,
    ):
        remote = BatchEncoder(config, client, cache, 1)
        vectors = remote(queries, "query")
        use = (remote.requests, remote.tokens)
    lines = [
        "# E5 与 Qwen3-Embedding-8B 检索对照",
        "",
        "这是 7 条定向查询的对照。使用同样的字段和排序加权，比较关键词融合及召回阈值之前的前五条，",
        "以便观察向量召回本身。已知正反例用于定向验证，其余结果未逐条评审。",
        "",
        "| 查询 | E5 前五案号 | Qwen 前五案号 | 已知正例命中 E5 / Qwen | 已知反例命中 E5 / Qwen |",
        "|---|---|---|---|---|",
    ]
    for i, (query, gold, negatives) in enumerate(QUERIES):
        ranks = [
            [
                dockets[id]
                for id in rank_query(
                    query, texts, idx, vec, threshold=-1, limit=5, margin=2
                )
            ]
            for idx, vec in [(old, local[i]), (new, vectors[i])]
        ]
        positives = " / ".join(str(len(set(rank) & gold)) for rank in ranks)
        false = (
            " / ".join(str(len(set(rank) & negatives)) for rank in ranks)
            if negatives
            else "—"
        )
        lines.append(
            f"| {query} | {'、'.join(ranks[0])} | {'、'.join(ranks[1])} | {positives} | {false} |"
        )
    lines.extend(["", f"本次对照请求 {use[0]} 次，返回用量 {use[1]} tokens。"])
    path = DB.parent / "Qwen检索对照.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf8")
    print(f"对照结束，本次请求 {use[0]} 次，用量 {use[1]} tokens")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--allow-paid", action="store_true")
    if parser.parse_args().allow_paid:
        compare()
    else:
        print("仅预览，对照包含 7 条查询，未发起请求。")
