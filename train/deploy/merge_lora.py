# -*- coding: utf-8 -*-
r"""把 GGUF 格式的 LoRA 适配器合并进 GGUF 底座模型，输出单个新模型文件，供 ollama create 导入。

做法：复制一份底座，只在副本上原地改写被 LoRA 命中的张量，其余字节一律不动。
整个过程在 CPU 上完成，内存占用几百 MB，磁盘只需要多一份模型的大小，不产生中间格式。

量化张量（Q4_K / Q6_K）保留每个块原有的缩放系数，只调整整数档位。这里有一个关键取舍：
底座权重本来就落在档位上，如果只是「就近取整」，小于半个档位间距的改动会全部消失，
而典型微调的权重改动只有间距的百分之几。所以默认用「随机取整」：以 |改动| / 间距 的概率
变动一格。标准流程（先合并进 16 位权重、再量化）在期望意义上就是这个效果，
因此随机取整是对标准流程的等价近似；种子固定，结果可复现。--rounding nearest 可切换成就近取整。

用法:
    python merge_lora.py --base qwen3:14b --lora 适配器.gguf --out 合并后.gguf
    python merge_lora.py --self-test --base qwen3:14b     # 只做编解码自检，不写任何文件

--base 可以是 Ollama 里的模型名（取它的权重文件作底座），也可以直接给 .gguf 路径。
适配器用 tools\llama.cpp\src\convert_lora_to_gguf.py 从 Hugging Face 格式转过来，见本目录 README。
"""
import argparse
import hashlib
import json
import os
import shutil
import sys
import time
from pathlib import Path

import numpy as np
from gguf import GGMLQuantizationType as T, quants
import gguf

MERGEABLE = ("F32", "F16", "Q4_K", "Q6_K")
CHUNK_WEIGHTS = 32_000_000  # 每次处理的权重数，约 128 MB float32
ROUNDING = "stochastic"
_rng = np.random.default_rng(0)


def reseed(label):
    """每个张量用固定种子，保证合并结果可复现。"""
    global _rng
    _rng = np.random.default_rng(int(hashlib.sha256(label.encode()).hexdigest()[:8], 16))


# ---------- 读适配器 ----------

def _scalar(fields, name):
    f = fields.get(name)
    if f is None:
        return None
    try:
        return f.contents()  # 新版 gguf：方法
    except TypeError:
        return f.parts[f.data[0]].tolist()  # 旧版 gguf：属性


def read_adapter(path):
    """返回 {底座张量名: {"a": 张量, "b": 张量, "scale": alpha / r}}。"""
    rd = gguf.GGUFReader(path)
    fields = rd.fields if isinstance(rd.fields, dict) else {f.name: f for f in rd.fields}
    global_alpha = _scalar(fields, "adapter.lora.alpha")
    adapters = {}
    for t in rd.tensors:
        for side, suffix in (("a", ".lora_a"), ("b", ".lora_b")):
            if t.name.endswith(suffix):
                adapters.setdefault(t.name[: -len(suffix)], {})[side] = t
                break
        else:
            raise SystemExit(f"适配器里有不认识的张量: {t.name}")
    for name, ad in adapters.items():
        if "a" not in ad or "b" not in ad:
            raise SystemExit(f"适配器不完整，{name} 缺 lora_a 或 lora_b")
        alpha = _scalar(fields, "adapter.lora.alpha." + name)
        if alpha is None:
            alpha = global_alpha
        if alpha is None:
            raise SystemExit("适配器里找不到 adapter.lora.alpha")
        ad["scale"] = float(alpha) / int(ad["a"].shape[1])  # shape[1] 是秩
    return adapters


def to_f32(t):
    """把 GGUF 张量的数据读成 (ne1, ne0) 的 float32 矩阵。"""
    raw = np.ascontiguousarray(t.data).view(np.uint8).reshape(-1)
    if t.tensor_type == T.F32:
        arr = raw.view(np.float32)
    elif t.tensor_type == T.F16:
        arr = raw.view(np.float16).astype(np.float32)
    else:
        arr = quants.dequantize(raw, t.tensor_type)
    return arr.reshape(int(t.shape[1]), int(t.shape[0]))


# ---------- 量化块的解码与重编码（顺序与 gguf.quants 的解码保持一致） ----------

def _q4_k_unpack(blk):
    nb = blk.shape[0]
    d = blk[:, 0:2].copy().view(np.float16).astype(np.float32)            # (块数, 1)
    sc, _ = quants.Q4_K.get_scale_min(blk[:, 4:16])
    step = np.repeat(d * sc.astype(np.float32), 32, axis=1)               # 每个权重的档位间距
    lo = ((blk[:, 16:144].reshape(nb, 4, 1, 32) >> np.array([0, 4], np.uint8).reshape(1, 1, 2, 1))
          & np.uint8(0x0F)).reshape(nb, 256)
    return lo, step


def _q4_k_pack(new):
    nb = new.shape[0]
    q = new.reshape(nb, 4, 2, 32)       # 每 32 字节：低 4 位是前一个子块，高 4 位是后一个子块
    return (q[:, :, 0, :] | (q[:, :, 1, :] << np.uint8(4))).reshape(nb, 128)


def _q6_k_unpack(blk):
    nb = blk.shape[0]
    lo = ((blk[:, 0:128].reshape(nb, 2, 1, 64) >> np.array([0, 4], np.uint8).reshape(1, 1, 2, 1))
          & np.uint8(0x0F)).reshape(nb, 8, 32)
    hi = ((blk[:, 128:192].reshape(nb, 2, 1, 32) >> np.array([0, 2, 4, 6], np.uint8).reshape(1, 1, 4, 1))
          & np.uint8(3)).reshape(nb, 8, 32)
    levels = (lo | (hi << np.uint8(4))).reshape(nb, 256)
    d = blk[:, 208:210].copy().view(np.float16).astype(np.float32)        # (块数, 1)
    scales = blk[:, 192:208].copy().view(np.int8).astype(np.float32)      # (块数, 16)，可为负
    return levels, np.repeat(d * scales, 16, axis=1)


def _q6_k_pack(new):
    nb = new.shape[0]
    q = new.reshape(nb, 2, 2, 64)       # ql：每 64 字节的低 4 位、高 4 位各对应一个子块
    lo, hi_l = q[:, :, 0, :] & np.uint8(0x0F), q[:, :, 1, :] & np.uint8(0x0F)   # 档位是 0~63，只取低 4 位
    ql = (lo | (hi_l << np.uint8(4))).reshape(nb, 128)
    hi = (new.reshape(nb, 2, 4, 32) >> np.uint8(4)) & np.uint8(3)   # qh：每字节放 4 个子块的高 2 位

    qh = (hi[:, :, 0] | (hi[:, :, 1] << np.uint8(2)) | (hi[:, :, 2] << np.uint8(4))
          | (hi[:, :, 3] << np.uint8(6))).reshape(nb, 64)
    return np.concatenate([ql, qh], axis=1)


def dequant_with_levels(raw2d, kind):
    """用本文件自己的档位解码还原出权重值，只用于和官方解码做对照。"""
    if kind == "Q4_K":
        blk = raw2d.reshape(-1, 144)
        levels, step = _q4_k_unpack(blk)
        dmin = blk[:, 2:4].copy().view(np.float16).astype(np.float32)
        _, m = quants.Q4_K.get_scale_min(blk[:, 4:16])
        return levels * step - np.repeat(dmin * m.astype(np.float32), 32, axis=1)
    blk = raw2d.reshape(-1, 210)
    levels, step = _q6_k_unpack(blk)
    return (levels.astype(np.float32) - 32.0) * step


def _relevel(old, step, delta, max_level):
    """保留缩放系数，把 delta 折算成档位变动。

    返回 (新档位, 改动比例, 实际落地的扰动, 实际扰动与预期扰动的内积)。
    """
    with np.errstate(divide="ignore", invalid="ignore"):
        ratio = delta / step
    ratio[~np.isfinite(ratio)] = 0.0  # 间距为 0 的块表示不了改动，保持原档位
    oldf = old.astype(np.float32)
    v = oldf + ratio
    if ROUNDING == "stochastic":
        lo = np.floor(v)
        p = v - lo                              # 落在两个相邻档位之间的位置
        sr = lo + (_rng.random(v.shape, dtype=np.float32) < p)
        new = np.where(np.abs(ratio) < 1.0, sr, np.rint(v))   # 改动不足一格时随机取整（期望无偏），更大时就近取整
    else:
        new = np.rint(v)
    np.clip(new, 0, max_level, out=new)
    new = new.astype(np.float32)
    realized = (new - oldf) * step
    return new.astype(np.uint8), float(np.mean(new != oldf)), realized, float(np.sum(realized * delta))


def merge_q4_k(raw2d, delta):
    blk = raw2d.reshape(-1, 144)
    delta = delta.reshape(-1, 256)
    old, step = _q4_k_unpack(blk)
    new, changed, realized, cross = _relevel(old, step, delta, 15)
    out = blk.copy()
    out[:, 16:] = _q4_k_pack(new)
    return out.reshape(raw2d.shape), changed, np.sum(realized ** 2), float(np.sum(delta ** 2)), cross


def merge_q6_k(raw2d, delta):
    blk = raw2d.reshape(-1, 210)
    delta = delta.reshape(-1, 256)
    old, step = _q6_k_unpack(blk)
    new, changed, realized, cross = _relevel(old, step, delta, 63)
    out = blk.copy()
    out[:, 0:192] = _q6_k_pack(new)
    return out.reshape(raw2d.shape), changed, np.sum(realized ** 2), float(np.sum(delta ** 2)), cross


def merge_f16(raw2d, delta):
    old = raw2d.copy().view(np.float16)
    new = (old.astype(np.float32) + delta).astype(np.float16)
    diff = (new.astype(np.float32) - old.astype(np.float32)).reshape(-1)
    want = float(np.sum(delta ** 2))
    return new.view(np.uint8).reshape(raw2d.shape), float(np.mean(new.view(np.int16) != old.view(np.int16))), float(np.sum(diff ** 2)), want, want


MERGERS = {"Q4_K": merge_q4_k, "Q6_K": merge_q6_k, "F16": merge_f16}


# ---------- 工具 ----------

def manifest_paths(root, name, tag):
    # Ollama 0.40.22 起本地模型清单放在 manifests-v2 下，更早的版本放在 manifests 下
    return [root / "manifests-v2" / "ollama.com" / "library" / name / tag,
            root / "manifests" / "registry.ollama.ai" / "library" / name / tag]


def resolve_base(s):
    p = Path(s)
    if p.is_file():
        return p
    name, _, tag = s.replace("\\", "/").partition(":")
    if "/" in name:
        name, _, tag2 = name.rpartition("/")
        tag = tag or tag2
    tag = tag or "latest"
    root = Path(os.environ.get("OLLAMA_MODELS") or (Path.home() / ".ollama" / "models"))
    for man in manifest_paths(root, name, tag):
        if not man.is_file():
            continue
        for layer in json.loads(man.read_text(encoding="utf-8"))["layers"]:
            if layer["mediaType"] == "application/vnd.ollama.image.model":
                return root / "blobs" / layer["digest"].replace(":", "-")
        raise SystemExit(f"{s} 的模型清单里没有权重层")
    raise SystemExit(f"找不到底座: {s}（既不是文件，也不是 Ollama 里已有的模型）")




def raw_rows(t):
    return np.ascontiguousarray(t.data).view(np.uint8).reshape(int(t.shape[1]), -1)


def merge_tensor(t, A, B, scale):
    """逐块合并一个张量并产出要写回的字节。统计结果放在 merge_tensor.last。"""
    ne0, ne1 = int(t.shape[0]), int(t.shape[1])
    kind = t.tensor_type.name
    merger = MERGERS.get(kind)
    if kind != "F32" and merger is None:
        raise SystemExit(f"{t.name} 是 {kind}，本工具不会合并这种类型（支持: {', '.join(MERGEABLE)}）")
    raw = raw_rows(t)
    if raw.shape[1] * ne1 != raw.size:
        raise SystemExit(f"{t.name} 的字节数和形状对不上")
    reseed(t.name)
    rows = max(1, CHUNK_WEIGHTS // ne0)
    acc = [0.0, 0.0, 0.0, 0.0]   # 改动的权重数, 实际扰动平方和, 预期扰动平方和, 两者的内积
    for a in range(0, ne1, rows):
        b = min(ne1, a + rows)
        delta = (scale * (B[a:b] @ A)).astype(np.float32)        # (行数, 输入维度)
        piece = raw[a:b]
        if merger is None:
            old = piece.copy().view(np.float32).reshape(b - a, ne0)
            new = old + delta
            acc[0] += float(np.count_nonzero(new != old))
            acc[1] += float(np.sum((new - old) ** 2))
            acc[2] += acc[3] if False else float(np.sum(delta ** 2))
            acc[3] += acc[2] if False else float(np.sum(delta ** 2))
            piece = new.view(np.uint8).reshape(piece.shape)
        else:
            piece, changed, real2, want2, cross = merger(piece, delta)
            acc[0] += changed * (b - a) * ne0
            acc[1] += real2
            acc[2] += want2
            acc[3] += cross
        yield piece.tobytes()
    merge_tensor.last = (acc[0] / (ne0 * ne1), acc[1], acc[2], acc[3])


def dequant_tensor(t):
    """把 GGUF 张量读成 (输出维度, 输入维度) 的 float32 矩阵。"""
    raw = np.ascontiguousarray(t.data).view(np.uint8).reshape(-1)
    if t.tensor_type == T.F32:
        arr = raw.view(np.float32)
    elif t.tensor_type == T.F16:
        arr = raw.view(np.float16).astype(np.float32)
    else:
        arr = quants.dequantize(raw, t.tensor_type)
    return arr.reshape(int(t.shape[1]), int(t.shape[0]))


def _cos(x, y):
    x = x.astype(np.float64).ravel()
    y = y.astype(np.float64).ravel()
    den = float(np.linalg.norm(x) * np.linalg.norm(y))
    return float(x @ y) / den if den else 0.0


def verify_merged(base, lora_path, merged, per_type=2, min_cos=0.3, extra_scale=1.0):
    """从文件层面核对合并结果：实际落地的扰动应与适配器预期的扰动方向一致。

    每种张量类型抽几个张量，比较「实际扰动」和「预期扰动」按列求和、按行求和后的相关性。
    方向搞反、转置错位、缩放系数用错，相关性都会掉到 0 附近；同时用一个张冠李戴的适配器
    做对照，把「错的方向」实测量出来，方便判断阈值。
    注意：适配器很弱时，随机取整带来的噪声会盖过信号，相关性天然偏低，所以这个检查
    要配合较强的适配器来看（例如用 --scale 放大后再合并一份来核对）。
    """
    adapters = read_adapter(lora_path)
    tb = {t.name: t for t in gguf.GGUFReader(base).tensors}
    tm = {t.name: t for t in gguf.GGUFReader(merged).tensors}
    if sorted(tb) != sorted(tm):
        raise SystemExit("合并前后的张量名单不一致")
    by_type = {}
    for name in adapters:
        by_type.setdefault(tb[name].tensor_type.name, []).append(name)
    print(f"核对 {merged}（每种类型抽至多 {per_type} 个张量，合并时的倍率 {extra_scale:g}）")
    worst = 1.0
    for kind, names in sorted(by_type.items()):
        pick = list(dict.fromkeys([names[i * len(names) // per_type] for i in range(per_type)]))
        for n, name in enumerate(pick):
            ad = adapters[name]
            expected = (ad["scale"] * extra_scale * (to_f32(ad["b"]) @ to_f32(ad["a"]))).astype(np.float32)
            realized = dequant_tensor(tm[name]) - dequant_tensor(tb[name])
            cs, rs = _cos(realized.sum(0), expected.sum(0)), _cos(realized.sum(1), expected.sum(1))
            worst = min(worst, cs, rs)
            print(f"  {name:<26} {kind:<5} 有变动的权重 {float(np.mean(realized != 0)) * 100:5.1f}%  "
                  f"按列求和相关 {cs:5.2f}  按行求和相关 {rs:5.2f}  "
                  f"落地/预期扰动 {np.linalg.norm(realized) / np.linalg.norm(expected):5.2f} 倍")
            if n == 0:   # 对照组：换一个形状相同、但张冠李戴的适配器，相关性应当接近 0
                other = next((x for x in names if x != name and tuple(tb[x].shape) == tuple(tb[name].shape)), None)
                if other is not None:
                    oa = adapters[other]
                    wrong = (oa["scale"] * extra_scale * (to_f32(oa["b"]) @ to_f32(oa["a"]))).astype(np.float32)
                    print(f"  {'  （对照组：错配的适配器）':<30} 按列求和相关 {_cos(realized.sum(0), wrong.sum(0)):5.2f}  "
                          f"按行求和相关 {_cos(realized.sum(1), wrong.sum(1)):5.2f}")
    print("核对", "通过" if worst >= min_cos else "未通过", f"（最低相关性 {worst:.2f}，要求不低于 {min_cos}）")
    return 0 if worst >= min_cos else 1




def self_test(base_path):
    """两种取整方式下，零扰动的结果都必须与原字节完全相同；
    加扰动后，随机取整的保留系数应接近 1，就近取整只保留改动较大的那部分。"""
    global ROUNDING
    rd = gguf.GGUFReader(base_path)
    ok = True
    for mode in ("nearest", "stochastic"):
        ROUNDING = mode
        seen = set()
        print(f"[取整方式: {mode}]")
        for t in rd.tensors:
            kind = t.tensor_type.name
            if kind not in MERGERS or kind in seen or not t.name.startswith("blk."):
                continue
            seen.add(kind)
            raw = raw_rows(t)[:64]                                     # 只取前 64 行
            zeros = np.zeros((64, int(t.shape[0])), np.float32)
            if kind == "Q4_K":
                step = _q4_k_unpack(raw.reshape(-1, 144))[1]
            elif kind == "Q6_K":
                step = _q6_k_unpack(raw.reshape(-1, 210))[1]
            else:
                step = None
            reseed("self-test")
            out = MERGERS[kind](raw, zeros)[0]
            same = np.array_equal(out, raw)
            # 解码出的档位必须对应正确的权重位置：用档位还原的值要和官方解码逐个元素相等
            if kind != "F16":
                mine = dequant_with_levels(raw, kind).reshape(raw.shape[0], -1)
                official = quants.dequantize(raw.reshape(-1), t.tensor_type).reshape(raw.shape[0], -1)
                dequant_err = float(np.max(np.abs(mine - official)))
            else:
                dequant_err = 0.0
            # 测试扰动取档位间距的 0.3 倍，让两种取整方式都有足够的样本
            sigma = 2e-4 if step is None else 0.3 * float(np.median(np.abs(step)))
            delta = np.random.default_rng(0).normal(0, sigma, zeros.shape).astype(np.float32)
            reseed("self-test")
            _, changed, real2, want2, cross = MERGERS[kind](raw, delta)
            kept = cross / want2
            print(f"  {t.name:<24} {kind:<5} 零扰动后逐字节一致: {str(same):<5} 加扰动: "
                  f"{changed * 100:5.2f}% 档位变动，落地/预期扰动 {real2 / want2:5.2f} 倍，保留系数 {kept:5.2f}，"
                  f"与官方解码的最大偏差 {dequant_err:.1e}")
            low = 0.7 if mode == "stochastic" else 0.2
            ok = ok and same and changed > 0 and low <= kept <= 1.3 and dequant_err < 1e-5
    print("自检", "通过" if ok else "未通过", f"（覆盖类型: {', '.join(sorted(seen))}）")
    return 0 if ok else 1




def main():
    global ROUNDING
    ap = argparse.ArgumentParser(description="把 GGUF LoRA 合并进 GGUF 底座（原地改写，不产生中间格式）")
    ap.add_argument("--base", required=True, help="Ollama 模型名（如 qwen3:14b）或 .gguf 文件路径")
    ap.add_argument("--lora", help="convert_lora_to_gguf.py 生成的适配器 .gguf")
    ap.add_argument("--out", help="合并后的 .gguf 输出路径")
    ap.add_argument("--rounding", choices=["stochastic", "nearest"], default="stochastic",
                    help="量化档位的取整方式，默认 stochastic（见文件开头的说明）")
    ap.add_argument("--scale", type=float, default=1.0, help="适配器强度的额外倍率，调试用")
    ap.add_argument("--force", action="store_true", help="覆盖已存在的输出文件")
    ap.add_argument("--per-type", type=int, default=2, help="--verify 时每种张量类型抽几个")
    ap.add_argument("--min-cos", type=float, default=0.3, help="--verify 时要求的相关性下限；方向搞错时相关性在 0 附近")
    ap.add_argument("--self-test", action="store_true", help="只做编解码自检")
    ap.add_argument("--verify", action="store_true",
                    help="不合并，只核对一个已经合并好的文件（--out 给已合并的文件，--scale 给合并时用的倍率）")
    args = ap.parse_args()
    ROUNDING = args.rounding

    base = resolve_base(args.base)
    if args.self_test:
        sys.exit(self_test(base))
    if args.verify:
        if not args.lora or not args.out:
            ap.error("--verify 需要 --lora 和 --out（已合并的文件）")
        sys.exit(verify_merged(base, args.lora, args.out, per_type=args.per_type, min_cos=args.min_cos, extra_scale=args.scale))
    if not args.lora or not args.out:
        ap.error("需要 --lora 和 --out（或用 --self-test）")

    adapters = read_adapter(args.lora)
    rd = gguf.GGUFReader(base)
    tensors = {t.name: t for t in rd.tensors}
    missing = sorted(n for n in adapters if n not in tensors)
    if missing:
        raise SystemExit(f"适配器指向了底座里没有的张量: {missing[:5]}{' ...' if len(missing) > 5 else ''}")
    bad = sorted({tensors[n].tensor_type.name for n in adapters if tensors[n].tensor_type.name not in MERGEABLE})
    if bad:
        raise SystemExit(f"底座里有本工具不会合并的类型: {bad}（支持: {', '.join(MERGEABLE)}）")

    out = Path(args.out)
    if out.exists() and not args.force:
        raise SystemExit(f"{out} 已存在，要覆盖请加 --force")
    out.parent.mkdir(parents=True, exist_ok=True)

    t0 = time.time()
    shutil.copyfile(base, out)
    print(f"已复制底座 {base.name} → {out}（{out.stat().st_size / 2**30:.2f} GiB，{time.time() - t0:.0f} 秒）", flush=True)

    order = sorted(adapters, key=lambda n: (int(n.split(".")[1]) if n.startswith("blk.") else 10**6, n))
    stats = {}   # 类型 -> [张量数, 权重数, 改动权重数, 实际扰动平方和, 预期扰动平方和, 内积]
    t1 = time.time()
    with open(out, "r+b") as f:
        for i, name in enumerate(order, 1):
            ad = adapters[name]
            t = tensors[name]
            A, B = to_f32(ad["a"]), to_f32(ad["b"])
            if A.shape[1] != int(t.shape[0]) or B.shape[0] != int(t.shape[1]) or A.shape[0] != B.shape[1]:
                raise SystemExit(f"{name} 的形状和适配器对不上: 底座 {tuple(int(x) for x in t.shape[:2])}，"
                                 f"lora_a {A.shape}，lora_b {B.shape}")
            f.seek(t.data_offset)
            for chunk in merge_tensor(t, A, B, ad["scale"] * args.scale):
                f.write(chunk)
            changed, real2, want2, cross = merge_tensor.last
            st = stats.setdefault(t.tensor_type.name, [0, 0, 0.0, 0.0, 0.0, 0.0])
            w = int(np.prod(t.shape[:2]))
            st[0] += 1
            st[1] += w
            st[2] += changed * w
            st[3] += real2
            st[4] += want2
            st[5] += cross
            if i % 70 == 0 or i == len(order):
                print(f"  进度 {i}/{len(order)}  已用 {time.time() - t1:.0f} 秒", flush=True)

    print(f"\n合并完成，共 {len(order)} 个张量，取整方式 {ROUNDING}，用时 {time.time() - t1:.0f} 秒 → {out}")
    print(f"  {'类型':<6} {'张量':>4} {'权重数':>14} {'档位变动比例':>10} {'落地/预期扰动':>12} {'保留系数':>8}")
    for kind, (n, w, ch, real2, want2, cross) in sorted(stats.items()):
        print(f"  {kind:<6} {n:>4} {w:>14,} {ch / w * 100:>9.2f}% {(real2 / want2) ** 0.5:>11.2f}x {cross / want2:>8.2f}")

    # 回读抽查：被改写的张量应与底座不同，没被改写的张量应与底座逐字节相同
    touched = set(order)
    sample_mod = list(dict.fromkeys([order[0], order[len(order) // 2], order[-1]]))
    sample_keep = [n for n in ("token_embd.weight", "output.weight", "blk.0.attn_norm.weight")
                   if n in tensors and n not in touched]
    n_diff = n_same = 0
    with open(base, "rb") as fb, open(out, "rb") as fo:
        for name in sample_mod + sample_keep:
            t = tensors[name]
            size = int(np.prod(t.data.shape)) * t.data.dtype.itemsize
            fb.seek(t.data_offset)
            fo.seek(t.data_offset)
            if fb.read(size) == fo.read(size):
                n_same += name not in touched
            else:
                n_diff += name in touched
    print(f"  回读抽查: 被改写的张量与底座不同 {n_diff}/{len(sample_mod)}，"
          f"未改写的张量与底座相同 {n_same}/{len(sample_keep)}")
    if n_diff != len(sample_mod) or n_same != len(sample_keep):
        raise SystemExit("回读抽查未通过，合并结果不可信")


if __name__ == "__main__":
    main()
