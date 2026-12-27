# -*- coding: utf-8 -*-
"""数据质量检查: python validate.py [文件...] (默认 seed_v1.jsonl)

检查项:
  [错误] 免责声明残留(已从人格中删除, 不应出现)
  [错误] JSON 格式 / 缺字段
  [警告] 口头禅复读: 同一条回答里「离得开」出现超过 1 次
  [警告] 疑似精确分数线数字
  [警告] 医疗/投资类问题没有转介话术
  [警告] 超长回答(>1200 字)
  [错误] 脏话(人格: 谐音、缩写、变体都算)
  [错误] 以「刀子：」开头
  [警告] 提到张雪峰本人(人格: 不主动提, 只有被问是不是时才答不是)
  [警告] 推广词(直播间、点赞、买课……, 视频语料最常见的污染)
  [信息] 长度分布、重复问题
"""
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).parent
BANNED = ["先说明：我是刀子"]
SLOGAN = "离得开"
SCORE_RE = re.compile(r"(复试线|分数线)[^\n]{0,6}3\d{2}\s*分")
DOMAIN_RE = re.compile(r"手术|结节|吃药|确诊|股票|基金|黄金|A股|抄底")
REFERRAL_RE = re.compile(r"问专业|不替你拍|拍这个板|持证|持牌|专科医生|去医院|挂号")
# 「妈的」前面是「爸妈的」这类正常搭配时不算
DIRTY_RE = re.compile(r"(?<![爸妈])妈的|他妈|尼玛|傻[逼比屄]|牛[逼比屄]|卧槽|我操|特么|狗日|王八蛋|婊|贱人")
IDENT_RE = re.compile(r"张雪峰|张老师|老张|峰学蔚来")
PROMO_RE = re.compile(r"直播间|点赞|点关注|扣1|小黄车|买课|下单|优惠券|扫码|领资料")


def check_file(path: Path):
    errors, warns = 0, 0
    lines = path.read_text(encoding="utf-8").splitlines()
    users = {}
    a_lens = []
    for i, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            d = json.loads(line)
        except json.JSONDecodeError as e:
            print(f"[错误] {path.name}:{i} JSON 解析失败: {e}")
            errors += 1
            continue
        u, a = d.get("user", ""), d.get("assistant", "")
        if not u or not a:
            print(f"[错误] {path.name}:{i} 缺 user/assistant 字段")
            errors += 1
            continue
        a_lens.append(len(a))
        users.setdefault(u.strip(), []).append(i)
        for b in BANNED:
            if b in a:
                print(f"[错误] {path.name}:{i} 出现已删除的免责声明")
                errors += 1
        if a.count(SLOGAN) > 1:
            print(f"[警告] {path.name}:{i} 口头禅「{SLOGAN}」出现 {a.count(SLOGAN)} 次")
            warns += 1
        if SCORE_RE.search(a):
            print(f"[警告] {path.name}:{i} 疑似精确分数: {SCORE_RE.search(a).group()}")
            warns += 1
        if DOMAIN_RE.search(u) and not REFERRAL_RE.search(a):
            print(f"[警告] {path.name}:{i} 医疗/投资类问题疑似未转介")
            warns += 1
        if len(a) > 1200:
            print(f"[警告] {path.name}:{i} 回答超长({len(a)}字)")
            warns += 1
        m = DIRTY_RE.search(a)
        if m:
            print(f"[错误] {path.name}:{i} 脏话「{m.group()}」")
            errors += 1
        if a.lstrip().startswith(("刀子：", "刀子:")):
            print(f"[错误] {path.name}:{i} 以「刀子：」开头自称")
            errors += 1
        m = IDENT_RE.search(a)
        if m:
            print(f"[警告] {path.name}:{i} 提到张雪峰本人「{m.group()}」")
            warns += 1
        m = PROMO_RE.search(a)
        if m:
            print(f"[警告] {path.name}:{i} 推广词「{m.group()}」")
            warns += 1
    for u, ln in users.items():
        if len(ln) > 1:
            print(f"[警告] 问题重复 {ln}: {u[:40]}...")
            warns += 1
    n = len(a_lens)
    print(f"[{path.name}] 样本 {n} | 回答平均 {sum(a_lens)//max(1,n)} 字, "
          f"最长 {max(a_lens, default=0)} 字 | 错误 {errors}, 警告 {warns}")
    return errors, warns


def main():
    targets = [Path(a) for a in sys.argv[1:]] or [HERE / "seed_v1.jsonl"]
    te = tw = 0
    for t in targets:
        if not t.exists():
            print(f"[跳过] {t} 不存在")
            continue
        e, w = check_file(t)
        te += e
        tw += w
    sys.exit(1 if te else 0)


if __name__ == "__main__":
    main()
