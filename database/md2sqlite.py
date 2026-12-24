# -*- coding: utf-8 -*-
"""Markdown 管道表格 → SQLite 转换器（database 层的通用小工具）。

用法:
    python md2sqlite.py --md 数据.md [--db out.db] [--table 表名] [--types 列:TEXT] [--drop]

把任意 Markdown 文件里的管道表格原样转成 SQLite 表，目标库默认是同目录下的同名 .db。
各校 data.md 汇入 manual.db 不走这里，用 build_db.py（按 schema.sql 建表），它复用本文件的 parse_tables()。

规则:
  - 表名取"最近的上一级标题", 无标题则 table_1/2/...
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
    ap = argparse.ArgumentParser(description="把 Markdown 文件里的管道表格转成 SQLite 表")
    ap.add_argument("--md", required=True, help="Markdown 文件")
    ap.add_argument("--db", help="目标库，默认与 md 文件同名的 .db")
    ap.add_argument("--table", help="只有一个表时，自定义表名")
    ap.add_argument("--types", help="强制类型, 如 分数线:INTEGER,代码:TEXT")
    ap.add_argument("--drop", action="store_true", help="表已存在时先删")
    args = ap.parse_args()

    forced = {}
    if args.types:
        for pair in args.types.split(","):
            col, _, typ = pair.partition(":")
            forced[col.strip()] = typ.strip().upper()

    tables = parse_tables(Path(args.md).read_text(encoding="utf-8"))
    if not tables:
        sys.exit("[!] 没找到管道表格")
    if args.table and len(tables) == 1:
        tables[0] = (safe_name(args.table, "table_1"), *tables[0][1:])
    db = Path(args.db) if args.db else Path(args.md).with_suffix(".db")
    n = write_tables(db, tables, args.drop, forced)
    print(f"[done] 共 {n} 行 -> {db}")


if __name__ == "__main__":
    main()
