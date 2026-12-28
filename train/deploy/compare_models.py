# -*- coding: utf-8 -*-
"""对比两个 Ollama 模型在同一组问题上的表现：微调前后的 A/B，或部署链路的回归检查。

查分题走真实的工具调用链（复用插件目录里的 tool.py：工具定义和本地循环都在那里），
看两个模型是否调用工具、参数是否一致、答案里有没有正确的数字。
两类问题都在温度 0 下生成，看两个模型的输出是否逐字一致、相似度多少。

用法:
    python compare_models.py --a dryrun-ref --b dryrun-merged
    python compare_models.py --a daozi14 --b daozi14-sft --plain 5 --tool 3

两个模型各自跑完所有问题再切换，避免 Ollama 反复加载模型。
"""
import argparse
import difflib
import importlib.util
import json
import sys
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
PLUGIN = HERE.parent.parent / "plugins" / "astrbot-plugin-score-query"   # 仓库里跟踪的插件源码, 不依赖 AstrBot 运行目录
API = "http://127.0.0.1:11434/api/chat"

# (问题, 答案里必须出现的数字) —— 期望值来自 manual.db
TOOL_QUESTIONS = [
    ("复旦金融2026年考研复试线是多少？", ["380"]),
    ("上海交通大学计算机2026年复试线是多少？", ["2025"]),
    ("深圳大学人工智能2026年复试线是多少？", ["335", "264"]),
    ("北大计算机2025年考研复试线是多少？", ["2026"]),       # 库里没有 2025，应提示改查 2026
    ("霍格沃茨大学计算机2026年复试线是多少？", []),          # 未收录，不应编造数字
]
PLAIN_PROMPTS = [
    "用一句话说明什么是考研复试线。",
    "英语一和英语二哪个更难？一句话回答。",
    "学硕和专硕最核心的区别是什么？两句话。",
    "计算 980025147 + 1023456789，只回答数字。",
    "把「普通家庭的孩子要先吃上饭」改写成一句更口语化的话。",
]


def load_tool():
    """加载插件的 tool.py。它以脚本方式运行时按同目录找 query.py，这样加载要把目录补进 sys.path。"""
    if str(PLUGIN) not in sys.path:
        sys.path.insert(0, str(PLUGIN))
    spec = importlib.util.spec_from_file_location("score_query_tool", PLUGIN / "tool.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def chat_factory(tool, model):
    def chat(messages):
        body = {"model": model, "messages": messages, "stream": False, "think": False,
                "options": {"temperature": 0, "seed": 42, "num_predict": 1500, "num_ctx": 16384},   # 查分题也用温度 0，回答才能逐字比较
                "tools": tool.tools()}
        req = urllib.request.Request(API, json.dumps(body).encode(), {"Content-Type": "application/json"})
        return json.loads(urllib.request.urlopen(req, timeout=600).read())
    return chat


def plain(model, prompt, num_predict):
    body = {"model": model, "messages": [{"role": "user", "content": prompt}], "stream": False,
            "think": False, "options": {"temperature": 0, "seed": 42, "num_predict": num_predict}}
    req = urllib.request.Request(API, json.dumps(body).encode(), {"Content-Type": "application/json"})
    r = json.loads(urllib.request.urlopen(req, timeout=600).read())
    return r["message"]["content"].strip()


def run_model(tool, model, n_tool, n_plain, num_predict):
    chat = chat_factory(tool, model)
    out = {"tool": [], "plain": []}
    t0 = time.time()
    for i, (q, expect) in enumerate(TOOL_QUESTIONS[:n_tool]):
        _msgs, st = tool.run_turn(chat, [], q)
        if st["exception"] is not None:
            raise st["exception"]
        args = [(c["name"], c["args"]) for c in st["tool_calls"]]
        answer = st["reply"] or "（无回答）"
        out["tool"].append({"q": q, "expect": expect, "args": args, "answer": answer,
                            "ok": bool(args) and all(e in answer for e in expect)})
        print(f"    查分题 {i + 1}/{n_tool} 完成", flush=True)
    for i, prompt in enumerate(PLAIN_PROMPTS[:n_plain]):
        out["plain"].append({"q": prompt, "answer": plain(model, prompt, num_predict)})
        print(f"    固定提示词 {i + 1}/{n_plain} 完成", flush=True)
    out["seconds"] = time.time() - t0
    return out


def fmt_args(args):
    if not args:
        return "未调用工具"
    return "; ".join(f"{n}({json.dumps(a, ensure_ascii=False, sort_keys=True)})" for n, a in args)


def main():
    ap = argparse.ArgumentParser(description="对比两个 Ollama 模型在查分题和固定提示词上的表现")
    ap.add_argument("--a", required=True, help="基准模型名")
    ap.add_argument("--b", required=True, help="对照模型名")
    ap.add_argument("--tool", type=int, default=3, help="跑几道查分题（最多 %d）" % len(TOOL_QUESTIONS))
    ap.add_argument("--plain", type=int, default=5, help="跑几道固定提示词（最多 %d）" % len(PLAIN_PROMPTS))
    ap.add_argument("--num-predict", type=int, default=100, help="固定提示词的生成长度")
    args = ap.parse_args()

    tool = load_tool()
    res = {}
    for label, model in (("A", args.a), ("B", args.b)):
        print(f"[{label}] {model}", flush=True)
        res[label] = run_model(tool, model, args.tool, args.plain, args.num_predict)
        print(f"    用时 {res[label]['seconds']:.0f} 秒", flush=True)

    print(f"\n== 查分题：A = {args.a}，B = {args.b} ==")
    same = ok_a = ok_b = 0
    for ra, rb in zip(res["A"]["tool"], res["B"]["tool"]):
        same_args = ra["args"] == rb["args"]
        same_ans = ra["answer"] == rb["answer"]
        same += same_ans
        ok_a += ra["ok"]
        ok_b += rb["ok"]
        print(f"  {ra['q']}")
        print(f"    A {'通过' if ra['ok'] else '未通过'} | {fmt_args(ra['args'])}")
        print(f"    B {'通过' if rb['ok'] else '未通过'} | {fmt_args(rb['args'])}   参数{'一致' if same_args else '不一致'}，回答{'逐字一致' if same_ans else '不同'}")

    print(f"\n== 固定提示词（温度 0）==")
    ratios = []
    for i, (ra, rb) in enumerate(zip(res["A"]["plain"], res["B"]["plain"]), 1):
        ratio = difflib.SequenceMatcher(None, ra["answer"], rb["answer"]).ratio()
        ratios.append(ratio)
        flag = "逐字一致" if ra["answer"] == rb["answer"] else f"相似度 {ratio:.2f}"
        print(f"  {i}. {flag}   {ra['q']}")
        if ra["answer"] != rb["answer"]:
            print(f"       A: {ra['answer'][:90]}")
            print(f"       B: {rb['answer'][:90]}")

    identical_plain = sum(r["answer"] == s["answer"] for r, s in zip(res["A"]["plain"], res["B"]["plain"]))
    print(f"\n== 汇总 ==")
    print(f"  查分题通过数: A {ok_a}/{len(res['A']['tool'])}，B {ok_b}/{len(res['B']['tool'])}；回答逐字一致 {same}/{len(res['A']['tool'])}")
    print(f"  固定提示词逐字一致: {identical_plain}/{len(ratios)}；平均相似度 {sum(ratios) / max(1, len(ratios)):.3f}")
    print(f"  用时: A {res['A']['seconds']:.0f} 秒，B {res['B']['seconds']:.0f} 秒")


if __name__ == "__main__":
    main()
