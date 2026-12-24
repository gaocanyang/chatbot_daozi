# -*- coding: utf-8 -*-
"""查分工具对外的唯一契约。

main.py（AstrBot 插件）、cli.py（终端）、report/acceptance/harness.py（测评）都从这里取工具定义，
不要再在别处手写一份描述或参数说明。

    NAME、params()         工具名和参数表
    description()          工具描述；学校数、年份从数据库里读，不写死
    tools()                给 Ollama / OpenAI 兼容接口用的 JSON schema
    docstring()            给 AstrBot 的 @llm_tool 解析的 docstring
    defined                装饰器：把 docstring() 写到函数上，配合 @llm_tool 使用
    call(args)             校验参数并执行 query.query_score_line；输入有问题时返回文字，不抛异常。
                          只做同步的磁盘读写，可以在线程里调用（main.py 就是这样做的）
    run_turn(chat, ...)    本地工具循环：发请求 → 执行 tool_calls → 回填 → 直到给出最终回答
"""
import json
import sqlite3
import time
import urllib.error

try:
    from . import query          # 作为 AstrBot 插件包加载
except ImportError:
    import query                 # 作为脚本直接运行


NAME = "query_score_line"
BRIEF = "查询某高校考研复试分数线（总分与各科最低要求）"
MAX_ROUNDS = 4                   # 一句提问里最多来回几轮工具
FALLBACK_YEAR = 2026             # 数据库还没建、读不到年份时的兜底值


class Param:
    def __init__(self, name, type_, description):
        self.name, self.type, self.description = name, type_, description


def _facts():
    """(有数据的学校数, 分数线年份列表)；数据库读不到时返回 None。"""
    try:
        con = sqlite3.connect(query._ro_uri(query._db_path()), uri=True)
    except (sqlite3.Error, OSError, ValueError):
        return None
    try:
        n = con.execute("SELECT COUNT(*) FROM schools WHERE abbr IS NOT NULL").fetchone()[0]
        years = [r[0] for r in con.execute("SELECT DISTINCT year FROM score_lines ORDER BY year")]
        return (n, years) if n and years else None
    except sqlite3.Error:
        return None
    finally:
        con.close()


def description():
    facts = _facts()
    scope = f"{facts[0]} 所高校 {'、'.join(map(str, facts[1]))} 年" if facts else "本库收录的高校"
    return (f"{BRIEF}，覆盖 {scope}；校名、专业名带错别字时会按最接近的写法查询并注明；"
            "境外院校会说明它不参加内地统考。")


def params():
    facts = _facts()
    years = list(map(str, facts[1])) if facts else [str(FALLBACK_YEAR)]
    return (
        Param("school", "string", "学校名，全称或常见简称均可，如 上海交通大学、上交、复旦、深大"),
        Param("year", "number", f"年份，{' 或 '.join(years)}；用户未说明年份时用 {years[-1]}"),
        Param("major", "string", "专业名关键词，如 计算机、金融、电子信息；不确定具体专业时传空字符串，"
                                "返回该校的校级线和概况"),
    )


def schema():
    """OpenAI / Ollama 的 tools 格式。"""
    ps = params()
    return {"type": "function", "function": {
        "name": NAME,
        "description": description(),
        "parameters": {"type": "object",
                       "properties": {p.name: {"type": p.type, "description": p.description} for p in ps},
                       "required": [p.name for p in ps]}}}


def tools():
    return [schema()]


def docstring():
    """AstrBot 只从函数的 __doc__ 里读工具定义：描述一段，加 Args: 每个参数一行。"""
    return description() + "\n\nArgs:\n" + "".join(
        f"    {p.name}({p.type}): {p.description}\n" for p in params())


def defined(func):
    """把 docstring() 写到函数上。写在 @llm_tool 的下一行，AstrBot 读到的就是这一份定义。"""
    func.__doc__ = docstring()
    return func


def call(args):
    """校验参数并执行。参数缺失、类型不对、数据库有问题，都返回一段文字交给模型，不抛异常。"""
    args = args if isinstance(args, dict) else {}
    school, year, major = args.get("school"), args.get("year"), args.get("major")
    school, major = ("" if school is None else str(school)), ("" if major is None else str(major))
    if not school.strip():
        return f"缺少学校名，无法查询。请传入学校名，如 上海交通大学、上交、复旦、深大。"
    if year is None or year == "" or year == 0:
        facts = _facts()
        year = facts[1][-1] if facts else FALLBACK_YEAR
    try:
        return query.query_score_line(school, year, major)
    except Exception as e:             # 数据库缺失、被占用等：交给模型说明，不让调用方崩掉
        return f"工具执行错误: {type(e).__name__}: {e}"


def _run_calls(calls, st, on_event):
    """执行一轮里的全部 tool_calls，返回要回填的 tool 消息。"""
    out = []
    for tc in calls:
        fn = tc.get("function") or {}
        name = fn.get("name", "")
        args = fn.get("arguments", {})
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except ValueError:
                args = {}
        if on_event:
            on_event("tool", (name, args))
        result = call(args) if name == NAME else "未知工具: " + name
        st["tool_calls"].append({"name": name, "args": args, "result": result})
        if on_event:
            on_event("result", result)
        out.append({"role": "tool", "content": result, "tool_name": name})
    return out


def run_turn(chat, history, text, on_event=None, max_rounds=MAX_ROUNDS):
    """本地工具循环。问一句，返回 (这一轮新增的消息, 统计)。

    chat(messages) 发一次请求，返回 Ollama /api/chat 的响应（dict）。
    统计里有什么：rounds、prompt_tokens、output_tokens、seconds、tool_calls（每次调用的名字、参数、结果）、
    reply（最终回答）、error（请求出错时的说明）、exception（出错时的异常对象）。
    on_event(kind, payload) 用来打印进度：kind 为 "tool"（即将执行的调用）或 "result"（工具返回的文本）。
    消息顺序：用户提问 → 工具往返 → 最终回答。请求出错时循环停止，异常对象留在统计里由调用方处理。
    """
    msgs = list(history) + [{"role": "user", "content": text}]
    start = len(history)
    st = {"rounds": 0, "prompt_tokens": 0, "output_tokens": 0, "seconds": 0.0,
          "tool_calls": [], "reply": "", "error": "", "exception": None}
    for _ in range(max_rounds):
        st["rounds"] += 1
        t0 = time.time()
        try:
            r = chat(msgs)
        except urllib.error.HTTPError as e:
            st["error"], st["exception"] = f"请求返回错误 {e.code}", e
            break
        except (urllib.error.URLError, OSError) as e:
            st["error"], st["exception"] = f"请求失败: {e}", e
            break
        st["seconds"] += time.time() - t0
        st["prompt_tokens"] += r.get("prompt_eval_count") or 0
        st["output_tokens"] += r.get("eval_count") or 0
        m = r.get("message") or {}
        calls = m.get("tool_calls") or []
        amsg = {"role": "assistant", "content": m.get("content", "")}
        if calls:
            amsg["tool_calls"] = calls
        msgs.append(amsg)
        if not calls:
            st["reply"] = (m.get("content") or "").strip()
            break
        msgs += _run_calls(calls, st, on_event)
    else:
        st["reply"] = f"（工具调用超过 {max_rounds} 轮，已中止）"
        msgs.append({"role": "assistant", "content": st["reply"]})
    st["seconds"] = round(st["seconds"], 1)
    return msgs[start:], st
