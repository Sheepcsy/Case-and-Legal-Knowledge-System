"""Local comparison, study prompts and saved work."""

from collections import Counter
import json
import re

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, field_validator

from .case_api import detail, library

router = APIRouter(prefix="/api")


class CaseSet(BaseModel):
    case_ids: list[str] = Field(min_length=2, max_length=5)

    @field_validator("case_ids")
    @classmethod
    def distinct(cls, value):
        if len(set(value)) != len(value):
            raise ValueError("请选择不同的文书")
        return value


class TopicDraft(CaseSet):
    title: str = Field(min_length=1, max_length=120)

    @field_validator("title")
    @classmethod
    def nonblank(cls, value):
        if not value.strip():
            raise ValueError("请输入专题标题")
        return value.strip()


class Topic(TopicDraft):
    content: str = Field(min_length=1, max_length=20000)


class NotePatch(BaseModel):
    note: str | None = Field(default=None, max_length=20000)
    favorite: bool | None = None


def comparison_cases(case_ids):
    cases = []
    for case_id in case_ids:
        case = detail(case_id)
        case.pop("original_text")
        cases.append(case)
    return cases


@router.post("/compare")
def compare(selection: CaseSet):
    return {"cases": comparison_cases(selection.case_ids)}


def prompts(case):
    questions = []
    if case["learning_question"]:
        questions.append(case["learning_question"])
    if case["evidence"]:
        questions.append("这些证据各自能说明什么？哪些结论需要其他材料印证？")
    if case["mo_description"]:
        questions.append("案情摘要中的核心行为是什么？哪些细节是当事人的主张？")
    if not questions:
        questions.append("原文中哪些信息属于当事人的陈述，哪些属于法院的判断？")
    return list(dict.fromkeys(questions))


@router.post("/cases/{case_id}/learning-points")
def learning_points(case_id: str):
    case = detail(case_id)
    sentences = re.split(r"(?<=[。！？])\s*", case["summary"] or "")
    findings = [
        sentence
        for sentence in sentences
        if re.search(
            r"法院(?:认为|认定|指出|裁定|判决)|上诉法院|陪审团认定|维持原判|发回重审",
            sentence,
        )
    ]
    points = [
        {"text": sentence, "source": "已存案情摘要", "reference": None}
        for sentence in findings[-2:]
    ]
    for index, evidence in enumerate(case["evidence"][:2]):
        references = case["evidence_references"]
        points.append(
            {
                "text": evidence,
                "source": "已存证据信息",
                "reference": references[index] if index < len(references) else None,
            }
        )
    if not points:
        points.extend(
            {"text": sentence, "source": "已存案情摘要", "reference": None}
            for sentence in [s for s in sentences if s.strip()][:2]
        )
    return {
        "case_id": case_id,
        "points": points,
    }


@router.post("/topics/draft")
def topic_draft(topic: TopicDraft):
    cases = comparison_cases(topic.case_ids)
    counts = Counter(tag for case in cases for tag in set(case["mo_tags"]))
    common = [tag for tag, count in sorted(counts.items()) if count == len(cases)]
    lines = ["共同线索"]
    if common:
        lines.append("全部案例共有的标签为" + "、".join(common) + "。")
    else:
        lines.append("现有标签未记录贯穿全部案例的共同项，可在核对原文后补充。")
    lines.extend(["", "逐案对照"])
    for number, case in enumerate(cases, 1):
        label = case["case_number"] or case["title"]
        lines.append(f"[{number}] {label}　{case['summary']}")
        if case["evidence"]:
            lines.append("已提取证据　" + "；".join(case["evidence"]))
    lines.extend(["", "复盘问题"])
    for number, case in enumerate(cases, 1):
        lines.append(f"[{number}] " + prompts(case)[0])
    lines.extend(["各案的核心行为、证据来源和证明范围有哪些不同？"])
    return {
        "title": topic.title,
        "case_ids": topic.case_ids,
        "content": "\n".join(lines),
    }


def ensure_schema(con):
    con.execute("""CREATE TABLE IF NOT EXISTS study_notes(
        case_id TEXT PRIMARY KEY, favorite INTEGER NOT NULL, note TEXT NOT NULL
    )""")
    con.execute("""CREATE TABLE IF NOT EXISTS study_topics(
        id INTEGER PRIMARY KEY, title TEXT NOT NULL, case_ids TEXT NOT NULL, content TEXT NOT NULL
    )""")


def has_table(con, name):
    return con.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone()


@router.get("/notes")
def notes(favorites_only: bool = False):
    with library() as con:
        if not has_table(con, "study_notes"):
            return {"items": []}
        rows = con.execute(
            """
            SELECT n.*,l.title,l.case_number FROM study_notes n JOIN learning_catalog l ON l.id=n.case_id
            WHERE (?=0 OR n.favorite=1) AND (n.favorite=1 OR n.note<>'')
            ORDER BY l.title,l.id
        """,
            (favorites_only,),
        ).fetchall()
    return {"items": [{**dict(row), "favorite": bool(row["favorite"])} for row in rows]}


@router.patch("/notes/{case_id}")
def save_note(case_id: str, patch: NotePatch):
    with library(write=True) as con, con:
        if not con.execute(
            "SELECT 1 FROM learning_catalog WHERE id=?", (case_id,)
        ).fetchone():
            raise HTTPException(404, "没有找到该文书")
        ensure_schema(con)
        row = con.execute(
            """
            INSERT INTO study_notes VALUES (?, coalesce(?,0),coalesce(?,''))
            ON CONFLICT(case_id) DO UPDATE SET
                favorite=coalesce(?,study_notes.favorite),note=coalesce(?,study_notes.note)
            RETURNING *
        """,
            (case_id, patch.favorite, patch.note, patch.favorite, patch.note),
        ).fetchone()
        return {**dict(row), "favorite": bool(row["favorite"])}


@router.get("/topics")
def topics():
    with library() as con:
        if not has_table(con, "study_topics"):
            return {"items": []}
        return {
            "items": [
                dict(row)
                for row in con.execute(
                    "SELECT id,title FROM study_topics ORDER BY id DESC"
                )
            ]
        }


def topic_response(row):
    return {**dict(row), "case_ids": json.loads(row["case_ids"])}


@router.get("/topics/{topic_id}")
def get_topic(topic_id: int):
    with library() as con:
        row = (
            con.execute("SELECT * FROM study_topics WHERE id=?", (topic_id,)).fetchone()
            if has_table(con, "study_topics")
            else None
        )
        if row is None:
            raise HTTPException(404, "没有找到该专题")
        return topic_response(row)


def store_topic(topic, topic_id=None):
    with library(write=True) as con, con:
        for case_id in topic.case_ids:
            if not con.execute(
                "SELECT 1 FROM learning_catalog WHERE id=?", (case_id,)
            ).fetchone():
                raise HTTPException(404, f"没有找到来源文书 {case_id}")
        ensure_schema(con)
        values = (topic.title, json.dumps(topic.case_ids), topic.content)
        if topic_id is None:
            row = con.execute(
                "INSERT INTO study_topics(title,case_ids,content) VALUES (?,?,?) RETURNING *",
                values,
            ).fetchone()
        else:
            row = con.execute(
                "UPDATE study_topics SET title=?,case_ids=?,content=? WHERE id=? RETURNING *",
                (*values, topic_id),
            ).fetchone()
        if row is None:
            raise HTTPException(404, "没有找到该专题")
        return topic_response(row)


@router.post("/topics", status_code=201)
def create_topic(topic: Topic):
    return store_topic(topic)


@router.put("/topics/{topic_id}")
def update_topic(topic_id: int, topic: Topic):
    return store_topic(topic, topic_id)
