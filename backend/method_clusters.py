"""Offline clustering of source-linked case methods."""

from collections import Counter
from contextlib import closing
from itertools import combinations
import json

import numpy as np
from sklearn.cluster import HDBSCAN

from .catalog import write_csv
from .db import DB, connect
from .semantic_search import INDEX_VERSION, get_index

SETTINGS = [(4, 3), (3, 2), (4, 2), (5, 3), (5, 4), (6, 4)]


def select_cases(con, indexed):
    rows = con.execute("""
        SELECT c.*,s.result FROM catalog c JOIN selection s ON s.doc=c.id
        ORDER BY length(c.mo_description) DESC,c.id
    """)
    selected = {}
    excluded = Counter()
    for row in rows:
        doc = row["id"]
        if not row["mo_description"] or doc not in indexed:
            excluded["无已索引手法描述"] += 1
            continue
        ref = json.loads(row["result"])["refs"]["mo_description"]
        if not ref or row["original_text"][ref["start"] : ref["end"]] != ref["quote"]:
            excluded["无可定位的手法原文"] += 1
            continue
        docket = "".join((row["case_number"] or "").split()).casefold()
        key = (docket, row["category"]) if docket else doc
        if key in selected:
            excluded["同案号同主类重复文书"] += 1
            continue
        selected[key] = {**dict(row), "ref": ref, "tags": json.loads(row["mo_tags"])}
    return list(selected.values()), excluded


def clusters(labels):
    return {
        int(label): set(np.flatnonzero(labels == label).tolist())
        for label in sorted(set(labels))
        if label >= 0
    }


def repeat_count(group, variants):
    return sum(
        any(
            len(group & candidate) / len(group | candidate) >= 0.7
            for candidate in groups.values()
        )
        for groups in variants
    )


def experiment():
    index = get_index()
    if index is None:
        raise SystemExit("找不到向量索引，请先运行 backend.build_semantic_index")
    indexed = {
        doc: n for n, doc in enumerate(index["ids"].tolist()) if index["has_method"][n]
    }
    with closing(connect()) as con:
        cases, excluded = select_cases(con, indexed)
    if len(cases) < max(max(pair) for pair in SETTINGS):
        raise SystemExit("样本不足")
    vectors = index["method"][[indexed[case["id"]] for case in cases]]
    similarities = np.clip(vectors @ vectors.T, -1.0, 1.0)
    fits = [
        HDBSCAN(
            min_cluster_size=size,
            min_samples=samples,
            metric="euclidean",
            cluster_selection_method="eom",
            copy=True,
        ).fit(vectors)
        for size, samples in SETTINGS
    ]
    families = [clusters(fit.labels_) for fit in fits]
    primary = families[0]
    lines = [
        "# Phase 7 · 作案手法聚类实验",
        "",
        f"对 {len(cases)} 份可定位手法原文的刑事文书聚类。向量版本为 {INDEX_VERSION}。",
        "同案号且同主类的文书仅保留手法描述较长的一份。不同案号仍可能涉及同案或关联案件。",
        *[f"- {reason} {count} 份" for reason, count in excluded.items()],
        "",
        "## 参数对照",
        "",
        "在归一化手法向量上使用欧氏距离及 EOM 簇选择。第一行为预设主方案。",
        "",
        "| 最小簇规模 | min_samples | 簇数 | 入簇 | 离群 |",
        "|---:|---:|---:|---:|---:|",
    ]
    for (size, samples), fit, groups in zip(SETTINGS, fits, families):
        noise = int((fit.labels_ == -1).sum())
        lines.append(
            f"| {size} | {samples} | {len(groups)} | {len(cases) - noise} | {noise} |"
        )
    lines.extend(
        [
            "",
            "## 主方案分组",
            "",
            "代表文书按与同簇成员的平均余弦相似度排序。参数复现指其余五组配置中，存在成员 Jaccard 重合度至少为 0.7 的簇的次数。",
            "重复标签只反映已有标签在簇内出现的频次，主类分布和成员原文可用于排查混簇。",
            "",
            "| 分组 | 文书数 | 参数复现 | 平均余弦 | 主类分布 | 重复标签 | 代表文书 |",
            "|---|---:|---:|---:|---|---|---|",
        ]
    )
    ranks = {}
    for label, members in primary.items():
        ordered = sorted(members)
        ranked = sorted(
            ordered,
            key=lambda i: (
                -float(np.mean([similarities[i, j] for j in ordered if j != i])),
                cases[i]["id"],
            ),
        )
        ranks.update({i: rank for rank, i in enumerate(ranked, 1)})
        count = repeat_count(members, families[1:])
        types = Counter(cases[i]["category"] for i in ordered)
        tags = Counter(tag for i in ordered for tag in set(cases[i]["tags"]))
        common = "、".join(
            f"{tag}（{n}）"
            for tag, n in sorted(tags.items(), key=lambda x: (-x[1], x[0]))[:5]
            if n >= 2
        )
        distribution = "、".join(f"{kind}（{n}）" for kind, n in types.most_common())
        average = np.mean([similarities[i, j] for i, j in combinations(ordered, 2)])
        reps = "；".join(
            f"{cases[i]['case_number'] or cases[i]['id'][:10]} {cases[i]['title']}"
            for i in ranked[:2]
        ).replace("|", "／")
        lines.append(
            f"| 簇 {label + 1} | {len(members)} | {count}/5 | {average:.3f} | {distribution} | {common or '无'} | {reps} |"
        )
    if not primary:
        lines.append("| 无可分组样本 | 0 | — | — | — | — | — |")
    lines.extend(
        [
            "",
            "## 复核方法",
            "",
            "- 从成员表的代表文书开始，按文书 ID 回查案例详情。引用区间使用 Unicode 字符索引，左闭右开。",
            "- 核对行为主体和对象，区分核心行为、程序背景、当事人主张和法院认定。",
            "- 样本覆盖有限，聚类和离群结果无法证明手法在现实中首次出现或形成趋势。",
        ]
    )
    (DB.parent / "手法聚类报告.md").write_text(
        "\n".join(lines) + "\n", encoding="utf-8"
    )
    with closing(connect()) as con:
        con.execute("""CREATE TEMP TABLE cluster_export (
            簇号 INTEGER, 代表顺序 INTEGER, 成员强度 REAL, 文书ID TEXT, 案号 TEXT,
            标题 TEXT, 主类 TEXT, 标签 TEXT, 引用起点 INTEGER, 引用终点 INTEGER
        )""")
        con.executemany(
            "INSERT INTO cluster_export VALUES (?,?,?,?,?,?,?,?,?,?)",
            [
                (
                    int(label) + 1 if label >= 0 else None,
                    ranks.get(i),
                    round(float(fits[0].probabilities_[i]), 4),
                    case["id"],
                    case["case_number"],
                    case["title"],
                    case["category"],
                    "、".join(case["tags"]),
                    case["ref"]["start"],
                    case["ref"]["end"],
                )
                for i, (label, case) in enumerate(zip(fits[0].labels_, cases))
            ],
        )
        write_csv(
            DB.parent / "手法聚类成员.csv",
            con.execute(
                "SELECT * FROM cluster_export ORDER BY 簇号 IS NULL, 簇号, 代表顺序, 文书ID"
            ),
        )
    print(
        f"{len(cases)} 份文书，主方案 {len(primary)} 簇，{int((fits[0].labels_ == -1).sum())} 份离群"
    )


if __name__ == "__main__":
    experiment()
