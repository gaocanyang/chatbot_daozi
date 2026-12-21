# -*- coding: utf-8 -*-
r"""从 AstrBot 数据库导出真实对话 → curated/ 下的 JSONL 草稿(仅供人工筛选)。

用法: python export_astrbot_conversations.py [--min-len 4] [--db 别处\data_v4.db]
输出: curated/astrbot_YYYYMMDD.jsonl, 每行 {"user":..., "assistant":..., "source":..., "ts":...}
数据库默认取仓库内 astrbot/data/data_v4.db (路径相对脚本自身定位, 仓库放在哪都行), 不在那里时用 --db 指定。
注意: 导出的是草稿! 里面混着人格修复前的旧回复和泛泛回答,
      必须人工过一遍再进训练集(README 有筛选清单)。
"""
import argparse
import json
import re
import sqlite3
import urllib.parse
from datetime import datetime
from pathlib import Path

DB = Path(__file__).resolve().parent.parent / "astrbot" / "data" / "data_v4.db"   # 仓库内 AstrBot 运行目录
REMINDER = re.compile(r"\s*<system_reminder>.*?</system_reminder>\s*", re.S)


def ro_uri(path: Path) -> str:
    # 路径里的 # ? % 等字符在 SQLite URI 里有特殊含义, 需转义
    return "file:" + urllib.parse.quote(path.as_posix(), safe="/:") + "?mode=ro"


def clean(content):
    if not isinstance(content, str):
        return None
    text = REMINDER.sub("", content).strip()
    return text or None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--min-len", type=int, default=4, help="过短消息直接丢弃")
    ap.add_argument("--out", default=None)
    ap.add_argument("--db", type=Path, default=DB, help="AstrBot 的 data_v4.db (默认: 仓库内 astrbot/data/)")
    args = ap.parse_args()

    if not args.db.is_file():
        raise SystemExit(f"找不到 {args.db}。仓库不携带 AstrBot 运行目录, 用 --db 指定它的位置。")
    con = sqlite3.connect(ro_uri(args.db), uri=True)
    rows = con.execute(
        "select user_id, content, updated_at from conversations order by updated_at"
    ).fetchall()
    con.close()

    out = Path(args.out) if args.out else (
        Path(__file__).parent / "curated" / f"astrbot_{datetime.now():%Y%m%d}.jsonl"
    )
    out.parent.mkdir(parents=True, exist_ok=True)

    n = 0
    with out.open("w", encoding="utf-8") as f:
        for umo, content, ts in rows:
            try:
                msgs = json.loads(content)
            except (json.JSONDecodeError, TypeError):
                continue
            pending_user = None
            for m in msgs:
                if not isinstance(m, dict):
                    continue
                role = m.get("role")
                if role not in ("user", "assistant"):
                    continue
                c = m.get("content")
                if isinstance(c, list):  # 多段消息拼接
                    c = "\n".join(
                        p.get("text", "") for p in c if isinstance(p, dict)
                    )
                c = clean(c)
                if not c or len(c) < args.min_len:
                    continue
                if role == "user":
                    if pending_user is None:
                        pending_user = c
                else:
                    if pending_user:
                        f.write(json.dumps({
                            "user": pending_user,
                            "assistant": c,
                            "source": f"astrbot:{umo}",
                            "ts": str(ts),
                        }, ensure_ascii=False) + "\n")
                        n += 1
                    pending_user = None
    print(f"导出 {n} 条草稿 → {out}")


if __name__ == "__main__":
    main()
