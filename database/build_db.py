# -*- coding: utf-8 -*-
"""按 schema.sql 建 manual.db。

用法:
    python build_db.py                     # 扫 <本目录>/*/data.md，建库并覆盖 manual.db
    python build_db.py --out 路径.db       # 输出到别处
    python build_db.py --refresh-catalog   # 重新抓取 kaoyan.cn 院校名录，覆盖 school_catalog.tsv

输入:
    schema.sql           表结构，唯一一份定义
    school_catalog.tsv   院校名录：编号、校名、省份、类型、985/211/双一流/自划线；不存在时联网抓一次并保存
    school_aliases.tsv   校名简称 -> 数据文件夹缩写
    school_overseas.tsv  境外院校名录（QS 2027），这些学校回答「不参加内地统考」而不是「未收录」
    <缩写>/data.md       各校数据，按「## <年份> 分数线」「## <年份> 招生目录」分节的管道表格
    <缩写>/declare.md    来源声明：院校编号、页面地址、爬取日期

规则:
    - 列按 data.md 的表头名对号入座，不依赖列的先后顺序；表里没有的列留空
    - 学位、学习方式归一化；代码位数推出粒度；管理类联考代码推出满分 300
    - 业务列完全相同的行只留一条并计入「重复跳过」，其余约束冲突直接报错
    - 先写临时文件，校验通过后原子替换目标文件；失败时原库不动
"""
import argparse
import csv
import json
import os
import re
import sqlite3
import sys
import urllib.request
from pathlib import Path

import md2sqlite

HERE = Path(__file__).parent
SCHEMA = HERE / "schema.sql"
CATALOG = HERE / "school_catalog.tsv"
ALIASES = HERE / "school_aliases.tsv"
OVERSEAS = HERE / "school_overseas.tsv"
CATALOG_URL = "https://static.kaoyan.cn/json/school/list.json"
CATALOG_HEADER = ("kaoyan_sid", "name", "province", "school_type",
                  "is_985", "is_211", "is_double_first_class", "is_self_line")
SITE = "kaoyan.cn"
DATASET = {"分数线": "score", "招生目录": "plan"}
SECTION = re.compile(r"^(\d{4})_(分数线|招生目录)$")     # parse_tables 把「## 2025 分数线」命名成 2025_分数线
DATE = re.compile(r"爬取日期[：:\s]*(\d{4}-\d{2}-\d{2})")      # 旧行写「爬取日期：」，新行写「爬取日期 」
SID = re.compile(r"school/(\d+)/")
GRANULARITY = {2: "discipline", 4: "category", 6: "major"}
DEGREE = {"学术学位": "academic", "学术型硕士": "academic",
          "专业学位": "professional", "专业型硕士": "professional"}
STUDY_MODE = {"全日制": "full_time", "非全日制": "part_time"}
MANAGEMENT_EXAM = {"1251", "1252", "1253", "1254", "1255", "1256", "1257"}   # 管理类联考，满分 300
ALIAS_KINDS = {"abbr", "common", "pinyin", "former"}
NO_ACADEMY = "不区分院系"

INSERT_SCORE = """INSERT INTO score_lines (school_id, year, source_id, upstream_row_id, code, major_name,
    granularity, academy_id, academy, degree_type, study_mode, direction, full_score,
    total, politics, foreign_lang, subject1, subject2, note)
    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"""
INSERT_PLAN = """INSERT INTO plan_rows (school_id, year, source_id, upstream_row_id, code, major_name,
    academy, academy_id, degree_type, study_mode, direction, enroll_count, exam_type, exam_subjects, remark)
    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"""
REQUIRED = {
    "score": ("学院", "专业", "代码", "学位", "总分", "政治", "英语", "业务课1", "业务课2"),
    "plan": ("学院", "专业", "代码", "学位", "学习方式", "研究方向", "招生人数", "考试科目", "备注"),
}


def _text(v):
    v = (v or "").strip()
    return v or None


def _int(v):
    v = (v or "").strip()
    return int(v) if v else None


def _req_int(where, col, v):
    try:
        v = _int(v)
    except ValueError:
        v = None
    if v is None:
        raise ValueError(f"{where}: 「{col}」不是整数: {v!r}")
    return v


def _academy(v):
    """学院名；空或「不区分院系」都表示校级。"""
    v = _text(v)
    return None if v in (None, NO_ACADEMY) else v


def _mapped(table, v, where, col):
    key = (v or "").strip()
    if key not in table:
        raise ValueError(f"{where}: 无法识别的「{col}」: {v!r}")
    return table[key]


def _flag(v):
    """上游用 1 表示是、2 表示否，从不用 0。转成 1 / 0；缺值才是 None。"""
    try:
        v = int(v)
    except (TypeError, ValueError):
        return None
    if v in (0, 1):
        return v
    return 0 if v == 2 else None


def _tier(row):
    """办学层次，只存最高的一档：4 = 985；3 = 211（非 985）；2 = 双一流（非 211）；1 = 都不是。

    三个标记层层包含，分开存既冗余又容易互相矛盾（名录里就有 211 标了、双一流没标的记录）。
    """
    if row.get("is_985") == 1:
        return 4
    if row.get("is_211") == 1:
        return 3
    if row.get("is_double_first_class") == 1:
        return 2
    return 1 if any(row.get(k) is not None for k in ("is_985", "is_211", "is_double_first_class")) else None


def fetch_catalog():
    req = urllib.request.Request(CATALOG_URL, headers={"User-Agent": "Mozilla/5.0"})
    j = json.loads(urllib.request.urlopen(req, timeout=30).read())
    rows = {}

    def walk(o):
        if isinstance(o, dict):
            sid, name = o.get("s_id") or o.get("id"), o.get("name")
            if sid and name and sid not in rows:
                rows[sid] = {"kaoyan_sid": int(sid), "name": name.strip(),
                             "province": o.get("pro") or "", "school_type": o.get("t_name") or "",
                             "is_985": _flag(o.get("is_985")), "is_211": _flag(o.get("is_211")),
                             "is_double_first_class": _flag(o.get("is_syl")),
                             "is_self_line": _flag(o.get("is_zhx"))}
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)

    walk(j)
    if not rows:
        raise RuntimeError(f"院校名录为空: {CATALOG_URL}")
    return [rows[k] for k in sorted(rows)]


def load_catalog(refresh=False):
    """院校名录；文件不存在或要求刷新时联网抓取并保存为 TSV。"""
    if refresh or not CATALOG.is_file():
        rows = fetch_catalog()
        CATALOG.write_text(
            f"# kaoyan.cn 院校名录，由 build_db.py 自 {CATALOG_URL} 抓取\n"
            f"# 重新抓取: python build_db.py --refresh-catalog\n"
            "# " + "\t".join(CATALOG_HEADER) + "\n"
            + "".join("\t".join("" if r[k] is None else str(r[k]) for k in CATALOG_HEADER) + "\n"
                      for r in rows), encoding="utf-8")
    with CATALOG.open(encoding="utf-8", newline="") as f:
        lines = [line for line in f if not line.startswith("#")]
    rows = []
    for rec in csv.DictReader(lines, delimiter="\t", fieldnames=CATALOG_HEADER):
        for k in ("is_985", "is_211", "is_double_first_class", "is_self_line"):
            rec[k] = _flag(rec[k])
        rec["kaoyan_sid"] = int(rec["kaoyan_sid"])
        rows.append(rec)
    return rows


def load_aliases():
    """[(文件夹缩写, 简称, 类型, 排序)]。"""
    with ALIASES.open(encoding="utf-8", newline="") as f:
        lines = [line for line in f if not line.startswith("#")]
    rows = []
    for rec in csv.DictReader(lines, delimiter="\t", fieldnames=("abbr", "alias", "kind", "priority")):
        if rec["kind"] not in ALIAS_KINDS:
            raise ValueError(f"{ALIASES.name}: 无法识别的简称类型 {rec['kind']!r}（{rec['alias']}）")
        priority = int(rec["priority"]) if rec["priority"].strip() else None
        rows.append((rec["abbr"].strip(), rec["alias"].strip(), rec["kind"], priority))
    return rows


def load_overseas():
    """[(校名, [简称], 英文名, 国家或地区)]。QS 名次只留在文件里说明来源，不入库。"""
    with OVERSEAS.open(encoding="utf-8", newline="") as f:
        lines = [line for line in f if not line.startswith("#")]
    rows = []
    for rec in csv.DictReader(lines, delimiter="\t", fieldnames=("name", "aliases", "name_en", "region", "qs_rank")):
        rows.append((rec["name"].strip(), [a.strip() for a in rec["aliases"].split("/") if a.strip()],
                     rec["name_en"].strip(), rec["region"].strip()))
    return rows


def parse_declare(text):
    """(院校编号或 None, {数据集: 抓取日期或 None})。

    旧格式的抓取日期是整个文件夹共用一行「- 爬取日期：」，新格式每类数据写在自己的那一行里。
    """
    sid = SID.search(text)
    dates, shared = {}, None
    for ln in text.splitlines():
        m = DATE.search(ln)
        if ln.startswith("- 爬取日期"):
            shared = m.group(1) if m else None
        elif ln.startswith(("- 分数线", "- 获取方式")):
            dates["score"] = m.group(1) if m else None
        elif ln.startswith("- 招生专业目录"):
            dates["plan"] = m.group(1) if m else None
    return (int(sid.group(1)) if sid else None), {k: v or shared for k, v in dates.items()}


def _score_row(v, where):
    code, major = (v["代码"] or "").strip(), (v["专业"] or "").strip()
    gran = GRANULARITY.get(len(code))
    if not major or gran is None:
        raise ValueError(f"{where}: 代码 {code!r} 或专业名 {major!r} 不合规")
    return (_text(v.get("行ID")), code, major, gran, _int(v.get("学院ID")), _academy(v.get("学院")),
            _mapped(DEGREE, v["学位"], where, "学位"), None, _text(v.get("研究方向")),
            300 if code[:4] in MANAGEMENT_EXAM else 500,
            _req_int(where, "总分", v["总分"]), _req_int(where, "政治", v["政治"]),
            _req_int(where, "英语", v["英语"]), _req_int(where, "业务课1", v["业务课1"]),
            _req_int(where, "业务课2", v["业务课2"]), _text(v.get("备注")))


def _plan_row(v, where):
    code, major = (v["代码"] or "").strip(), (v["专业"] or "").strip()
    if not code or not major:
        raise ValueError(f"{where}: 代码 {code!r} 或专业名 {major!r} 为空")
    mode = (v["学习方式"] or "").strip()
    return (_text(v.get("行ID")), code, major, _academy(v.get("学院")), _int(v.get("学院ID")),
            _mapped(DEGREE, v["学位"], where, "学位"),
            STUDY_MODE.get(mode) if mode else None,
            _text(v.get("研究方向")), _int(v.get("招生人数")),
            _text(v.get("考试方式")), _text(v.get("考试科目")), _text(v.get("备注")))


def _load_school(con, folder, id_by_sid, id_by_name, log, stats, expect):
    """把一个学校文件夹写入库，返回 school_id。"""
    abbr = folder.name
    md = (folder / "data.md").read_text(encoding="utf-8")
    title = md.splitlines()[0].lstrip("# ").replace(" 考研分数线", "").strip()
    if not title:
        raise ValueError(f"{abbr}/data.md: 首行不是「# <校名> 考研分数线」")
    decl_path = folder / "declare.md"
    sid, dates = parse_declare(decl_path.read_text(encoding="utf-8") if decl_path.is_file() else "")
    school_id = id_by_sid.get(sid, id_by_name.get(title))
    if school_id is None:
        # 名录里没有这所学校：只登记校名和编号，院校属性留空
        log(f"  [!] {abbr}: 院校名录里没有「{title}」（编号 {sid}），院校属性留空")
        school_id = con.execute("INSERT INTO schools (name, kaoyan_sid, abbr) VALUES (?, ?, ?)",
                                (title, sid, abbr)).lastrowid
    else:
        name, taken = con.execute("SELECT name, abbr FROM schools WHERE school_id=?",
                                  (school_id,)).fetchone()
        if name != title:
            raise ValueError(f"{abbr}/data.md: 标题「{title}」与院校名录里的「{name}」不一致")
        if taken:
            raise ValueError(f"{abbr}: 院校编号 {sid} 已被文件夹 {taken} 使用")
        con.execute("UPDATE schools SET abbr=? WHERE school_id=?", (abbr, school_id))
    stats["covered"] += 1

    for tname, header, rows in md2sqlite.parse_tables(md):
        m = SECTION.match(tname)
        if not m:
            raise ValueError(f"{abbr}/data.md: 无法识别的节「{tname}」，应为「## <年份> 分数线」或「## <年份> 招生目录」")
        year, dataset = int(m.group(1)), DATASET[m.group(2)]
        where = f"{abbr}/{year} {dataset}"
        missing = [c for c in REQUIRED[dataset] if c not in header]
        if missing:
            raise ValueError(f"{where}: 表头缺少列 {'、'.join(missing)}")
        raw = root_raw(folder, dataset, year)
        source_id = con.execute(
            "INSERT INTO sources (school_id, dataset, year, site, url, crawled_at, raw_path)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (school_id, dataset, year, SITE,
             f"https://www.kaoyan.cn/school/{sid}/{dataset}" if sid else None,
             dates.get(dataset), raw)).lastrowid

        col = {h: i for i, h in enumerate(header)}
        out, seen = [], set()
        for cells in rows:
            v = {h: cells[i].strip() if i < len(cells) else "" for h, i in col.items()}
            r = _score_row(v, where) if dataset == "score" else _plan_row(v, where)
            if dataset == "score":
                key = (r[1], r[2], r[6], r[5] or "", r[7] or "", r[8] or "") + r[10:]
            else:                                   # 行 ID 和学院 ID 是来源属性，不参与判重
                key = r[1:5] + r[6:]
            if key in seen:
                stats[f"{dataset}_dups"] += 1
                continue
            seen.add(key)
            out.append((school_id, year, source_id) + r)
        sql = INSERT_SCORE if dataset == "score" else INSERT_PLAN
        con.executemany(sql, out)
        con.execute("UPDATE sources SET row_count=? WHERE source_id=?", (len(out), source_id))
        stats[dataset] += len(out)
        expect[(school_id, dataset, year)] = len(out)
    return school_id


def root_raw(folder, dataset, year):
    p = folder.parent / "raw" / folder.name / f"{dataset}_{year}.json"
    return p.relative_to(folder.parent).as_posix() if p.is_file() else None


def _validate(con, expect):
    bad = con.execute("PRAGMA foreign_key_check").fetchall()
    if bad:
        raise ValueError(f"外键检查未通过 {len(bad)} 处，例如 {bad[:3]}")
    if con.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
        raise ValueError("PRAGMA integrity_check 未通过")
    for (school_id, dataset, year), n in expect.items():
        table = "score_lines" if dataset == "score" else "plan_rows"
        got = con.execute(f"SELECT COUNT(*) FROM {table} WHERE school_id=? AND year=?",
                          (school_id, year)).fetchone()[0]
        if got != n:
            raise ValueError(f"行数对不上: school_id={school_id} {dataset} {year}，应有 {n}，实际 {got}")


def build(out, root=HERE, refresh_catalog=False, log=print):
    """建库并原子替换 out，返回统计。任何一步出错都抛异常，且不动原有的 out。"""
    out, root = Path(out), Path(root)
    catalog = load_catalog(refresh_catalog)
    aliases = load_aliases()
    overseas = load_overseas()
    folders = sorted(d for d in root.iterdir() if d.is_dir() and (d / "data.md").is_file())
    if not folders:
        raise FileNotFoundError(f"{root} 下没有 <缩写>/data.md")

    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".tmp")
    tmp.unlink(missing_ok=True)
    stats = {"schools": 0, "covered": 0, "aliases": 0, "overseas": 0, "sources": 0,
             "score": 0, "score_dups": 0, "plan": 0, "plan_dups": 0}
    expect = {}
    con = sqlite3.connect(tmp)
    try:
        con.execute("PRAGMA foreign_keys = ON")
        con.executescript(SCHEMA.read_text(encoding="utf-8"))
        with con:
            for row in catalog:
                row.setdefault("is_overseas", 0)        # kaoyan.cn 名录里的学校先按内地处理，港澳院校下一步改回来
                row["tier"] = _tier(row)
            con.executemany(
                "INSERT INTO schools (name, kaoyan_sid, province, school_type, is_self_line, is_overseas, tier)"
                " VALUES (:name, :kaoyan_sid, :province, :school_type, :is_self_line, :is_overseas, :tier)", catalog)
            id_by_sid = dict(con.execute("SELECT kaoyan_sid, school_id FROM schools"))
            id_by_name = dict(con.execute("SELECT name, school_id FROM schools"))
            ids = {}
            for folder in folders:
                ids[folder.name] = _load_school(con, folder, id_by_sid, id_by_name, log, stats, expect)
            for name, short_names, name_en, region in overseas:
                hit = con.execute("SELECT school_id, abbr FROM schools WHERE name=?", (name,)).fetchone()
                if hit and hit[1] is not None:
                    log(f"  [!] {OVERSEAS.name}: 「{name}」和有数据的院校重名，没有并入")
                    continue
                if hit:      # 名录里已经有这所学校（如港澳高校），只补上境外标记
                    school_id = hit[0]
                    con.execute("UPDATE schools SET is_overseas=1, tier=NULL, province=coalesce(province, ?)"
                                " WHERE school_id=?", (region, school_id))
                else:
                    school_id = con.execute("INSERT INTO schools (name, province, is_overseas)"
                                            " VALUES (?, ?, 1)", (name, region)).lastrowid
                for alias, kind in [(name_en, "english")] + [(a, "common") for a in short_names]:
                    if alias and alias != name:
                        con.execute("INSERT OR IGNORE INTO school_aliases (school_id, alias, alias_kind)"
                                    " VALUES (?, ?, ?)", (school_id, alias, kind))
                stats["overseas"] += 1
            for abbr, alias, kind, priority in aliases:
                if abbr not in ids:
                    raise ValueError(f"{ALIASES.name}: 简称「{alias}」指向的文件夹「{abbr}」没有数据")
                con.execute("INSERT INTO school_aliases (school_id, alias, alias_kind, priority)"
                            " VALUES (?, ?, ?, ?)", (ids[abbr], alias, kind, priority))
            stats["aliases"] = con.execute("SELECT COUNT(*) FROM school_aliases").fetchone()[0]
            stats["schools"] = con.execute("SELECT COUNT(*) FROM schools").fetchone()[0]
            stats["sources"] = con.execute("SELECT COUNT(*) FROM sources").fetchone()[0]
        _validate(con, expect)
        con.close()
        try:
            os.replace(tmp, out)
        except PermissionError:
            raise PermissionError(f"目标库 {out} 正被占用，先停掉正在读它的进程（AstrBot、cli.py）再重建")
    except BaseException:
        con.close()
        tmp.unlink(missing_ok=True)
        raise
    log(f"[done] {out.name}: 院校 {stats['schools']}（有数据 {stats['covered']}，境外 {stats['overseas']}），"
        f"简称 {stats['aliases']}，"
        f"分数线 {stats['score']} 行（重复跳过 {stats['score_dups']}），"
        f"招生目录 {stats['plan']} 行（重复跳过 {stats['plan_dups']}），来源 {stats['sources']}")
    return stats


def main():
    ap = argparse.ArgumentParser(description="按 schema.sql 建 manual.db")
    ap.add_argument("--out", default=str(HERE / "manual.db"), help="目标库，默认本目录 manual.db")
    ap.add_argument("--root", default=str(HERE), help="数据根目录（含 <缩写>/data.md），默认本目录")
    ap.add_argument("--refresh-catalog", action="store_true", help="重新抓取 kaoyan.cn 院校名录")
    args = ap.parse_args()
    try:
        build(Path(args.out), Path(args.root), args.refresh_catalog)
    except (OSError, ValueError, RuntimeError, sqlite3.Error) as e:
        sys.exit(f"[!] 建库失败: {type(e).__name__}: {e}")


if __name__ == "__main__":
    main()
