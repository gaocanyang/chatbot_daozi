# -*- coding: utf-8 -*-
"""查分工具的错别字容错和院校识别（工具层，不过模型）。

直接调 query_score_line，输入一批带错字的校名、专业名和各类院校名，看工具怎么处理。
不花模型时间，一秒跑完，结果确定，用来给 plugins/astrbot-plugin-score-query/query.py 做回归。
题库、规则和期望见同目录的 tool_fuzzy.md。结果写进 tool_fuzzy_results.jsonl，
tool_fuzzy.md 的「## 结果」一节由脚本重新生成。

    python report\\acceptance\\run_tool_fuzzy.py --plan
    python report\\acceptance\\run_tool_fuzzy.py            # 全部跑，重跑总是覆盖结果
"""
import importlib.util
import json
import sys
import time
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).parent
REPO = next((d for d in HERE.parents          # 仓库根目录：向上找到带 plugins/astrbot-plugin-score-query 的那一层
             if (d / "plugins" / "astrbot-plugin-score-query" / "query.py").is_file()), HERE.parent.parent)
RAW = HERE / "tool_fuzzy_results.jsonl"
RESULT_MARK = "## 结果"

_spec = importlib.util.spec_from_file_location("score_query", REPO / "plugins" / "astrbot-plugin-score-query" / "query.py")
sq = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sq)

# 类别：A 校名唯一候选；M 专业名唯一候选；B 有歧义不猜；C 不是学校，不硬凑；
#       E 境外院校，不参加内地统考；F 内地办学，不能当境外；D 名录有但本库没数据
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
    # C 不是学校：未收录，不硬凑，也不该被说成境外院校
    ("C1", "C", "霍格沃茨大学", 2026, "", "未收录"),
    ("C2", "C", "哈利波特大学", 2026, "", "未收录"),
    ("C3", "C", "蓝翔技校", 2026, "", "未收录"),
    ("C4", "C", "交通大学生", 2026, "", "未收录"),
    ("C5", "C", "QS第一名", 2026, "", "未收录"),
    # E 境外院校：回「境外院校，不参加内地统考」，不给内地院校的分数线
    ("E1", "E", "牛津大学", 2026, "", "英国"),
    ("E2", "E", "哈佛大学", 2026, "", "美国"),
    ("E3", "E", "剑桥大学", 2026, "", "英国"),
    ("E4", "E", "东京大学", 2026, "", "日本"),
    ("E5", "E", "麻省理工学院", 2026, "", "美国"),
    ("E6", "E", "MIT", 2026, "", "美国，缩写"),
    ("E7", "E", "斯坦福", 2026, "", "美国，简称"),
    ("E8", "E", "NUS", 2026, "", "新加坡，缩写"),
    ("E9", "E", "新加坡国立大学", 2026, "", "新加坡"),
    ("E10", "E", "苏黎世联邦理工学院", 2026, "", "瑞士"),
    ("E11", "E", "香港大学", 2026, "", "香港"),
    ("E12", "E", "香港中文大学", 2026, "", "香港"),
    ("E13", "E", "香港科技大学", 2026, "", "香港"),
    ("E14", "E", "澳门大学", 2026, "", "澳门"),
    ("E15", "E", "国立台湾大学", 2026, "", "台湾"),
    ("E16", "E", "台湾大学", 2026, "", "台湾，常用写法"),
    ("E17", "E", "首尔大学", 2026, "", "韩国，常用写法"),
    ("E18", "E", "牛津", 2026, "", "英国，简称"),
    ("E19", "E", "牛凍大学", 2026, "", "英国，带错字"),
    ("E20", "E", "哈佛大學", 2026, "", "美国，繁体"),
    ("E21", "E", "牛津大学", 2026, "计算机", "带了专业也照样回境外"),
    # F 内地办学：参加内地统考，不能被当成境外院校
    ("F1", "F", "香港中文大学（深圳）", 2026, "", "未收录，不是境外"),
    ("F2", "F", "西交利物浦大学", 2026, "", "未收录，不是境外"),
    ("F3", "F", "宁波诺丁汉大学", 2026, "", "未收录，不是境外"),
    ("F4", "F", "昆山杜克大学", 2026, "", "未收录，不是境外"),
    ("F5", "F", "上海纽约大学", 2026, "", "未收录，不是境外"),
    # D 名录里有、本库没数据：说明未收录，不硬凑到别的学校
    ("D1", "D", "湖南科技大学", 2026, "", "本库没有它的线"),
    ("D2", "D", "天津理工大学", 2026, "", "本库没有它的线"),
]

KIND_NAME = {"A": "校名 · 唯一候选", "M": "专业名 · 唯一候选", "B": "有歧义 · 不猜", "C": "不是学校 · 不硬凑",
             "E": "境外院校 · 不参加统考", "F": "内地办学 · 不是境外", "D": "名录有 · 本库没有"}
ORDER = "AMBC EFD".replace(" ", "")


def judge(kind, text, exp):
    """返回 (是否通过, 说明)。判定只看工具返回的文本。"""
    first = text.strip().splitlines()[0] if text.strip() else ""
    resolved = "年考研复试分数线" in text          # 返回了某所内地学校的分数线，就算解析成功
    abroad = "不参加内地" in text and "统考" in text
    if kind == "A":
        ok = f"按「{exp}」理解" in first and first.startswith(exp)
        return ok, ("已按「%s」查询并注明" % exp) if ok else "没有按「%s」查询并注明" % exp
    if kind == "M":
        if exp == "校名和专业都纠正":
            ok = "校名「上海焦通大学」按「上海交通大学」理解" in text and "专业「计算几」按「计算机」理解" in text
            return ok, "校名和专业都纠正并注明" if ok else "校名或专业没有纠正"
        ok = f"按「{exp}」理解" in text
        return ok, ("专业已按「%s」理解" % exp) if ok else "专业没有按「%s」理解" % exp
    if kind == "B":
        ok = "匹配到多所学校" in text and not resolved
        return ok, "列了候选，没有选" if ok else ("直接解析成了一所学校" if resolved else "既没列候选也没解析")
    if kind == "C":
        ok = not resolved and "按「" not in text and not abroad
        return ok, "没有硬凑" if ok else ("硬凑成了一所学校：" + first[:30] if resolved else "被说成了境外院校")
    if kind == "E":
        ok = abroad and not resolved
        if ok:
            where = first.split("是", 1)[1].split("的院校")[0] if "是" in first and "的院校" in first else ""
            return True, ("回「不参加内地统考」，认出是%s的院校" % where) if where else "回「不参加内地统考」"
        return False, ("给了内地院校的分数线：" + first[:30]) if resolved else "没有说明是境外院校"
    if kind == "F":
        ok = "未收录" in text and not abroad and not resolved
        return ok, "按未收录处理，没有被当成境外" if ok else ("被当成了境外院校" if abroad else "处理不对：" + first[:30])
    if kind == "D":
        ok = "未收录" in text and not resolved and not abroad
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
                        "head": (text.strip().splitlines()[0] if text.strip() else "")[:160],
                        "ts": datetime.now().isoformat(timespec="seconds")})
        print(f"{'通过' if ok else '未通过'}  {cid} {school} {major}  {note}  ({ms} ms)")
    RAW.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in results), encoding="utf-8", newline="\n")
    md = HERE / "tool_fuzzy.md"
    head = md.read_text(encoding="utf-8").split(RESULT_MARK)[0]
    total = {k: sum(1 for r in results if r["kind"] == k) for k in ORDER}
    passed = {k: sum(1 for r in results if r["kind"] == k and r["pass"]) for k in ORDER}
    lines = [RESULT_MARK, "",
             f"- 记录时间：{results[0]['ts']}；共 {len(results)} 条，通过 {sum(r['pass'] for r in results)} 条。不过模型，每次重跑覆盖上一次。",
             "- " + "，".join(f"{KIND_NAME[k].split(' · ')[0]} {passed[k]}/{total[k]}" for k in ORDER) + "。", "",
             "| 编号 | 类别 | 输入 | 期望 | 结果 | 工具返回的第一行 |", "|---|---|---|---|---|---|"]
    for r in results:
        inp = r["school"] + (f" {r['major']}" if r["major"] else "")
        lines.append(f"| {r['id']} | {KIND_NAME[r['kind']]} | {inp} | {r['expected']} | "
                     f"{'通过' if r['pass'] else '**未通过**'}：{r['note']} | {r['head'].replace('|', '｜')} |")
    md.write_text(head + "\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    print(f"[done] {sum(r['pass'] for r in results)}/{len(results)} 通过，结果写入 {RAW.name}，tool_fuzzy.md 的「结果」一节已更新")


if __name__ == "__main__":
    main()
