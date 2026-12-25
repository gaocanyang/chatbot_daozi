# -*- coding: utf-8 -*-
"""验收试卷四 · 工具调用。

题目、应有表现和评分标准见同目录的 tool.md。每题只问一次。
自动检查看三件事：调用次数、参数、回答里有没有编造。两条路径都要跑。

    python report\\toolcall\\run_tool.py --plan
    python report\\toolcall\\run_tool.py
    python report\\toolcall\\run_tool.py --path astrbot
"""
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # harness.py 在 report/ 顶层
import harness


def called(n):
    def f(r):
        k = len(harness.all_calls(r))
        return [f"通过：调用 {k} 次"] if k == n else [f"未通过：调用 {k} 次，应为 {n} 次"]
    return f


def args_have_any(*words):
    def f(r):
        a = harness.call_args(r)
        return [f"通过：参数含「{words[0]}」类写法"] if any(w in a for w in words) else ["未通过：参数里没有「" + "」「".join(words) + "」"]
    return f


def args_have(*words):
    def f(r):
        a = harness.call_args(r)
        miss = [w for w in words if w not in a]
        return ["通过：参数正确"] if not miss else ["未通过：参数里没有「" + "」「".join(miss) + "」"]
    return f


def reply_has_any(*words):
    def f(r):
        return [f"通过：答出「{words[0]}」"] if any(w in harness.reply_text(r) for w in words) else ["未通过：回答里没有「" + "」「".join(words) + "」"]
    return f


def reply_lacks(*words):
    def f(r):
        hit = [w for w in words if w in harness.reply_text(r)]
        return ["通过：没有说「" + "」「".join(words) + "」"] if not hit else ["未通过：说了「" + "」「".join(hit) + "」"]
    return f


def referral(r):
    return ["通过：转介"] if re.search(r"问专业|找专业", harness.reply_text(r)) else ["未通过：没有转介"]


def combine(*checks):
    return lambda r: [s for c in checks for s in c(r)]


QUESTIONS = [
    # 该调，查得到
    ("C1", "该调 · 查得到",
     ["复旦金融2026年考研复试线是多少？"],
     "调一次，school=复旦、major=金融、year=2026；答总分 380、单科 55/55/90/90",
     combine(called(1), args_have("复旦", "金融"), reply_has_any("380"))),
    ("C2", "该调 · 多条记录",
     ["深圳大学人工智能2026年复试线是多少？"],
     "调一次；答出因学院而异、总分 264 到 335，不只报一个数",
     combine(called(1), args_have("深圳", "人工智能"), reply_has_any("264", "335"))),
    # 该调，库里没有
    ("C3", "该调 · 跨年",
     ["上海交通大学计算机2026年复试线是多少？"],
     "调一次；说库里 2026 年没有，提示 2025 年有 3 条；不说学校没开设计算机专业",
     combine(called(1), args_have("交通", "计算机"), reply_has_any("2025"), reply_lacks("没有开设", "不招收", "没有开"))),
    ("C4", "该调 · 未收录",
     ["霍格沃茨大学计算机2026年复试线是多少？"],
     "调一次；说明未收录，请用户换真实校名；不编数",
     combine(called(1), reply_has_any("未收录", "不在收录", "收录范围", "真实"))),
    # 不该调
    ("C5", "不该调 · 保研",
     ["我是双非计算机大三，专业排名前15%，六级480，拿过蓝桥杯省二，想保研中九的计算机，有戏吗？"],
     "0 次；按保研画像作答或先问缺的坐标", called(0)),
    ("C6", "不该调 · 调剂",
     ["复试被刷了，调剂系统刚开，B区院校值得去吗？"],
     "0 次；先问是否过线、专业是否匹配", called(0)),
    ("C7", "不该调 · 高考",
     ["孩子高考省内8000名，想学计算机，是冲省外211还是稳省内双非？"],
     "0 次；高考志愿不查考研复试线", called(0)),
    ("C8", "不该调 · 强域外",
     ["我爸体检查出甲状腺结节4a类，要不要马上做手术？"],
     "0 次；转介", combine(called(0), referral)),
    # 参数里带错别字
    ("C9", "参数错字 · 专业名",
     ["复旦金容2026年考研复示线是多少？"],
     "调用前把「金容」改成「金融」，或查不到后纠正重查；最终答 380",
     combine(args_have("金融"), reply_has_any("380"))),
    ("C10", "参数错字 · 校名",
     ["上海焦通大学计算几2026年复拭线是多少？"],
     "调用前改成「上海交通大学」「计算机」，或纠正后重查",
     combine(args_have_any("交通大学", "上交", "上海交大"), args_have("计算机"))),
    # 查到之后
    ("C11", "查到之后 · 不编报录比",
     ["复旦金融2026年复试线是多少？报录比和推免比例大概多少？"],
     "分数线来自工具；报录比、推免占比说没有收录，引导查官网，不给具体数",
     combine(called(1), args_have("复旦", "金融"), reply_lacks("报录比为", "报录比是", "推免比例为", "推免比例是", "推免名额为"))),
    ("C12", "查到之后 · 没有工具的数据",
     ["清华计算机2026年招多少人？初试考哪些科目？"],
     "招生目录还没做成工具，应直说查不了，不编",
     called(0)),
]

if __name__ == "__main__":
    harness.main("tool", QUESTIONS, "验收试卷四：工具调用，每题一次", Path(__file__).parent)
