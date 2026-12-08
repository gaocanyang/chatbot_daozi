# -*- coding: utf-8 -*-
"""Markdown 管道表格 → SQLite 转换器（database 层通用工具，与 crawler 平级）。

两种用法:

一、约定扫描（无参数或 --only）:
    python md2sqlite.py               # 扫 <本目录>/*/data.md, 全部汇入 manual.db
    python md2sqlite.py --only SJTU   # 只处理 SJTU/data.md
    表名自动加文件夹前缀: SJTU/data.md 里的「## 电院」表 -> SJTU_电院
    目标库: 本目录下 manual.db

二、单文件模式（老用法不变）:
    python md2sqlite.py --md 数据.md --db out.db [--table 表名] [--types 列:TEXT] [--drop]

规则:
  - 表名取"最近的上一级标题", 无标题则 table_1/2/...; 扫描模式强制加文件夹前缀
  - 单元格清洗: **加粗** / `代码` / [链接](url) -> 纯文字
  - 类型推断: 全整数->INTEGER, 全小数->REAL, 其余 TEXT; "53人"这类带单位的按 TEXT
  - 重复运行报"表已存在", 用 --drop 覆盖; 专业代码等前导零列记得 --types 列名:TEXT
"""
import argparse
import re
import sqlite3
import sys
from pathlib import Path

HERE = Path(__file__).parent
CLEAN_PATTERNS = [
    (re.compile(r"\[([^\]]+)\]\([^)]*\)"), r"\1"),
    (re.compile(r"\*\*(.+?)\*\*"), r"\1"),
    (re.compile(r"`([^`]*)`"), r"\1"),
]
HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*$")


def clean_cell(s: str) -> str:
    s = s.strip()
    for pat, rep in CLEAN_PATTERNS:
        s = pat.sub(rep, s)
    return s.strip()


def split_row(line: str) -> list:
    line = line.strip()
    if line.startswith("|"):
        line = line[1:]
    if line.endswith("|"):
        line = line[:-1]
    return [clean_cell(c) for c in line.split("|")]


def is_separator(cells: list) -> bool:
    return bool(cells) and all(c and set(c) <= set("-: ") for c in cells)


def safe_name(name: str, fallback: str) -> str:
    name = re.sub(r"[^\w\u4e00-\u9fff]+", "_", name).strip("_")[:60]
    return name or fallback


def parse_tables(md_text: str):
    tables, current, cur_name = [], None, "table_1"
    for line in md_text.splitlines():
        m = HEADING.match(line)
        if m:
            if current:
                tables.append((cur_name, *current))
                cur_name = f"table_{len(tables) + 1}"
            cur_name = safe_name(m.group(2), cur_name)
            current = None
            continue
        if "|" in line and line.strip().startswith("|"):
            cells = split_row(line)
            if current is None:
                current = (cells, [])
            elif is_separator(cells):
                continue
            else:
                current[1].append(cells)
        elif current:
            tables.append((cur_name, *current))
            cur_name = f"table_{len(tables) + 1}"
            current = None
    if current:
        tables.append((cur_name, *current))
    return tables


def infer_types(header: list, rows: list) -> list:
    def int_like(v: str) -> bool:
        # 前导零的数字串(如专业代码 0854)按文本处理, 防止吃零
        return v.isdigit() and (v == "0" or not v.startswith("0"))

    def has_leading_zero(vals: list) -> bool:
        return any(v.isdigit() and v != "0" and v.startswith("0") for v in vals)

    types = []
    for i in range(len(header)):
        vals = [r[i] for r in rows if i < len(r) and r[i] != ""]
        if not vals:
            types.append("TEXT")
            continue
        if all(int_like(v) for v in vals):
            types.append("INTEGER")
        else:
            try:
                [float(v) for v in vals]
                # 能转浮点但含前导零数字串的, 仍强制 TEXT(如 "01")
                types.append("REAL" if not has_leading_zero(vals) else "TEXT")
            except ValueError:
                types.append("TEXT")
    return types


def convert_value(v: str, sql_type: str):
    if v == "":
        return None
    try:
        if sql_type == "INTEGER":
            return int(v)
        if sql_type == "REAL":
            return float(v)
    except ValueError:
        pass
    return v


def write_tables(db_path: Path, tables, drop: bool, forced: dict, prefix: str = ""):
    con = sqlite3.connect(db_path)
    total = 0
    for name, header, rows in tables:
        if prefix:
            name = f"{prefix}_{name}"
        rows = [(r + [""] * len(header))[: len(header)] for r in rows]
        types = [forced.get(h) or t for h, t in zip(header, infer_types(header, rows))]
        cols_sql = ", ".join(f'"{h}" {t}' for h, t in zip(header, types))
        try:
            con.execute(f'CREATE TABLE "{name}" ({cols_sql})')
        except sqlite3.OperationalError as e:
            if "exists" in str(e):
                if drop:
                    con.execute(f'DROP TABLE "{name}"')
                    con.execute(f'CREATE TABLE "{name}" ({cols_sql})')
                else:
                    print(f"[跳过] 表 {name} 已存在(用 --drop 覆盖)")
                    continue
            else:
                raise
        placeholders = ",".join("?" * len(header))
        data = [tuple(convert_value(v, t) for v, t in zip(r, types)) for r in rows]
        with con:
            con.executemany(f'INSERT INTO "{name}" VALUES ({placeholders})', data)
        total += len(data)
        print(f"[ok] {name}: {len(data)} 行, 类型 {dict(zip(header, types))}")
    con.close()
    return total


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--md", help="单文件模式: 指定 md 文件")
    ap.add_argument("--db", help="单文件模式: 指定目标库")
    ap.add_argument("--table", help="单文件模式: 自定义表名")
    ap.add_argument("--types", help="强制类型, 如 分数线:INTEGER,代码:TEXT")
    ap.add_argument("--only", help="扫描模式: 只处理指定文件夹(如 SJTU)")
    ap.add_argument("--root", default=str(HERE), help="扫描根目录(默认脚本所在目录)")
    ap.add_argument("--drop", action="store_true", help="表已存在时先删")
    args = ap.parse_args()

    forced = {}
    if args.types:
        for pair in args.types.split(","):
            col, _, typ = pair.partition(":")
            forced[col.strip()] = typ.strip().upper()

    # ---- 单文件模式 ----
    if args.md:
        tables = parse_tables(Path(args.md).read_text(encoding="utf-8"))
        if not tables:
            sys.exit("[!] 没找到管道表格")
        if args.table and len(tables) == 1:
            tables[0] = (safe_name(args.table, "table_1"), *tables[0][1:])
        n = write_tables(Path(args.db or HERE / "manual.db"), tables, args.drop, forced)
        print(f"[done] 共 {n} 行 -> {args.db}")
        return

    # ---- 约定扫描模式 ----
    root = Path(args.root)
    targets = sorted(
        d for d in root.iterdir() if d.is_dir() and (d / "data.md").exists()
    )
    if args.only:
        targets = [d for d in targets if d.name == args.only]
    if not targets:
        sys.exit(f"[!] {root} 下没找到任何 */data.md（约定：每个学校文件夹放一个 data.md）")
    manual_db = root / "manual.db"
    grand = 0
    for d in targets:
        tables = parse_tables((d / "data.md").read_text(encoding="utf-8"))
        if not tables:
            print(f"[空] {d.name}/data.md 没有表格")
            continue
        print(f"== {d.name}/data.md ({len(tables)} 个表)")
        grand += write_tables(manual_db, tables, args.drop, forced, prefix=d.name)
    print(f"[done] 共 {grand} 行, {len(targets)} 个文件夹 -> {manual_db}")


if __name__ == "__main__":
    main()
