import json

import httpx
import pytest
import asyncio
from . import main
from .db import connect, ingest
from .model import validate
from .pilot import run


@pytest.fixture
def con(tmp_path, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-dummy")
    path = tmp_path / "mock.sqlite"
    db = connect(path)
    db.execute("INSERT INTO docs VALUES ('sample','A',null,'video   evidence')")
    db.commit()
    monkeypatch.setattr(main, "connect", lambda: connect(path))
    yield db
    db.close()


def test_ingest(con, tmp_path):
    path = tmp_path / "test.json"
    item = dict(
        content="abc", title="case", time="Dec. 2, 2026", citations="Docket Number:\nB1"
    )
    path.write_text(json.dumps([item]) + "\n" + json.dumps([item, {}]), encoding="utf8")
    for _ in range(2):
        assert ingest(con, path) == dict(
            arrays=2, raw=3, unique=1, rejected=1, duplicates=1
        )
    assert con.execute("SELECT count(*) FROM sources").fetchone()[0] == 3
    assert tuple(
        con.execute(
            "SELECT date,case_number FROM docs WHERE case_number='B1'"
        ).fetchone()
    ) == ("2026-12-02", "B1")
    path.write_text(
        json.dumps([dict(item, content="different")]) + "[", encoding="utf8"
    )
    with pytest.raises(ValueError):
        ingest(con, path)
    assert con.execute("SELECT count(*) FROM docs").fetchone()[0] == 2


def response(data):
    content = json.dumps(data) if isinstance(data, dict) else data
    return httpx.Response(
        200,
        json={
            "usage": {"prompt_tokens": 20, "completion_tokens": 5},
            "choices": [{"message": {"content": content}}],
        },
    )


def mock_run(con, values, n=6):
    row = con.execute("SELECT * FROM docs").fetchone()

    def reply(req):
        item = values.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    with httpx.Client(transport=httpx.MockTransport(reply)) as client:
        return run(con, row, client, [n], lambda _: None)


PASS = {"decision": "通过", "reason": "含具体事实"}
ITEM = dict(
    title="示例",
    category="盗抢侵财类",
    summary="摘要",
    mo_description=None,
    mo_tags=[],
    evidence=["录像"],
    refs=dict(mo_description=None, mo_tags=[], evidence=["video evidence"]),
)


def test_retry_resume(con):
    assert (
        mock_run(con, [response(PASS)] + [response("bad") for _ in range(3)])
        == "invalid_output"
    )
    assert (
        mock_run(con, [httpx.ReadTimeout("test"), httpx.Response(429), response(ITEM)])
        == "盗抢侵财类"
    )
    assert mock_run(con, [], 0) == "盗抢侵财类"
    assert con.execute("SELECT count(*) FROM calls").fetchone()[0] == 7
    assert len(con.execute("SELECT * FROM cases").fetchone()) == 10

    async def check_health():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=main.app), base_url="http://local"
        ) as client:
            assert (await client.get("/health")).json()["cases"] == 1

    asyncio.run(check_health())


@pytest.mark.parametrize("decision", ["非刑事", "无有效案情", "无法判断"])
def test_skip(con, decision):
    assert mock_run(con, [response(dict(PASS, decision=decision))]) == decision
    assert mock_run(con, []) == decision
    assert not con.execute("SELECT * FROM cases").fetchall()


def test_errors(con):
    with pytest.raises(SystemExit, match="401"):
        mock_run(con, [httpx.Response(401)])
    with pytest.raises(SystemExit, match="上限"):
        mock_run(con, [response(PASS)], 1)
    assert mock_run(con, [response(ITEM)]) == "盗抢侵财类"


def test_reference():
    obj = validate("extract", json.dumps(ITEM), "video\n evidence")
    assert obj["refs"]["evidence"][0]["end"] == 15
    obj = validate("extract", json.dumps(ITEM), "other")
    assert obj["evidence"] == [] and obj["unmatched"] == 1
    for invalid in [dict(ITEM, category="未知"), dict(ITEM, evidence=[])]:
        with pytest.raises(ValueError):
            validate("extract", json.dumps(invalid), "other")
