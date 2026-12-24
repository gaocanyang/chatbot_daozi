# -*- coding: utf-8 -*-
"""kaoyan.cn 院校分数线爬虫（新约定版）。

用法:
    python crawl_score.py --years 2025 2026                 # 全部学校（所有含 data.md 的文件夹）
    python crawl_score.py --school 上海交通大学 --folder SJTU --years 2025 2026
    python crawl_score.py --retry                            # 只重跑 crawl_score_failed.txt 里的学校

约定:
  - 数据落盘为 <folder>/data.md 的「## <year> 分数线」节（管道表格），其它节（如招生目录）原样保留
  - 原始接口响应存档到 raw/<folder>/score_<year>.json
  - 来源声明写在 <folder>/declare.md 的「- 分数线：」行，其它行原样保留
  - 之后用平级的 build_db.py 汇入 manual.db:  python build_db.py
  - 校名 -> 院校编号: declare.md 里有就直接用，否则查 static.kaoyan.cn/json/school/list.json
  - 接口忽略 type 参数且自带 degree_type(1=专业学位, 2=学术学位), 单次请求即可
  - 幂等: 重跑替换同年份的分数线节；接口没返回数据的年份保留原有节
"""
import argparse
import json
import re
import time
import urllib.request
from datetime import datetime
from pathlib import Path

from crawl_plan import rebuild_md, section_order, split_md

STATIC = "https://static.kaoyan.cn"
API = "https://api.kaoyan.cn/h5/school/schoolScore"
DEGREE = {1: "专业学位", 2: "学术学位"}
ROOT = Path(__file__).parent
SLEEP = 1.6
HEADER = ("| 学院 | 专业 | 代码 | 学位 | 总分 | 政治 | 英语 | 业务课1 | 业务课2 | 备注 "
          "| 研究方向 | 学院ID | 行ID |")
SEP = "|" + "---|" * 13
SECTION = re.compile(r"^## (\d{4}) 分数线$")
SID = re.compile(r"school/(\d+)/score")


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


def md_cell(v):
    if v is None:
        return ""
    return str(v).replace("|", "\\|").replace("\n", " ")


def resolve_ids():
    """{校名: 院校编号}，来自全站院校列表。"""
    j = http_json(f"{STATIC}/json/school/list.json")
    out = {}

    def walk(o):
        if isinstance(o, dict):
            n, sid = o.get("name"), (o.get("s_id") or o.get("id"))
            if n and sid and n not in out:
                out[n] = sid
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)

    walk(j)
    return out


def fetch_year(sid, year, raw_dir):
    body = {"school_id": sid, "year": year, "type": 1, "kind": "00", "page": 1}
    j = http_json(API, body)
    if str(j.get("code")) not in ("0000", "None"):
        raise RuntimeError(f"接口返回 code={j.get('code')} message={j.get('message')}")
    rows = {}
    for r in j.get("data") or []:
        rows[r["id"]] = r
    raw_dir.mkdir(parents=True, exist_ok=True)
    (raw_dir / f"score_{year}.json").write_text(json.dumps(j, ensure_ascii=False), encoding="utf-8")
    return list(rows.values())


def render(rows):
    recs = []
    for r in rows:
        academy = (r.get("depart_name") or "").strip()
        if academy in ("不区分院系", ""):
            academy = None
        recs.append((
            academy or "",
            (r.get("name") or "").strip(),
            str(r.get("code") or "").strip(),
            DEGREE.get(r.get("degree_type"), ""),
            num(r.get("total")), num(r.get("politics")), num(r.get("english")),
            num(r.get("special_one")), num(r.get("special_two")),
            str(r.get("note") or "").strip(),
            str(r.get("special_remark") or "").strip(),    # 研究方向
            r.get("depart_id"),                            # 学院 ID
            str(r.get("id") or "").strip(),                # 行 ID
        ))
    recs.sort(key=lambda x: (x[0], x[2], x[1], x[10]))
    return [HEADER, SEP] + ["| " + " | ".join(md_cell(v) for v in rec) + " |" for rec in recs]


def update_declare(out_dir, sid, years):
    f = out_dir / "declare.md"
    if f.is_file():
        keep = [l for l in f.read_text(encoding="utf-8").splitlines()
                if not l.startswith("- 获取方式：") and not l.startswith("- 分数线：")]
    else:
        keep = ["# 数据来源声明", "", "- 本文件夹全部数据来自 https://www.kaoyan.cn （中国考研网）"]
    keep.append(f"- 分数线：院校库分数线数据（school/{sid}/score 页面同源接口），"
                f"年份 {'/'.join(str(y) for y in years)}，爬取日期 {datetime.now().strftime('%Y-%m-%d')}")
    f.write_text("\n".join(keep).strip() + "\n", encoding="utf-8")


def run(school, folder, years, sid=None, log=print):
    years = [int(y) for y in years]
    if sid is None:
        sid = resolve_ids().get(school)
        if not sid:
            raise SystemExit(f"[!] 院校列表里找不到「{school}」")
    log(f"[school] {school} -> id={sid}")

    out_dir = ROOT / folder
    out_dir.mkdir(parents=True, exist_ok=True)
    md_path = out_dir / "data.md"
    if md_path.is_file():
        head, sections = split_md(md_path.read_text(encoding="utf-8"))
    else:
        head, sections = [f"# {school} 考研分数线"], []

    fresh, total = {}, 0
    for year in years:
        rows = fetch_year(sid, year, ROOT / "raw" / folder)
        time.sleep(SLEEP)
        if not rows:
            log(f"  [{year}] 接口返回 0 行" + ("，保留原有节" if any(
                (m := SECTION.match(s[0])) and int(m.group(1)) == year for s in sections) else ""))
            continue
        fresh[year] = [f"## {year} 分数线", render(rows)]
        total += len(rows)
        log(f"  [{year}] {len(rows)} 行")

    sections = [s for s in sections if not ((m := SECTION.match(s[0])) and int(m.group(1)) in fresh)]
    sections += list(fresh.values())
    sections.sort(key=section_order)
    md_path.write_text(rebuild_md(head, sections), encoding="utf-8")
    update_declare(out_dir, sid, years)
    log(f"[done] {folder}: {total} 行 -> data.md（分数线节已更新，其它节保留）")
    return total


def main():
    ap = argparse.ArgumentParser(description="kaoyan.cn 院校分数线爬虫")
    ap.add_argument("--school", help="院校全称（单校模式）")
    ap.add_argument("--folder", help="数据文件夹名(缩写), 如 SJTU（单校模式）")
    ap.add_argument("--years", nargs="+", type=int, default=[2025, 2026])
    ap.add_argument("--retry", action="store_true", help="只重跑 crawl_score_failed.txt 里的学校")
    args = ap.parse_args()

    if args.school or args.folder:
        if not (args.school and args.folder):
            ap.error("--school 和 --folder 必须一起给")
        run(args.school, args.folder, args.years)
        return

    fail_file = ROOT / "crawl_score_failed.txt"
    folders = sorted(d for d in ROOT.iterdir()
                     if d.is_dir() and (d / "data.md").is_file())
    if args.retry:
        names = set(fail_file.read_text(encoding="utf-8").split()) if fail_file.exists() else set()
        folders = [d for d in folders if d.name in names]
    if not folders:
        raise SystemExit("[!] 没有匹配的学校文件夹（单校请用 --school 和 --folder）")

    log = lambda s: print(s, flush=True)
    log(f"[score] {len(folders)} 校, 年份 {args.years}, 每请求间隔 {SLEEP}s")
    ids = None
    t0 = time.time()
    grand, failed = 0, []
    for i, folder in enumerate(folders, 1):
        school = (folder / "data.md").read_text(encoding="utf-8").splitlines()[0] \
            .lstrip("# ").replace(" 考研分数线", "").strip()
        declare = folder / "declare.md"
        m = SID.search(declare.read_text(encoding="utf-8")) if declare.is_file() else None
        sid = int(m.group(1)) if m else None
        log(f"[{i}/{len(folders)}] {folder.name} {school} sid={sid}")
        try:
            if sid is None:
                ids = ids or resolve_ids()
                sid = ids.get(school)
                if not sid:
                    raise LookupError("校名映射不到 sid")
            grand += run(school, folder.name, args.years, sid, log)
        except Exception as e:
            failed.append(folder.name)
            log(f"    [!] 失败: {type(e).__name__}: {e}")
        if i % 10 == 0:
            log(f"    ... {i}/{len(folders)}, {time.time() - t0:.0f}s")

    if failed:
        fail_file.write_text("\n".join(failed) + "\n", encoding="utf-8")
        log(f"[done] 共 {grand} 行, 失败 {len(failed)} 校: {' '.join(failed)}")
        log("       重跑: python crawl_score.py --retry")
    else:
        if fail_file.exists():
            fail_file.unlink()
        log(f"[done] 共 {grand} 行, 全部成功, 用时 {time.time() - t0:.0f}s")


if __name__ == "__main__":
    main()
