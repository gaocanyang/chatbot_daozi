# -*- coding: utf-8 -*-
"""四份验收试卷共用的调用与记录逻辑。本文件放在 report/ 顶层，各试卷目录下的 run_*.py
把上一级加进 sys.path 后 import；试卷和结果写在 run_*.py 所在的目录，由 folder 参数传入。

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

结果分组：带 --tag 时，记录写进 <试卷名>_results.<tag>.jsonl，md 里单独一节「## 结果 · <tag>」，
各组互不覆盖，微调前后用不同的 tag 各跑一遍（compare_runs.py 把两组并排）；不带 --tag 沿用
<试卷名>_results.jsonl 和「## 结果」一节。--render-only 不调用模型，只用已有记录重新生成那一节。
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

# 工具定义、参数处理和本地工具循环都来自插件的 tool.py，这里不再手写一份
_PLUGIN = REPO / "plugins" / "astrbot-plugin-score-query"
if str(_PLUGIN) not in sys.path:
    sys.path.insert(0, str(_PLUGIN))          # tool.py 以脚本方式加载时，要按同目录找 query.py
_tspec = importlib.util.spec_from_file_location("score_query_tool", _PLUGIN / "tool.py")
score_tool = importlib.util.module_from_spec(_tspec)
_tspec.loader.exec_module(score_tool)


def http_json(url, body=None, headers=None, method=None, timeout=REQUEST_TIMEOUT):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data, {"Content-Type": "application/json", **(headers or {})}, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


# ---------- 本地直连 ----------
def run_ollama_turn(model, history, text):
    """本地直连的一轮。工具循环在 score_tool.run_turn 里，这里只负责发请求和补全错误信息。"""
    def chat(messages):
        body = {"model": model, "messages": messages, "stream": False, "options": OPTIONS,
                "think": False, "tools": score_tool.tools()}
        return http_json(OLLAMA + "/api/chat", body)

    msgs, st = score_tool.run_turn(chat, history, text)
    if isinstance(st["exception"], urllib.error.HTTPError):
        st["error"] += "：" + st["exception"].read().decode("utf-8", "replace")[:300]
    return msgs, st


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


BUILTIN_TOOLS = {"send_message_to_user"}   # AstrBot 内置的回复工具：模型有时用它来回答，不算工具调用


def all_calls(rec):
    """插件工具调用。内置工具保留在原始记录里，但计数和参数检查都不看它。"""
    return [tc for t in rec["turns"] for tc in t.get("tool_calls", []) if tc.get("name") not in BUILTIN_TOOLS]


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


def render_results(paper, questions, recs, tag=""):
    models = "、".join(sorted({str(r.get("model")) for r in recs.values()}))
    lines = [section_mark(tag), "", f"- 模型：{models or '-'}；"
             f"记录时间：{max((r['ts'] for r in recs.values()), default='')}；"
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


def results_path(folder, paper, tag):
    """记录文件：带 tag 时每组一份，如 domain_results.sft.jsonl；不带时沿用 domain_results.jsonl。"""
    return folder / f"{paper}_results{f'.{tag}' if tag else ''}.jsonl"


def section_mark(tag):
    return f"{RESULT_MARK} · {tag}" if tag else RESULT_MARK


def _fence(line):
    return line.lstrip().startswith("```")


def replace_section(text, mark, body):
    """把 mark 这一节换成 body：从 mark 这一整行起，到下一个二级标题之前；没有这一节就追加到末尾。
    整行精确匹配，所以「## 结果」不会碰到「## 结果 · sft」；代码块里的行不算标题，回答原文里
    带markdown标题也不会把节切断。"""
    lines = text.split("\n")
    fenced = False
    for i, line in enumerate(lines):
        if _fence(line):
            fenced = not fenced
            continue
        if fenced:
            continue
        if line.rstrip() == mark:
            j, fenced = i + 1, False
            while j < len(lines):
                if _fence(lines[j]):
                    fenced = not fenced
                elif not fenced and lines[j].startswith("## "):
                    break
                j += 1
            head = "\n".join(lines[:i])
            tail = "\n".join(lines[j:]).strip("\n")
            out = (head + "\n" if head else "") + body.rstrip("\n") + "\n"
            return out + ("\n" + tail + "\n" if tail else "")
    return text.rstrip("\n") + "\n\n" + body


def write_results(paper, questions, recs, folder, tag=""):
    md = folder / f"{paper}.md"
    md.write_text(replace_section(md.read_text(encoding="utf-8"), section_mark(tag), render_results(paper, questions, recs, tag)),
                  encoding="utf-8", newline="\n")


def main(paper, questions, doc, folder, write_md=True):
    """doc 是脚本的说明文字，显示在 --help 里；folder 是试卷所在目录，结果和试卷都写在那里。
    write_md=False 时只写 jsonl、不往 md 写结果节，给把回答原文嵌在别处（如试卷一的「评分」节）的试卷用。"""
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
    ap.add_argument("--tag", default="", help="结果分组标签，如 origin / sft：记录写进 <试卷>_results.<tag>.jsonl，"
                                             "md 里单独一节「## 结果 · <tag>」，各组互不覆盖")
    ap.add_argument("--render-only", action="store_true", help="不调用模型，只用已有记录重新生成 md 的结果一节")
    args = ap.parse_args()
    if args.tag and not re.fullmatch(r"[A-Za-z0-9_-]+", args.tag):
        sys.exit("tag 只能由字母、数字、- 和 _ 组成")
    raw = results_path(folder, paper, args.tag)
    mark = section_mark(args.tag)
    done = {} if args.rerun and not args.render_only else load_records(raw)
    if args.render_only:
        if not write_md:
            print(f"[done] {raw.name} 共 {len(done)} 条记录；这张试卷不往 md 写结果节", flush=True)
            return
        write_results(paper, questions, done, folder, args.tag)
        print(f"[done] {raw.name} 共 {len(done)} 条记录，{paper}.md 的「{mark}」一节已重新生成", flush=True)
        return
    want = {x.strip() for x in args.only.split(",") if x.strip()}
    bad = want - {q[0] for q in questions}
    if bad:
        sys.exit("未知题号: " + ",".join(sorted(bad)))
    todo = [q for q in questions if q[0] not in done and (not want or q[0] in want)]
    print(f"{paper}{' · ' + args.tag if args.tag else ''}：待跑 {len(todo)} 题（已有记录 {len(done)} 题）", flush=True)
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
    if write_md:
        write_results(paper, questions, done, folder, args.tag)
        print(f"[done] 结果写入 {raw.name}，{paper}.md 的「{mark}」一节已更新", flush=True)
    else:
        print(f"[done] 结果写入 {raw.name}；这张试卷不往 md 写结果节", flush=True)