# -*- coding: utf-8 -*-
"""删掉某一年的某一类数据：data.md 里对应的节、raw/ 下对应的原始响应，并改掉 declare.md 里的年份列表。之后要重建库。

用法:
    python drop_year.py --dataset score --year 2025      # 删掉 2025 年分数线
    python drop_year.py --dataset plan  --year 2026      # 删掉 2026 年招生目录

删掉以后爬虫默认不会再抓它：crawl_score.py 默认只抓 2026 年，crawl_plan.py 默认抓 2026、2027 年。
"""
import argparse
import re
from pathlib import Path

from crawl_plan import rebuild_md, split_md

ROOT = Path(__file__).parent
KIND = {"score": "分数线", "plan": "招生目录"}
LINE = {"score": "- 分数线：", "plan": "- 招生专业目录："}
YEARS = re.compile(r"年份 \d{4}(?:/\d{4})*")


def _fix_declare(path, dataset, years):
    """declare.md 里那一行写着「年份 2025/2026」，改成还留着的年份。"""
    if not path.is_file():
        return
    lines = []
    for ln in path.read_text(encoding="utf-8").splitlines():
        if ln.startswith(LINE[dataset]) and YEARS.search(ln):
            ln = YEARS.sub("年份 " + "/".join(map(str, years)) if years else "", ln).replace("，，", "，")
        lines.append(ln)
    path.write_text("\n".join(lines).strip() + "\n", encoding="utf-8")


def drop(root, dataset, year, log=print):
    heading = re.compile(rf"^## (\d{{4}}) {KIND[dataset]}$")
    files = raws = 0
    for folder in sorted(d for d in root.iterdir() if d.is_dir() and (d / "data.md").is_file()):
        md = folder / "data.md"
        head, sections = split_md(md.read_text(encoding="utf-8"))
        years = [int(m.group(1)) for s in sections if (m := heading.match(s[0]))]
        if year in years:
            keep = [s for s in sections if not ((m := heading.match(s[0])) and int(m.group(1)) == year)]
            md.write_text(rebuild_md(head, keep), encoding="utf-8")
            files += 1
        raw = root / "raw" / folder.name / f"{dataset}_{year}.json"
        if raw.is_file():
            raw.unlink()
            raws += 1
        _fix_declare(folder / "declare.md", dataset, [y for y in years if y != year])
    log(f"[done] {dataset} {year}: 改了 {files} 个 data.md，删了 {raws} 个原始响应。"
        f"接着运行 python build_db.py 重建库")


def main():
    ap = argparse.ArgumentParser(description="删掉某一年的某一类数据")
    ap.add_argument("--dataset", required=True, choices=sorted(KIND))
    ap.add_argument("--year", required=True, type=int)
    ap.add_argument("--root", default=str(ROOT), help="数据根目录，默认本目录")
    args = ap.parse_args()
    drop(Path(args.root), args.dataset, args.year)


if __name__ == "__main__":
    main()
