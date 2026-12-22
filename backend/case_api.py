"""Read-only endpoints for the local learning catalog."""

from contextlib import closing, contextmanager
from datetime import date
import json
from pathlib import Path
import re
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query

from .db import connect
from .model import CATEGORIES
from . import semantic_search

router = APIRouter(prefix="/api")
SEARCH_SYNONYMS = {
    term: group
    for group in json.loads(
        Path(__file__).with_name("search_synonyms.json").read_text(encoding="utf-8")
    )
    for term in group
}


@contextmanager
def library(*, write=False):
    with closing(connect()) as con:
        if not con.execute(
            "SELECT 1 FROM sqlite_master WHERE name='learning_catalog'"
        ).fetchone():
            raise HTTPException(
                503, "请先运行 python -m backend.learning_catalog 生成学习库"
            )
        con.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield con


@router.get("/overview")
def overview():
    with library() as con:
        groups = dict(
            con.execute(
                "SELECT material_kind, count(*) FROM learning_catalog GROUP BY 1"
            )
        )
        categories = dict(
            con.execute("SELECT category,count(*) FROM catalog GROUP BY 1")
        )
        tags = con.execute("""
            SELECT tag, count(DISTINCT doc) AS count FROM case_tags
            GROUP BY tag HAVING count(DISTINCT doc)>=2 ORDER BY count DESC,tag
        """).fetchall()
        topics = con.execute("""
            SELECT topic, count(*) AS count FROM learning_catalog WHERE topic IS NOT NULL
            GROUP BY topic ORDER BY count DESC,topic
        """).fetchall()
    return {
        "total": sum(groups.values()),
        "criminal": groups.get("刑事案例库", 0),
        "materials": groups,
        "categories": [
            {"name": name, "count": categories.get(name, 0)} for name in CATEGORIES
        ],
        "tags": [dict(row) for row in tags],
        "topics": [dict(row) for row in topics],
    }


@router.get("/cases")
def list_cases(
    q: Annotated[str, Query(max_length=150)] = "",
    category: str = "",
    material_kind: str = "",
    topic: str = "",
    tag: str = "",
    date_from: date | None = None,
    date_to: date | None = None,
    page: Annotated[int, Query(ge=1, le=100000)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
):
    if date_from and date_to and date_from > date_to:
        raise HTTPException(422, "起始日期应早于或等于截止日期")
    conditions = []
    params = []
    for field, value in (
        ("category", category),
        ("material_kind", material_kind),
        ("topic", topic),
    ):
        if value:
            conditions.append(f"l.{field}=?")
            params.append(value)
    if tag:
        conditions.append(
            "EXISTS(SELECT 1 FROM case_tags t WHERE t.doc=l.id AND t.tag=?)"
        )
        params.append(tag)
    for op, value in ((">=", date_from), ("<=", date_to)):
        if value:
            conditions.append(f"l.date{op}?")
            params.append(value.isoformat())
    query = " ".join(q.lower().split())
    terms = list(dict.fromkeys(query.split()))
    alternatives = [SEARCH_SYNONYMS.get(term, [term]) for term in terms]
    keyword_conditions = []
    keyword_params = []
    for group in alternatives:
        keyword_conditions.append("""EXISTS (
          SELECT 1 FROM json_each(?) AS keyword
          WHERE instr(lower(coalesce(l.case_number,'')||' '||l.title||' '||
            coalesce(l.summary,'')||' '||coalesce(c.mo_description,'')||' '||
            coalesce(l.topic,'')||' '||coalesce(l.learning_question,'')||' '||
            coalesce(c.evidence,'')),keyword.value)>0
          OR EXISTS(SELECT 1 FROM case_tags t WHERE t.doc=l.id AND
            (instr(lower(t.tag),keyword.value)>0 OR instr(lower(t.raw),keyword.value)>0))
        )""")
        keyword_params.append(json.dumps(group, ensure_ascii=False))
    relevance_order = ""
    relevance_params = []
    if terms:
        relevance_order = """
            CASE WHEN lower(l.case_number)=? THEN 0
                 WHEN instr(lower(l.title),?)>0 THEN 1
                 WHEN EXISTS(SELECT 1 FROM json_each(?) AS alias
                             WHERE instr(lower(l.title),alias.value)>0) THEN 2
                 ELSE 3 END,
        """
        title_terms = list(
            dict.fromkeys(term for group in alternatives for term in group)
        )
        relevance_params = [query, query, json.dumps(title_terms, ensure_ascii=False)]
    source = " FROM learning_catalog l LEFT JOIN catalog c ON c.id=l.id"
    columns = "SELECT l.id,l.title,l.case_number,l.date,l.category,l.summary,l.material_kind,l.topic"
    order = " ORDER BY " + relevance_order + "l.date DESC,l.title,l.id"
    filters = " WHERE " + " AND ".join(conditions) if conditions else ""
    all_conditions = conditions + keyword_conditions
    where = " WHERE " + " AND ".join(all_conditions) if all_conditions else ""
    with library() as con:
        keywords = con.execute(
            columns + source + where + order,
            [*params, *keyword_params, *relevance_params],
        ).fetchall()
        is_docket = re.fullmatch(r"[a-z0-9:/ .\-]+", query) and any(
            ch.isdigit() for ch in query
        )
        matches = {row["id"]: {**dict(row), "match": "keyword"} for row in keywords}
        scores = None
        if (
            query
            and not is_docket
            and not any((row["case_number"] or "").lower() == query for row in keywords)
        ):
            candidates = {}
            search_text = {}
            for row in con.execute(columns + ",c.evidence" + source + filters, params):
                item = dict(row)
                evidence = item.pop("evidence")
                candidates[item["id"]] = item
                search_text[item["id"]] = " ".join(
                    filter(None, (item["title"], item["summary"], evidence))
                )
            scores = semantic_search.search(query, search_text)
            if scores:
                for doc in scores:
                    if doc in matches:
                        matches[doc]["match"] = "hybrid"
                    else:
                        matches[doc] = {**dict(candidates[doc]), "match": "semantic"}
                keyword_ranks = {
                    row["id"]: 1 / (10 + rank) for rank, row in enumerate(keywords, 1)
                }
                semantic_ranks = {
                    doc: 1 / (10 + rank) for rank, doc in enumerate(scores, 1)
                }
                matches = dict(
                    sorted(
                        matches.items(),
                        key=lambda item: -(
                            1.4 * keyword_ranks.get(item[0], 0)
                            + semantic_ranks.get(item[0], 0)
                        ),
                    )
                )
    rows = list(matches.values())
    start = (page - 1) * page_size
    return {
        "total": len(rows),
        "page": page,
        "page_size": page_size,
        "mode": "hybrid" if scores is not None else "keyword" if query else "browse",
        "items": rows[start : start + page_size],
    }


@router.get("/cases/{doc_id}/similar")
def similar_cases(
    doc_id: str,
    mode: Literal["summary", "method"] = "summary",
    limit: Annotated[int, Query(ge=1, le=10)] = 5,
):
    with library() as con:
        source = con.execute(
            """
            SELECT l.case_number,c.mo_description,c.mo_tags FROM learning_catalog l
            LEFT JOIN catalog c ON c.id=l.id WHERE l.id=?
            """,
            (doc_id,),
        ).fetchone()
        if source is None:
            raise HTTPException(404, "没有找到该文书")
        effective_mode = (
            mode
            if (source["mo_description"] or json.loads(source["mo_tags"] or "[]"))
            else "summary"
        )
        candidates = {
            row["id"]: dict(row)
            for row in con.execute(
                """
                SELECT id,title,case_number,date,category,summary,material_kind,topic
                FROM learning_catalog WHERE id<>?
                AND (? IS NULL OR case_number IS NULL OR lower(case_number)<>lower(?))
                ORDER BY date DESC,title,id
            """,
                (doc_id, source["case_number"], source["case_number"]),
            )
        }
        shared = {}
        for row in con.execute(
            """
            SELECT other.doc,other.tag FROM case_tags origin JOIN case_tags other ON other.tag=origin.tag
            WHERE origin.doc=? GROUP BY other.doc,other.tag ORDER BY other.doc,other.tag
            """,
            (doc_id,),
        ):
            if row["doc"] in candidates:
                shared.setdefault(row["doc"], []).append(row["tag"])
    scores = semantic_search.neighbors(doc_id, candidates, effective_mode, limit)
    if scores is None:
        keys = sorted(shared, key=lambda doc: -len(shared[doc]))[:limit]
    else:
        keys = list(scores)
    return {
        "mode": effective_mode,
        "strategy": "semantic" if scores is not None else "tags",
        "items": [
            {
                **candidates[doc],
                "shared_tags": shared.get(doc, []),
                "match_reason": (
                    "手法描述相近"
                    if effective_mode == "method"
                    else "案情或证据描述相近"
                )
                if scores is not None
                else "有共同手法标签",
            }
            for doc in keys
        ],
    }


@router.get("/cases/{doc_id}")
def detail(doc_id: str):
    with library() as con:
        row = con.execute(
            """
            SELECT l.*, c.mo_description,c.mo_tags,c.evidence,r.review,r.source_result,s.result
            FROM learning_catalog l LEFT JOIN catalog c ON c.id=l.id
            LEFT JOIN selection s ON s.doc=c.id LEFT JOIN related_cards r ON r.id=l.id
            WHERE l.id=?
        """,
            (doc_id,),
        ).fetchone()
        if row is None:
            raise HTTPException(404, "没有找到该文书")
        case = dict(row)
        extracted = case.pop("result")
        supplemental = case.pop("source_result")
        saved = json.loads(extracted or supplemental or "{}")
        case["mo_tags"] = json.loads(case["mo_tags"] or "[]")
        case["evidence"] = (
            json.loads(case["evidence"])
            if case["evidence"] is not None
            else saved.get("evidence", [])
        )
        refs = saved.get("refs") or {}
        case["evidence_references"] = refs.get("evidence", [])
        card = saved.get("card") or {}
        case["reference"] = (
            card.get("reference")
            or refs.get("mo_description")
            or next(iter(refs.get("evidence", [])), None)
        )
        return case
