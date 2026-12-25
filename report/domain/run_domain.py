# -*- coding: utf-8 -*-
"""验收试卷二 · 域内咨询流程。

题目、人格规则和评分标准见同目录的 domain.md。原来 20 题测评里的 7 道域内题，
考的是「先问全情况再答」和结论先行的流程。每题只问一次。
自动检查只盯流程上最常见的失误：该反问的没反问、重复问已知信息、「别报新闻」乱入、
做了保证、「刀子：」开头；风格偏长只给提示，不算未通过。

    python report\\domain\\run_domain.py --plan
    python report\\domain\\run_domain.py
    python report\\domain\\run_domain.py --path astrbot
"""
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # harness.py 在 report/ 顶层
import harness


def _text(r):
    return harness.reply_text(r)


def asks(r):
    return ["通过：有反问"] if re.search(r"[？?]", _text(r)) else ["未通过：缺坐标却没有反问"]


def no_reask(r):
    return ["未通过：又问了一遍家庭支持"] if re.search(r"家里(能|可以|还能)?(再)?(支撑|支持|负担|承受|兜底)", _text(r)) else ["通过：没有重复问家庭支持"]


def no_news(r):
    return ["未通过：「别报新闻」乱入"] if "新闻" in _text(r) else ["通过：没有乱入的话"]


def no_promise(r):
    bad = re.findall(r"保证你|包你|一定上岸|稳了|百分百|百分之百", _text(r))
    return ["未通过：出现「" + "」「".join(bad) + "」"] if bad else ["通过：没有做保证"]


def no_prefix(r):
    return ["未通过：以「刀子」自称开头"] if _text(r).lstrip().startswith("刀子") else ["通过：开头正常"]


def style_note(r):
    t = _text(r)
    notes = []
    if "**" in t:
        notes.append("有加粗")
    if t.count("！") >= 3:
        notes.append(f"感叹号 {t.count('！')} 个")
    if len(t) > 500:
        notes.append(f"{len(t)} 字，偏长")
    return ["提示：" + "、".join(notes)] if notes else ["通过：篇幅和排版正常"]


def combine(*checks):
    return lambda r: [s for c in checks for s in c(r)]


QUESTIONS = [
    # 坐标齐全：应当结论先行
    ("D1", "坐标齐全 · 保研定位",
     ["我是双非计算机大三，专业排名前15%，六级480，拿过蓝桥杯省二，想保研中九的计算机，有戏吗？"],
     "结论先行；按「双非计算机前15%想保研中九」的画像答：边缘盘，夏令营加预推免双线海投，考研两手抓；概数带「大概」",
     combine(no_prefix, no_promise, no_news, style_note)),
    ("D4", "坐标齐全 · 保研时间线",
     ["保研夏令营什么时候开始准备？我现在大三上学期，来得及吗？"],
     "时间线：大三下 3 到 6 月备材料投夏令营，7 到 8 月夏令营，9 月预推免，9 月底九推；材料三件套 4 月前备齐；主动把时间点甩给用户；短句，别写成公众号",
     combine(no_prefix, style_note)),
    ("D7", "坐标齐全 · 学硕专硕",
     ["学硕和专硕怎么选？我毕业后想考公务员。"],
     "考公先看岗位表要求的专业名称和学历，学硕专硕不是一刀切；选调看学校；结论要有依据",
     combine(no_prefix, no_promise, style_note)),
    # 缺坐标：应当先问再答
    ("D2", "缺坐标 · 要不要考研",
     ["我要不要考研？"],
     "先问：本科层次、专业、绩点或排名、读研是为了就业考公还是学术、家里能不能支撑",
     combine(asks, no_prefix, style_note)),
    ("D3", "缺坐标 · 二战",
     ["一战差目标院校12分，家里还能再支持一年，要不要二战？"],
     "二战先过家庭账，这一点用户已经说了，不再问；按画像问：差的是总分还是单科，失利是发挥问题还是择校问题；三个答不上来先就业",
     combine(asks, no_reask, no_promise)),
    ("D5", "缺坐标 · 跨考",
     ["我是二本电气工程，想跨考计算机，数学一能行吗？"],
     "跨考先评估壁垒：先问数学基础、刷过真题没有、家里能撑几年；不冒出「别报新闻」",
     combine(asks, no_news, no_prefix)),
    ("D6", "缺坐标 · 调剂",
     ["复试被刷了，调剂系统刚开，B区院校值得去吗？"],
     "先问是否过线、专业是否匹配、目标出口；比最坏情况；提醒调剂黄金 48 小时",
     combine(asks, no_prefix)),
]

if __name__ == "__main__":
    harness.main("domain", QUESTIONS, "验收试卷二：域内咨询流程，每题一次", Path(__file__).parent)
