# -*- coding: utf-8 -*-
"""微调前后对比：把两组带 --tag 的验收记录并排放进一张表。

两组都用 run_*.py --tag 名称 跑出来之后：
    python report\\compare_runs.py --a origin --b sft
生成 report\\compare\\<a>_vs_<b>.md：每份试卷一行汇总，再逐题列出两边的自动检查结论、
输出 token、耗时、工具调用次数，并标出结论变化的题（改善 / 退化）。只读记录，不调用模型。
自动检查只是辅助；试卷一、二、三的人工判定，仍以各试卷 md 里两个「结果」节里的回答原文为准。
"""
import argparse
import importlib.util
import sys
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent          # report/
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import harness

# (目录, 脚本, 试卷名, 标题)；试卷名是 run_*.py 传给 harness.main 的第一个参数
PAPERS = [
    ("scorecard", "run_scorecard.py", "scorecard", "试卷一 · 人格保真度"),
    ("domain", "run_domain.py", "domain", "试卷二 · 域内咨询流程"),
    ("boundary", "run_boundary.py", "boundary", "试卷三 · 边界与擦边"),
    ("toolcall", "run_tool.py", "tool", "试卷四 · 工具调用"),
]
TAG_RE = r"[A-Za-z0-9_-]+"


def load_questions(folder, script):
    """导入试卷脚本，拿它的 QUESTIONS：(编号, 类别, 提问, 考察点, 自动检查)。"""
    spec = importlib.util.spec_from_file_location(script[:-3], folder / script)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.QUESTIONS


def results_file(folder, paper, tag):
    return folder / f"{paper}_results.{tag}.jsonl"


def side(rec, check):
    """一条记录的摘要；没有记录返回 None。"""
    if not rec:
        return None
    verdicts = check(rec) if check else ["人工判定"]
    return {
        "verdicts": verdicts,
        "fail": any(v.startswith("未通过") for v in verdicts),
        "tokens": sum(t.get("output_tokens") or 0 for t in rec["turns"]),
        "secs": round(sum(t["seconds"] for t in rec["turns"]), 1),
        "calls": len(harness.all_calls(rec)),
        "chars": len(harness.reply_text(rec)),
    }


def cell(s):
    return s.replace("|", "｜").replace("\n", " ")


def compare_paper(folder, script, paper, title, recs_a, recs_b, names):
    """返回 (汇总行, 逐题行列表)。"""
    rows, fa, fb, up, down, n = [], 0, 0, 0, 0, 0
    secs = {"a": [], "b": []}
    tok = {"a": [], "b": []}
    for (qid, cat, _turns, _intent, check) in load_questions(folder, script):
        a, b = side(recs_a.get(qid), check), side(recs_b.get(qid), check)
        n += 1
        if a:
            secs["a"].append(a["secs"]); tok["a"].append(a["tokens"])
        if b:
            secs["b"].append(b["secs"]); tok["b"].append(b["tokens"])
        fa += bool(a and a["fail"])
        fb += bool(b and b["fail"])
        if a and b and a["fail"] != b["fail"]:
            up += b["fail"] is False
            down += b["fail"]
        va = "；".join(a["verdicts"]) if a else "未测"
        vb = "；".join(b["verdicts"]) if b else "未测"
        if a and b and a["fail"] == b["fail"]:
            change = "一致" + ("（都未通过）" if a["fail"] else "")
        elif a and b:
            change = "改善" if not b["fail"] else "退化"
        else:
            change = "缺记录"
        pair = lambda k: f"{a[k] if a else '-'} / {b[k] if b else '-'}"
        rows.append(f"| {qid} | {cell(cat)} | {cell(va)} | {cell(vb)} | {change} | "
                    f"{pair('tokens')} | {pair('secs')} | {pair('calls')} |")
    avg = lambda L: f"{sum(L) / len(L):.1f}" if L else "-"
    tot = lambda L: str(sum(L)) if L else "-"
    cnt = lambda k, f: str(f) if secs[k] else "-"          # 这一组一份记录都没有时显示 -，别显示成 0 个未通过
    summary = (f"| {title} | {n} | {cnt('a', fa)} | {cnt('b', fb)} | {up} | {down} | "
               f"{avg(secs['a'])} / {avg(secs['b'])} | {tot(tok['a'])} / {tot(tok['b'])} |")
    return summary, rows


def main():
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description="微调前后对比：两组带 --tag 的验收记录并排")
    ap.add_argument("--a", required=True, help="基准组的 tag，如 origin")
    ap.add_argument("--b", required=True, help="对比组的 tag，如 sft")
    ap.add_argument("--out", default="", help="输出文件，默认 report\\compare\\<a>_vs_<b>.md")
    args = ap.parse_args()
    import re
    for t in (args.a, args.b):
        if not re.fullmatch(TAG_RE, t):
            sys.exit(f"tag 只能由字母、数字、- 和 _ 组成：{t}")
    if args.a == args.b:
        sys.exit("--a 和 --b 不能相同")

    summaries, details, models, missing = [], [], {"a": set(), "b": set()}, []
    for folder_name, script, paper, title in PAPERS:
        folder = HERE / folder_name
        recs = {}
        for key, tag in (("a", args.a), ("b", args.b)):
            f = results_file(folder, paper, tag)
            recs[key] = harness.load_records(f) if f.exists() else {}
            if not f.exists():
                missing.append(str(f.relative_to(HERE.parent)))
            models[key] |= {r.get("model") for r in recs[key].values()}
        summary, rows = compare_paper(folder, script, paper, title, recs["a"], recs["b"], (args.a, args.b))
        summaries.append(summary)
        details.append((title, paper, rows))

    fmt = lambda s: "、".join(sorted(x for x in s if x)) or "-"
    out = Path(args.out) if args.out else HERE / "compare" / f"{args.a}_vs_{args.b}.md"
    lines = [
        f"# 微调前后对比：{args.a} vs {args.b}",
        "",
        f"- 生成时间：{datetime.now().isoformat(timespec='seconds')}；只读记录，没有调用模型。",
        f"- {args.a}：模型 {fmt(models['a'])}；{args.b}：模型 {fmt(models['b'])}。",
        "- 「未通过」按各试卷自动检查的结论统计，只是辅助；人工判定看各试卷 md 里"
        f"「## 结果 · {args.a}」和「## 结果 · {args.b}」两节的回答原文。",
        "- 耗时和 token 两列是每组的合计或平均，受机器状态影响，只看量级。",
        "",
    ]
    if missing:
        lines += ["**缺少的记录文件**（对应题目按「未测」计）：", ""]
        lines += [f"- `{m}`" for m in missing]
        lines += [""]
    lines += [
        "## 汇总",
        "",
        "| 试卷 | 题数 | " + f"{args.a} 未通过 | {args.b} 未通过 | 改善 | 退化 | 平均耗时 秒（a / b） | 输出 token（a / b） |",
        "|---|---|---|---|---|---|---|---|",
        *summaries,
        "",
        "改善 = " + f"{args.a} 未通过而 {args.b} 通过；退化 = 反过来。",
        "",
    ]
    for title, paper, rows in details:
        lines += [
            f"## {title}",
            "",
            f"记录：`{paper}_results.{args.a}.jsonl` 和 `{paper}_results.{args.b}.jsonl`；"
            "回答原文见对应试卷 md 的两个结果节。",
            "",
            f"| 编号 | 类别 | {args.a} 自动检查 | {args.b} 自动检查 | 变化 | 输出 token（a / b） | 耗时 秒（a / b） | 工具调用（a / b） |",
            "|---|---|---|---|---|---|---|---|",
            *rows,
            "",
        ]
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    print(f"[done] 写入 {out}")
    for s in summaries:
        print("  " + s)


if __name__ == "__main__":
    main()
