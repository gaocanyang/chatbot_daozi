# -*- coding: utf-8 -*-
"""kaoyan.cn 院校分数线爬虫（新约定版）。

用法:
    python crawl_score.py --school 上海交通大学 --folder SJTU --years 2025 2026

约定:
  - 数据落盘为 <folder>/data.md（按年份分节的管道表格）+ <folder>/declare.md（来源声明）
  - 之后用平级的 md2sqlite.py 汇入 manual.db:  python md2sqlite.py --drop
  - 校名 -> 院校编号 自动解析（static.kaoyan.cn/json/school/list.json, 全站1108所）
  - 接口忽略 type 参数且自带 degree_type(1=专业学位, 2=学术学位), 单次请求即可
  - 幂等: 重跑直接覆盖生成 data.md / declare.md
"""
import argparse
import json
import time
import urllib.request
from datetime import datetime
from pathlib import Path

STATIC = "https://static.kaoyan.cn"
API = "https://api.kaoyan.cn/h5/school/schoolScore"
DEGREE = {1: "专业学位", 2: "学术学位"}
ROOT = Path(__file__).parent


def http_json(url, body=None):
    headers = {"User-Agent": "Mozilla/5.0"}
    if body is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(body).encode()
    req = urllib.request.Request(url, body, headers)
    return json.loads(urllib.request.urlopen(req, timeout=30).read())


def num(x):
    if x is None or x == "":
        return None
    try:
        return int(float(x))
    except (TypeError, ValueError):
        return None


def resolve_school_id(name):
    j = http_json(f"{STATIC}/json/school/list.json")

    def walk(o):
        if isinstance(o, dict):
            if o.get("name") == name and (o.get("s_id") or o.get("id")):
                return o.get("s_id") or o.get("id")
            for v in o.values():
                r = walk(v)
                if r:
                    return r
        elif isinstance(o, list):
            for v in o:
                r = walk(v)
                if r:
                    return r

    sid = walk(j)
    if not sid:
        raise SystemExit(f"[!] 院校列表里找不到「{name}」")
    return sid


def fetch_year(sid, year):
    body = {"school_id": sid, "year": year, "type": 1, "kind": "00", "page": 1}
    j = http_json(API, body)
    rows = {}
    for r in j.get("data") or []:
        rows[r["id"]] = r
    return list(rows.values())


def md_cell(v):
    if v is None:
        return ""
    return str(v).replace("|", "\\|").replace("\n", " ")


def run(school, folder, years, sid=None, log=print):
    if sid is None:
        sid = resolve_school_id(school)
    log(f"[school] {school} -> id={sid}")

    out_dir = ROOT / folder
    out_dir.mkdir(parents=True, exist_ok=True)

    sections, total = [], 0
    for year in years:
        rows = fetch_year(sid, year)
        log(f"  [{year}] 接口返回 {len(rows)} 行(已按id去重)")
        time.sleep(1.6)
        if not rows:
            continue
        recs = []
        for r in rows:
            academy = (r.get("depart_name") or "").strip()
            if academy in ("不区分院系", ""):
                academy = None
            recs.append((
                academy or "",
                (r.get("name") or "").strip(),
                (str(r.get("code") or "").strip()),
                DEGREE.get(r.get("degree_type"), ""),
                num(r.get("total")), num(r.get("politics")), num(r.get("english")),
                num(r.get("special_one")), num(r.get("special_two")),
                (str(r.get("note")).strip() if r.get("note") else ""),
            ))
        recs.sort(key=lambda x: (x[0], x[2], x[1]))
        lines = [f"## {year} 分数线", "",
                 "| 学院 | 专业 | 代码 | 学位 | 总分 | 政治 | 英语 | 业务课1 | 业务课2 | 备注 |",
                 "|---|---|---|---|---|---|---|---|---|---|"]
        for rec in recs:
            lines.append("| " + " | ".join(md_cell(v) for v in rec) + " |")
        sections.append("\n".join(lines))
        total += len(recs)

    data_md = out_dir / "data.md"
    data_md.write_text(
        f"# {school} 考研分数线\n\n" + "\n\n".join(sections) + "\n",
        encoding="utf-8",
    )
    today = datetime.now().strftime("%Y-%m-%d")
    (out_dir / "declare.md").write_text(
        f"# 数据来源声明\n\n"
        f"- 本文件夹全部数据来自 https://www.kaoyan.cn （中国考研网）\n"
        f"- 爬取日期：{today}\n"
        f"- 获取方式：院校库分数线数据（school/{sid}/score 页面同源接口），"
        f"按学校编号与年份（{years[0]}、{years[-1]}）查询\n",
        encoding="utf-8",
    )
    log(f"[done] {folder}: {total} 行 -> {data_md.name} + declare.md")
    return total


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--school", required=True, help="院校全称")
    ap.add_argument("--folder", required=True, help="数据文件夹名(缩写), 如 SJTU")
    ap.add_argument("--years", nargs="+", type=int, default=[2025, 2026])
    args = ap.parse_args()
    run(args.school, args.folder, args.years)


if __name__ == "__main__":
    main()
