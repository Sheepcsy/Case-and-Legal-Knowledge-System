import argparse
import json
import time
import httpx
from pydantic import ValidationError
from .db import connect, ingest, sample
from .model import (
    VERSION,
    EXTRACT_VERSION,
    RELATED_VERSION,
    request,
    validate,
    validate_related,
)


def run(con, row, client, budget, sleep=time.sleep, *, related=False):
    body = row["original_text"]
    if len(body.encode("utf-8")) > 300000:
        raise ValueError("正文超过本批次整篇处理上限")
    stages = (
        {"related": RELATED_VERSION}
        if related
        else {"screen": VERSION, "extract": EXTRACT_VERSION}
    )
    for stage, version in stages.items():
        key = (row["id"], version, stage)
        prev = con.execute(
            "SELECT result FROM jobs WHERE doc=? AND version=? AND stage=? AND status='ok'",
            key,
        ).fetchone()
        if prev:
            result = json.loads(prev[0])
        else:
            for attempt in range(3):
                if hasattr(budget, "reserve"):
                    budget.reserve()
                else:
                    if budget[0] <= 0:
                        raise SystemExit("已达本次请求上限，进度已保存")
                    budget[0] -= 1
                inp = out = 0
                fatal = False
                result = None
                try:
                    data = request(client, stage, body, retry=attempt > 0)
                    usage = data["usage"]
                    inp, out = (
                        int(usage["prompt_tokens"]),
                        int(usage["completion_tokens"]),
                    )
                    content = data["choices"][0]["message"]["content"]
                    result = (
                        validate_related(content, body)
                        if related
                        else validate(stage, content, body)
                    )
                    status = "ok"
                except httpx.HTTPStatusError as e:
                    code = e.response.status_code
                    status = f"http_{code}"
                    fatal = code < 500 and code not in (408, 429)
                except httpx.TransportError as e:
                    status = type(e).__name__
                except ValidationError as e:
                    detail = e.errors(include_input=False)[0]
                    status = "invalid_output"
                    print(
                        stage,
                        detail["type"],
                        str(detail["loc"][:1])
                        if detail["type"] != "extra_forbidden"
                        else "extra",
                    )
                except (ValueError, KeyError, TypeError, IndexError):
                    status = "invalid_output"
                with con:
                    con.execute(
                        "INSERT INTO calls(doc,version,stage,status,input,output) VALUES (?,?,?,?,?,?)",
                        (*key, status, inp, out),
                    )
                    con.execute(
                        "INSERT OR REPLACE INTO jobs VALUES(?,?,?,?,?)",
                        (*key, status, json.dumps(result, ensure_ascii=False)),
                    )
                if fatal:
                    raise SystemExit(status)
                if status == "ok":
                    break
                if attempt < 2:
                    sleep(2**attempt)
            else:
                return status
        if stage == "screen" and result["decision"] != "通过":
            return result["decision"]
    if related:
        return "补收候选" if result["card"] else "排除"
    return result["category"]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("task", choices=["import", "sample"])
    parser.add_argument("--limit", type=int, choices=range(1, 31), default=3)
    parser.add_argument("--max-calls", type=int, default=60)
    parser.add_argument("--allow-paid", action="store_true")
    args = parser.parse_args()
    con = connect()
    if args.task == "import":
        print(ingest(con))
        return
    rows = list(sample(con, args.limit))
    if not args.allow_paid:
        print(
            "预览，不调用 API",
            len(rows),
            "份",
            sum(len(r["original_text"]) for r in rows),
            "字符",
        )
        return
    budget = [args.max_calls]
    with httpx.Client(timeout=90) as client:
        for row in rows:
            print(row["case_number"][:25], run(con, row, client, budget), flush=True)
    print("本次请求", args.max_calls - budget[0])


if __name__ == "__main__":
    main()
