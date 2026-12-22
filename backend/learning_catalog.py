"""Expose related materials to search with the confirmed source and admission reason."""

from collections import Counter
from contextlib import closing
import json

from .catalog import write_csv
from .db import DB, connect
from .model import EXTRACT_VERSION, RELATED_VERSION


CONFIRMED = {
    "1-26-0807": ("民事材料", "人际关系纠纷", "多次接触的记录如何支持保护令申请？"),
    "2185 EDA 2026": ("民事材料", "人际关系纠纷", "文书如何区分直接证据与传闻材料？"),
    "379864": (
        "民事材料",
        "人际关系纠纷",
        "法院在亲权争议中考察了哪些事实和服务记录？",
    ),
    "1:26-cv-01130": (
        "刑事关联程序",
        "证据与程序",
        "申请人提出了哪些证据争议，法院分别如何处理？",
    ),
    "25-3091": ("刑事关联程序", "证据与程序", "法院如何分析迟延披露的影响？"),
    "2:26-cv-00787": ("刑事关联程序", "证据与程序", "文书如何区分案情证据和程序争议？"),
    "3:26-cv-00448": (
        "刑事关联程序",
        "证据与程序",
        "证言和影像争议在这份文书中分别如何呈现？",
    ),
    "3:26-cv-00855": (
        "刑事关联程序",
        "证据与程序",
        "监督记录与申请人的程序主张各起什么作用？",
    ),
    "8:26-cv-03761": (
        "刑事关联程序",
        "证据与程序",
        "证人翻供与法院已确认的事实如何区分？",
    ),
}


def confirmed_rows(con):
    for number, (kind, topic, question) in CONFIRMED.items():
        matches = con.execute(
            """
            SELECT d.id,j.result FROM docs d JOIN jobs j ON j.doc=d.id
            WHERE case_number=? AND stage='extract' AND version=? AND status='ok'
            """,
            (number, EXTRACT_VERSION),
        ).fetchall()
        if not matches:
            continue  # A fresh database may not include the original experiment.
        if len(matches) != 1:
            raise ValueError(f"确认记录对应多份文书 {number}")
        row = matches[0]
        item = json.loads(row["result"])
        yield (
            row["id"],
            kind,
            topic,
            item["title"],
            item["summary"],
            question,
            "用户确认",
            row["result"],
        )


def rebuild(con):
    entries = {row[0]: row for row in confirmed_rows(con)}
    decisions = Counter()
    for row in con.execute(
        """
        SELECT doc,result,status,original_text FROM jobs JOIN docs ON doc=id
        WHERE stage='related' AND version=?
        """,
        (RELATED_VERSION,),
    ):
        if row["status"] != "ok":
            decisions["失败"] += 1
            continue
        result = json.loads(row["result"])
        card = result["card"]
        if card is None:
            decisions["排除"] += 1
            continue
        span = card["reference"]
        if row["original_text"][span["start"] : span["end"]] != span["quote"]:
            raise ValueError(f"复筛原文位置错误 {row['doc']}")
        decisions["命中"] += 1
        topic = card["topic"]
        if topic == "技术相关违法":
            topic = "技术相关违法争议"
        entries.setdefault(
            row["doc"],
            (
                row["doc"],
                "相关材料",
                topic,
                card["title"],
                card["summary"],
                card["learning_question"],
                "模型复筛 · " + result["reason"],
                row["result"],
            ),
        )
    with con:
        con.execute("""CREATE TABLE IF NOT EXISTS related_cards(
            id TEXT PRIMARY KEY, material_kind TEXT, topic TEXT, title TEXT, summary TEXT,
            learning_question TEXT, review TEXT, source_result TEXT
        )""")
        con.execute("DELETE FROM related_cards")
        con.executemany(
            "INSERT INTO related_cards VALUES (?,?,?,?,?,?,?,?)", entries.values()
        )
        con.execute("""CREATE VIEW IF NOT EXISTS learning_catalog AS
            SELECT id,title,case_number,date,original_text,category,summary,
                   '刑事案例库' AS material_kind, NULL AS topic, NULL AS learning_question
            FROM catalog
            UNION ALL
            SELECT d.id,r.title,d.case_number,d.date,d.original_text,NULL,r.summary,
                   r.material_kind,r.topic,r.learning_question
            FROM related_cards r JOIN docs d ON d.id=r.id
            WHERE NOT EXISTS(SELECT 1 FROM catalog c WHERE c.id=d.id)
        """)
    return decisions


def export(con):
    decisions = rebuild(con)
    write_csv(
        DB.parent / "补充案例.csv",
        con.execute("""
        SELECT r.id 文书ID, d.case_number 案号,r.material_kind 材料类型,r.topic 专题,r.title 标题,
               r.summary 摘要,r.learning_question 学习问题,r.review 收录依据,
               json_extract(r.source_result,'$.card.reference.quote') 复筛原文
        FROM related_cards r JOIN docs d ON d.id=r.id
        ORDER BY r.review<>'用户确认',r.topic,r.title
    """),
    )
    write_csv(
        DB.parent / "学习价值复筛台账.csv",
        con.execute(
            """
        SELECT d.id 文书ID,d.case_number 案号,j.status 执行状态,
               CASE WHEN j.status<>'ok' THEN '失败' WHEN json_type(j.result,'$.card')='object'
                    THEN '收录' ELSE '排除' END 复筛结果,
               json_extract(j.result,'$.reason') 复筛说明
        FROM jobs j JOIN docs d ON d.id=j.doc WHERE stage='related' AND version=?
        ORDER BY d.case_number
    """,
            (RELATED_VERSION,),
        ),
    )
    print(
        "复筛",
        dict(decisions),
        "补充案例",
        con.execute("SELECT count(*) FROM related_cards").fetchone()[0],
    )


if __name__ == "__main__":
    with closing(connect()) as con:
        export(con)
