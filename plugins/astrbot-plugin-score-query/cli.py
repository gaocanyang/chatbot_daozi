# -*- coding: utf-8 -*-
"""在终端里直接和 daozi14 聊天，工具调用走本插件的 query.py（不经过 AstrBot）。

ollama run 做不到这件事：它只把模型的话打印出来，不会执行工具。
本脚本补上这一圈：发送工具定义 → 解析 tool_calls → 执行 query_score_line → 回填结果 → 取最终回答。

用法:
    python cli.py                        交互模式，多轮对话，保留上下文
    python cli.py 复旦金融2026年复试线      只问一句就退出
    python cli.py --model 模型名 ...       指定别的模型（默认 daozi14）

交互命令:
    /exit   退出      /clear   清空对话历史      /tool   显示/隐藏工具返回的全文
"""
import argparse
import importlib.util
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

API = "http://127.0.0.1:11434"
MODEL = "daozi14"
OPTIONS = {"num_predict": 1500, "num_ctx": 16384, "temperature": 0.8}
MAX_TOOL_ROUNDS = 4      # 一句提问里最多来回几轮工具
HISTORY_CHARS = 12000    # 历史超过这个字符数就丢最早的对话；上下文 16K，系统提示词已占约 5K tokens
SHOW_TOOL = True         # 是否打印工具返回的全文

# 与 main.py 的 @llm_tool 定义保持一致
TOOLS = [{
    "type": "function",
    "function": {
        "name": "query_score_line",
        "description": "查询某高校考研复试分数线（总分与各科最低要求），覆盖 165 所高校 2025/2026 年；校名、专业名带错别字时会按最接近的写法查询并注明。",
        "parameters": {
            "type": "object",
            "properties": {
                "school": {"type": "string", "description": "学校名，全称或常见简称均可，如 上海交通大学、上交、复旦、深大"},
                "year": {"type": "number", "description": "年份，2025 或 2026；用户未说明年份时用 2026"},
                "major": {"type": "string", "description": "专业名关键词，如 计算机、金融、电子信息；不确定具体专业时传空字符串，返回该校的校级线和概况"},
            },
            "required": ["school", "year", "major"],
        },
    },
}]


def load_query():
    path = Path(__file__).resolve().parent / "query.py"
    spec = importlib.util.spec_from_file_location("score_query_db", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def chat(messages):
    body = {"model": MODEL, "messages": messages, "stream": False,
            "options": OPTIONS, "think": False, "tools": TOOLS}
    req = urllib.request.Request(API + "/api/chat", json.dumps(body).encode(),
                                 {"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=600).read())


def run_turn(history, user_text, sq):
    """问一句，返回 (这一轮新增的消息, 生成的 token 数)。

    消息顺序：用户提问 → 工具往返 → 最终回答。
    """
    msgs = list(history) + [{"role": "user", "content": user_text}]
    start = len(history)
    out_tokens = 0
    for _ in range(MAX_TOOL_ROUNDS):
        r = chat(msgs)
        out_tokens += r.get("eval_count", 0)
        m = r.get("message", {})
        calls = m.get("tool_calls") or []
        amsg = {"role": "assistant", "content": m.get("content", "")}
        if calls:
            amsg["tool_calls"] = calls
        msgs.append(amsg)
        if not calls:
            return msgs[start:], out_tokens
        for tc in calls:
            fn = tc.get("function") or {}
            name = fn.get("name", "")
            args = fn.get("arguments", {})
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except ValueError:
                    args = {}
            print("  [工具] %s(%s)" % (name, json.dumps(args, ensure_ascii=False)), flush=True)
            if name != "query_score_line":
                result = "未知工具: " + name
            else:
                try:
                    result = sq.query_score_line(str(args.get("school", "")),
                                                 int(args.get("year", 2026)),
                                                 str(args.get("major", "")))
                except Exception as e:            # 工具出错也照样回填，由模型决定怎么跟用户说
                    result = "工具执行错误: %s: %s" % (type(e).__name__, e)
            if SHOW_TOOL:
                for line in result.splitlines():
                    print("    │ " + line)
            msgs.append({"role": "tool", "content": result, "tool_name": name})
    msgs.append({"role": "assistant", "content": "（工具调用超过 %d 轮，已中止）" % MAX_TOOL_ROUNDS})
    return msgs[start:], out_tokens


def ask(sq, turns, text):
    """问一句。成功后才把这一轮并入历史，中途出错不会留下半截工具往返。"""
    history = [m for t in turns for m in t]
    print("（生成中…）", flush=True)
    t0 = time.time()
    new_msgs, out_tokens = run_turn(history, text, sq)
    turns.append(new_msgs)
    while len(turns) > 1 and sum(
            len(m.get("content") or "") + 200 * len(m.get("tool_calls") or [])
            for t in turns for m in t) > HISTORY_CHARS:
        turns.pop(0)                                 # 整轮丢弃，不拆散工具往返
    print(new_msgs[-1]["content"].strip())
    print("（%.1f 秒，生成 %d tokens）" % (time.time() - t0, out_tokens))


def main():
    global SHOW_TOOL, MODEL
    for s in (sys.stdin, sys.stdout, sys.stderr):      # 被重定向到管道/文件时用 UTF-8；交互终端保持默认
        try:
            if s is not None and not s.isatty():
                s.reconfigure(encoding="utf-8")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description="终端聊天 + query_score_line 工具（不经 AstrBot）")
    ap.add_argument("question", nargs="?", help="只问一句就退出；不带则进入交互模式")
    ap.add_argument("--model", default=MODEL, help="Ollama 模型名，默认 daozi14")
    args = ap.parse_args()
    MODEL = args.model
    sq = load_query()
    turns = []                                         # 每个元素是一轮对话的消息列表

    if args.question:
        try:
            ask(sq, turns, args.question)
        except urllib.error.HTTPError as e:
            sys.exit("Ollama 返回错误 %s：%s" % (e.code, e.read().decode("utf-8", "replace")[:300]))
        except (urllib.error.URLError, OSError) as e:
            sys.exit("连不上 Ollama（%s）。先启动它：打开 Ollama 应用，或运行 ollama serve。\n%s" % (API, e))
        return

    print("模型 %s，工具 query_score_line 已接入（manual.db，165 校）。" % MODEL)
    print("命令：/exit 退出   /clear 清空历史   /tool 显示/隐藏工具返回全文")
    while True:
        try:
            text = input("\n你> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not text:
            continue
        low = text.lower()
        if low in ("/exit", "/quit", "/q", "exit", "quit"):
            break
        if low == "/clear":
            turns = []
            print("（历史已清空）")
            continue
        if low == "/tool":
            SHOW_TOOL = not SHOW_TOOL
            print("工具返回全文：%s" % ("显示" if SHOW_TOOL else "隐藏"))
            continue
        try:
            ask(sq, turns, text)
        except KeyboardInterrupt:
            print("\n（已取消这一轮）")
        except urllib.error.HTTPError as e:
            print("Ollama 返回错误 %s：%s" % (e.code, e.read().decode("utf-8", "replace")[:300]))
        except (urllib.error.URLError, OSError) as e:
            print("连不上 Ollama（%s）。先启动它：打开 Ollama 应用，或运行 ollama serve。\n%s" % (API, e))


if __name__ == "__main__":
    main()