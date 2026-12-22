from concurrent.futures import ThreadPoolExecutor
import json
import pytest
from .batch import Budget, pending
from .catalog import export, rebuild
from .db import connect
from .model import VERSION, EXTRACT_VERSION
from .pilot import run
import httpx


def test_thread_limit():
    budget = Budget(12)

    def reserve(_):
        try:
            budget.reserve()
            return 1
        except SystemExit:
            return 0

    with ThreadPoolExecutor(8) as pool:
        assert sum(pool.map(reserve, range(50))) == budget.used == 12


def test_long_and_resume(tmp_path):
    db = connect(tmp_path / "test.db")
    body = "abc " * 60000 + "tail"
    db.execute("INSERT INTO docs VALUES ('A','A',NULL,?)", (body,))
    db.commit()

    def handler(req):
        assert json.loads(req.content)["messages"][1]["content"] == body
        return httpx.Response(
            200,
            json={
                "usage": {"prompt_tokens": 1, "completion_tokens": 1},
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                dict(decision="非刑事", reason="测试")
                            )
                        }
                    }
                ],
            },
        )

    with (
        httpx.Client(transport=httpx.MockTransport(handler)) as client,
        pytest.MonkeyPatch.context() as env,
    ):
        env.setenv("DEEPSEEK_API_KEY", "sk-dummy")
        assert run(db, pending(db)[0], client, Budget(1)) == "非刑事"
        assert not pending(db)
    db.close()


def test_catalog(tmp_path):
    db = connect(tmp_path / "test.db")
    tags = ["酒后驾驶", "饮酒后驾车", "供述合作", "未归并词"]
    ref = dict(start=0, end=1, quote="a")
    item = dict(
        title="测试",
        mo_tags=tags,
        category="道路交通犯罪类",
        evidence=[],
        unmatched=0,
        mo_description=None,
        refs=dict(mo_tags=[ref] * 4, evidence=[], mo_description=None),
    )
    for name in ("A", "B-cv-1"):
        db.execute("INSERT INTO docs VALUES (?,?,NULL,'abc')", (name, name))
        db.execute(
            "INSERT INTO jobs VALUES(?,?,'screen','ok',?)",
            (name, VERSION, json.dumps(dict(decision="通过", reason="理由"))),
        )
        db.execute(
            "INSERT INTO jobs VALUES(?,?,'extract','ok',?)",
            (name, "old", json.dumps(item)),
        )
    db.commit()
    assert len(pending(db)) == 2
    db.execute("UPDATE jobs SET version=? WHERE stage='extract'", (EXTRACT_VERSION,))
    db.commit()
    assert not pending(db)
    for _ in range(2):
        assert export(db, tmp_path)["入库"] == 1
        row = db.execute("SELECT * FROM catalog").fetchone()
        assert len(row) == 10 and json.loads(row["mo_tags"]) == ["酒后驾驶", "未归并词"]
        assert (
            db.execute(
                "SELECT count(*) FROM case_tags WHERE tag='酒后驾驶'"
            ).fetchone()[0]
            == 2
        )
    ref["quote"] = "z"
    db.execute("UPDATE jobs SET result=? WHERE stage='extract'", (json.dumps(item),))
    db.commit()
    with pytest.raises(ValueError):
        rebuild(db)
    assert db.execute("SELECT count(*) FROM catalog").fetchone()[0] == 1
    db.close()
