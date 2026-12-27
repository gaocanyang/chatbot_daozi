# -*- coding: utf-8 -*-
r"""合成最终 SFT 数据集: {"messages": [system, user, assistant]}。

用法示例:
  python build_dataset.py                          # zxf + synth + curated 全部来源
  python build_dataset.py --source synth_v1.jsonl  # 只用其中一份
  python build_dataset.py --system-file short.txt  # 换短人格时用
  python build_dataset.py --db 别处\data_v4.db     # AstrBot 运行目录不在仓库里时

system 提示词默认从 AstrBot 数据库的 daozi 人格实时读取,
以后人格改版后重新跑一遍本脚本即可同步, 不用动数据本身。
所有路径都相对脚本自身位置定位, 仓库放在哪个目录都行。
"""
import argparse
import json
import random
import sqlite3
import urllib.parse
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent                                   # 仓库根目录
DB = ROOT / "astrbot" / "data" / "data_v4.db"        # 仓库内 AstrBot 运行目录的数据库, 在别处时用 --db
MODELFILE = ROOT / "Modelfile14.txt"


def ro_uri(path: Path) -> str:
    # 路径里的 # ? % 等字符在 SQLite URI 里有特殊含义, 需转义
    return "file:" + urllib.parse.quote(path.as_posix(), safe="/:") + "?mode=ro"


def persona_from_db(db: Path):
    if not db.is_file():
        raise SystemExit(f"找不到 {db}。仓库不携带 AstrBot 运行目录: "
                         "运行目录在别处时用 --db 指定, 或改用 --system modelfile。")
    con = sqlite3.connect(ro_uri(db), uri=True)
    row = con.execute(
        "select system_prompt from personas where persona_id='daozi'"
    ).fetchone()
    con.close()
    if not row:
        raise SystemExit("数据库里找不到 daozi 人格")
    return row[0]


def persona_from_modelfile(modelfile: Path):
    txt = modelfile.read_text(encoding="utf-8")
    start = txt.index('SYSTEM """') + len('SYSTEM """')
    return txt[start : txt.index('"""', start)].strip()


def load_sources(patterns):
    files = []
    for p in patterns:
        files.extend(sorted(HERE.glob(p)))
    seen_files, uniq = set(), []
    for f in files:
        if f not in seen_files:
            seen_files.add(f)
            uniq.append(f)
    samples, skipped = [], 0
    for f in uniq:
        for i, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
            line = line.strip()
            if not line:
                continue
            try:
                d = json.loads(line)
            except json.JSONDecodeError:
                print(f"[跳过] {f.name}:{i} JSON 格式错误")
                skipped += 1
                continue
            if not (d.get("user") and d.get("assistant")):
                continue
            if d.get("rejected"):
                skipped += 1
                continue
            samples.append(d)
    return samples, skipped, uniq


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", nargs="+",
                    default=["zxf_v1.jsonl", "synth_v1.jsonl", "curated/**/*.jsonl"],
                    help="相对本目录的 glob 模式; 按顺序去重, 排在前面的优先。"
                         "seed_v1.jsonl 是验收试卷的题目, 不要放进训练来源")
    ap.add_argument("--out", default="sft_v1.jsonl")
    ap.add_argument("--system", default="db", choices=["db", "modelfile"])
    ap.add_argument("--system-file", default=None, help="从文件读 system, 优先级最高")
    ap.add_argument("--db", type=Path, default=DB, help="AstrBot 的 data_v4.db (默认: 仓库内 astrbot/data/)")
    ap.add_argument("--modelfile", type=Path, default=MODELFILE, help="--system modelfile 时读取的 Modelfile")
    ap.add_argument("--seed", type=int, default=42)
    args = ap.parse_args()

    system = None
    if args.system_file:
        system = Path(args.system_file).read_text(encoding="utf-8").strip()
    elif args.system == "db":
        system = persona_from_db(args.db)
    else:
        system = persona_from_modelfile(args.modelfile)

    samples, skipped, files = load_sources(args.source)

    # 按问题去重(排在前面的来源优先)
    seen_q, deduped = set(), []
    for d in samples:
        key = d["user"].strip()
        if key in seen_q:
            continue
        seen_q.add(key)
        deduped.append(d)

    rng = random.Random(args.seed)
    rng.shuffle(deduped)

    out = HERE / args.out
    with out.open("w", encoding="utf-8") as f:
        for d in deduped:
            f.write(json.dumps({
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": d["user"]},
                    {"role": "assistant", "content": d["assistant"]},
                ]
            }, ensure_ascii=False) + "\n")

    u_lens = [len(d["user"]) for d in deduped]
    a_lens = [len(d["assistant"]) for d in deduped]
    print(f"来源文件: {[f.name for f in files]}")
    print(f"样本 {len(deduped)} 条(去重丢弃 {len(samples)-len(deduped)}, 无效 {skipped}) → {out}")
    print(f"问题长度 平均{sum(u_lens)//max(1,len(u_lens))} / 最长{max(u_lens, default=0)} 字"
          f" | 回答长度 平均{sum(a_lens)//max(1,len(a_lens))} / 最长{max(a_lens, default=0)} 字"
          f" | system {len(system)} 字")


if __name__ == "__main__":
    main()
