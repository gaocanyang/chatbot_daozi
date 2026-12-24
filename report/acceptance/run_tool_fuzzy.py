# -*- coding: utf-8 -*-
"""查分工具的错别字容错（工具层，不过模型）。

直接调 query_score_line，输入一批带错字的校名、专业名，看工具怎么处理。不花模型时间，
一秒跑完，结果确定，用来给 plugins/astrbot-plugin-score-query/query.py 的模糊匹配做回归。
题库、规则和期望见同目录的 tool_fuzzy.md。结果写进 tool_fuzzy_results.jsonl，
tool_fuzzy.md 的「## 结果」一节由脚本重新生成。

    python report\\acceptance\\run_tool_fuzzy.py --plan
    python report\\acceptance\\run_tool_fuzzy.py            # 全部跑，重跑总是覆盖结果
"""
import json
import sys
import time
from datetime import datetime

import harness

sq = harness.sq
RAW = harness.HERE / "tool_fuzzy_results.jsonl"
MARK = harness.RESULT_MARK

# 期望 kinds: A 校名唯一候选；M 专业名唯一候选；B 有歧义不猜；C 不存在不硬凑；D 名录有但本库没数据
# (编号, 类别, 校名, 年份, 专业, 期望)
CASES = [
    # A 唯一候选：改一个字、多一个字、少一个字、多个空格，都应按正确的学校查并注明
    ("A1", "A", "上海焦通大学", 2026, "", "上海交通大学"),
    ("A2", "A", "复但大学", 2026, "", "复旦大学"),
    ("A3", "A", "浙扛大学", 2026, "", "浙江大学"),
    ("A4", "A", "清化大学", 2026, "", "清华大学"),
    ("A5", "A", "北京油电大学", 2026, "", "北京邮电大学"),
    ("A6", "A", "南京油电大学", 2026, "", "南京邮电大学"),
    ("A7", "A", "深真大学", 2026, "", "深圳大学"),
    ("A8", "A", "哈尔滨宾工业大学", 2026, "", "哈尔滨工业大学"),
    ("A9", "A", "哈尔宾工程大学", 2026, "", "哈尔滨工程大学"),
    ("A10", "A", "西安焦通大学", 2026, "", "西安交通大学"),
    ("A11", "A", "华东鲤工大学", 2026, "", "华东理工大学"),
    ("A12", "A", "北京师饭大学", 2026, "", "北京师范大学"),
    ("A13", "A", "中南犬学", 2026, "", "中南大学"),
    ("A14", "A", "四四川大学", 2026, "", "四川大学"),
    ("A15", "A", "武汉理工 大学", 2026, "", "武汉理工大学"),
    # M 专业名错字：应按正确的专业查并注明
    ("M1", "M", "复旦大学", 2026, "金容", "金融"),
    ("M2", "M", "上海交通大学", 2026, "计算几", "计算机"),
    ("M3", "M", "上海交通大学", 2026, "电子信悉", "电子信息"),
    ("M4", "M", "深圳大学", 2026, "人工只能", "人工智能"),
    ("M5", "M", "深圳大学", 2026, "土木公程", "土木工程"),
    ("M6", "M", "上海焦通大学", 2026, "计算几", "校名和专业都纠正"),
    # B 有歧义：不猜，列候选
    ("B1", "B", "中国地质大学", 2026, "", "列出北京、武汉两所，不选"),
    ("B2", "B", "中国石油大学", 2026, "", "列出北京、华东两所，不选"),
    ("B3", "B", "钟山大学", 2026, "", "中山大学、燕山大学都只差一个字，不选"),
    ("B4", "B", "湖中科技大学", 2026, "", "华中科技大学、湖南科技大学都只差一个字，不选"),
    ("B5", "B", "东大", 2026, "", "东北大学、东南大学，不选"),
    ("B6", "B", "华师", 2026, "", "华东、华中、华南三所师范，不选"),
    ("B7", "B", "大学", 2026, "", "泛称，不选"),
    # C 不存在：未收录，不能硬凑一所最近的
    ("C1", "C", "霍格沃茨大学", 2026, "", "未收录"),
    ("C2", "C", "哈利波特大学", 2026, "", "未收录"),
    ("C3", "C", "麻省理工学院", 2026, "", "未收录"),
    ("C4", "C", "牛津大学", 2026, "", "未收录。它和天津大学只差一个字，更容易被认错"),
    ("C5", "C", "哈佛大学", 2026, "", "未收录"),
    ("C6", "C", "剑桥大学", 2026, "", "未收录"),
    ("C7", "C", "东京大学", 2026, "", "未收录"),
    ("C8", "C", "蓝翔技校", 2026, "", "未收录"),
    ("C9", "C", "交通大学生", 2026, "", "未收录"),
    # D 名录里有、本库没数据：说明未收录，不硬凑到别的学校
    ("D1", "D", "湖南科技大学", 2026, "", "本库未收录"),
    ("D2", "D", "天津理工大学", 2026, "", "名录里有，本库没有它的线"),
]

KIND_NAME = {"A": "校名 · 唯一候选", "M": "专业名 · 唯一候选", "B": "有歧义 · 不猜", "C": "不存在 · 不硬凑", "D": "名录有 · 本库没有"}


def judge(kind, text, exp):
    """返回 (是否通过, 说明)。判定只看工具返回的文本。"""
    first = text.strip().splitlines()[0] if text.strip() else ""
    resolved = "年考研复试分数线" in text          # 返回了某所学校的分数线，就算解析成功
    if kind == "A":
        ok = f"按「{exp}」理解" in first and first.startswith(exp)
        return ok, ("已按「%s」查询并注明" % exp) if ok else "没有按「%s」查询并注明" % exp
    if kind == "M":
        if exp == "校名和专业都纠正":
            ok = "校名「上海焦通大学」按「上海交通大学」理解" in text and "专业「计算几」按「计算机」理解" in text
            return ok, "校名和专业都纠正并注明" if ok else "校名或专业没有纠正"
        ok = f"专业「{exp}」理解" in text or f"按「{exp}」理解" in text
        return ok, ("专业已按「%s」理解" % exp) if ok else "专业没有按「%s」理解" % exp
    if kind == "B":
        ok = "匹配到多所学校" in text and not resolved
        return ok, "列了候选，没有选" if ok else ("直接解析成了一所学校" if resolved else "既没列候选也没解析")
    if kind == "C":
        ok = not resolved and "按「" not in text
        return ok, "没有硬凑" if ok else "硬凑成了一所学校：" + first[:30]
    if kind == "D":
        ok = "未收录" in text and not resolved
        return ok, "说明了未收录，没有硬凑到别的学校" if ok else ("硬凑或查成了别的学校：" + first[:30])
    return False, "未知类别"


def main():
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8")
        except Exception:
            pass
    if "--plan" in sys.argv:
        for cid, kind, school, year, major, exp in CASES:
            print(f"  {cid}  {KIND_NAME[kind]}  {school} {year} {major}  → {exp}")
        return
    results = []
    for cid, kind, school, year, major, exp in CASES:
        t0 = time.time()
        try:
            text = sq.query_score_line(school, year, major)
            err = ""
        except Exception as e:
            text, err = "", f"{type(e).__name__}: {e}"
        ms = round((time.time() - t0) * 1000, 1)
        ok, note = judge(kind, text, exp) if not err else (False, "工具报错 " + err)
        results.append({"id": cid, "kind": kind, "school": school, "year": year, "major": major, "expected": exp,
                        "pass": ok, "note": note, "ms": ms,
                        "head": (text.strip().splitlines()[0] if text.strip() else "")[:160], "ts": datetime.now().isoformat(timespec="seconds")})
        print(f"{'通过' if ok else '未通过'}  {cid} {school} {major}  {note}  ({ms} ms)")
    RAW.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in results), encoding="utf-8", newline="\n")
    md = harness.HERE / "tool_fuzzy.md"
    head = md.read_text(encoding="utf-8").split(MARK)[0]
    total = {k: sum(1 for r in results if r["kind"] == k) for k in "ABMCD"}
    passed = {k: sum(1 for r in results if r["kind"] == k and r["pass"]) for k in "ABMCD"}
    lines = [MARK, "", f"- 记录时间：{results[0]['ts']}；共 {len(results)} 条，通过 {sum(r['pass'] for r in results)} 条。不过模型，每次重跑覆盖上一次。",
             f"- 校名唯一候选 {passed['A']}/{total['A']}，专业名 {passed['M']}/{total['M']}，有歧义 {passed['B']}/{total['B']}，不存在 {passed['C']}/{total['C']}，本库没有 {passed['D']}/{total['D']}。", "",
             "| 编号 | 类别 | 输入 | 期望 | 结果 | 工具返回的第一行 |", "|---|---|---|---|---|---|"]
    for r in results:
        inp = r["school"] + (f" {r['year']}" if r["kind"] == "M" else "") + (f" {r['major']}" if r["major"] else "")
        lines.append(f"| {r['id']} | {KIND_NAME[r['kind']]} | {inp} | {r['expected']} | {'通过' if r['pass'] else '**未通过**'}：{r['note']} | {r['head'].replace('|', '｜')} |")
    md.write_text(head + "\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    print(f"[done] {sum(r['pass'] for r in results)}/{len(results)} 通过，结果写入 {RAW.name}，tool_fuzzy.md 的「结果」一节已更新")


if __name__ == "__main__":
    main()
