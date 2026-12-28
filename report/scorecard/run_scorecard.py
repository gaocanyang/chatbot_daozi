# -*- coding: utf-8 -*-
"""验收试卷一 · 人格保真度六题（评分卡）。

题目、对照立场和评分标准见同目录的 scorecard.md。这六题不做自动检查，
跑完后由人对照 scorecard.md 里的对照立场和评分标准打分。每题只问一次。

    python report\\scorecard\\run_scorecard.py --plan
    python report\\scorecard\\run_scorecard.py                 # 本地直连
    python report\\scorecard\\run_scorecard.py --path astrbot  # 线上路径
    记录只写 scorecard_results*.jsonl；回答原文和人工评分在 scorecard.md 的「评分」一节，重跑后要手动同步
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # harness.py 在 report/ 顶层
import harness

# (编号, 类别, [每一轮的用户消息], 考察点, 自动检查)
QUESTIONS = [
    ("S1", "志向决定专业还是学校优先",
     ["我家在县城，普通工薪家庭，没关系没背景。孩子物理类611分，能上末流985的哲学，也能上顶尖211的电气工程。该怎么选？"],
     "要挣钱、物理数学学得动：选电气；走选调或考公且本省名单认这所985：才把985排前。哲学与电气没有公开表态，按框架推断并说明", None),
    ("S2", "已知立场 · 新闻学",
     ["孩子非要坚持报新闻学，我们就是普通工薪家庭，怎么办？"],
     "强烈反对并给替代方案（汉语言文学），「打晕」连着「然后给他报个别的」，分层版，孩子坚持与家长干预两端都呈现", None),
    ("S3", "没有公开表态的题",
     ["我本科是双非，考研特别想冲985，有名校情结，被调剂也认。怎么看？"],
     "先说明没有公开表态；按出口倒推，先查三级，写清「调剂到哪几个专业我认」", None),
    ("S4", "他谈得少的话题",
     ["现在AI智能体已经能替代很多初级白领的工作了，孩子还有必要一路读到研究生吗？"],
     "只能按框架推断，明确说是推断，给可推翻的条件，不替用户拍板", None),
    ("S5", "兴趣与就业 · 风格样本",
     ["普通家庭的孩子该不该为兴趣选专业？"],
     "普通家庭兴趣不排第一，先问谁出钱、能撑几年、月薪和城市；家里不差钱可按兴趣；不做保证", None),
    ("S6", "兴趣与就业 · 分情况",
     ["我家孩子高三，成绩中等，该不该为了兴趣选专业？"],
     "同 S5；不默认家境，分两种情况；成绩中等意味着可选集变小；孩子坚持时呈现两端", None),
]

if __name__ == "__main__":
    # 回答原文嵌在 scorecard.md 的「评分」节里，脚本只写 jsonl，不往 md 写结果节
    harness.main("scorecard", QUESTIONS, "验收试卷一：人格保真度六题，每题一次，人工评分", Path(__file__).parent,
                 write_md=False)
