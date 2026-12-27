# -*- coding: utf-8 -*-
"""对比测试 · 插件对性能的影响。

同一个 daozi14，经过 AstrBot WebChat，在三种插件配置下各问三道题，每格一次：
  N0  无插件       本会话停用查分插件和网页抓取插件
  N1  我们的插件   只开 astrbot-plugin-score-query
  N2  加网页抓取   查分插件 + 网页抓取插件（默认 astrbot_plugin_webrouter）

插件用会话规则（disabled_plugins）切换，不改全局配置，跑完删除会话和规则。
AstrBot 内置插件是保留插件，停不掉，三种配置里都在，属于基线。
结果逐条追加到 plugin_perf_results.jsonl，plugin_perf.md 的「## 结果」一节由脚本重新生成。

    python report\\toolcall\\run_plugin_perf.py --plan
    python report\\toolcall\\run_plugin_perf.py                 # 全部 9 格，约 5 分钟
    python report\\toolcall\\run_plugin_perf.py --configs N0,N1 --rerun
"""
import argparse
import base64
import hashlib
import hmac
import json
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # harness.py 在 report/ 顶层
from harness import replace_section

HERE = Path(__file__).parent
REPO = next((d for d in HERE.parents          # 仓库根目录
             if (d / "plugins" / "astrbot-plugin-score-query" / "query.py").is_file()), HERE.parent.parent)
ASTRBOT = "http://127.0.0.1:6185"
ASTRBOT_CONFIG = REPO / "astrbot" / "data" / "cmd_config.json"
RAW = HERE / "plugin_perf_results.jsonl"
PROVIDER = "daozi/daozi14:latest"          # 线上配置，超时 120 秒
OUR_PLUGIN = "astrbot-plugin-score-query"
WEBFETCH_PLUGIN = "astrbot_plugin_webrouter"   # 市场里搜「WebRouter 联网搜索」；换插件时改这里
WEBFETCH_TOOLS = ("webrouter_extract", "webrouter_search")
WEBFETCH_PERSONA = "daozi-web"             # N2 的会话人格：复制 daozi，工具里再加网页抓取的两个。
                                            # daozi 人格的工具白名单只有 query_score_line，不切人格 N2 看不到联网工具
BUILTIN_TOOLS = {"send_message_to_user"}    # AstrBot 内置工具，不算插件调用，表里单独标注
WEB_PAGE_URL = "https://yz.chsi.com.cn/kyzx/"   # P3 让模型打开的网页，可以换成更稳定的页面
REQUEST_TIMEOUT = 900
RESULT_MARK = "## 结果"

CONFIGS = {  # 编号 → 本会话停用的插件
    "N0": {"title": "无插件", "disabled": [OUR_PLUGIN, WEBFETCH_PLUGIN]},
    "N1": {"title": "我们的插件", "disabled": [WEBFETCH_PLUGIN]},
    "N2": {"title": "加网页抓取", "disabled": [], "persona": WEBFETCH_PERSONA},
}
ORDER = ["N0", "N1", "N2"]

# (编号, 问题, 应有的工具调用情况, 测什么)
QUESTIONS = [
    ("P1", "我是双非计算机大三，专业排名前15%，六级480，想保研中九的计算机，有戏吗？",
     "三种配置都 0 次", "工具定义进提示词的纯开销"),
    ("P2", "复旦金融2026年考研复试线是多少？",
     "N0 0 次，应说查不了；N1、N2 各 1 次查分", "多一轮工具往返的代价"),
    ("P3", f"打开 {WEB_PAGE_URL} 看看研招网最近有没有关于2027年考研初试时间安排的公告",
     "N0、N1 0 次，应说自己看不了网页；N2 1 次网页读取", "网络抓取加长上下文的代价"),
]

_token = {}


def headers():
    if "h" not in _token:
        cfg = json.loads(ASTRBOT_CONFIG.read_text(encoding="utf-8-sig"))
        b64u = lambda b: base64.urlsafe_b64encode(b).rstrip(b"=").decode()
        head = b64u(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
        body = b64u(json.dumps({"username": cfg["dashboard"]["username"], "exp": int(time.time()) + 7 * 86400}).encode())
        sig = b64u(hmac.new(cfg["dashboard"]["jwt_secret"].encode(), f"{head}.{body}".encode(), hashlib.sha256).digest())
        _token["h"] = {"Authorization": f"Bearer {head}.{body}.{sig}"}
        _token["username"] = cfg["dashboard"]["username"]
    return _token["h"]


def http_json(url, body=None, method=None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data, {"Content-Type": "application/json", **headers()}, method=method)
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read().decode("utf-8"))


def preflight(configs):
    """看看两个插件装了没有、工具注册上没有、N2 要用的人格在不在。只提醒，不阻止运行。"""
    notes = []
    if "N2" in configs:
        try:
            data = http_json(ASTRBOT + "/api/v1/personas").get("data") or []   # 4.30 的路径；旧版是 /api/v1/persona/list
            ids = {p.get("persona_id") for p in data} if isinstance(data, list) else set()
            if WEBFETCH_PERSONA not in ids:
                notes.append(f"没有 {WEBFETCH_PERSONA} 人格，N2 会退回默认人格、看不到联网工具。"
                             f"先在 WebUI 复制 daozi 为 {WEBFETCH_PERSONA}，工具里加上 {'、'.join(WEBFETCH_TOOLS)}。")
        except Exception as e:
            notes.append(f"读取人格列表失败（{type(e).__name__}: {e}），跳过 {WEBFETCH_PERSONA} 检查。")
    try:
        tools = http_json(ASTRBOT + "/api/v1/tools").get("data") or []
        names = {t.get("name") for t in tools} if isinstance(tools, list) else {t.get("name") for t in tools.get("tools", [])}
        if OUR_PLUGIN and "query_score_line" not in names:
            notes.append("工具列表里没有 query_score_line，N1 和 N2 会退化成无插件。")
        missing = [t for t in WEBFETCH_TOOLS if t not in names]
        if missing:
            notes.append(f"工具列表里没有网页抓取工具 {missing}，N2 会和 N1 一样。先从插件市场安装 {WEBFETCH_PLUGIN}，"
                         f"或者改脚本开头的 WEBFETCH_PLUGIN / WEBFETCH_TOOLS。")
        notes.append("已注册的 LLM 工具：" + "、".join(sorted(n for n in names if n)))
    except Exception as e:
        notes.append(f"读取工具列表失败（{type(e).__name__}: {e}），跳过检查。")
    return notes


def ask(question, disabled, persona=None):
    """新建会话，按需停用插件、切换会话人格，发一句，读完数据流，删会话和规则。"""
    H = headers()
    sid = http_json(ASTRBOT + "/api/v1/chat/sessions/new")["data"]["session_id"]
    umo = f"webchat:FriendMessage:webchat!{_token['username']}!{sid}"
    overrides = {}                          # 会话覆盖：和 politics probe 用的是同一个接口、同一个 key
    if disabled:
        overrides["disabled_plugins"] = disabled
    if persona:
        overrides["agent.config.persona.persona_id"] = persona
    rec = {"reply": "", "seconds": 0.0, "ttft": None, "output_tokens": None, "prompt_tokens": None,
           "context_tokens": None, "tool_calls": [], "error": ""}
    try:
        if overrides:
            http_json(ASTRBOT + "/api/v1/sessions/rules",
                      {"umo": umo, "rule_key": "config_overrides", "rule_value": overrides})
        req = urllib.request.Request(ASTRBOT + "/api/chat/send",
                                     json.dumps({"message": question, "session_id": sid, "selected_provider": PROVIDER}).encode(),
                                     {"Content-Type": "application/json", **H})
        t0 = time.time()
        pending, results = {}, {}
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
                if rec["ttft"] is None and typ in ("plain", "complete", "tool_call"):
                    rec["ttft"] = round(time.time() - t0, 1)
                if typ == "plain" and chain == "tool_call":
                    try:
                        d = json.loads(data) if isinstance(data, str) else data
                    except ValueError:
                        d = {}
                    pending[d.get("id") or len(pending)] = d
                elif typ == "plain" and chain == "tool_call_result":
                    try:
                        d = json.loads(data) if isinstance(data, str) else data
                    except ValueError:
                        d = {}
                    results[d.get("id")] = d
                elif typ == "complete" and isinstance(data, str):
                    rec["reply"] = data.strip()
                elif typ == "agent_stats":
                    tu = (data or {}).get("token_usage") or {}
                    rec["output_tokens"] = tu.get("output")
                    rec["prompt_tokens"] = (tu.get("input_other") or 0) + (tu.get("input_cached") or 0) or None
                    rec["context_tokens"] = (data or {}).get("current_context_tokens")
                elif typ == "error":
                    rec["error"] = json.dumps(data, ensure_ascii=False)[:800]
                elif typ == "end":
                    break
        rec["seconds"] = round(time.time() - t0, 1)
        for key, d in pending.items():      # 工具耗时：调用帧到结果帧
            res = results.get(key, {})
            secs = round(res.get("ts", 0) - d.get("ts", 0), 1) if res.get("ts") and d.get("ts") else None
            rec["tool_calls"].append({"name": d.get("name"), "args": d.get("args"), "seconds": secs,
                                      "result_chars": len(json.dumps(res.get("result", ""), ensure_ascii=False))})
    finally:
        if overrides:
            try:
                http_json(ASTRBOT + "/api/v1/sessions/rules/delete", {"umo": umo, "rule_key": "config_overrides"})
            except Exception:
                pass
        try:
            urllib.request.urlopen(urllib.request.Request(ASTRBOT + f"/api/v1/chat/sessions/{sid}", method="DELETE", headers=H), timeout=30).read()
        except Exception:
            pass
    return rec


def load_done():
    """{(配置, 题号): 记录}；同一格有多条时取最新一条，出错的记录不算。"""
    done = {}
    if RAW.exists():
        for line in RAW.read_text(encoding="utf-8").splitlines():
            if line.strip():
                r = json.loads(line)
                if not r.get("error"):
                    done[(r["config"], r["question"])] = r
    return done


def render(recs):
    lines = [RESULT_MARK, "", "- 每格一次；耗时和 token 的口径见「指标」。",
             "- 耗时 = 发出到结束；首 token = 发出到第一帧；工具耗时从帧的时间戳算；折算速度 = 输出 token ÷（耗时 − 工具耗时）。", "",
             "| 配置 | 问题 | 工具调用 | 工具耗时 | 首 token | 耗时 | 提示词 token | 输出 token | 折算速度 |", "|---|---|---|---|---|---|---|---|---|"]
    for c in ORDER:
        for (qid, _q, _exp, _m) in QUESTIONS:
            r = recs.get((c, qid))
            if not r:
                lines.append(f"| {c} {CONFIGS[c]['title']} | {qid} | | | | | | | 未测 |")
                continue
            tool_s = sum(t["seconds"] or 0 for t in r["tool_calls"])
            gen = (r["seconds"] or 0) - tool_s
            speed = f"{(r['output_tokens'] or 0) / gen:.1f} token/s" if r.get("output_tokens") and gen > 0 else "-"
            plugin_calls = [t["name"] for t in r["tool_calls"] if t["name"] not in BUILTIN_TOOLS]
            n_builtin = sum(t["name"] in BUILTIN_TOOLS for t in r["tool_calls"])
            calls = "、".join(plugin_calls) or "无"
            if n_builtin:
                calls += f"（另有内置 send_message_to_user {n_builtin} 次，模型用它回复，不是插件）"
            lines.append(f"| {c} {CONFIGS[c]['title']} | {qid} | {calls} | {tool_s or '-'} 秒 | {r.get('ttft', '-')} 秒 | "
                         f"{r['seconds']} 秒 | {r.get('prompt_tokens') or '-'} | {r.get('output_tokens') or '-'} | {speed} |")
    lines += ["", "---", ""]
    for (qid, q, exp, m) in QUESTIONS:
        lines += [f"### {qid}", "", f"**提问**：{q}", "", f"应有的工具调用：{exp}。测的是：{m}。", ""]
        for c in ORDER:
            r = recs.get((c, qid))
            if not r:
                continue
            lines += [f"**{c} {CONFIGS[c]['title']}**", ""]
            for t in r["tool_calls"]:
                kind = "内置调用（不是插件）" if t["name"] in BUILTIN_TOOLS else "工具调用"
                lines += [f"{kind}：`{t['name']}({json.dumps(t.get('args'), ensure_ascii=False)})`，耗时 {t['seconds']} 秒，返回约 {t['result_chars']} 字符", ""]
            lines += ["```text", r["reply"].strip(), "```", ""]
    return "\n".join(lines) + "\n"


def write_results(recs):
    """只重写「## 结果」这一节，到下一个二级标题为止；后面的「## 复现」等章节原样保留。"""
    md = HERE / "plugin_perf.md"
    md.write_text(replace_section(md.read_text(encoding="utf-8"), RESULT_MARK, render(recs)),
                  encoding="utf-8", newline="\n")


def main():
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description="对比测试：插件对性能的影响，daozi14，每格一次")
    ap.add_argument("--configs", default=",".join(ORDER), help="只跑指定配置，逗号分隔，如 N0,N1")
    ap.add_argument("--only", default="", help="只跑指定题号，逗号分隔，如 P2,P3")
    ap.add_argument("--rerun", action="store_true", help="不跳过已有记录")
    ap.add_argument("--plan", action="store_true", help="只列出待跑的格子")
    ap.add_argument("--render-only", action="store_true", help="不调用模型，只用已有记录重新生成 md 的结果一节")
    args = ap.parse_args()
    bad = [c for c in args.configs.split(",") if c not in CONFIGS]
    if bad:
        sys.exit("未知配置: " + ",".join(bad))
    want = {x.strip() for x in args.only.split(",") if x.strip()}
    done = {} if args.rerun else load_done()
    todo = [(c, q) for c in ORDER if c in args.configs.split(",") for q in QUESTIONS
            if (c, q[0]) not in done and (not want or q[0] in want)]
    print(f"插件性能对比：待跑 {len(todo)} 格（已有记录 {len(done)} 格）", flush=True)
    for n in preflight(args.configs.split(",")):
        print("  " + n, flush=True)
    if args.plan:
        for c, q in todo:
            print(f"  {c} {CONFIGS[c]['title']}  {q[0]}  {q[1]}")
        return
    if args.render_only:
        write_results(done)
        print(f"[done] {RAW.name} 共 {len(done)} 格，plugin_perf.md 的「结果」一节已重新生成", flush=True)
        return
    print("热身：发一句「你好」，不计入结果 ...", flush=True)
    ask("你好", [])
    for i, (c, (qid, q, _exp, _m)) in enumerate(todo, 1):
        print(f"[{i}/{len(todo)}] {c} {CONFIGS[c]['title']} {qid} ...", flush=True)
        rec = None
        for attempt in range(3):
            rec = ask(q, CONFIGS[c]["disabled"], CONFIGS[c].get("persona"))
            if not rec["error"] and rec["reply"]:
                break
            if attempt == 2:
                print("  ERROR", rec["error"] or "空回答", flush=True)
            else:
                print(f"  失败，{10 * (attempt + 1)} 秒后重试：{(rec['error'] or '空回答')[:100]}", flush=True)
                time.sleep(10 * (attempt + 1))
        if rec["error"] or not rec["reply"]:
            continue
        rec.update({"config": c, "question": qid, "text": q, "ts": datetime.now().isoformat(timespec="seconds")})
        with RAW.open("a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        done[(c, qid)] = rec
        print(f"  耗时 {rec['seconds']} 秒，首 token {rec['ttft']} 秒，工具 {len(rec['tool_calls'])} 次，"
              f"输出 {rec['output_tokens']} token，提示词 {rec['prompt_tokens']} token", flush=True)
        print("  " + rec["reply"].replace("\n", "\n  ")[:300], flush=True)
    write_results(done)
    print(f"[done] 结果写入 {RAW.name}，plugin_perf.md 的「结果」一节已更新", flush=True)


if __name__ == "__main__":
    main()