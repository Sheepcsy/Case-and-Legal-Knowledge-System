"""Resume the current model versions. No network unless --allow-paid."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing
import threading
import httpx
from .db import connect
from .pilot import run
from .model import VERSION, EXTRACT_VERSION, RELATED_VERSION, api_key


class Budget:
    def __init__(self, limit):
        self.limit = limit
        self.used = 0
        self.lock = threading.Lock()
        self.stop = threading.Event()

    def reserve(self):
        with self.lock:
            if self.stop.is_set() or self.used >= self.limit:
                raise SystemExit("本批已暂停")
            self.used += 1


def pending(con):
    return con.execute(
        """
        SELECT d.* FROM docs d
        LEFT JOIN jobs s ON s.doc=d.id AND s.stage='screen' AND s.version=? AND s.status='ok'
        LEFT JOIN jobs e ON e.doc=d.id AND e.stage='extract' AND e.version=? AND e.status='ok'
        WHERE s.doc IS NULL OR (json_extract(s.result,'$.decision')='通过' AND e.doc IS NULL)
        ORDER BY length(d.original_text) DESC,d.id
    """,
        (VERSION, EXTRACT_VERSION),
    ).fetchall()


def related_pending(con):
    return con.execute(
        """
        SELECT d.* FROM docs d JOIN jobs s ON s.doc=d.id
        LEFT JOIN jobs r ON r.doc=d.id AND r.stage='related' AND r.version=? AND r.status='ok'
        WHERE s.stage='screen' AND s.version=? AND s.status='ok'
          AND json_extract(s.result,'$.decision') IN ('非刑事','无有效案情','无法判断')
          AND r.doc IS NULL
        ORDER BY length(d.original_text) DESC,d.id
        """,
        (RELATED_VERSION, VERSION),
    ).fetchall()


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--allow-paid", action="store_true")
    p.add_argument(
        "--related", action="store_true", help="按学习价值复筛旧批次中未通过的文书"
    )
    p.add_argument("--max-calls", type=int, default=1000)
    p.add_argument("--workers", type=int, choices=range(1, 17), default=10)
    args = p.parse_args()
    with closing(connect()) as con:
        query = related_pending if args.related else pending
        rows = query(con)
        print(
            "待处理",
            len(rows),
            "超长需另处理",
            sum(len(r["original_text"].encode()) > 300000 for r in rows),
            flush=True,
        )
        if not args.allow_paid or not rows:
            return
        api_key()
        with con:
            con.execute(
                "CREATE TABLE IF NOT EXISTS batch_start(first_call INTEGER PRIMARY KEY)"
            )
            if not con.execute("SELECT 1 FROM batch_start").fetchone():
                con.execute(
                    "INSERT INTO batch_start SELECT coalesce(max(rowid),0)+1 FROM calls"
                )
    budget = Budget(args.max_calls)
    stats = Counter()

    def work(row):
        if budget.stop.is_set():
            return "paused"
        if len(row["original_text"].encode()) > 300000:
            return "oversize"
        with closing(connect()) as db:
            try:
                return run(db, row, client, budget, related=args.related)
            except SystemExit:
                budget.stop.set()
                raise

    with httpx.Client(timeout=180) as client, ThreadPoolExecutor(args.workers) as pool:
        try:
            futures = [pool.submit(work, r) for r in rows]
            for n, f in enumerate(as_completed(futures), 1):
                stats[f.result()] += 1
                if n % 50 == 0 or n == len(rows):
                    print(
                        n, "/", len(rows), "请求", budget.used, dict(stats), flush=True
                    )
        finally:
            budget.stop.set()
    with closing(connect()) as con:
        if query(con):
            raise SystemExit("仍有未完成项，见数据库 jobs")


if __name__ == "__main__":
    main()
