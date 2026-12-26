# -*- coding: utf-8 -*-
"""考研复试分数线查询（纯逻辑层，不依赖 AstrBot，可独立测试）。

数据来源: <仓库根目录>/database/manual.db，表结构见 database/schema.sql；位置由 _db_path() 自动定位
"""
import os
import sqlite3
import urllib.parse
from dataclasses import dataclass, replace
from pathlib import Path

ENV_DB_PATH = "DAOZI_DB_PATH"   # manual.db 不在仓库里时，用这个环境变量指定它的完整路径
LINE_LIMIT = 20                 # 明细最多列这么多行；超过就按学院、专业合并，不静默截断
BASIC_LIMIT = 30                # 不指定专业时，校级线（门类线 + 类别线）最多列这么多行
CANDIDATE_LIMIT = 8             # 候选学校最多列这么多
UNCOVERED = "（本库未收录）"
OVERSEAS = "（境外院校，不参加内地统考）"
DEGREE = {"academic": "学术学位", "professional": "专业学位"}
MODE = {"full_time": "全日制", "part_time": "非全日制"}
TIER = {4: "985", 3: "211", 2: "双一流", 1: "双非"}     # schools.tier：只存最高的一档
LEVEL = {"discipline": "门类线", "category": "类别线"}
FOOTER = (
    "注：以上为进入复试的最低要求（复试基本线），非实际录取最低分，最终以院校官网公示为准。",
    "特别说明：当前知识库尚不完整，某专业未出现在结果中，不代表该校没有开设或不招收该专业。",
    "图例：校级=全校基本线；门类线、类别线=按学科门类或一级学科（专业学位类别）划的线，覆盖其下所有专业；"
    "其余为具体专业的线。",
)

DB_PATH = None                  # manual.db 的位置，首次查询时由 _db_path() 确定并缓存


def _db_path() -> Path:
    """定位 manual.db：环境变量优先，否则从本文件所在目录逐级向上找 database/manual.db。

    本文件可能从仓库的 plugins/ 下直接运行，也可能经目录联接挂在 astrbot/data/plugins/ 下，
    层数不固定，所以逐级向上找；resolve() 会穿过目录联接回到源码所在的位置。
    """
    global DB_PATH
    if DB_PATH is not None:
        return DB_PATH
    env = os.environ.get(ENV_DB_PATH)
    if env:
        found = Path(env).expanduser()
        if not found.is_file():
            raise FileNotFoundError(f"环境变量 {ENV_DB_PATH} 指向的文件不存在: {env}")
    else:
        here = Path(__file__).resolve().parent
        found = next((d / "database" / "manual.db" for d in here.parents
                      if (d / "database" / "manual.db").is_file()), None)
        if found is None:
            raise FileNotFoundError(
                f"找不到 database/manual.db（已从 {here} 逐级向上查找）。"
                f"请在仓库根目录运行 python database/build_db.py 生成，"
                f"或设置环境变量 {ENV_DB_PATH} 指向 manual.db 的完整路径。")
    DB_PATH = found
    return DB_PATH


def _ro_uri(path: Path) -> str:
    """只读打开的 SQLite URI；路径里的空格、#、?、% 等字符按 URI 规则转义。"""
    return "file:" + urllib.parse.quote(path.as_posix(), safe="/:") + "?mode=ro"


@dataclass
class School:
    school_id: int
    name: str
    abbr: str | None      # None：名录里有这所学校，但本库没有它的数据
    how: str              # exact / alias / substring / fuzzy
    overseas: bool = False    # 境外院校：不参加内地考研统考
    region: str = ""          # 境外院校所在的国家或地区
    tier: int | None = None   # 办学层次 1–4 见 TIER；名录里查不到时为空
    also: tuple = ()          # 模糊匹配时同样只差一个字的境外院校，提示给模型


def _norm(s):
    return (s or "").strip().casefold()


def _lev1(a, b):
    """a 和 b 的编辑距离是否恰好为 1（改、多、少一个字）。"""
    if not a or not b or a == b or abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b)) == 1
    if len(a) > len(b):
        a, b = b, a
    i = j = 0
    skipped = False
    while i < len(a):
        if a[i] != b[j]:
            if skipped:
                return False
            skipped = True
        else:
            i += 1
        j += 1
    return True


def _candidates(hits):
    """候选列表：能查的在前，没数据的标出来，境外院校单独标出来。"""
    plain = sorted(s.name for s in hits if s.abbr is not None)
    lost = sorted(s.name + UNCOVERED for s in hits if s.abbr is None and not s.overseas)
    abroad = sorted(s.name + OVERSEAS for s in hits if s.overseas)
    return (plain + lost + abroad)[:CANDIDATE_LIMIT]


def resolve_school(con, text):
    """把用户给的校名解析成学校，返回 (School 或 None, 候选列表)。

    顺序：全称或文件夹缩写精确 → 简称精确（含英文名） → 名录里有但本库没数据 → 唯一子串 → 错别字。
    错别字只在改一个字、且本库能查的学校唯一时采纳；同时只差一个字的境外院校不拦它，而是随结果提示。
    有取舍：名录里没有的境外院校，如果恰好和某所内地院校只差一个字，会被当成那所内地院校，见 README 5.3。
    """
    q = (text or "").strip()
    if not q:
        return None, []
    # 每行依次是：school_id、校名、文件夹缩写、是否境外、国家或地区、办学层次
    schools = con.execute("SELECT school_id, name, abbr, is_overseas, province, tier FROM schools"
                          " ORDER BY school_id").fetchall()
    by_id = {s[0]: s for s in schools}

    def mk(i):
        _, n, a, o, p, t = by_id[i]
        return School(i, n, a, "exact", overseas=bool(o), region=p or "", tier=t)

    covered = [(s[0], s[1], s[2]) for s in schools if s[2] is not None]
    key = _norm(q)

    for i, n, a in covered:
        if _norm(n) == key or _norm(a) == key:
            return mk(i), []

    aliases = con.execute("SELECT alias, school_id FROM school_aliases "
                          "ORDER BY priority, alias_id").fetchall()
    exact = sorted({i for alias, i in aliases if _norm(alias) == key})
    if len(exact) == 1:
        return replace(mk(exact[0]), how="alias"), []
    if len(exact) > 1:
        return None, _candidates([mk(i) for i in exact])

    for i, n, a, o, p, t in schools:
        if a is None and _norm(n) == key:
            return mk(i), []

    hits = [(i, n, a) for i, n, a in covered if q in n]
    if len(hits) == 1:
        return replace(mk(hits[0][0]), how="substring"), []
    q2 = q.replace("大学", "").replace("学院", "")
    if q2 and q2 != q:
        hits2 = [(i, n, a) for i, n, a in covered
                 if q2 in n.replace("大学", "").replace("学院", "")]
        if len(hits2) == 1:
            return replace(mk(hits2[0][0]), how="substring"), []
        hits += hits2
    if hits:
        return None, sorted({n for _, n, _ in hits})[:CANDIDATE_LIMIT]

    if len(q) < 3:
        return None, []
    folded = q.casefold()
    near = {s[0] for s in schools if len(s[1]) >= 3 and _lev1(folded, s[1].casefold())}
    for alias, i in aliases:
        if len(alias) >= 3 and _lev1(folded, alias.casefold()):
            near.add(i)
    found = [mk(i) for i in near]
    usable = [s for s in found if s.abbr is not None]
    missing = [s for s in found if s.abbr is None and not s.overseas]
    abroad = [s for s in found if s.overseas]
    if len(usable) == 1 and not missing:
        return replace(usable[0], how="fuzzy", also=tuple(sorted(s.name for s in abroad))), []
    if found:
        return None, _candidates(found)
    return None, []


def _fuzzy_keywords(q, names):
    """把 q 改一个字后，能成为某个专业名子串的关键词。"""
    n = len(q)
    found = set()
    if n < 2:
        return []
    for name in names:
        for i in range(len(name) - n + 1):
            seg = name[i:i + n]
            if seg != q and _lev1(q, seg):
                found.add(seg)
    return sorted(found)


def _count(con, school_id, year, keyword):
    return con.execute("SELECT COUNT(*) FROM score_lines WHERE school_id=? AND year=?"
                       " AND major_name LIKE ?", (school_id, year, f"%{keyword}%")).fetchone()[0]


def _line(r):
    academy, code, major, gran, degree, mode, direction, full, total, pol, eng, s1, s2, note = r
    dept = (academy or "校级") + (f"·{LEVEL[gran]}" if gran != "major" else "")
    text = (f"- [{dept}] {major}({code}) {DEGREE[degree]}：总分{total}"
            + ("" if full == 500 else f"/{full}") + f"，单科{pol}/{eng}/{s1}/{s2}")
    if mode:
        text += f"，{MODE[mode]}"
    if direction:
        text += f"；方向：{direction}"
    if note:
        text += f"（{note}）"
    return text


def _span(rs):
    """合并后的一行：总分区间（满分不是 500 时注明）和条数。"""
    lo, hi = min(r[8] for r in rs), max(r[8] for r in rs)
    text = f"总分{lo}" if lo == hi else f"总分{lo}–{hi}"
    if rs[0][7] != 500:
        text += f"/{rs[0][7]}"
    if len(rs) > 1:
        colleges = {r[0] for r in rs if r[0]}
        text += f"（{len(colleges)} 个学院）" if len(colleges) > 1 else f"（{len(rs)} 条）"
    return text


def _granularity_note(con, school_id, year):
    """该校这一年的线有没有信息量。两种情况等同于校级基本线，要提醒模型：
    绝大多数专业没有单独的线；或者学院线虽然按学院列出，数值却基本相同。"""
    lines = con.execute(
        "SELECT total, politics, foreign_lang, subject1, subject2, code FROM score_lines"
        " WHERE school_id=? AND year=? AND granularity='major' AND academy IS NOT NULL",
        (school_id, year)).fetchall()
    plan = {r[0] for r in con.execute("SELECT DISTINCT code FROM plan_rows WHERE school_id=? AND year=?",
                                      (school_id, year))}
    if not plan:       # 这一年没有招生目录可比时，用最近一年的目录做参照
        latest = con.execute("SELECT MAX(year) FROM plan_rows WHERE school_id=?",
                             (school_id,)).fetchone()[0]
        if latest:
            plan = {r[0] for r in con.execute("SELECT DISTINCT code FROM plan_rows WHERE school_id=? AND year=?",
                                              (school_id, latest))}
    own = {r[5] for r in lines}
    if plan and len(own & plan) < 0.2 * len(plan):
        lack = "中绝大多数专业没有单独划线"
    elif lines and len({r[:5] for r in lines}) < 0.15 * len(lines):
        lack = "里各学院单独列出的线数值上基本相同"
    elif not lines:
        lack = "里没有学院或专业单独划的线"
    else:
        return None
    return (f"提醒：本库收录的该校这一年分数线{lack}，基本等同于校级基本线，"
            "没有反映各学院、各专业的实际复试线；热门专业的实际线通常更高，"
            "报数时要说明这一点，并建议查学院官网。")


def _overview(rows):
    """不指定专业时：校级线全列（有上限），具体专业的线只给数量。"""
    is_basic = lambda r: r[0] is None and r[3] != "major"
    basic = [r for r in rows if is_basic(r)]
    detailed = [r for r in rows if not is_basic(r)]
    lines = [_line(r) for r in basic[:BASIC_LIMIT]]
    if len(basic) > BASIC_LIMIT:
        lines.append(f"- …另有 {len(basic) - BASIC_LIMIT} 条校级线未列出，传专业关键词可查")
    if detailed:
        colleges = {r[0] for r in detailed if r[0]}
        lines.append(f"- 另有 {len(detailed)} 条具体专业的线"
                     + (f"，来自 {len(colleges)} 个学院" if colleges else "")
                     + "；传专业关键词（如 计算机、金融）可查")
    return lines or ["- 无记录"]


def _detail(rows):
    """指定专业时：条数少就逐条列，多了先按「学院 × 专业」合并，再多按专业合并。"""
    if len(rows) <= LINE_LIMIT:
        return [_line(r) for r in rows]
    note = "（条目较多，已合并：同一专业在不同学院或方向的线，给出总分区间和条数）"
    groups = {}
    for r in rows:
        groups.setdefault((r[0], r[1], r[2], r[4]), []).append(r)
    if len(groups) <= LINE_LIMIT:
        return [note] + [f"- [{k[0] or '校级'}] {k[2]}({k[1]}) {DEGREE[k[3]]}：{_span(rs)}"
                         for k, rs in groups.items()]
    by_major = {}
    for r in rows:
        by_major.setdefault((r[1], r[2]), []).append(r)
    names = sorted(by_major)
    lines = [f"- {m}({c})：{_span(by_major[(c, m)])}" for c, m in names[:LINE_LIMIT]]
    if len(names) > LINE_LIMIT:
        lines.append(f"- …另有 {len(names) - LINE_LIMIT} 个专业未列出，请换更具体的专业名")
    return [note] + lines


def _no_record(con, found, year, major, crawled, hints, note):
    if not major:
        return f"{found.name} {year} 年库内没有分数线记录。{note}"
    parts = [f"{found.name} {year} 年的分数线库里没有「{major}」的记录（{crawled or '抓取日期未知'}）。{note}"]
    other = con.execute(
        "SELECT year, COUNT(*) FROM score_lines WHERE school_id=? AND major_name LIKE ? AND year != ?"
        " GROUP BY year ORDER BY year DESC", (found.school_id, f"%{major}%", year)).fetchall()
    if other:
        parts.append("其他年份：" + "；".join(f"{y} 年有「{major}」相关记录 {n} 条" for y, n in other) + "。")
    plan = [r[0] for r in con.execute(
        "SELECT DISTINCT major_name FROM plan_rows WHERE school_id=? AND year=? AND major_name LIKE ?"
        " ORDER BY major_name LIMIT 5", (found.school_id, year, f"%{major}%"))]
    if plan:
        parts.append(f"该校 {year} 年招生目录里有：{'、'.join(plan)}，但分数线库没有收录它们的线。")
    if hints:
        parts.append(hints)
    n = con.execute("SELECT COUNT(*) FROM score_lines WHERE school_id=? AND year=?",
                    (found.school_id, year)).fetchone()[0]
    parts.append(f"库内该年共 {n} 条分数线。这只能说明本库没有收录，不代表该校没有开设或不招收这个专业，"
                 "建议查院校官网。")
    return "\n".join(parts)


def _coverage(con):
    """「165 所高校（985 38 所、211 77 所、双一流 32 所、双非 18 所）」，数字从库里数。"""
    rows = dict(con.execute("SELECT tier, COUNT(*) FROM schools WHERE abbr IS NOT NULL GROUP BY tier"))
    parts = "、".join(f"{TIER[t]} {rows[t]} 所" for t in (4, 3, 2, 1) if rows.get(t))
    return f"{sum(rows.values())} 所高校" + (f"（{parts}）" if parts else "")


def _resolve_message(school, cands, coverage):
    """校名解析不出一所能查的学校时，返回给模型的那段话。"""
    if cands and all(c.endswith(OVERSEAS) for c in cands):
        names = "、".join(c[:-len(OVERSEAS)] for c in cands)
        return (f"「{school}」最接近的是{names}，这是境外院校，不参加内地考研统考，没有考研复试分数线。"
                "申请方式、语言要求和学费以学校官网为准。")
    if cands and all(c.endswith((UNCOVERED, OVERSEAS)) for c in cands):
        return (f"「{school}」可能是：{'、'.join(cands)}。标「本库未收录」的，本库目前覆盖 {coverage}，"
                "不含它们；标「境外院校」的，不参加内地考研统考。")
    if cands:
        return f"「{school}」匹配到多所学校，请让用户明确或换更完整的校名。候选：{'、'.join(cands)}"
    return f"数据未收录「{school}」。目前收录 {coverage}，可换完整校名再试。"


def _query(con, school, year, major="", academy=""):
    found, cands = resolve_school(con, school)
    coverage = _coverage(con)
    if found is None:
        return _resolve_message(school, cands, coverage)
    if found.abbr is None:
        if found.overseas:
            where = f"{found.region}的院校" if found.region else "境外院校"
            return (f"{found.name}是{where}，不参加内地考研统考，没有考研复试分数线。"
                    "申请方式、语言要求和学费以学校官网为准。")
        level = f"（{TIER[found.tier]}）" if found.tier in TIER else ""
        return (f"数据未收录「{found.name}」{level}。本库目前覆盖 {coverage}，不含这一所，"
                "建议查院校官网。")
    note = ""
    if found.how == "fuzzy":
        note = f"（校名「{school}」按「{found.name}」理解）"
        if found.also:
            note += f"（如果你问的是「{'」「'.join(found.also)}」，那是境外院校，不参加内地统考）"

    try:
        year = int(year)
    except (TypeError, ValueError):
        return f"年份参数无效：{year!r}（应为入学年份，如 2026）"
    years = [r[0] for r in con.execute(
        "SELECT DISTINCT year FROM score_lines WHERE school_id=? ORDER BY year", (found.school_id,))]
    if year not in years:
        return f"{found.name} 没有 {year} 年数据，可用年份：{'、'.join(map(str, years)) or '无'}。{note}"

    major, academy = (major or "").strip(), (academy or "").strip()
    hints = ""
    if major and not _count(con, found.school_id, year, major):
        names = [r[0] for r in con.execute(
            "SELECT DISTINCT major_name FROM score_lines WHERE school_id=? AND year=?"
            " UNION SELECT DISTINCT major_name FROM plan_rows WHERE school_id=? AND year=?",
            (found.school_id, year, found.school_id, year))]
        fixed = _fuzzy_keywords(major, names)
        if len(fixed) == 1:
            note += f"（专业「{major}」按「{fixed[0]}」理解）"
            major = fixed[0]
        elif fixed:
            hints = f"你是否想查：{'、'.join(fixed)}？"
    where, params = ["school_id = ?", "year = ?"], [found.school_id, year]
    if major:
        where.append("major_name LIKE ?")
        params.append(f"%{major}%")
    if academy:
        where.append("academy LIKE ?")
        params.append(f"%{academy}%")
    rows = con.execute(
        "SELECT academy, code, major_name, granularity, degree_type, study_mode, direction,"
        " full_score, total, politics, foreign_lang, subject1, subject2, note"
        " FROM score_lines WHERE " + " AND ".join(where) +
        " ORDER BY code, coalesce(academy, ''), degree_type, coalesce(direction, '')", params).fetchall()
    crawled = con.execute("SELECT crawled_at FROM sources WHERE school_id=? AND dataset='score'"
                          " AND year=?", (found.school_id, year)).fetchone()[0]
    if not rows:
        return _no_record(con, found, year, major, crawled, hints, note)
    head = (f"{found.name} {year} 年考研复试分数线（数据来源 kaoyan.cn 院校库，{crawled or '抓取日期未知'} 抓取；"
            f"匹配 {len(rows)} 条）：{note}"
            + (f"（办学层次：{TIER[found.tier]}）" if found.tier in TIER else ""))
    caution = _granularity_note(con, found.school_id, year)
    return "\n".join([head] + ([caution] if caution else [])
                     + (_overview(rows) if not major else _detail(rows)) + list(FOOTER))


def query_score_line(school, year, major="", academy="") -> str:
    """主入口：返回给模型阅读的紧凑文本。校名、专业名带错别字时会按最接近的写法查询，并在结果里注明。"""
    con = sqlite3.connect(_ro_uri(_db_path()), uri=True)
    try:
        return _query(con, school, year, major, academy)
    except sqlite3.OperationalError as e:
        if "no such table" in str(e):
            return "manual.db 不是当前的表结构，请运行 python database/build_db.py 重建后再查。"
        raise
    finally:
        con.close()
