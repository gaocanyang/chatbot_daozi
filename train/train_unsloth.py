# -*- coding: utf-8 -*-
"""Qwen3-14B 的 QLoRA 微调（unsloth，单卡 24G，AutoDL 4090 实测路线）。

产物是标准 PEFT 适配器目录（adapter_config.json + adapter_model.safetensors），
交给 train/deploy/README.md 的链路转 GGUF、合并进 qwen3:14b。约束都来自那条链路：
只打 7 个线性层、不碰 embed_tokens / lm_head、不用 rsLoRA。

用法（云端，先 --check-only 看格式，再正式训）:
  python train/train_unsloth.py --model /root/autodl-tmp/Qwen3-14B --data train/sft_v1.jsonl \
      --out /root/autodl-tmp/outputs/v0 --check-only
  python train/train_unsloth.py --model /root/autodl-tmp/Qwen3-14B --data train/sft_v1.jsonl \
      --out /root/autodl-tmp/outputs/v0 --smoke "普通家庭，双非大三，绩点3.2，想考研计算机，值不值？"
显存不够就 --bs 1 --accum 16。流程见 train/README.md 的「云端训练」。
"""
import argparse
import json
import re
from pathlib import Path

THINK = "<think>\n\n</think>\n\n"      # Ollama 模板生成时预填的空思考块，训练样本必须带同样的前缀
A_START = "<|im_start|>assistant\n"
U_START = "<|im_start|>user\n"


_EMPTY_THINK = re.compile(r"(?<=" + re.escape(A_START) + r")<think>\s*</think>\s*")


def _normalize(t):
    """assistant 开头的空思考块统一成 Ollama 模板预填的 THINK。不同 transformers 版本的
    Qwen3 模板渲染不一样（<think>\\n</think>\\n 或 <think>\\n\\n</think>\\n\\n），token 数相同但不是
    同一串 token；推理时这一段是预填的，训练样本必须逐 token 一致。"""
    return _EMPTY_THINK.sub(THINK, t)


def build_text(tokenizer, messages):
    """把一条 messages 渲染成训练文本。用模型自带的 chat 模板：Qwen3 的模板会给非思考回答
    自动补空思考块，再统一成 THINK；万一模板没补（比如被替换过），手动补上。"""
    msgs = [dict(m) for m in messages]
    t = _normalize(tokenizer.apply_chat_template(msgs, tokenize=False))
    if THINK not in t.rsplit(A_START, 1)[1]:
        msgs[-1]["content"] = THINK + msgs[-1]["content"]
        t = _normalize(tokenizer.apply_chat_template(msgs, tokenize=False))
    return t


def main():
    ap = argparse.ArgumentParser(description="Qwen3-14B QLoRA（unsloth）")
    ap.add_argument("--model", required=True, help="本地模型目录，如 /root/autodl-tmp/Qwen3-14B")
    ap.add_argument("--data", default="train/sft_v1.jsonl")
    ap.add_argument("--out", default="outputs/v0")
    ap.add_argument("--epochs", type=float, default=3)
    ap.add_argument("--lr", type=float, default=2e-4, help="unsloth 示例默认 5e-4，对 115 条只有 24 步的数据太猛")
    ap.add_argument("--r", type=int, default=16)
    ap.add_argument("--alpha", type=int, default=32, help="alpha/r = 2，与 deploy 预演用的占位 LoRA 一致")
    ap.add_argument("--max-len", type=int, default=6144, help="sft_v1 最长 5,778 token（system 占 5,418）")
    ap.add_argument("--bs", type=int, default=2)
    ap.add_argument("--accum", type=int, default=8, help="有效 batch = bs × accum = 16，115 条约 8 步一个 epoch")
    ap.add_argument("--seed", type=int, default=3407)
    ap.add_argument("--check-only", action="store_true", help="只打印格式化样本和 token 统计，不训练")
    ap.add_argument("--smoke", default=None, help="训练完用这个问题试生成一次")
    args = ap.parse_args()

    import torch                                   # 先 unsloth，再 trl / transformers
    from unsloth import FastModel
    from unsloth.chat_templates import train_on_responses_only
    from datasets import Dataset
    from trl import SFTConfig, SFTTrainer

    rows = [json.loads(l) for l in Path(args.data).read_text(encoding="utf-8").splitlines() if l.strip()]
    model, tokenizer = FastModel.from_pretrained(
        model_name=args.model, max_seq_length=args.max_len, load_in_4bit=True)

    texts = [build_text(tokenizer, r["messages"]) for r in rows]
    ntok = lambda s: len(tokenizer(s, add_special_tokens=False)["input_ids"])
    lens = [ntok(t) for t in texts]
    alens = [ntok(t.rsplit(A_START, 1)[1]) for t in texts]
    print(f"样本 {len(rows)} 条 | 整条 min/med/max = {min(lens)}/{sorted(lens)[len(lens) // 2]}/{max(lens)}"
          f" token | assistant 合计 {sum(alens)} token | max_len {args.max_len}")
    over = sum(n > args.max_len for n in lens)
    if over:
        print(f"[警告] {over} 条超过 max_len，结尾会被截断")
    print("---- 第 1 条：从 user 起到结尾 ----")
    print(texts[0][texts[0].rindex(U_START):])
    if args.check_only:
        return

    model = FastModel.get_peft_model(
        model, r=args.r, lora_alpha=args.alpha, lora_dropout=0.0, bias="none",
        target_modules=["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"],
        use_gradient_checkpointing="unsloth", random_state=args.seed, use_rslora=False)
    model.print_trainable_parameters()

    out = Path(args.out)
    cfg = SFTConfig(
        dataset_text_field="text", max_length=args.max_len, packing=False,
        per_device_train_batch_size=args.bs, gradient_accumulation_steps=args.accum,
        num_train_epochs=args.epochs, learning_rate=args.lr, warmup_ratio=0.05,
        logging_steps=1, optim="adamw_8bit", weight_decay=0.01, lr_scheduler_type="linear",
        seed=args.seed, bf16=True, dataset_num_proc=4,
        output_dir=str(out / "ckpt"), save_strategy="epoch", save_only_model=True, report_to="none")
    trainer = SFTTrainer(model=model, processing_class=tokenizer,
                         train_dataset=Dataset.from_dict({"text": texts}), args=cfg)
    trainer = train_on_responses_only(trainer, instruction_part=U_START, response_part=A_START)

    labels = trainer.data_collator([trainer.train_dataset[0]])["labels"][0]
    keep = int((labels != -100).sum())
    print(f"掩码核对：第 1 条共 {lens[0]} token，参与 loss 的 {keep} 个（assistant 段 {alens[0]} 个）")
    # 边界 token（<|im_start|>assistant\n 算不算、<|im_end|> 后的换行算不算）各版本不同，允许几个的出入；
    # 要防的是整条 5,600 个都算进去，或者 assistant 段根本没算
    if not alens[0] - 6 <= keep <= alens[0] + 20:
        raise SystemExit("掩码不对：system/user 段被算进 loss，或 assistant 段没算全，先别训")

    trainer.train()
    final = out / "final"
    model.save_pretrained(str(final))
    tokenizer.save_pretrained(str(final))
    print("适配器已保存:", final, "| 每个 epoch 的版本在", out / "ckpt")

    if args.smoke:
        FastModel.for_inference(model)
        msgs = [rows[0]["messages"][0], {"role": "user", "content": args.smoke}]
        ids = tokenizer.apply_chat_template(msgs, add_generation_prompt=True, enable_thinking=False,
                                            tokenize=True, return_tensors="pt").to("cuda")
        print("---- 冒烟测试 ----")
        from transformers import TextStreamer
        model.generate(input_ids=ids, max_new_tokens=256, temperature=0.8, top_p=0.9,
                       use_cache=True, streamer=TextStreamer(tokenizer))


if __name__ == "__main__":
    main()
