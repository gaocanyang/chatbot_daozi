# -*- coding: utf-8 -*-
"""tool.py 的测试：工具定义只有一份、各入口用的是同一份、参数处理不抛异常、本地工具循环正确。

    python plugins/astrbot-plugin-score-query/test_tool.py
"""
import json
import sqlite3
import sys
import unittest
import urllib.error
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import query  # noqa: E402
import tool  # noqa: E402

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]


def _db_ready():
    try:
        path = query._db_path()
    except FileNotFoundError:
        return False
    con = sqlite3.connect(query._ro_uri(path), uri=True)
    try:
        return bool(con.execute("SELECT 1 FROM sqlite_master WHERE name='score_lines'").fetchone())
    finally:
        con.close()


DB_READY = _db_ready()


def reply(content="", calls=None):
    return {"message": {"role": "assistant", "content": content, "tool_calls": calls},
            "prompt_eval_count": 10, "eval_count": 5}


class FakeChat:
    def __init__(self, *responses):
        self.responses, self.seen = list(responses), []

    def __call__(self, messages):
        self.seen.append([dict(m) for m in messages])
        return self.responses.pop(0)


CALL = {"function": {"name": tool.NAME,
                     "arguments": json.dumps({"school": "复旦", "year": 2026, "major": "金融"}, ensure_ascii=False)}}


class DefinitionTest(unittest.TestCase):
    def test_schema_matches_params(self):
        fn = tool.schema()["function"]
        ps = tool.params()
        self.assertEqual(fn["name"], tool.NAME)
        self.assertEqual(fn["parameters"]["required"], [p.name for p in ps])
        self.assertEqual(fn["parameters"]["properties"],
                         {p.name: {"type": p.type, "description": p.description} for p in ps})
        self.assertEqual(tool.tools(), [tool.schema()])

    def test_docstring_is_the_same_definition(self):
        doc = tool.docstring()
        self.assertTrue(doc.startswith(tool.description() + "\n\nArgs:\n"))
        for p in tool.params():
            self.assertIn(f"\n    {p.name}({p.type}): {p.description}\n", doc)

    def test_defined_writes_that_docstring(self):
        def handler(event, school: str = ""):
            """旧的手写说明"""
        self.assertIs(tool.defined(handler), handler)
        self.assertEqual(handler.__doc__, tool.docstring())

    @unittest.skipUnless(DB_READY, "没有可用的 manual.db")
    def test_description_comes_from_the_database(self):
        con = sqlite3.connect(query._ro_uri(query._db_path()), uri=True)
        try:
            n = con.execute("SELECT COUNT(*) FROM schools WHERE abbr IS NOT NULL").fetchone()[0]
            years = [str(r[0]) for r in con.execute("SELECT DISTINCT year FROM score_lines ORDER BY year")]
        finally:
            con.close()
        self.assertIn(f"覆盖 {n} 所高校 {'、'.join(years)} 年", tool.description())
        self.assertIn(f"用户未说明年份时用 {years[-1]}", tool.params()[1].description)


class SingleSourceTest(unittest.TestCase):
    """工具描述只能写在 tool.py 里；各入口只许引用，不许再抄一份。"""
    PREFIX = "查询某高校考研" + "复试分数线"

    def py_files(self):
        for folder in ("plugins", "report"):
            for p in (REPO / folder).rglob("*.py"):
                if "__pycache__" not in p.parts and p.name != "test_tool.py":
                    yield p

    def test_description_lives_only_in_tool_py(self):
        offenders = [p.relative_to(REPO).as_posix() for p in self.py_files()
                     if p.name != "tool.py" and self.PREFIX in p.read_text(encoding="utf-8")]
        self.assertEqual(offenders, [])

    def test_entry_points_use_the_shared_loop(self):
        cli = (HERE / "cli.py").read_text(encoding="utf-8")
        self.assertIn("tool.run_turn(", cli)
        self.assertIn("tool.tools()", cli)
        self.assertNotIn("def run_turn", cli)
        self.assertNotIn('"type": "function"', cli)
        harness = (REPO / "report" / "acceptance" / "harness.py").read_text(encoding="utf-8")
        self.assertIn("score_tool.run_turn(", harness)
        self.assertIn("score_tool.tools()", harness)
        self.assertNotIn('"type": "function"', harness)

    def test_main_py_carries_no_handwritten_definition(self):
        src = (HERE / "main.py").read_text(encoding="utf-8")
        self.assertNotIn("Args:", src)
        self.assertIn("asyncio.to_thread(tool.call", src)      # 查库不占事件循环
        self.assertLess(src.index("@llm_tool("), src.index("@tool.defined"))   # defined 先执行，llm_tool 才读得到


# 本文件（test_tool.py）为了断言自己会提到那句描述，扫描时跳过
@unittest.skipUnless(DB_READY, "没有可用的 manual.db")
class CallTest(unittest.TestCase):
    def test_call_never_raises(self):
        for args in ({}, None, [], "x", {"school": None, "year": None, "major": None},
                     {"school": "复旦", "year": "abc", "major": "金融"},
                     {"school": "复旦", "year": [2026], "major": "金融"}):
            with self.subTest(args=args):
                self.assertIsInstance(tool.call(args), str)

    def test_missing_year_means_latest(self):
        self.assertIn("复旦大学 2026 年", tool.call({"school": "复旦", "major": "金融"}))
        self.assertIn("总分380", tool.call({"school": "复旦", "year": None, "major": "金融"}))

    def test_missing_school_is_explained(self):
        self.assertIn("学校名", tool.call({}))


class RunTurnTest(unittest.TestCase):
    def test_plain_reply(self):
        chat = FakeChat(reply("你好"))
        msgs, st = tool.run_turn(chat, [], "在吗")
        self.assertEqual([m["role"] for m in msgs], ["user", "assistant"])
        self.assertEqual((st["reply"], st["rounds"], st["output_tokens"], st["tool_calls"]), ("你好", 1, 5, []))
        self.assertIsNone(st["exception"])

    @unittest.skipUnless(DB_READY, "没有可用的 manual.db")
    def test_tool_round_trip(self):
        chat = FakeChat(reply("", [CALL]), reply("复旦金融 380"))
        kinds = []
        msgs, st = tool.run_turn(chat, [], "复旦金融2026年复试线", on_event=lambda k, p: kinds.append(k))
        self.assertEqual([m["role"] for m in msgs], ["user", "assistant", "tool", "assistant"])
        self.assertIn("总分380", msgs[2]["content"])
        self.assertEqual(st["tool_calls"][0]["name"], tool.NAME)
        self.assertEqual(st["tool_calls"][0]["args"], {"school": "复旦", "year": 2026, "major": "金融"})
        self.assertEqual(kinds, ["tool", "result"])
        self.assertEqual(st["reply"], "复旦金融 380")
        self.assertEqual(len(chat.seen[1]), 3)          # 第二次请求带上了整段往返
        self.assertEqual(st["rounds"], 2)

    def test_unknown_tool_and_bad_arguments(self):
        bad = {"function": {"name": "delete_everything", "arguments": "{not json"}}
        msgs, st = tool.run_turn(FakeChat(reply("", [bad]), reply("done")), [], "x")
        self.assertEqual(msgs[2]["content"], "未知工具: delete_everything")
        self.assertEqual(st["tool_calls"][0]["args"], {})

    def test_round_limit(self):
        chat = FakeChat(*[reply("", [CALL]) for _ in range(tool.MAX_ROUNDS)])
        msgs, st = tool.run_turn(chat, [], "x")
        self.assertEqual((st["rounds"], st["reply"]), (tool.MAX_ROUNDS, f"（工具调用超过 {tool.MAX_ROUNDS} 轮，已中止）"))
        self.assertEqual(msgs[-1], {"role": "assistant", "content": st["reply"]})

    def test_request_error_is_recorded_not_raised(self):
        def boom(messages):
            raise urllib.error.URLError("refused")
        msgs, st = tool.run_turn(boom, [], "x")
        self.assertEqual([m["role"] for m in msgs], ["user"])
        self.assertIn("refused", st["error"])
        self.assertIsInstance(st["exception"], urllib.error.URLError)


if __name__ == "__main__":
    unittest.main()
