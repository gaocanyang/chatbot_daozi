# -*- coding: utf-8 -*-
"""build_db.py 的测试。

运行:  python database/test_build_db.py    或    python -m unittest database.test_build_db
除最后一个用例外都用临时目录里的迷你数据，不联网；最后一个用例读真实的 database/ 目录建一次库。
"""
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_db  # noqa: E402
import drop_year  # noqa: E402
import schema_doc  # noqa: E402

SCORE_MD = """# 测试大学 考研分数线

## 2025 分数线
| 学院 | 专业 | 代码 | 学位 | 总分 | 政治 | 英语 | 业务课1 | 业务课2 | 备注 | 研究方向 | 学院ID | 行ID |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 不区分院系 | 哲学 | 01 | 学术学位 | 330 | 45 | 45 | 90 | 90 |  |  | 1 | a1 |
| 计算机学院 | 计算机科学与技术 | 081200 | 学术学位 | 350 | 50 | 50 | 90 | 90 |  | （01）人工智能 | 2 | a2 |
| 计算机学院 | 计算机科学与技术 | 081200 | 学术学位 | 340 | 50 | 50 | 90 | 90 |  | （02）大数据 | 2 | a3 |
| 商学院 | 工商管理 | 125100 | 专业学位 | 170 | 0 | 45 | 90 | 0 |  |  | 3 | a4 |
| 商学院 | 会计 | 125300 | 专业学位 | 220 | 0 | 50 | 100 | 0 |  |  | 3 | a5 |
| 商学院 | 会计 | 125300 | 专业学位 | 220 | 0 | 50 | 100 | 0 |  |  | 3 | a6 |
"""
PLAN_MD = """## 2026 招生目录
| 学院 | 专业 | 代码 | 学位 | 学习方式 | 研究方向 | 招生人数 | 考试科目 | 备注 | 考试方式 | 学院ID | 行ID |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 计算机学院 | 计算机科学与技术 | 081200 | 学术型硕士 | 全日制 | （01）人工智能 | 12 | 政治；英语；数学；408 | 专业总数 | 统考 | 2 | p1 |
| 计算机学院 | 计算机科学与技术 | 081200 | 学术型硕士 |  |  | 0 |  |  | 统考 | 2 | p2 |
"""
DECLARE_MD = """# 数据来源声明

- 本文件夹全部数据来自 https://www.kaoyan.cn （中国考研网）
- 爬取日期：2026-11-26
- 招生专业目录：院校库招生计划数据（school/999/plan，年份 2026）
- 分数线：院校库分数线数据（school/999/score 页面同源接口），年份 2025，爬取日期 2026-12-23
"""
CATALOG = [
    {"kaoyan_sid": 999, "name": "测试大学", "province": "测试省", "school_type": "综合类",
     "is_985": 1, "is_211": 0, "is_double_first_class": 1, "is_self_line": None},
    {"kaoyan_sid": 1000, "name": "别处大学", "province": "别处省", "school_type": "理工类",
     "is_985": 0, "is_211": 0, "is_double_first_class": 0, "is_self_line": 0},
]
ALIASES = [("TEST", "测大", "common", None)]
OVERSEAS = [("哈佛大学", ["哈佛"], "Harvard University", "美国"),      # 名录里没有的新学校
            ("别处大学", [], "Elsewhere University", "月亮")]        # 名录里已有，只补境外标记
FULL_MD = SCORE_MD + "\n" + PLAN_MD
YEAR_2026 = """## 2026 分数线
| 学院 | 专业 | 代码 | 学位 | 总分 | 政治 | 英语 | 业务课1 | 业务课2 | 备注 | 研究方向 | 学院ID | 行ID |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 计算机学院 | 计算机科学与技术 | 081200 | 学术学位 | 360 | 50 | 50 | 90 | 90 |  |  | 2 | b1 |
"""


class BuildTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "TEST").mkdir()
        self.out = self.root / "manual.db"
        self.write_md(FULL_MD)
        (self.root / "TEST" / "declare.md").write_text(DECLARE_MD, encoding="utf-8")
        patcher = mock.patch.multiple(
            build_db,
            load_catalog=mock.Mock(return_value=CATALOG),
            load_aliases=mock.Mock(return_value=ALIASES),
            load_overseas=mock.Mock(return_value=OVERSEAS))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.stats = build_db.build(self.out, self.root, log=lambda *_: None)
        self.addCleanup(self.tmp.cleanup)      # 先登记，后执行：连接会在删临时目录之前关掉
        con = sqlite3.connect(self.out)
        self.addCleanup(con.close)
        self.q = lambda sql, *p: con.execute(sql, p).fetchall()

    def write_md(self, text):
        (self.root / "TEST" / "data.md").write_text(text, encoding="utf-8")

    def test_rows_after_dedupe(self):
        self.assertEqual(len(self.q("SELECT line_id FROM score_lines")), 5)    # 6 行里 1 行完全重复
        self.assertEqual((self.stats["score"], self.stats["score_dups"]), (5, 1))
        self.assertEqual(self.stats["plan"], 2)

    def test_score_values_are_normalized(self):
        row = self.q("SELECT code, major_name, granularity, academy_id, academy, degree_type, direction,"
                     " full_score, total, politics, subject2, upstream_row_id"
                     " FROM score_lines WHERE upstream_row_id='a1'")[0]
        self.assertEqual(row, ("01", "哲学", "discipline", 1, None, "academic", None, 500, 330, 45, 90, "a1"))
        self.assertEqual(self.q("SELECT code, degree_type, full_score, total, politics, subject2"
                                " FROM score_lines WHERE code='125100'"),
                         [("125100", "professional", 300, 170, 0, 0)])
        self.assertEqual([r[0] for r in self.q("SELECT direction FROM score_lines WHERE code='081200'"
                                               " ORDER BY direction")],
                         ["（01）人工智能", "（02）大数据"])

    def test_plan_values_are_normalized(self):
        self.assertEqual(self.q("SELECT study_mode, direction, enroll_count, exam_subjects, degree_type,"
                                " exam_type, academy_id, upstream_row_id"
                                " FROM plan_rows ORDER BY enroll_count DESC"),
                         [("full_time", "（01）人工智能", 12, "政治；英语；数学；408", "academic",
                           "统考", 2, "p1"),
                          (None, None, 0, None, "academic", "统考", 2, "p2")])

    def test_sources_keep_their_own_dates(self):
        rows = {d: (c, n, u) for d, c, n, u in self.q("SELECT dataset, crawled_at, row_count, url FROM sources")}
        self.assertEqual(rows["score"], ("2026-12-23", 5, "https://www.kaoyan.cn/school/999/score"))
        self.assertEqual(rows["plan"], ("2026-11-26", 2, "https://www.kaoyan.cn/school/999/plan"))

    def test_schools_and_aliases(self):
        self.assertEqual(self.q("SELECT name, abbr, province, tier, is_self_line FROM schools"
                                " WHERE abbr='TEST'"), [("测试大学", "TEST", "测试省", 4, None)])
        self.assertEqual(self.q("SELECT name, abbr FROM schools WHERE abbr IS NULL ORDER BY name"),
                         [("别处大学", None), ("哈佛大学", None)])   # ORDER BY name 按码位排
        self.assertEqual(self.q("SELECT alias, alias_kind FROM school_aliases WHERE alias = '测大'"),
                         [("测大", "common")])

    def test_overseas_schools_are_merged(self):
        rows = {r[0]: r[1:] for r in self.q("SELECT name, is_overseas, tier, province, abbr FROM schools"
                                            " WHERE is_overseas = 1")}
        self.assertEqual(rows, {"哈佛大学": (1, None, "美国", None), "别处大学": (1, None, "别处省", None)})   # 境外院校没有办学层次
        self.assertEqual(self.q("SELECT alias, alias_kind FROM school_aliases ORDER BY alias"),
                         [("Elsewhere University", "english"), ("Harvard University", "english"),
                          ("哈佛", "common"), ("测大", "common")])
        self.assertEqual(self.stats["overseas"], 2)

    def test_bad_input_leaves_old_db_untouched(self):
        before = self.out.read_bytes()
        cases = [
            (FULL_MD.replace("| 081200 | 学术学位 | 350", "| 0812Z | 学术学位 | 350"), ValueError),
            (FULL_MD.replace("| 081200 | 学术型硕士", "| 08120A | 学术型硕士"), sqlite3.IntegrityError),
            (FULL_MD.replace("| 哲学 | 01 |", "|  | 01 |"), ValueError),
            (FULL_MD + "\n## 2024 报录比\n| 专业 | 报录比 |\n|---|---|\n| 哲学 | 3:1 |\n", ValueError),
        ]
        for md, err in cases:
            with self.subTest(md=md[md.index("## 2025"):md.index("## 2025") + 60]):
                self.write_md(md)
                with self.assertRaises(err):
                    build_db.build(self.out, self.root, log=lambda *_: None)
                self.assertEqual(self.out.read_bytes(), before)
                self.assertFalse((self.root / "manual.db.tmp").exists())


class TierTest(unittest.TestCase):
    def test_upstream_flags(self):
        # 上游用 1 表示是、2 表示否，从不用 0
        self.assertEqual([build_db._flag(v) for v in (1, "1", 2, "2", 0, "", None, 3)],
                         [1, 1, 0, 0, 0, None, None, None])

    def test_only_the_highest_level_is_kept(self):
        f = lambda a, b, c: build_db._tier({"is_985": a, "is_211": b, "is_double_first_class": c})
        self.assertEqual([f(1, 1, 1), f(0, 1, 1), f(0, 1, 0), f(0, 0, 1), f(0, 0, 0), f(None, None, None)],
                         [4, 3, 3, 2, 1, None])


class DropYearTest(unittest.TestCase):
    def test_drops_section_raw_and_declare_year(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "TEST").mkdir()
            (root / "raw" / "TEST").mkdir(parents=True)
            (root / "TEST" / "data.md").write_text(FULL_MD + "\n" + YEAR_2026, encoding="utf-8")
            (root / "TEST" / "declare.md").write_text(DECLARE_MD, encoding="utf-8")
            for name in ("score_2025.json", "score_2026.json"):
                (root / "raw" / "TEST" / name).write_text("{}", encoding="utf-8")
            drop_year.drop(root, "score", 2025, log=lambda *_: None)
            md = (root / "TEST" / "data.md").read_text(encoding="utf-8")
            self.assertNotIn("## 2025 分数线", md)
            for kept in ("## 2026 分数线", "## 2026 招生目录"):
                self.assertIn(kept, md)
            self.assertEqual([p.name for p in (root / "raw" / "TEST").iterdir()], ["score_2026.json"])
            declare = (root / "TEST" / "declare.md").read_text(encoding="utf-8")
            self.assertNotIn("2025", declare)
            drop_year.drop(root, "score", 2025, log=lambda *_: None)      # 幂等：再跑一次不报错


class RealDataTest(unittest.TestCase):
    """读真实的 database/ 目录建一次库，几个用例共用。"""

    @classmethod
    def setUpClass(cls):
        cls.root = build_db.HERE
        if not any(d.is_dir() and (d / "data.md").is_file() for d in cls.root.iterdir()):
            raise unittest.SkipTest("database/ 下没有数据")
        cls.tmp = tempfile.TemporaryDirectory()
        cls.out = Path(cls.tmp.name) / "manual.db"
        build_db.build(cls.out, cls.root, log=lambda *_: None)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def q(self, sql, *params):
        con = sqlite3.connect(f"file:{self.out.as_posix()}?mode=ro", uri=True)
        try:
            return con.execute(sql, params).fetchall()
        finally:
            con.close()

    def one(self, sql, *params):
        return self.q(sql, *params)[0][0]

    def test_every_school_with_a_folder_has_score_lines(self):
        folders = sum(1 for d in self.root.iterdir() if d.is_dir() and (d / "data.md").is_file())
        self.assertEqual(self.one("SELECT COUNT(*) FROM schools WHERE abbr IS NOT NULL"), folders)
        self.assertEqual(self.one("SELECT COUNT(*) FROM schools WHERE abbr IS NOT NULL AND NOT EXISTS"
                                  " (SELECT 1 FROM score_lines l WHERE l.school_id = schools.school_id)"), 0)

    def test_scope_and_provenance(self):
        # 分数线和招生目录都只保留 2026 年；每年换年份时，改这里（流程见 README 5.2）
        self.assertEqual(self.q("SELECT DISTINCT year FROM score_lines ORDER BY 1"), [(2026,)])
        self.assertEqual(self.q("SELECT DISTINCT year FROM plan_rows ORDER BY 1"), [(2026,)])
        self.assertEqual(self.one("SELECT COUNT(*) FROM sources WHERE crawled_at IS NULL"), 0)
        if (self.root / "raw").is_dir():             # 原始响应不入库，CI 上没有
            self.assertEqual(self.one("SELECT COUNT(*) FROM sources WHERE raw_path IS NULL"), 0)
        self.assertEqual(self.one("SELECT COUNT(*) FROM score_lines WHERE upstream_row_id IS NULL"
                                  " OR academy_id IS NULL"), 0)
        self.assertEqual(self.one("SELECT COUNT(*) FROM plan_rows WHERE upstream_row_id IS NULL"
                                  " OR academy_id IS NULL OR exam_type IS NULL"), 0)

    def test_overseas_list(self):
        abroad, usable = self.q("SELECT COUNT(*), SUM(abbr IS NOT NULL) FROM schools WHERE is_overseas = 1")[0]
        self.assertGreater(abroad, 400)                 # QS 前 500 的非内地院校，加港澳台
        self.assertEqual(usable, 0)                     # 没有任何一所和有数据的内地院校重名
        self.assertEqual(self.one("SELECT COUNT(*) FROM schools WHERE name IN ('牛津大学', '东京大学',"
                                  " '哈佛大学', '香港大学') AND is_overseas = 1"), 4)

    def test_tiers(self):
        # 985 都是 211，211 都是双一流；自划线院校都是 985；境外院校没有办学层次
        self.assertEqual(self.one("SELECT COUNT(*) FROM schools WHERE abbr IS NOT NULL AND tier IS NULL"), 0)
        self.assertEqual(self.one("SELECT COUNT(*) FROM schools WHERE is_overseas = 1 AND tier IS NOT NULL"), 0)
        self.assertEqual(self.one("SELECT COUNT(*) FROM schools WHERE is_self_line = 1 AND tier != 4"), 0)
        self.assertEqual(self.q("SELECT tier, COUNT(*) FROM schools WHERE abbr IS NOT NULL AND tier IS NOT NULL"
                                " GROUP BY tier ORDER BY tier DESC"),
                         [(4, 38), (3, 77), (2, 32), (1, 18)])

    def test_integrity(self):
        self.assertEqual(self.q("PRAGMA integrity_check"), [("ok",)])
        self.assertEqual(self.q("PRAGMA foreign_key_check"), [])

    def test_readme_schema_section_is_up_to_date(self):
        readme = (build_db.HERE.parent / "README.md").read_text(encoding="utf-8")
        self.assertIn(schema_doc.BEGIN, readme)
        current = readme.split(schema_doc.BEGIN, 1)[1].split(schema_doc.END, 1)[0].strip("\r\n")
        self.assertEqual(current, schema_doc.render(self.out).strip("\r\n"),
                         "README 的表结构说明过期了，运行 python database/schema_doc.py 重新生成")
        self.assertEqual(schema_doc.update_readme(readme, schema_doc.render(self.out)), readme)   # 重复生成不会改坏 README


if __name__ == "__main__":
    unittest.main()
