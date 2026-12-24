# -*- coding: utf-8 -*-
"""kaoyan.cn 招生专业目录爬虫（追加版，不覆盖分数线）。

用法:
    python crawl_plan.py                     # 全部学校, 2026 2027
    python crawl_plan.py --only SJTU         # 单校/多校
    python crawl_plan.py --years 2027        # 指定年份
    python crawl_plan.py --retry             # 只重跑 crawl_plan_failed.txt 里的学校

约定:
  - 读取现有 <folder>/data.md, 只替换「## <year> 招生目录」节, 分数线节原样保留
  - 原始接口响应存档到 raw/<folder>/plan_<year>.json
  - 来源声明写在 <folder>/declare.md 的「- 招生专业目录：」行, 其它行原样保留
  - 幂等: 重跑替换同名节; 接口没返回数据的年份保留原有节
  - 招生人数为专业总数, 同专业多方向重复出现, 不可相加
"""
import argparse
import json
import re
import time
import urllib.request
from datetime import datetime
from pathlib import Path

STATIC = "https://static.kaoyan.cn"
API = "https://api.kaoyan.cn/h5/school/planList"
ROOT = Path(__file__).parent
SLEEP = 1.6
HEADER = ("| 学院 | 专业 | 代码 | 学位 | 学习方式 | 研究方向 | 招生人数 | 考试科目 | 备注 "
          "| 考试方式 | 学院ID | 行ID |")
SEP = "|" + "---|" * 12
NOTE = ("注：招生人数为专业招生总数，非方向人数；同专业多个方向重复列出，人数不可相加。"
        "人数 0 表示未公布或仅招推免，原样保留。")
PLAN_HEADING = re.compile(r"^## (\d{4}) 招生目录$")
YEAR = re.compile(r"^## (\d{4}) ")


def section_order(section):
    """data.md 里的节：「分数线」排在「招生目录」前面，各自按年份。"""
    m = YEAR.match(section[0])
    return (0 if section[0].endswith("分数线") else 1, int(m.group(1)) if m else 0)


def http_json(url, body=None):
    headers = {"User-Agent": "Mozilla/5.0"}
    if body is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(body).encode()
    req = urllib.request.Request(url, body, headers)
    return json.loads(urllib.request.urlopen(req, timeout=60).read())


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
    return str(v).replace("|", "\\|").replace("\n", " ").strip()


def exam_text(v):
    s = str(v or "")
    s = re.sub(r"<br\s*/?>", "；", s, flags=re.I)
    s = s.replace("&nbsp;", " ").replace("\r", " ").replace("\n", " ")
    s = re.sub(r"\s+", " ", s).strip()
    return re.sub(r"[；;]\s*$", "", s)


def resolve_ids():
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


def fetch_plan(sid, year, raw_dir, limit=1000, log=print):
    seen, total, page = {}, None, 1
    while True:
        j = http_json(API, {"school_id": sid, "year": year,
                            "page": page, "limit": limit})
        time.sleep(SLEEP)
        if str(j.get("code")) not in ("0000", "None"):
            raise RuntimeError(f"接口返回 code={j.get('code')} message={j.get('message')}")
        d = j.get("data") or {}
        rows = d.get("data") or []
        total = d.get("total", total)
        new = 0
        for r in rows:
            pid = r.get("plan_id")
            if pid not in seen:
                seen[pid] = r
                new += 1
        if not rows or new == 0 or (total is not None and len(seen) >= total):
            break
        page += 1
    if total is not None and len(seen) < total:
        log(f"    [!] {year} 只拿到 {len(seen)}/{total} 条")
    if seen:
        raw_dir.mkdir(parents=True, exist_ok=True)
        (raw_dir / f"plan_{year}.json").write_text(
            json.dumps({"total": total, "rows": list(seen.values())},
                       ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    return list(seen.values()), total


def plan_section(year, rows):
    recs = []
    for r in rows:
        recs.append((
            (r.get("depart_name") or "").strip(),
            (r.get("special_name") or "").strip(),
            str(r.get("special_code") or "").strip(),
            (r.get("degree_type_name") or "").strip(),
            (r.get("recruit_type_name") or "").strip(),
            (r.get("research_area") or "").strip(),
            num(r.get("recruit_number")),
            exam_text(r.get("exam_subject")),
            (r.get("remark") or r.get("note") or "").strip(),
            (r.get("exam_class_name") or "").strip(),      # 考试方式
            r.get("depart_id"),                            # 学院 ID
            str(r.get("plan_id") or "").strip(),           # 行 ID
        ))
    recs.sort(key=lambda x: (x[0], x[2], x[1], x[5]))
    lines = [f"## {year} 招生目录", "", HEADER, SEP]
    for rec in recs:
        lines.append("| " + " | ".join(md_cell(v) for v in rec) + " |")
    lines += ["", NOTE]
    return "\n".join(lines)


def split_md(text):
    head, sections, cur = [], [], None
    for ln in text.splitlines():
        if ln.startswith("## "):
            if cur is not None:
                sections.append(cur)
            cur = [ln, []]
        elif cur is not None:
            cur[1].append(ln)
        else:
            head.append(ln)
    if cur is not None:
        sections.append(cur)
    return head, sections


def rebuild_md(head, sections):
    parts = ["\n".join(head).strip("\n")]
    for h, body in sections:
        parts.append(h + "\n" + "\n".join(body).strip("\n"))
    return "\n\n".join(p for p in parts if p) + "\n"


def update_declare(out_dir, sid, years):
    f = out_dir / "declare.md"
    old = f.read_text(encoding="utf-8") if f.exists() else "# 数据来源声明\n"
    keep = [l for l in old.splitlines()
            if not l.startswith("- 招生专业目录：") and not l.startswith("- 爬取日期：")]
    keep.append(f"- 招生专业目录：院校库招生计划数据（school/{sid}/plan，年份 "
                f"{'/'.join(str(y) for y in years)}），爬取日期 {datetime.now().strftime('%Y-%m-%d')}")
    f.write_text("\n".join(keep).strip() + "\n", encoding="utf-8")


def process(folder, school, sid, years, limit, log=print):
    md_path = folder / "data.md"
    head, sections = split_md(md_path.read_text(encoding="utf-8"))
    raw_dir = ROOT / "raw" / folder.name
    fresh, added = {}, 0
    for year in years:
        rows, total = fetch_plan(sid, year, raw_dir, limit, log)
        log(f"    [{year}] {len(rows)} 条 (total={total})")
        if not rows:
            log("    [!] 没拿到数据，保留原有节")
            continue
        fresh[year] = [f"## {year} 招生目录", plan_section(year, rows).split("\n")[1:]]
        added += len(rows)
    sections = [s for s in sections
                if not ((m := PLAN_HEADING.match(s[0])) and int(m.group(1)) in fresh)]
    sections += list(fresh.values())
    sections.sort(key=section_order)
    md_path.write_text(rebuild_md(head, sections), encoding="utf-8")
    update_declare(folder, sid, years)
    return added


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--years", nargs="+", type=int, default=[2026, 2027])
    ap.add_argument("--only", nargs="*", help="只处理指定文件夹名")
    ap.add_argument("--limit", type=int, default=1000)
    ap.add_argument("--retry", action="store_true")
    args = ap.parse_args()

    fail_file = ROOT / "crawl_plan_failed.txt"
    folders = sorted(d for d in ROOT.iterdir()
                     if d.is_dir() and (d / "data.md").exists())
    if args.only:
        want = set(args.only)
        folders = [d for d in folders if d.name in want]
    if args.retry:
        names = set(fail_file.read_text(encoding="utf-8").split()) if fail_file.exists() else set()
        folders = [d for d in folders if d.name in names]
    if not folders:
        raise SystemExit("[!] 没有匹配的学校文件夹")

    log = lambda s: print(s, flush=True)
    log(f"[plan] {len(folders)} 校, 年份 {args.years}, 每请求间隔 {SLEEP}s")
    ids = resolve_ids()
    t0 = time.time()
    grand, failed = 0, []
    for i, folder in enumerate(folders, 1):
        first = (folder / "data.md").read_text(encoding="utf-8").splitlines()[0]
        school = first.lstrip("# ").replace(" 考研分数线", "").strip()
        sid = ids.get(school)
        log(f"[{i}/{len(folders)}] {folder.name} {school} sid={sid}")
        if not sid:
            failed.append(folder.name)
            log("    [!] 校名映射不到 sid, 跳过")
            continue
        try:
            grand += process(folder, school, sid, args.years, args.limit, log)
        except Exception as e:
            failed.append(folder.name)
            log(f"    [!] 失败: {type(e).__name__}: {e}")
        if i % 10 == 0:
            log(f"    ... {i}/{len(folders)}, {time.time() - t0:.0f}s")

    if failed:
        fail_file.write_text("\n".join(failed) + "\n", encoding="utf-8")
        log(f"[done] 新增 {grand} 行, 失败 {len(failed)} 校: {' '.join(failed)}")
        log(f"       重跑: python crawl_plan.py --retry")
    else:
        if fail_file.exists():
            fail_file.unlink()
        log(f"[done] 新增 {grand} 行, 全部成功, 用时 {time.time() - t0:.0f}s")


if __name__ == "__main__":
    main()
