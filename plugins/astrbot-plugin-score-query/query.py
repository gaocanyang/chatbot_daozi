# -*- coding: utf-8 -*-
"""考研复试分数线查询（纯逻辑层，不依赖 AstrBot，可独立测试）。

数据来源: <仓库根目录>/database/manual.db，位置由 _db_path() 自动定位，不写死绝对路径
表命名:  <缩写>_<年份>_分数线   （缩写可能有下划线, 如 NCEPU_BD_2025_分数线）
校名索引: 扫描 database\\<缩写>\\data.md 的首行标题 "# <校名> 考研分数线"
"""
import os
import sqlite3
import urllib.parse
from pathlib import Path

ENV_DB_PATH = "DAOZI_DB_PATH"   # manual.db 不在仓库里时，用这个环境变量指定它的完整路径
ROW_LIMIT = 20

# 常用简称 -> 文件夹缩写（全名匹配交给模糊逻辑，这里只放"缩写对不上"的口语简称）
ALIASES = {
    "清华": "thu", "北大": "pku", "复旦": "FDU", "上交": "SJTU", "交大": "SJTU",
    "上海交大": "SJTU", "浙大": "ZJU", "南大": "NJU", "中科大": "USTC",
    "科大": "USTC", "人大": "RUC", "武大": "WHU", "华科": "HUST",
    "华中科大": "HUST", "西交": "XJTU", "西安交大": "XJTU", "哈工大": "HIT",
    "北航": "BUAA", "北理工": "BIT", "北师大": "BNU", "同济": "TONGJI",
    "天大": "TJU", "南开": "NKY", "中大": "SYSU", "华师大": "ECNU",
    "华东师大": "ECNU", "电子科大": "UESTC", "成电": "UESTC", "川大": "SCU",
    "山大": "SDU", "吉大": "JLU", "重大": "CQU", "厦大": "XMU", "东南": "SEU",
    "北邮": "BUPT", "西电": "XIDIAN", "南航": "NUAA", "南理工": "NJUST",
    "华政": "ECUPL", "西政": "SWUPL", "东财": "DUFE", "江财": "JUFE",
    "深大": "SZU", "杭电": "HDU", "苏大": "SUDA", "上财": "SUFE",
    "央财": "CUFE", "贸大": "UIBE", "中政": "CUPL", "国科大": "UCAS",
    "协和": "PUMC", "首医": "CCMU", "中国医大": "CMU", "南方医科": "SMU",
    "南京医科": "NMU", "哈工程": "HEU", "华工": "SCUT", "天工大": "TPU",
}

_schools_cache = None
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
                f"请在仓库根目录运行 python database/md2sqlite.py 生成，"
                f"或设置环境变量 {ENV_DB_PATH} 指向 manual.db 的完整路径。")
    DB_PATH = found
    return DB_PATH


def _ro_uri(path: Path) -> str:
    """只读打开的 SQLite URI；路径里的空格、#、?、% 等字符按 URI 规则转义。"""
    return "file:" + urllib.parse.quote(path.as_posix(), safe="/:") + "?mode=ro"


def load_schools() -> dict:
    """{校名: 缩写}，扫描各 data.md 首行。"""
    global _schools_cache
    if _schools_cache is None:
        schools = {}
        for d in sorted(_db_path().parent.iterdir()):
            f = d / "data.md"
            if not f.is_file():
                continue
            first = f.read_text(encoding="utf-8").splitlines()[0]
            name = first.lstrip("# ").replace(" 考研分数线", "").strip()
            if name:
                schools[name] = d.name
        _schools_cache = schools
    return _schools_cache


def match_school(query: str):
    """返回 (校名, 缩写) 或 (None, 候选列表)。"""
    q = (query or "").strip()
    schools = load_schools()
    if not q:
        return None, []
    if q in ALIASES:
        abbr = ALIASES[q]
        for name, a in schools.items():
            if a == abbr:
                return name, abbr
    for name, abbr in schools.items():
        if abbr.upper() == q.upper():
            return name, abbr
    hits = [(n, a) for n, a in schools.items() if q in n]
    if len(hits) == 1:
        return hits[0]
    q2 = q.replace("大学", "").replace("学院", "")
    if q2 and q2 != q:
        hits2 = [(n, a) for n, a in schools.items()
                 if q2 in n.replace("大学", "").replace("学院", "")]
        if len(hits2) == 1:
            return hits2[0]
        hits += hits2
    seen, uniq = set(), []
    for n, a in hits:
        if a not in seen:
            seen.add(a)
            uniq.append((n, a))
    return None, uniq[:5]


def _fmt(v):
    return "" if v is None else str(v)


def query_score_line(school: str, year, major: str = "", academy: str = "") -> str:
    """主入口：返回给模型阅读的紧凑文本。"""
    name, abbr_or_cands = match_school(school)
    if not name:
        cands = abbr_or_cands
        if cands:
            tips = "、".join(f"{n}({a})" for n, a in cands)
            return f"「{school}」匹配到多所学校，请让用户明确或换更完整的校名。候选：{tips}"
        return f"数据未收录「{school}」。目前收录 985/211/双一流及部分强双非共 165 所，可换完整校名再试。"
    abbr = abbr_or_cands

    try:
        year = int(year)
    except (TypeError, ValueError):
        return f"年份参数无效：{year!r}（应为 2025 或 2026）"

    con = sqlite3.connect(_ro_uri(_db_path()), uri=True)
    tables = {r[0] for r in con.execute("select name from sqlite_master where type='table'")}
    table = f"{abbr}_{year}_分数线"
    if table not in tables:
        years = sorted({t.split("_")[-2] for t in tables
                        if t.startswith(abbr + "_") and t.endswith("_分数线")})
        con.close()
        return f"{name} 没有 {year} 年数据，可用年份：{years or '无'}。"

    where, params = [], []
    if major:
        where.append("专业 LIKE ?")
        params.append(f"%{major}%")
    if academy:
        where.append("学院 LIKE ?")
        params.append(f"%{academy}%")
    sql = (f'SELECT 学院,专业,代码,学位,总分,政治,英语,业务课1,业务课2,备注 FROM "{table}"')
    if where:
        sql += " WHERE " + " AND ".join(where)
    total = con.execute(f'SELECT COUNT(*) FROM "{table}"'
                        + (" WHERE " + " AND ".join(where) if where else ""),
                        params).fetchone()[0]
    sql += ' ORDER BY 总分 DESC, 学院, 专业 LIMIT ?'
    params.append(ROW_LIMIT)
    rows = con.execute(sql, params).fetchall()

    if not rows:
        sample = [r[0] for r in con.execute(
            f'SELECT DISTINCT 专业 FROM "{table}" ORDER BY 专业 LIMIT 15')]
        # 跨年提示: 该校其他年份是否有这个专业（源头数据各年覆盖不一）
        other_hit = ""
        if major:
            for t in sorted(tables):
                if (t.startswith(abbr + "_") and t.endswith("_分数线")
                        and t != table):
                    n = con.execute(
                        f'SELECT COUNT(*) FROM "{t}" WHERE 专业 LIKE ?',
                        (f"%{major}%",)).fetchone()[0]
                    if n:
                        other_hit += f" {t.split('_')[-2]} 年有「{major}」相关记录 {n} 条，可改查该年。"
                        break
        con.close()
        if major:
            return (f"{name} {year} 年没有匹配「{major}」的专业。{other_hit}"
                    f"该校 {year} 年专业示例：{'、'.join(sample)}。"
                    "注意：当前知识库收录并不齐全，某专业未出现在库中，不代表该校没有开设或不招收该专业。")
        return f"{name} {year} 年无数据。"

    lines = [f"{name} {year} 年考研复试分数线（数据来源 kaoyan.cn 院校库，"
             f"匹配 {total} 条{f'，显示前 {ROW_LIMIT} 条' if total > ROW_LIMIT else ''}）："]
    for ac, major_name, code, degree, total_, pol, eng, b1, b2, note in rows:
        dept = ac or "校级"
        subj = "/".join(_fmt(x) for x in (pol, eng, b1, b2))
        line = f"- [{dept}] {major_name}({_fmt(code)}) {degree}：总分{_fmt(total_)}，单科{subj}"
        if note:
            line += f"（{note}）"
        lines.append(line)
    lines.append("注：以上为进入复试的最低要求（复试基本线），非实际录取最低分，最终以院校官网公示为准。")
    lines.append("特别说明：当前知识库尚不完整，某专业未出现在结果中，不代表该校没有开设或不招收该专业。")
    con.close()
    return "\n".join(lines)
