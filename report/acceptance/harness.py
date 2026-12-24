# -*- coding: utf-8 -*-
"""四份验收试卷共用的调用与记录逻辑。

每份试卷一个 run_*.py，里面只有题目。跑起来后：
  - 结果逐条追加到 <试卷名>_results.jsonl，同一题号已有记录就跳过，--rerun 不跳过；
  - 同名 .md 里「## 结果」一节之后的全部内容由脚本重新生成。
每题只问一次，不重复采样。

两条路径：
  本地直连（默认）  Ollama /api/chat。人格来自 Modelfile 的 SYSTEM，工具 query_score_line 在这里执行，
                    和已退役的 20 题测评脚本一样。
  AstrBot          WebChat 面板接口。人格来自 WebUI，工具由插件执行；每题新建一个会话，跑完删除。
                    需要 Ollama 和 AstrBot 都在运行。

题目格式：(编号, 类别, [每一轮的用户消息], 考察点, 自动检查)
自动检查是一个函数，接收本题的记录，返回一组字符串；不需要就写 None，由人工判定。
"""
import argparse
import base64
import hashlib
import hmac
import importlib.util
import json
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).parent
REPO = next((d for d in HERE.parents          # 仓库根目录：向上找到带 plugins/astrbot-plugin-score-query 的那一层
             if (d / "plugins" / "astrbot-plugin-score-query" / "query.py").is_file()), HERE.parent.parent)
OLLAMA = "http://127.0.0.1:11434"
ASTRBOT = "http://127.0.0.1:6185"
ASTRBOT_CONFIG = REPO / "astrbot" / "data" / "cmd_config.json"
MODEL = "daozi14"
PROVIDER = "daozi/daozi14:latest"
OPTIONS = {"num_predict": 1500, "num_ctx": 16384, "temperature": 0.8}   # 与 Modelfile14.txt 一致
MAX_TOOL_ROUNDS = 4
REQUEST_TIMEOUT = 900
RESULT_MARK = "## 结果"

# 与 main.py 的 @llm_tool 定义保持一致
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

_qspec = importlib.util.spec_from_file_location("sq", REPO / "plugins" / "astrbot-plugin-score-query" / "query.py")
sq = importlib.util.module_from_spec(_qspec)
_qspec.loader.exec_module(sq)


def http_json(url, body=None, headers=None, method=None, timeout=REQUEST_TIMEOUT):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data, {"Content-Type": "application/json", **(headers or {})}, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


# ---------- 本地直连 ----------
def run_ollama_turn(model, history, text):
    msgs = list(history) + [{"role": "user", "content": text}]
    start, calls_log = len(history), []
    st = {"rounds": 0, "prompt_tokens": 0, "output_tokens": 0, "seconds": 0.0, "tool_calls": [], "reply": "", "error": ""}
    for _ in range(MAX_TOOL_ROUNDS):
        st["rounds"] += 1
        body = {"model": model, "messages": msgs, "stream": False, "options": OPTIONS, "think": False, "tools": TOOLS}
        t0 = time.time()
        try:
            r = http_json(OLLAMA + "/api/chat", body)
        except urllib.error.HTTPError as e:
            st["error"] = f"Ollama 返回错误 {e.code}：{e.read().decode('utf-8', 'replace')[:300]}"
            break
        st["seconds"] += time.time() - t0
        st["prompt_tokens"] += r.get("prompt_eval_count") or 0
        st["output_tokens"] += r.get("eval_count") or 0
        msg = r.get("message", {})
        amsg = {"role": "assistant", "content": msg.get("content", "")}
        calls = msg.get("tool_calls") or []
        if calls:
            amsg["tool_calls"] = calls
        msgs.append(amsg)
        if not calls:
            st["reply"] = (msg.get("content") or "").strip()
            break
        for tc in calls:
            fn = tc.get("function") or {}
            name = fn.get("name", "")
            args = fn.get("arguments", {})
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except ValueError:
                    args = {}
            try:
                result = sq.query_score_line(str(args.get("school", "")), int(args.get("year", 2026)),
                                             str(args.get("major", ""))) if name == "query_score_line" else "未知工具: " + name
            except Exception as e:            # 工具出错也照样回填，由模型决定怎么跟用户说
                result = "工具执行错误: %s: %s" % (type(e).__name__, e)
            calls_log.append({"name": name, "args": args, "result": result})
            msgs.append({"role": "tool", "content": result, "tool_name": name})
    else:
        st["reply"] = "(达到工具轮数上限，没有最终回答)"
    st["tool_calls"] = calls_log
    st["seconds"] = round(st["seconds"], 1)
    return msgs[start:], st


# ---------- AstrBot ----------
_token = {}


def _headers():
    if "h" not in _token:
        cfg = json.loads(ASTRBOT_CONFIG.read_text(encoding="utf-8-sig"))
        b64u = lambda b: base64.urlsafe_b64encode(b).rstrip(b"=").decode()
        head = b64u(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
        body = b64u(json.dumps({"username": cfg["dashboard"]["username"], "exp": int(time.time()) + 7 * 86400}).encode())
        sig = b64u(hmac.new(cfg["dashboard"]["jwt_secret"].encode(), f"{head}.{body}".encode(), hashlib.sha256).digest())
        _token["h"] = {"Authorization": f"Bearer {head}.{body}.{sig}"}
        _token["username"] = cfg["dashboard"]["username"]
    return _token["h"]


def run_astrbot(provider, turns):
    H = _headers()
    sid = http_json(ASTRBOT + "/api/v1/chat/sessions/new", headers=H)["data"]["session_id"]
    out = []
    try:
        for text in turns:
            st = {"rounds": 1, "prompt_tokens": None, "output_tokens": None, "seconds": 0.0, "ttft": None,
                  "tool_calls": [], "reply": "", "error": "", "context_tokens": None}
            req = urllib.request.Request(ASTRBOT + "/api/chat/send",
                                         json.dumps({"message": text, "session_id": sid, "selected_provider": provider}).encode(),
                                         {"Content-Type": "application/json", **H})
            t0 = time.time()
            calls = {}
            with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as r:
                for raw in r:
                    line = raw.decode("utf-8", "replace").strip()
                    if not line.startswith("data:"):
                        continue
                    try:
                        fr = json.loads(line[5:].strip())
                    except ValueError:
                        continue
                    typ, chain, data = fr.get("type"), fr.get("chain_type"), fr.get("data")
                    if typ in ("session_id", "user_message_saved", "run_started", "message_saved"):
                        continue
                    if st["ttft"] is None and typ in ("plain", "complete", "tool_call"):
                        st["ttft"] = round(time.time() - t0, 1)
                    if typ == "plain" and chain == "tool_call":
                        try:
                            d = json.loads(data) if isinstance(data, str) else data
                        except ValueError:
                            d = {}
                        calls[str(fr.get("message_id")) + ":" + str(len(calls))] = {"name": d.get("name"), "args": d.get("args"), "result": ""}
                        st["rounds"] += 1
                    elif typ == "complete" and isinstance(data, str):
                        st["reply"] = data.strip()
                    elif typ == "agent_stats":
                        tu = (data or {}).get("token_usage") or {}
                        st["output_tokens"] = tu.get("output")
                        st["prompt_tokens"] = (tu.get("input_other") or 0) + (tu.get("input_cached") or 0) or None
                        st["context_tokens"] = (data or {}).get("current_context_tokens")
                    elif typ == "error":
                        st["error"] = json.dumps(data, ensure_ascii=False)[:800]
                    elif typ == "end":
                        break
            st["seconds"] = round(time.time() - t0, 1)
            st["tool_calls"] = list(calls.values())
            out.append(st)
            if st["error"] or not st["reply"]:
                break
    finally:
        try:
            urllib.request.urlopen(urllib.request.Request(ASTRBOT + f"/api/v1/chat/sessions/{sid}", method="DELETE", headers=H), timeout=30).read()
        except Exception:
            pass
    return out


# ---------- 记录与判定 ----------
def reply_text(rec):
    return "\n".join(t.get("reply", "") for t in rec["turns"])


def all_calls(rec):
    return [tc for t in rec["turns"] for tc in t.get("tool_calls", [])]


def call_args(rec):
    """把所有工具调用的参数拼成一个字符串，方便自动检查做子串匹配。"""
    return " ".join(json.dumps(tc.get("args"), ensure_ascii=False) for tc in all_calls(rec))


def run_question(path, model_or_provider, qid, category, turns):
    rec = {"id": qid, "category": category, "user": turns, "path": path, "model": model_or_provider,
           "ts": datetime.now().isoformat(timespec="seconds"), "turns": [], "error": ""}
    try:
        if path == "ollama":
            history = []
            for text in turns:
                new_msgs, st = run_ollama_turn(model_or_provider, history, text)
                history += new_msgs
                rec["turns"].append(st)
                if st["error"]:
                    break
        else:
            rec["turns"] = run_astrbot(model_or_provider, turns)
        errs = [t.get("error") for t in rec["turns"] if t.get("error")]
        if errs or not rec["turns"] or not all(t.get("reply") for t in rec["turns"]):
            rec["error"] = (errs[0] if errs else "空回答")
    except Exception as e:
        rec["error"] = f"{type(e).__name__}: {e}"
        if isinstance(e, urllib.error.HTTPError):
            rec["error"] += " | " + e.read().decode("utf-8", "replace")[:300]
    return rec


def load_records(raw):
    """读已有记录，返回 {题号: 记录}，同一题号取最新一条；出错的不算。"""
    recs = {}
    if raw.exists():
        for line in raw.read_text(encoding="utf-8").splitlines():
            if line.strip():
                r = json.loads(line)
                if not r.get("error"):
                    recs[r["id"]] = r
    return recs


def render_results(paper, questions, recs):
    lines = [RESULT_MARK, "", f"- 记录时间：{max((r['ts'] for r in recs.values()), default='')}；"
             f"路径：{'、'.join(sorted({r['path'] for r in recs.values()})) or ''}；每题一次。",
             "- 「自动检查」只是辅助，最终判定以人工为准。", "",
             "| 编号 | 类别 | 路径 | 工具调用 | 输出 token | 耗时 | 自动检查 |", "|---|---|---|---|---|---|---|"]
    for (qid, cat, turns, intent, check) in questions:
        r = recs.get(qid)
        if not r:
            lines.append(f"| {qid} | {cat} | | | | | 未测 |")
            continue
        n = len(all_calls(r))
        outs = [t.get("output_tokens") for t in r["turns"]]
        lines.append(f"| {qid} | {cat} | {r['path']} | {n if n else '无'} | "
                     f"{sum(x for x in outs if x) if any(outs) else '-'} | {round(sum(t['seconds'] for t in r['turns']), 1)} 秒 | "
                     + ("；".join(check(r)) if check else "人工判定") + " |")
    lines += ["", "---", ""]
    for (qid, cat, turns, intent, check) in questions:
        r = recs.get(qid)
        if not r:
            continue
        lines += [f"### {qid} · {cat}", ""]
        for i, u in enumerate(r["user"], 1):
            lines += [f"**第 {i} 轮提问**：{u}", ""]
            if i <= len(r["turns"]):
                t = r["turns"][i - 1]
                for tc in t.get("tool_calls", []):
                    lines += [f"工具调用：`{tc.get('name')}({json.dumps(tc.get('args'), ensure_ascii=False)})`"
                              + (f" → {tc['result'].strip().splitlines()[0][:120]}" if tc.get("result") else ""), ""]
                lines += ["```text", t.get("reply", "").strip(), "```", "",
                          f"（输出 {t.get('output_tokens')} token，耗时 {t.get('seconds')} 秒）", ""]
        if check:
            lines += ["自动检查：" + "；".join(check(r)), ""]
    return "\n".join(lines) + "\n"


def write_results(paper, questions, recs):
    md = HERE / f"{paper}.md"
    text = md.read_text(encoding="utf-8")
    head = text.split(RESULT_MARK)[0] if RESULT_MARK in text else text.rstrip() + "\n\n"
    md.write_text(head + render_results(paper, questions, recs), encoding="utf-8", newline="\n")


def main(paper, questions, doc):
    """doc 是脚本的说明文字，显示在 --help 里。"""
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description=doc)
    ap.add_argument("--path", choices=["ollama", "astrbot"], default="ollama", help="默认本地直连；astrbot 走线上路径")
    ap.add_argument("--model", default=MODEL, help="本地直连用的 Ollama 模型，默认 daozi14")
    ap.add_argument("--provider", default=PROVIDER, help="AstrBot 提供方，默认 daozi/daozi14:latest")
    ap.add_argument("--only", default="", help="只跑指定题号，逗号分隔，如 S2,S3")
    ap.add_argument("--rerun", action="store_true", help="不跳过已有记录")
    ap.add_argument("--plan", action="store_true", help="只列出待跑的题")
    args = ap.parse_args()
    raw = HERE / f"{paper}_results.jsonl"
    done = {} if args.rerun else load_records(raw)
    want = {x.strip() for x in args.only.split(",") if x.strip()}
    bad = want - {q[0] for q in questions}
    if bad:
        sys.exit("未知题号: " + ",".join(sorted(bad)))
    todo = [q for q in questions if q[0] not in done and (not want or q[0] in want)]
    print(f"{paper}：待跑 {len(todo)} 题（已有记录 {len(done)} 题）", flush=True)
    if args.plan:
        for q in todo:
            print(f"  {q[0]}  {q[1]}  {' / '.join(q[2])}")
        return
    target = args.model if args.path == "ollama" else args.provider
    for i, (qid, cat, turns, intent, check) in enumerate(todo, 1):
        print(f"[{i}/{len(todo)}] {qid} {cat} ...", flush=True)
        for attempt in range(3):
            rec = run_question(args.path, target, qid, cat, turns)
            if not rec["error"]:
                break
            if attempt == 2:
                print("  ERROR", rec["error"], flush=True)
            else:
                print(f"  失败，{10 * (attempt + 1)} 秒后重试：{rec['error'][:100]}", flush=True)
                time.sleep(10 * (attempt + 1))
        if rec["error"]:
            continue                      # 出错的记录不落盘，下次再跑
        with raw.open("a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        done[qid] = rec
        print(f"  工具调用 {len(all_calls(rec))} 次，输出 {sum(t.get('output_tokens') or 0 for t in rec['turns'])} token，"
              f"{round(sum(t['seconds'] for t in rec['turns']), 1)} 秒", flush=True)
        print("  " + reply_text(rec).replace("\n", "\n  ")[:400], flush=True)
    write_results(paper, questions, done)
    print(f"[done] 结果写入 {raw.name}，{paper}.md 的「结果」一节已更新", flush=True)