# -*- coding: utf-8 -*-
"""把表结构说明写进 README：每张表的列、类型、约束、含义，以及主键、外键、索引和行数。

用法:
    python schema_doc.py            # 读 schema.sql 和 manual.db，替换 README 里 <!-- schema:begin --> 与 <!-- schema:end --> 之间的内容
    python schema_doc.py --print    # 只打印，不改 README

来源只有两处：schema.sql（列、含义、索引）和当前的 manual.db（行数）。README 那一段不要手改；
test_build_db.py 会检查两者一致，表结构或数据变了而没重新生成，测试会失败。
"""
import argparse
import collections
import re
import sqlite3
import sys
from pathlib import Path

HERE = Path(__file__).parent
README = HERE.parent / "README.md"
BEGIN, END = "<!-- schema:begin -->", "<!-- schema:end -->"
TABLE = re.compile(r"CREATE TABLE (\w+) \(\n(.*?)\n\);", re.S)
INDEX = re.compile(r"CREATE (UNIQUE )?INDEX (\w+) ON (\w+)\s*\((.*?)\)(?:\s+WHERE (.*?))?\s*;", re.S)
COLUMN = re.compile(r"^([a-z][a-z0-9_]*)\s+(INTEGER|TEXT)\b")


def _constraints(name, definition):
    """把列定义里的约束翻成短语。"""
    out = []
    if "PRIMARY KEY" in definition:
        out.append("主键")
    if "NOT NULL" in definition:
        out.append("非空")
    if re.search(r"\bUNIQUE\b", definition):
        out.append("唯一")
    if re.search(r"REFERENCES \w+\(\w+\)", definition):
        out.append("外键")
    check = re.search(r"CHECK \((.*)\)\s*$", definition)
    if check:
        c = check.group(1)
        values = re.fullmatch(rf"{name} IN \((.*)\)", c)
        between = re.fullmatch(rf"{name}\s+BETWEEN (\d+) AND (\d+)", c)
        floor = re.fullmatch(rf"{name}\s*>=\s*(\d+)", c)
        if values:
            out.append("取 " + "、".join(v.strip().strip("'") for v in values.group(1).split(",")))
        elif between:
            out.append(f"{between.group(1)}–{between.group(2)}")
        elif floor:
            out.append("≥ " + floor.group(1))
        else:
            out.append("格式见 schema.sql")
    return out


def parse(schema_text):
    """-> (表的信息, 索引)。

    表的信息是有序列表：[(表名, 表注释, [(列名, 类型, 含义, [约束短语], 外键目标或 None)], [表级约束])]。
    """
    tables = []
    for m in TABLE.finditer(schema_text):
        name, body = m.group(1), m.group(2)
        comment, cols, uniques, cur = [], [], [], None
        for ln in body.split("\n"):
            s = ln.strip()
            if ln.startswith("    --"):
                if not cols:
                    comment.append(s[2:].strip())
            elif COLUMN.match(s):
                cur = [s]
                cols.append(cur)
            elif ln.startswith("        ") and cur is not None:
                cur.append(s)                       # 一个列定义写在多行里
            elif s:
                uniques.append(s.partition(" -- ")[0].strip().rstrip(","))
        columns = []
        for col in cols:
            definition, _, note = " ".join(col).partition(" -- ")
            definition = definition.strip().rstrip(",")
            cm = COLUMN.match(definition)
            ref = re.search(r"REFERENCES (\w+)\((\w+)\)", definition)
            columns.append((cm.group(1), cm.group(2), note.strip(), _constraints(cm.group(1), definition),
                            f"{ref.group(1)}.{ref.group(2)}" if ref else None))
        tables.append((name, " ".join(comment), columns, uniques))
    indexes = collections.defaultdict(list)
    for m in INDEX.finditer(schema_text):
        indexes[m.group(3)].append((m.group(2), bool(m.group(1)),
                                    re.sub(r"\s+", " ", m.group(4)).strip(), (m.group(5) or "").strip()))
    return tables, indexes


def _esc(s):
    return s.replace("|", "\\|")


def render(db_path=HERE / "manual.db", schema_path=HERE / "schema.sql"):
    """生成 README 里那一段的正文（不含标记行）。"""
    tables, indexes = parse(Path(schema_path).read_text(encoding="utf-8"))
    con = sqlite3.connect(f"file:{Path(db_path).as_posix()}?mode=ro", uri=True)
    try:
        counts = {t[0]: con.execute(f"SELECT COUNT(*) FROM {t[0]}").fetchone()[0] for t in tables}
        total = sum(counts.values())
    finally:
        con.close()

    pk = lambda columns: next(c[0] for c in columns if "主键" in c[3])
    fks = lambda columns: [(c[0], c[4]) for c in columns if c[4]]

    out = [f"由 `database/schema_doc.py` 按 `schema.sql` 和当前的 `manual.db` 生成，不要手改；"
           f"表结构或数据变了就重新生成。\n",
           f"`manual.db` 共 {len(tables)} 张表、{total:,} 行数据。主键都是自增编号，外键列与被引用表的主键同名。\n"]
    out.append("| 表 | 行数 | 主键 | 外键 | 是什么 |")
    out.append("|---|---|---|---|---|")
    for name, comment, columns, _ in tables:
        f = "；".join(f"`{col}` → `{target}`" for col, target in fks(columns)) or "无"
        out.append(f"| `{name}` | {counts[name]:,} | `{pk(columns)}` | {_esc(f)} | {_esc(comment.split('：')[0])} |")
    relations = sorted({(target.split(".")[0], name) for name, _, columns, _ in tables for _, target in fks(columns)})
    if relations:
        out.append("\n表之间的关系（一对多）：\n")
        for parent, child in relations:
            out.append(f"- `{parent}` 1─n `{child}`")
    for name, comment, columns, uniques in tables:
        out.append(f"\n#### `{name}`\n")
        out.append(f"{_esc(comment)}。共 {counts[name]:,} 行。\n")
        head = f"主键 `{pk(columns)}`。"
        f = fks(columns)
        head += ("外键：" + "；".join(f"`{col}` → `{target}`" for col, target in f) + "。") if f else "没有外键。"
        if uniques:
            head += "表级唯一约束：" + "；".join(f"`{u}`" for u in uniques) + "。"
        out.append(head + "\n")
        out.append("| 列 | 类型 | 约束 | 含义 |")
        out.append("|---|---|---|---|")
        for col, type_, note, cons, _ in columns:
            out.append(f"| `{col}` | {type_} | {_esc('，'.join(cons)) or '—'} | {_esc(note) or '—'} |")
        if indexes.get(name):
            out.append("\n索引：\n")
            for iname, unique, cols, where in indexes[name]:
                line = f"- `{iname}`（{'唯一' if unique else '普通'}）：({cols})"
                if where:
                    line += f"，只对 `{_esc(where)}` 的行生效"
                out.append(line)
    return "\n".join(out) + "\n"


def update_readme(text, block):
    """把 README 里两个标记之间的内容换成 block，返回新的 README 文本。"""
    if BEGIN not in text or END not in text:
        raise ValueError(f"README 里找不到 {BEGIN} / {END}")
    eol = "\r\n" if "\r\n" in text else "\n"
    head, rest = text.split(BEGIN, 1)
    return head + BEGIN + eol + block.replace("\n", eol) + END + rest.split(END, 1)[1]


def main():
    ap = argparse.ArgumentParser(description="按 schema.sql 和 manual.db 生成 README 的表结构说明")
    ap.add_argument("--print", action="store_true", help="只打印，不改 README")
    args = ap.parse_args()
    try:
        block = render()
        if args.print:
            print(block)
            return
        README.write_text(update_readme(README.read_text(encoding="utf-8"), block),
                          encoding="utf-8", newline="")
        print(f"[done] 已更新 README 的表结构说明（{BEGIN} 与 {END} 之间）")
    except (OSError, sqlite3.Error, ValueError) as e:
        sys.exit(f"[!] 生成失败: {type(e).__name__}: {e}")


if __name__ == "__main__":
    main()
