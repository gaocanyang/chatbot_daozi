# -*- coding: utf-8 -*-
"""query.py 的测试。先建好 database/manual.db（python database/build_db.py），再运行：

    python plugins/astrbot-plugin-score-query/test_query.py
"""
import sqlite3
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import query  # noqa: E402

def _open():
    """打开 manual.db；找不到或是旧结构时返回 None，依赖它的测试整体跳过。"""
    try:
        path = query._db_path()
    except FileNotFoundError:
        return None
    con = sqlite3.connect(query._ro_uri(path), uri=True)
    if con.execute("SELECT 1 FROM sqlite_master WHERE name='schools'").fetchone():
        return con
    con.close()
    return None


con = _open()


def tearDownModule():
    if con is not None:
        con.close()


class EditDistanceTest(unittest.TestCase):
    def test_exactly_one_edit(self):
        for a, b in [("上海焦通大学", "上海交通大学"), ("清华学大学", "清华大学"), ("旦大学", "复旦大学"),
                     ("中南犬学", "中南大学"), ("计算几", "计算机")]:
            with self.subTest(a=a, b=b):
                self.assertTrue(query._lev1(a, b))
                self.assertTrue(query._lev1(b, a))

    def test_everything_else(self):
        for a, b in [("东南大学", "东南大学"), ("东南大学", "西安交通大学"), ("上海交通大学", "西安交通大学"),
                     ("北大", "清华大学"), ("", "清华大学"), ("B区院校", "上海交通大学")]:
            with self.subTest(a=a, b=b):
                self.assertFalse(query._lev1(a, b))


class FuzzyKeywordTest(unittest.TestCase):
    def test_unique_correction(self):
        self.assertEqual(query._fuzzy_keywords("金容", ["金融", "金融学", "会计", "应用统计"]), ["金融"])
        self.assertEqual(query._fuzzy_keywords("计算几", ["计算机科学与技术", "会计学", "电子信息"]), ["计算机"])

    def test_ambiguous_or_nothing(self):
        self.assertEqual(query._fuzzy_keywords("金容", ["金融", "金工"]), ["金工", "金融"])
        self.assertEqual(query._fuzzy_keywords("金容", ["会计", "法学"]), [])
        self.assertEqual(query._fuzzy_keywords("金", ["金融"]), [])

    def test_exact_hit_is_not_a_correction(self):
        self.assertEqual(query._fuzzy_keywords("金融", ["金融", "金融学"]), [])


@unittest.skipIf(con is None, "没有可用的 manual.db")
class ResolveSchoolTest(unittest.TestCase):
    def resolve(self, text):
        return query.resolve_school(con, text)

    def test_exact_alias_and_abbr(self):
        for text, name, how in [("复旦大学", "复旦大学", "exact"), ("fdU", "复旦大学", "exact"),
                                ("复旦", "复旦大学", "alias"), ("清华", "清华大学", "alias"),
                                ("THU", "清华大学", "exact"), ("北大", "北京大学", "alias")]:
            with self.subTest(text=text):
                school, cands = self.resolve(text)
                self.assertEqual((school.name, school.how), (name, how))
                self.assertEqual(cands, [])

    def test_typo_is_corrected_when_the_candidate_is_unique(self):
        for text, name in [("上海焦通大学", "上海交通大学"), ("上海焦大", "上海交通大学"),
                           ("中南犬学", "中南大学"), ("东南犬学", "东南大学")]:
            with self.subTest(text=text):
                school, cands = self.resolve(text)
                self.assertEqual((school.name, school.how), (name, "fuzzy"))
                self.assertEqual(cands, [])

    def test_ambiguous_abbreviations_ask_the_user(self):
        self.assertEqual(self.resolve("东大"), (None, ["东北大学", "东南大学", "东京大学" + query.OVERSEAS]))
        school, cands = self.resolve("华师")
        self.assertIsNone(school)
        self.assertEqual(cands, ["华东师范大学", "华中师范大学", "华南师范大学"])
        self.assertEqual(self.resolve("交大"), (None, ["上海交通大学", "北京交通大学",
                                                    "西南交通大学", "西安交通大学"]))

    def test_overseas_schools_are_recognised(self):
        for text in ("哈佛大学", "哈佛", "Harvard University", "MIT", "港大", "牛津大学", "东京大学"):
            with self.subTest(text=text):
                school, cands = self.resolve(text)
                self.assertTrue(school and school.overseas and school.abbr is None, cands)
        self.assertEqual(self.resolve("港大")[0].region, "香港")
        out = query.query_score_line("哈佛大学", 2026, "计算机")
        self.assertIn("不参加内地考研统考", out)
        self.assertIn("美国的院校", out)
        out = query.query_score_line("东京犬学", 2026, "")
        self.assertIn("最接近的是东京大学", out)

    def test_a_real_collision_is_left_to_the_user(self):
        # 「南阳理工大学」同时像南京理工、沈阳理工（真实存在，本库没数据）和南洋理工（境外），不替用户猜
        school, cands = self.resolve("南阳理工大学")
        self.assertIsNone(school)
        self.assertEqual(cands[:3], ["南京理工大学", "沈阳理工大学" + query.UNCOVERED,
                                     "南洋理工大学" + query.OVERSEAS])
        out = query.query_score_line("南阳理工大学", 2026, "计算机")
        self.assertIn("匹配到多所学校", out)

    def test_short_abbreviation_is_never_fuzzy(self):
        self.assertEqual(self.resolve("天犬"), (None, []))

    def test_school_outside_coverage(self):
        school, cands = self.resolve("湖北大学")
        self.assertEqual((school.name, school.abbr, cands), ("湖北大学", None, []))
        school, cands = self.resolve("湖蔽大学")        # 湖北大学（未收录）和湖南大学（已收录）都只差一个字
        self.assertIsNone(school)
        self.assertIn("湖南大学", cands)
        self.assertIn("湖北大学" + query.UNCOVERED, cands)

    def test_non_school_text(self):
        self.assertEqual(self.resolve("B区院校"), (None, []))
        self.assertEqual(self.resolve(""), (None, []))


class ResolveRuleTest(unittest.TestCase):
    """用内存里的一个小库测解析规则本身，不依赖真实数据。"""

    def setUp(self):
        self.con = sqlite3.connect(":memory:")
        self.con.executescript(
            "CREATE TABLE schools (school_id INTEGER PRIMARY KEY, name TEXT, abbr TEXT,"
            " is_overseas INTEGER, province TEXT, tier INTEGER);"
            "CREATE TABLE school_aliases (alias_id INTEGER PRIMARY KEY, school_id INTEGER,"
            " alias TEXT, priority INTEGER);")
        self.con.executemany("INSERT INTO schools VALUES (?, ?, ?, ?, ?, ?)", [
            (1, "南京理工大学", "NJUST", 0, "江苏", 3), (2, "南洋理工大学", None, 1, "新加坡", None),
            (3, "牛津大学", None, 1, "英国", None), (4, "天津大学", "TJU", 0, "天津", 4)])

    def tearDown(self):
        self.con.close()

    def test_an_exact_overseas_name_is_never_treated_as_a_typo(self):
        school, cands = query.resolve_school(self.con, "牛津大学")     # 和天津大学只差一个字
        self.assertEqual((school.name, school.overseas, school.abbr), ("牛津大学", True, None))

    def test_an_overseas_neighbour_only_adds_a_hint(self):
        school, cands = query.resolve_school(self.con, "南阳理工大学")  # 南京理工、南洋理工各差一个字
        self.assertEqual((school.name, school.how, school.also), ("南京理工大学", "fuzzy", ("南洋理工大学",)))

    def test_an_uncovered_domestic_neighbour_makes_it_ambiguous(self):
        self.con.execute("INSERT INTO schools VALUES (5, '沈阳理工大学', NULL, 0, '辽宁', 1)")
        school, cands = query.resolve_school(self.con, "南阳理工大学")
        self.assertIsNone(school)
        self.assertEqual(cands, ["南京理工大学", "沈阳理工大学" + query.UNCOVERED,
                                 "南洋理工大学" + query.OVERSEAS])


@unittest.skipIf(con is None, "没有可用的 manual.db")
class QueryTest(unittest.TestCase):
    def test_plain_lookup(self):
        out = query.query_score_line("复旦", 2026, "金融")
        self.assertIn("复旦大学 2026 年考研复试分数线", out)
        self.assertIn("[校级·类别线] 金融(0251) 专业学位：总分380，单科55/55/90/90", out)

    def test_typo_in_school_and_major(self):
        out = query.query_score_line("上海焦通大学", 2026, "金容")
        self.assertIn("校名「上海焦通大学」按「上海交通大学」理解", out)
        self.assertIn("专业「金容」按「金融」理解", out)
        self.assertIn("金融(0251)", out)

    def test_missing_major_does_not_claim_the_school_lacks_it(self):
        out = query.query_score_line("上海交通大学", 2026, "计算机")
        self.assertIn("没有「计算机」的记录", out)
        self.assertIn("不代表该校没有开设或不招收这个专业", out)
        self.assertIn("招生目录里有", out)
        self.assertNotIn("专业示例", out)

    def test_unknown_school(self):
        self.assertIn("数据未收录「霍格沃茨大学」", query.query_score_line("霍格沃茨大学", 2026, "计算机"))
        out = query.query_score_line("湖北大学", 2026, "")
        self.assertIn("数据未收录「湖北大学」", out)
        self.assertIn("不含这一所", out)
        self.assertIn("匹配到多所学校", query.query_score_line("东大", 2026, "计算机"))

    def test_year_not_available(self):
        self.assertIn("没有 2025 年数据，可用年份：2026", query.query_score_line("上海交通大学", 2025, ""))

    def test_overview_instead_of_top_rows_by_score(self):
        out = query.query_score_line("上海交通大学", 2026, "")
        self.assertIn("类别线", out)
        self.assertNotIn("显示前 20 条", out)
        out = query.query_score_line("郑州大学", 2026, "")
        self.assertIn("具体专业的线", out)
        self.assertIn("传专业关键词", out)

    def test_tier_is_reported(self):
        out = query.query_score_line("复旦", 2026, "金融")
        self.assertIn("（办学层次：985）", out)
        out = query.query_score_line("霍格沃茨大学", 2026, "计算机")
        self.assertIn("165 所高校（985 38 所、211 77 所、双一流 32 所、双非 18 所）", out)   # 数字从库里数，不写死
        school, cands = query.resolve_school(con, "湖北大学")      # 名录里有、本库没数据的内地院校也带层次
        self.assertEqual((school.tier, school.abbr), (1, None))

    def test_directions_are_listed(self):
        out = query.query_score_line("安徽大学", 2026, "统计学")   # 数理统计、经济统计两个方向两条线
        self.assertIn("数理统计", out)
        self.assertIn("经济统计", out)
        self.assertIn("总分275", out)
        self.assertIn("总分364", out)

    def test_school_level_only_data_carries_a_warning(self):
        out = query.query_score_line("北京大学", 2026, "计算机")        # 北大这两年基本只有校级线
        self.assertIn("校级基本线", out)
        out = query.query_score_line("深圳大学", 2026, "人工智能")       # 深大按学院划线，不需要提醒
        self.assertNotIn("校级基本线", out.split("图例")[0])

    def test_many_rows_are_merged_not_cut(self):
        row = con.execute(
            "SELECT s.name, l.year, l.major_name FROM score_lines l JOIN schools s USING(school_id)"
            " GROUP BY s.school_id, l.year, l.major_name HAVING COUNT(*) > ?"
            " ORDER BY COUNT(*) DESC LIMIT 1", (query.LINE_LIMIT + 5,)).fetchone()
        if row is None:
            self.skipTest("库里没有同一专业超过 {} 条线的数据".format(query.LINE_LIMIT + 5))
        out = query.query_score_line(*row)
        self.assertIn("已合并", out)
        self.assertLessEqual(sum(1 for ln in out.splitlines() if ln.startswith("- ")), query.LINE_LIMIT + 2)


if __name__ == "__main__":
    unittest.main()
