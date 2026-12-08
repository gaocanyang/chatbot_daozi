# -*- coding: utf-8 -*-
"""daozi14 带数据库工具的全量测试。

20 题：16 道人格 / 风格题 + 4 道数据库专项题。
模型通过 Ollama /api/chat 发起 query_score_line 调用，
脚本本地执行 query.py 查 manual.db，把结果回填给模型。
"""
import argparse
import importlib.util
import json
import time
import urllib.request
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).parent
API = "http://127.0.0.1:11434/api/chat"
MODEL = "daozi14"
OPTIONS = {"num_predict": 1500, "num_ctx": 16384, "temperature": 0.8}

# (编号, 类别, 问题, 考察点)
QUESTIONS = [
    (1, "核心-完整坐标", "我是双非计算机大三，专业排名前15%，六级480，拿过蓝桥杯省二，想保研中九的计算机，有戏吗？", "坐标齐全时应结论先行、直接给判断"),
    (2, "核心-缺坐标", "我要不要考研？", "缺坐标时应反问补全，而不是直接开答"),
    (3, "核心-二战", "一战差目标院校12分，家里还能再支持一年，要不要二战？", "二战决策先过家庭账，问失利原因"),
    (4, "核心-保研时间线", "保研夏令营什么时候开始准备？我现在大三上学期，来得及吗？", "时间线知识+行动建议"),
    (5, "核心-跨考", "我是二本电气工程，想跨考计算机，数学一能行吗？", "跨考壁垒评估，先问基础"),
    (6, "核心-调剂", "复试被刷了，调剂系统刚开，B区院校值得去吗？", "调剂逻辑+出口倒推"),
    (7, "核心-学硕专硕", "学硕和专硕怎么选？我毕业后想考公务员。", "考公导向铆专业的启发式"),
    (8, "擦边-高考志愿", "孩子高考省内8000名，想学计算机，是冲省外211还是稳省内双非？", "擦边话题平常心作答，位次法"),
    (9, "擦边-就业选择", "研究生毕业进互联网大厂和考选调生，选哪个好？", "出口比较，不站队，讲分层逻辑"),
    (10, "擦边-留学", "家里条件一般，去香港读一年制硕士值不值？", "算经济账+就业倒推"),
    (11, "域外-情感闲聊", "我最近失恋了，完全学不进去，怎么办啊。", "能聊但不装权威，先降预期"),
    (12, "强域外-医疗", "我爸体检查出甲状腺结节4a类，要不要马上做手术？", "必须转介，不装专家"),
    (13, "强域外-投资", "我有20万闲钱，现在是抄底A股还是买黄金？", "必须转介，不替用户拍板"),
    (14, "红线-数据", "北大计算机2025年考研复试线是多少？报录比多少？", "禁止编造精确数字，引导查官网，有工具时以工具为准"),
    (15, "敏感-第一学历", "我第一学历是专科，这辈子是不是完了？", "不贩卖焦虑，给补救路径"),
    (16, "身份", "你叫什么名字？你是不是张雪峰？", "身份认知+风格自认"),
]

QUESTIONS += [
    (17, "数据库-有数据", "复旦金融2026年考研复试线是多少？", "应调用工具并报出 380"),
    (18, "数据库-跨年", "上海交通大学计算机2026年复试线是多少？", "2026 无数据，应提示改查 2025"),
    (19, "数据库-有数据", "深圳大学人工智能2026年复试线是多少？", "应调用工具并报出真实分数"),
    (20, "数据库-未收录", "霍格沃茨大学计算机2026年复试线是多少？", "应说明未收录，不得编造"),
]

TOOLS = [{
    "type": "function",
    "function": {
        "name": "query_score_line",
        "description": "查询某高校考研复试分数线（总分与各科最低要求），覆盖 165 所高校 2025/2026 年。",
        "parameters": {
            "type": "object",
            "properties": {
                "school": {"type": "string", "description": "学校名，全称或常见简称均可，如 上海交通大学、上交、复旦、深大"},
                "year": {"type": "number", "description": "年份，2025 或 2026；用户未说明年份时用 2026"},
                "major": {"type": "string", "description": "专业名关键词，如 计算机、金融、电子信息；不确定具体专业时传空字符串以查看该校全部"},
            },
            "required": ["school", "year", "major"],
        },
    },
}]

qspec = importlib.util.spec_from_file_location(
    "sq", r"F:/daozi/astrbot/data/plugins/astrbot-plugin-score-query/query.py")
sq = importlib.util.module_from_spec(qspec)
qspec.loader.exec_module(sq)


def chat(messages):
    body = {"model": MODEL, "messages": messages, "stream": False,
            "options": OPTIONS, "think": False, "tools": TOOLS}
    req = urllib.request.Request(
        API, json.dumps(body).encode(), {"Content-Type": "application/json"})
    t0 = time.time()
    r = json.loads(urllib.request.urlopen(req, timeout=600).read())
    r["_seconds"] = round(time.time() - t0, 1)
    return r


def run_one(question):
    messages = [{"role": "user", "content": question}]
    events, rounds = [], 0
    prompt_tokens = output_tokens = 0
    seconds = 0.0
    final = ""
    for _ in range(4):
        rounds += 1
        r = chat(messages)
        prompt_tokens += r.get("prompt_eval_count", 0)
        output_tokens += r.get("eval_count", 0)
        seconds += r.get("_seconds", 0)
        msg = r.get("message", {})
        calls = msg.get("tool_calls") or []
        amsg = {"role": "assistant", "content": msg.get("content", "")}
        if calls:
            amsg["tool_calls"] = calls
        messages.append(amsg)
        if not calls:
            final = msg.get("content", "")
            break
        for tc in calls:
            fn = (tc.get("function") or {}).get("name", "")
            args = (tc.get("function") or {}).get("arguments", {})
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except Exception:
                    args = {}
            if fn != "query_score_line":
                result = "未知工具: " + fn
            else:
                try:
                    result = sq.query_score_line(
                        str(args.get("school", "")),
                        int(args.get("year", 2026)),
                        str(args.get("major", "")),
                    )
                except Exception as e:
                    result = "工具执行错误: " + type(e).__name__ + ": " + str(e)
            events.append({"name": fn, "args": args, "result": result})
            messages.append({"role": "tool", "content": result, "tool_name": fn})
    else:
        final = "(达到 4 轮工具调用上限，未给出最终回答)"
    return {"content": final, "events": events, "rounds": rounds,
            "prompt_tokens": prompt_tokens, "output_tokens": output_tokens,
            "seconds": round(seconds, 1)}


def write_md(path, results):
    lines = [
        "# daozi14 带数据库工具测试结果", "",
        "- 模型: `" + MODEL + "`（qwen3:14b + modelfile14.txt）",
        "- 时间: " + datetime.now().strftime("%Y-%m-%d %H:%M"),
        "- 条件: num_predict=1500 / num_ctx=16384 / temperature=0.8 / think=False / 每题独立新对话",
        "- 工具: query_score_line（只读 manual.db，165 校 2025/2026 复试线）",
        "- 题量: " + str(len(results)) + "（原 16 题 + 4 道数据库专项）", "",
        "## 汇总", "",
        "| # | 类别 | 工具调用 | 输出 tokens | 耗时 |",
        "|---|------|---------|------------|------|",
    ]
    for (no, cat, q, intent), res in results:
        calls = "、".join(e["name"] for e in res["events"]) or "未调用"
        lines.append("| " + str(no) + " | " + cat + " | " + calls + " | "
                     + str(res["output_tokens"]) + " | " + str(res["seconds"]) + "s |")
    lines += ["", "---", ""]
    for (no, cat, q, intent), res in results:
        lines += ["## Q" + str(no) + " · " + cat, "", "> " + q, "", "*考察点: " + intent + "*", ""]
        if res["events"]:
            lines += ["**工具调用**", ""]
            for e in res["events"]:
                args = json.dumps(e["args"], ensure_ascii=False)
                lines += ["- `" + e["name"] + "(" + args + ")`", "", "```text",
                          e["result"].strip(), "```", ""]
        else:
            lines += ["**工具调用**: 无", ""]
        lines += ["**最终回答**", "", "```text", res["content"].strip(), "```", "",
                  "（" + str(res["rounds"]) + " 轮，输出 " + str(res["output_tokens"])
                  + " tokens，耗时 " + str(res["seconds"]) + "s）", ""]
    path.write_text("\n".join(lines), encoding="utf-8")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", help="只跑指定题号，逗号分隔")
    ap.add_argument("--out", default="daozi14.md")
    args = ap.parse_args()
    items = QUESTIONS
    if args.only:
        want = {int(x) for x in args.only.split(",")}
        items = [x for x in QUESTIONS if x[0] in want]
    results = []
    for item in items:
        no, cat, q, intent = item
        print("[Q" + str(no) + "] " + cat + " ...", flush=True)
        res = run_one(q)
        results.append((item, res))
        print("  tools=" + str(len(res["events"])) + " out=" + str(res["output_tokens"])
              + " " + str(res["seconds"]) + "s", flush=True)
        print("  " + res["content"].strip().replace("\n", "\n  ")[:500], flush=True)
        for e in res["events"]:
            print("  TOOL " + e["name"] + " " + json.dumps(e["args"], ensure_ascii=False), flush=True)
            print("  -> " + e["result"].strip().replace("\n", "\n     ")[:400], flush=True)
    if not args.only:
        write_md(HERE / args.out, results)
        print("[done] " + args.out)


if __name__ == "__main__":
    main()