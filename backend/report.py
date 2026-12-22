"""Export the pilot without the original long documents or any credentials."""

import json
import re
from collections import Counter
from contextlib import closing
from .db import DB, connect, sample
from .model import VERSION, EXTRACT_VERSION


def export(con, folder):
    results = []
    counts = Counter()
    classes = Counter()
    checks = []
    changes = []
    removed = matched = 0
    for row in sample(con, 30):
        key = row["case_number"].split("|")[0]
        jobs = {
            (j["stage"], j["version"]): json.loads(j["result"])
            for j in con.execute(
                "SELECT * FROM jobs WHERE doc=? AND status='ok'", (row["id"],)
            )
        }
        decision = jobs.get(("screen", VERSION), {"decision": "待处理", "reason": ""})
        counts[decision["decision"]] += 1
        item = dict(
            id=row["id"], case_number=row["case_number"], date=row["date"], **decision
        )
        result = jobs.get(("extract", EXTRACT_VERSION))
        old = jobs.get(("extract", VERSION))
        flags = []
        if result:
            classes[result["category"]] += 1
            item.update(result)
            removed += result["unmatched"]
            refs = result["refs"]
            for ref in [refs["mo_description"], *refs["mo_tags"], *refs["evidence"]]:
                if ref:
                    assert (
                        row["original_text"][ref["start"] : ref["end"]] == ref["quote"]
                    )
                    matched += 1
            if old and old["category"] != result["category"]:
                changes.append(f"- {key}　{old['category']} → {result['category']}")
            if result["unmatched"]:
                flags.append(f"已剔除 {result['unmatched']} 项未匹配引用")
            if not result["mo_description"]:
                flags.append("手法描述为空")
            for i, line in enumerate(result["evidence"], 1):
                if re.search(
                    "前科|先前定罪|量刑|刑期|认罪答辩|裁决|赔偿|未决指控", line
                ):
                    flags.append(f"证据{i}需核对关联性")
            if re.search("枪支|武器", result["summary"]):
                flags.append("核对涉枪主类")
        elif decision["decision"] == "通过":
            flags.append("尚无新版抽取")
        item["review"] = flags
        results.append(item)
        checks.append(
            " | ".join(
                [
                    key,
                    decision["decision"],
                    item.get("category", "—"),
                    item.get("title", decision["reason"]).replace("|", "/"),
                    "、".join(flags) or "—",
                ]
            )
        )
    report = [
        "# CourtListener 小样本试抽取",
        "",
        f"筛选版本 {VERSION}，抽取版本 {EXTRACT_VERSION}。按案号定向选样，不代表全库分布。",
        "",
        "、".join(f"{k} {v} 份" for k, v in counts.items()) + "。",
        f"新版成功抽取 {sum(classes.values())} 份。保留 {matched} 条可定位引用，剔除 {removed} 条未匹配引用及对应项。只核验原文位置，不代表语义正确。",
        "",
        "、".join(f"{k} {v} 份" for k, v in classes.items()),
        "",
        "## 两版主类变化",
        "",
        *(changes or ["暂无变化"]),
        "",
        "## 模型调用记录",
        "",
        "| 版本 | 阶段 | 状态 | 次数 | 输入 tokens | 输出 tokens |",
        "|---|---|---|---:|---:|---:|",
    ]
    for stat in con.execute(
        "SELECT version,stage,status,count(*),sum(input),sum(output) FROM calls GROUP BY version,stage,status"
    ):
        report.append("| " + " | ".join(map(str, stat)) + " |")
    report.extend(
        [
            "",
            "用量累计包含重试，连接失败无返回用量。费用以服务商账单为准。",
            "",
            "## 样本逐项检查",
            "",
            "| 案号 | 筛选 | 主类 | 标题或排除原因 | 自动复核提示 |",
            "|---|---|---|---|---|",
        ]
    )
    report.extend("| " + line + " |" for line in checks)
    (folder / "试抽取报告.md").write_text("\n".join(report) + "\n", encoding="utf8")
    (folder / "试抽取明细.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2), encoding="utf8"
    )


if __name__ == "__main__":
    with closing(connect()) as con:
        export(con, DB.parent)
