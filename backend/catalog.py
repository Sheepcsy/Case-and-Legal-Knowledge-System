"""Materialize reviewed tag mappings without changing the extraction audit trail."""

from collections import Counter
from contextlib import closing
import csv
import json
from pathlib import Path
from .db import DB, connect
from .model import VERSION, EXTRACT_VERSION

# Retain these in extraction history, but exclude them from method statistics.
EXCLUDED = {
    "第三次酒驾定罪",
    "庭审中出示儿童照片",
    "供述合作",
    "被注射镇静剂",
    "无意识状态下被采血",
    "承认饮酒并涉事故",
    "行为躁动被约束",
    "言语含糊、动作笨拙",
    "下车时踉跄失衡",
    "流弹击中路人",
    "失控撞树",
    "为帮派利益实施犯罪",
    "乘坐车辆",
}


def aliases():
    mapping = {}
    groups = json.loads(
        Path(__file__).with_name("aliases.json").read_text(encoding="utf8")
    )
    for standard, names in groups.items():
        for name in [standard, *names]:
            if not name.strip() or name in mapping:
                raise ValueError(f"重复或空别名 {name!r}")
            mapping[name] = standard
    return mapping


def hold(row, item):
    title = item["title"]
    if (
        any(
            term in title
            for term in (
                "终止父母权利",
                "禁止接触令申请",
                "人身保护令",
                "监护权",
                "律师纪律",
            )
        )
        or "-cv-" in (row["case_number"] or "").lower()
    ):
        return "非刑事或附带程序待核"
    if (
        not set(item["mo_tags"]).difference(EXCLUDED)
        and not item["mo_description"]
        and not item["evidence"]
    ):
        return "缺少可定位信息"
    return ""


def rebuild(con):
    mapping = aliases()
    rows = con.execute(
        """
    SELECT d.*,s.status ss,s.result screening,e.status es,e.result extraction
    FROM docs d LEFT JOIN jobs s ON s.doc=d.id AND s.stage='screen' AND s.version=?
    LEFT JOIN jobs e ON e.doc=d.id AND e.stage='extract' AND e.version=?
    ORDER BY d.rowid""",
        (VERSION, EXTRACT_VERSION),
    ).fetchall()
    entries = []
    tags = []
    for row in rows:
        status = row["ss"] or "未筛选"
        note = ""
        result = None
        if status == "ok":
            screen = json.loads(row["screening"])
            status = screen["decision"]
            note = screen["reason"]
            if status == "通过":
                if row["es"] != "ok":
                    status = "抽取失败或未完成"
                    note = row["es"] or "未抽取"
                else:
                    result = json.loads(row["extraction"])
                    status = hold(row, result) or "入库"
                    refs = result["refs"]
                    for span in [
                        refs["mo_description"],
                        *refs["mo_tags"],
                        *refs["evidence"],
                    ]:
                        if (
                            span
                            and row["original_text"][span["start"] : span["end"]]
                            != span["quote"]
                        ):
                            raise ValueError(f"引文位置错误 {row['id']}")
                    if status == "入库":
                        for i, raw in enumerate(result["mo_tags"]):
                            if raw not in EXCLUDED:
                                tags.append((row["id"], i, raw, mapping.get(raw, raw)))
        entries.append((row["id"], status, note, row["extraction"] if result else None))
    with con:
        con.execute("BEGIN IMMEDIATE")
        con.execute(
            "CREATE TABLE IF NOT EXISTS selection(doc TEXT PRIMARY KEY,state TEXT,reason TEXT,result TEXT)"
        )
        con.execute(
            "CREATE TABLE IF NOT EXISTS case_tags(doc TEXT,idx INTEGER,raw TEXT,tag TEXT,PRIMARY KEY(doc,idx))"
        )
        con.execute("CREATE INDEX IF NOT EXISTS by_tag ON case_tags(tag,doc)")
        con.execute("DELETE FROM selection")
        con.execute("DELETE FROM case_tags")
        con.executemany("INSERT INTO selection VALUES(?,?,?,?)", entries)
        con.executemany("INSERT INTO case_tags VALUES(?,?,?,?)", tags)
        con.execute("""CREATE VIEW IF NOT EXISTS catalog AS SELECT d.id,json_extract(s.result,'$.title') title,
            d.case_number,d.date,d.original_text,json_extract(s.result,'$.category') category,
            json_extract(s.result,'$.summary') summary,json_extract(s.result,'$.mo_description') mo_description,
            (SELECT json_group_array(tag) FROM (SELECT tag FROM case_tags t WHERE t.doc=d.id GROUP BY tag ORDER BY min(idx))) mo_tags,
            json_extract(s.result,'$.evidence') evidence
            FROM docs d JOIN selection s ON d.id=s.doc WHERE s.state='入库'""")
    return Counter(x[1] for x in entries)


def write_csv(path, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as fp:
        writer = csv.writer(fp)
        writer.writerow([desc[0] for desc in rows.description])
        for row in rows:
            writer.writerow(
                [
                    "'" + x
                    if isinstance(x, str) and x.startswith(("=", "+", "-", "@"))
                    else x
                    for x in row
                ]
            )


def export(con, folder):
    counts = rebuild(con)
    write_csv(
        folder / "标签映射.csv",
        con.execute("""
        SELECT j.value 原词,coalesce(t.tag,'不参与手法统计') 归一标签,count(distinct s.doc) 文书数
        FROM selection s JOIN json_each(s.result,'$.mo_tags') j LEFT JOIN case_tags t ON t.doc=s.doc AND t.idx=j.key
        WHERE s.state='入库' GROUP BY j.value,t.tag ORDER BY j.value=t.tag,t.tag,j.value"""),
    )
    write_csv(
        folder / "筛选台账.csv",
        con.execute("""
        SELECT doc 文书ID,case_number 案号,state 处理结果,reason 模型初筛理由,
        json_extract(result,'$.title') 标题,json_extract(result,'$.unmatched') 未匹配引用数
        FROM selection JOIN docs ON doc=id ORDER BY state,case_number"""),
    )
    write_csv(
        folder / "待复核.csv",
        con.execute("""
        SELECT doc 文书ID,case_number 案号,state 状态,reason 初筛说明,json_extract(result,'$.title') 标题,
        json_extract(result,'$.unmatched') 剔除引用数,json_extract(result,'$.mo_description') 手法,
        (SELECT count(*) FROM case_tags t WHERE t.doc=selection.doc) 有效标签数
        FROM selection JOIN docs ON doc=id WHERE state NOT IN ('非刑事','无有效案情','入库')
        OR json_extract(result,'$.unmatched')>0 OR (state='入库' AND
        (json_extract(result,'$.mo_description') IS NULL OR NOT EXISTS(SELECT 1 FROM case_tags t WHERE t.doc=selection.doc)
        OR case_number IN (SELECT case_number FROM catalog GROUP BY case_number HAVING count(*)>1)))
        ORDER BY state,case_number"""),
    )
    cases = []
    for row in con.execute("SELECT * FROM catalog ORDER BY id"):
        item = dict(row)
        item.pop("original_text")
        for key in ("mo_tags", "evidence"):
            item[key] = json.loads(item[key])
        cases.append(item)
    (folder / "案例索引.json").write_text(
        json.dumps(cases, ensure_ascii=False, indent=2), encoding="utf8"
    )
    summary(con, folder, counts)
    return counts


def summary(con, folder, counts):
    def one(sql):
        return con.execute(sql).fetchone()[0]

    passed = one(
        "SELECT count(*) FROM selection WHERE result IS NOT NULL OR state='抽取失败或未完成'"
    )
    total = sum(counts.values())
    long = one("SELECT count(*) FROM docs WHERE length(original_text)>60000")
    lines = [
        "# Phase 3 · CourtListener 全量处理报告",
        "",
        f"共 {total} 份去重文书，其中 {long} 份超过 6 万字符。初筛通过 {passed} 份，业务库收录 {counts['入库']} 份。按文书统计，同案多份文书仍分别计数。",
        "",
        "## 处理去向",
        "",
        "| 最终状态 | 文书数 |",
        "|---|---:|",
    ]
    lines.extend(f"| {k} | {n} |" for k, n in counts.most_common())
    lines.extend(["", "## 业务库分类", "", "| 主类 | 文书数 |", "|---|---:|"])
    from .model import CATEGORIES

    dist = dict(con.execute("SELECT category,count(*) FROM catalog GROUP BY category"))
    lines.extend(f"| {k} | {dist.get(k, 0)} |" for k in CATEGORIES)
    raw = one(
        "SELECT count(distinct j.value) FROM selection s,json_each(s.result,'$.mo_tags') j WHERE s.state='入库'"
    )
    ntags = one("SELECT count(distinct tag) FROM case_tags")
    merged = one("SELECT count(distinct raw) FROM case_tags WHERE raw<>tag")
    removed = one(
        "SELECT coalesce(sum(json_array_length(result,'$.mo_tags')),0) FROM selection WHERE state='入库'"
    ) - one("SELECT count(*) FROM case_tags")
    lines.extend(
        [
            "",
            "## 标签与引用",
            "",
            f"业务库出现 {raw} 种原词，{merged} 种原词映射到标准名称，排除 {removed} 条非手法或过于笼统的标签，保留 {ntags} 种标签。只合并明确同义词，不推断新型犯罪。",
            "",
            "| 手法 | 关联文书 |",
            "|---|---:|",
        ]
    )
    lines.extend(
        f"| {k} | {n} |"
        for k, n in con.execute(
            "SELECT tag,count(distinct doc) n FROM case_tags GROUP BY tag HAVING n>1 ORDER BY n DESC,tag LIMIT 10"
        )
    )
    matched = unmatched = 0
    for row in con.execute("SELECT result FROM selection WHERE state='入库'"):
        r = json.loads(row[0])
        refs = r["refs"]
        matched += (
            len(refs["evidence"])
            + len(refs["mo_tags"])
            + int(bool(refs["mo_description"]))
        )
        unmatched += r["unmatched"]
    lines.extend(
        [
            "",
            f"入库文书的抽取记录在标签整理前有 {matched} 条可定位引用，另剔除 {unmatched} 项无法定位的内容。只检查了原文位置，语义仍需复核。",
            "",
        ]
    )
    for field in ("mo_description", "mo_tags", "evidence"):
        missing = one(
            f"SELECT count(*) FROM catalog WHERE {field} IS NULL OR {field}='[]'"
        )
        lines.append(f"- {field} 为空的文书共 {missing} 份")
    for number, n in con.execute(
        "SELECT case_number,count(*) FROM catalog GROUP BY case_number HAVING count(*)>1"
    ):
        lines.append(f"- 重复案号 {number} 共 {n} 份，未自动合并")
    if one("SELECT count(*) FROM sqlite_master WHERE name='batch_start'"):
        lines.extend(
            [
                "",
                "## Phase 3 新增调用（含重试）",
                "",
                "| 阶段 | 状态 | 次数 | 输入 tokens | 输出 tokens |",
                "|---|---|---:|---:|---:|",
            ]
        )
        for row in con.execute(
            "SELECT stage,status,count(*),sum(input),sum(output) FROM calls WHERE rowid>=(SELECT first_call FROM batch_start) GROUP BY stage,status"
        ):
            lines.append("| " + " | ".join(map(str, row)) + " |")
    lines.extend(
        [
            "",
            "筛选台账覆盖全部文书。待复核清单也包含已经收录但引文不完整、标签缺失或案号重复的记录。出现频次仅描述当前样本。",
        ]
    )
    (folder / "全量处理报告.md").write_text("\n".join(lines) + "\n", encoding="utf8")


if __name__ == "__main__":
    with closing(connect()) as con:
        print(export(con, DB.parent))
