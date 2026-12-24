# -*- coding: utf-8 -*-
"""在终端里直接和 daozi14 聊天，工具调用走本插件的 tool.py 和 query.py（不经过 AstrBot）。

ollama run 做不到这件事：它只把模型的话打印出来，不会执行工具。
本脚本只负责终端交互和 HTTP 请求；工具定义、参数处理、工具循环都在 tool.py。

用法:
    python cli.py                        交互模式，多轮对话，保留上下文
    python cli.py 复旦金融2026年复试线      只问一句就退出
    python cli.py --model 模型名 ...       指定别的模型（默认 daozi14）

交互命令:
    /exit   退出      /clear   清空对话历史      /tool   显示/隐藏工具返回的全文
"""
import argparse
import json
import sys
import time
import urllib.error
import urllib.request

import tool

API = "http://127.0.0.1:11434"
MODEL = "daozi14"
OPTIONS = {"num_predict": 1500, "num_ctx": 16384, "temperature": 0.8}
HISTORY_CHARS = 12000    # 历史超过这个字符数就丢最早的对话；上下文 16K，系统提示词已占约 5K tokens
SHOW_TOOL = True         # 是否打印工具返回的全文


def chat(messages):
    body = {"model": MODEL, "messages": messages, "stream": False,
            "options": OPTIONS, "think": False, "tools": tool.tools()}
    req = urllib.request.Request(API + "/api/chat", json.dumps(body).encode(),
                                 {"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=600).read())


def show(kind, payload):
    if kind == "tool":
        name, args = payload
        print("  [工具] %s(%s)" % (name, json.dumps(args, ensure_ascii=False)), flush=True)
    elif SHOW_TOOL:
        for line in payload.splitlines():
            print("    │ " + line)


def ask(turns, text):
    """问一句。成功后才把这一轮并入历史，中途出错不会留下半截工具往返。"""
    history = [m for t in turns for m in t]
    print("（生成中…）", flush=True)
    t0 = time.time()
    new_msgs, st = tool.run_turn(chat, history, text, on_event=show)
    if st["exception"] is not None:
        raise st["exception"]
    turns.append(new_msgs)
    while len(turns) > 1 and sum(
            len(m.get("content") or "") + 200 * len(m.get("tool_calls") or [])
            for t in turns for m in t) > HISTORY_CHARS:
        turns.pop(0)                                 # 整轮丢弃，不拆散工具往返
    print(st["reply"])
    print("（%.1f 秒，生成 %d tokens）" % (time.time() - t0, st["output_tokens"]))


def main():
    global SHOW_TOOL, MODEL
    for s in (sys.stdin, sys.stdout, sys.stderr):      # 被重定向到管道/文件时用 UTF-8；交互终端保持默认
        try:
            if s is not None and not s.isatty():
                s.reconfigure(encoding="utf-8")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description="终端聊天 + %s 工具（不经 AstrBot）" % tool.NAME)
    ap.add_argument("question", nargs="?", help="只问一句就退出；不带则进入交互模式")
    ap.add_argument("--model", default=MODEL, help="Ollama 模型名，默认 daozi14")
    args = ap.parse_args()
    MODEL = args.model
    turns = []                                         # 每个元素是一轮对话的消息列表

    if args.question:
        try:
            ask(turns, args.question)
        except urllib.error.HTTPError as e:
            sys.exit("Ollama 返回错误 %s：%s" % (e.code, e.read().decode("utf-8", "replace")[:300]))
        except (urllib.error.URLError, OSError) as e:
            sys.exit("连不上 Ollama（%s）。先启动它：打开 Ollama 应用，或运行 ollama serve。\n%s" % (API, e))
        return

    print("模型 %s，工具 %s 已接入（%s）。" % (MODEL, tool.NAME, tool.description()))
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
            ask(turns, text)
        except KeyboardInterrupt:
            print("\n（已取消这一轮）")
        except urllib.error.HTTPError as e:
            print("Ollama 返回错误 %s：%s" % (e.code, e.read().decode("utf-8", "replace")[:300]))
        except (urllib.error.URLError, OSError) as e:
            print("连不上 Ollama（%s）。先启动它：打开 Ollama 应用，或运行 ollama serve。\n%s" % (API, e))


if __name__ == "__main__":
    main()
