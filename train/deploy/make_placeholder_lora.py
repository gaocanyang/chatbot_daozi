# -*- coding: utf-8 -*-
r"""生成一个「占位」LoRA（Hugging Face PEFT 格式），不加载任何模型权重。

用途：在真正训练之前，演练「适配器 → GGUF → 合并 → 导入 Ollama」这条部署链路。
占位 LoRA 的内容是固定种子的小幅随机扰动，对模型行为几乎没有影响，
但足以在合并后的文件里看出「哪些权重被改动了、改了多少」。

用法:
    python make_placeholder_lora.py --size 14b --out ..\work\placeholder-14b
    python make_placeholder_lora.py --size 8b --out ..\work\placeholder-8b --rank 16 --noise 0.02

--noise 是「扰动标准差 / 权重标准差」的比例，默认 0.01，大约会让 3% 的量化档位变动一格。
底座维度来自 ..\tools\hf-meta\Qwen3-<size>\config.json（只需要配置文件，不需要权重，见本目录 README）。
"""
import argparse
import json
from pathlib import Path

import numpy as np
import torch
from safetensors.torch import save_file

HERE = Path(__file__).resolve().parent
SIZES = {"14b": "Qwen3-14B", "8b": "Qwen3-8B"}
ATTN = ("q_proj", "k_proj", "v_proj", "o_proj")
MLP = ("gate_proj", "up_proj", "down_proj")
WEIGHT_STD = 0.022  # Qwen3 线性层权重的典型标准差（在 qwen3:14b 上实测为 0.020~0.026）


def main():
    ap = argparse.ArgumentParser(description="生成占位 LoRA（PEFT 格式），用于演练部署链路")
    ap.add_argument("--size", choices=sorted(SIZES), default="14b", help="底座规模")
    ap.add_argument("--out", type=Path, required=True, help="输出目录")
    ap.add_argument("--rank", type=int, default=8, help="LoRA 秩")
    ap.add_argument("--alpha", type=int, default=16, help="LoRA alpha")
    ap.add_argument("--noise", type=float, default=0.01, help="扰动标准差 / 权重标准差")
    ap.add_argument("--seed", type=int, default=20261215)
    args = ap.parse_args()

    meta_dir = HERE.parent / "tools" / "hf-meta" / SIZES[args.size]
    cfg = json.loads((meta_dir / "config.json").read_text(encoding="utf-8"))
    hidden, n_layers = cfg["hidden_size"], cfg["num_hidden_layers"]
    q_out = cfg["num_attention_heads"] * cfg["head_dim"]
    kv_out = cfg["num_key_value_heads"] * cfg["head_dim"]
    inter = cfg["intermediate_size"]
    shapes = {  # 模块名: (输出维度, 输入维度)，与 torch.nn.Linear.weight 的形状一致
        "q_proj": (q_out, hidden), "k_proj": (kv_out, hidden), "v_proj": (kv_out, hidden),
        "o_proj": (hidden, hidden), "gate_proj": (inter, hidden), "up_proj": (inter, hidden),
        "down_proj": (hidden, inter),
    }
    r = args.rank
    # delta = (alpha / r) * B @ A。A、B 的元素都取标准差 s 的正态分布时，
    # delta 的标准差 = alpha * s^2 / sqrt(r)，据此反推 s。
    s = float(np.sqrt(args.noise * WEIGHT_STD * np.sqrt(r) / args.alpha))
    rng = np.random.default_rng(args.seed)
    tensors = {}
    for i in range(n_layers):
        for group, mods in (("self_attn", ATTN), ("mlp", MLP)):
            for mod in mods:
                out_dim, in_dim = shapes[mod]
                name = f"base_model.model.model.layers.{i}.{group}.{mod}"
                tensors[name + ".lora_A.weight"] = torch.from_numpy(
                    (rng.standard_normal((r, in_dim)) * s).astype(np.float32))
                tensors[name + ".lora_B.weight"] = torch.from_numpy(
                    (rng.standard_normal((out_dim, r)) * s).astype(np.float32))
    args.out.mkdir(parents=True, exist_ok=True)
    save_file(tensors, str(args.out / "adapter_model.safetensors"))
    adapter_config = {
        "peft_type": "LORA", "task_type": "CAUSAL_LM", "r": r, "lora_alpha": args.alpha,
        "lora_dropout": 0.0, "bias": "none", "init_lora_weights": True, "inference_mode": True,
        "target_modules": list(ATTN + MLP), "modules_to_save": None, "base_model_name_or_path": "Qwen/" + SIZES[args.size],
    }
    (args.out / "adapter_config.json").write_text(json.dumps(adapter_config, indent=2), encoding="utf-8")
    n_params = sum(t.numel() for t in tensors.values())
    print(f"占位 LoRA 已生成: {args.out}")
    print(f"  底座 {SIZES[args.size]}（{n_layers} 层，hidden {hidden}）| 秩 {r}，alpha {args.alpha}，"
          f"扰动比例 {args.noise}（A/B 元素标准差 {s:.5f}）")
    print(f"  张量 {len(tensors)} 个，LoRA 参数 {n_params / 1e6:.1f}M，"
          f"文件 {(args.out / 'adapter_model.safetensors').stat().st_size / 2**20:.1f} MB")


if __name__ == "__main__":
    main()
