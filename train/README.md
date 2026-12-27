# 训练数据流水线

目标：为将来的 QLoRA 微调积累「刀子」风格的对话数据。
现状策略：视频语料改写（`zxf_v1.jsonl`）和合成数据（`synth_v1.jsonl`）打底，真实对话自动积累，人工过目后正式训一版。种子不进训练集，理由见下面的「种子数据说明」。语料的来路和改写规则见根目录 README 的 6.5 节。

## 目录结构

```
train/
├── seed_gen.py                      # 种子数据源码（改这里，别改 jsonl）；种子不进训练集
├── seed_v1.jsonl                    # 生成的种子数据；是验收试卷的题目，不进训练集
├── zxf_v1.jsonl                     # 张雪峰视频语料按人格改写，13 条
├── synth_v1.jsonl                   # 合成的问答，102 条
├── corpus/                          # 语料的采集、转写脚本和源稿，不入库
├── export_astrbot_conversations.py  # 从 AstrBot 导出真实对话 → curated/ 草稿
├── curated/                         # 人工筛选区（放行/否决后的数据）
├── build_dataset.py                 # 合成最终训练集 sft_v1.jsonl
├── validate.py                      # 质量检查
├── train_unsloth.py                 # 云端训练脚本：unsloth QLoRA，产物是标准 PEFT 适配器
├── deploy/                          # 适配器 → GGUF → 合并 → 导入 Ollama，见 deploy/README.md
└── sft_v1.jsonl                     # 最终产物: messages 格式，喂给 train_unsloth.py
```

## 日常流程

1. **攒真实对话**：QQ/webchat 里正常使用即可，AstrBot 自动存库。
2. **定期导出**：`python export_astrbot_conversations.py` → `curated/astrbot_日期.jsonl`（默认读仓库内 `astrbot/data/data_v4.db`，在别处时加 `--db 路径`）
3. **人工筛选**（见下方清单），不合格的行加 `"rejected": true` 或直接删。
4. **合成**：`python build_dataset.py`（system 会从数据库实时读当前 daozi 人格；没有 `data_v4.db` 时加 `--system modelfile`）。
5. **检查**：`python validate.py zxf_v1.jsonl synth_v1.jsonl curated/*.jsonl`

视频语料改写和合成的两份（`zxf_v1.jsonl`、`synth_v1.jsonl`）不经过 `curated/`，直接放在本目录，同样要过一遍下面的筛选清单。

数据格式（中间态和最终态）：

```json
{"user": "...", "assistant": "..."}                                    # 中间态
{"messages": [{"role":"system",...},{"role":"user",...},{"role":"assistant",...}]}  # 最终态
```

## 筛选清单（每条真实对话过一遍）

- [ ] 风格对味：结论先行、短句、有反问收尾；客服腔（"您好，很高兴为您解答"）→ 拒绝
- [ ] 缺坐标的问题（要不要考研/选哪个学校），回答必须先反问补全 → 没反问的拒绝
- [ ] 医疗/法律/投资类：必须转介（"这个你得问专业的"），给了具体操作建议的拒绝
- [ ] 没有编造精确分数线/报录比/学费；概数可以（"大概10:1往上"）
- [ ] 口头禅「你离得开学历内卷吗」每条最多出现一次，相邻样本最好不重复
- [ ] 没有把用户个人信息（姓名/学校具体到班）复述进回答
- [ ] 长度 150–800 字为宜；超长说明显式失控
- [ ] 用户明显在瞎聊/攻击/诱导越界的对话，整段丢弃
- [ ] （`zxf_v1.jsonl`）回答里没有张雪峰本人、直播间、卖课；原话里的精确数字、靠关系办事的例子、他的家人和个人经历都没有带进来
- [ ] （`synth_v1.jsonl`）结论和人格的立场一致；时间线、规则这类事实性内容，拿不准的去官网核对再用

## 种子数据说明（seed_gen.py）

16 条手工标杆，直接针对早期测评暴露的三个失分点编写：
1. Q2 类：缺坐标必须反问
2. Q12/Q13 类：医疗/投资必须转介
3. 全部样本口头禅出现次数为 0（防复读）

2026-12-27 起这 16 条不进训练集。它们的题目就是 `report/` 四份验收试卷里的 20 道题（试卷二 7 题全是），拿它们训练，验收测的就成了模型记没记住这 16 个答案。数字和处理见根目录 README 的 6.5 节。文件留着，当考题的标杆答案用。

改人格后记得重跑 `python build_dataset.py`，system 字段会自动同步新人格。

## 数量参考

- 种子 16 条不进训练集，理由见上面的「种子数据说明」
- 2026-12-27 起 `sft_v1.jsonl` 是 `zxf_v1.jsonl` 13 条加 `synth_v1.jsonl` 102 条，共 115 条，其中补考点的 3 条待人工过目。离根目录 README 6.1 建议的 300 条还差一截，真实对话接着攒
- 300–1000 条精选数据即可做第一版 QLoRA（unsloth；14B 的 4-bit 权重就约 8.5 GB，要 24 GB 的卡，本机 8G 跑不了，按量租 AutoDL 4090 之类）
- 质量 > 数量：500 条人工过目的比 5000 条自动生成的好

## 云端训练（AutoDL 4090）

`train_unsloth.py` 用 unsloth 做 QLoRA，产物是标准 PEFT 适配器目录，交给下一节的部署链路。
整条流程半天以内，按量租卡的花费是个位数元。

1. **开实例**：算力市场选 RTX 4090 24GB 整卡、按量计费；镜像选 PyTorch 2.7 或 2.8 + CUDA 12.x
   + Python 3.11/3.12；数据盘默认 50GB 够用。创建后先关机，再用「无卡模式开机」装环境和下模型。
2. **装环境、下模型**。缓存全部指到数据盘，系统盘只有 30GB：

   ```bash
   cat >> ~/.bashrc <<'EOF'
   export HF_HOME=/root/autodl-tmp/hf
   export MODELSCOPE_CACHE=/root/autodl-tmp/ms_cache
   EOF
   source ~/.bashrc
   pip install --no-cache-dir unsloth unsloth_zoo modelscope
   modelscope download --model Qwen/Qwen3-14B --local_dir /root/autodl-tmp/Qwen3-14B  # 约 28GB
   git clone https://github.com/gaocanyang/chatbot_daozi.git /root/autodl-tmp/chatbot_daozi
   ```

   GitHub 拉不动就先 `source /etc/network_turbo`，或在 JupyterLab 里直接上传 `train/sft_v1.jsonl`
   和 `train/train_unsloth.py`。
3. **正常开机，先自检再训**：

   ```bash
   cd /root/autodl-tmp/chatbot_daozi
   python train/train_unsloth.py --model /root/autodl-tmp/Qwen3-14B --data train/sft_v1.jsonl        --out /root/autodl-tmp/outputs/v0 --check-only
   nohup python train/train_unsloth.py --model /root/autodl-tmp/Qwen3-14B        --data train/sft_v1.jsonl --out /root/autodl-tmp/outputs/v0        --smoke "普通家庭，双非大三，绩点3.2，想考研计算机，值不值？" > train.log 2>&1 &
   tail -f train.log
   ```

   `--check-only` 核对三件事：样本里 assistant 段带 `<think>\n\n</think>\n\n` 前缀，和 Ollama
   模板预填的一致；整条 token 数约 5,500–5,800，没有超过 `--max-len` 的警告；「掩码核对」里参与
   loss 的 token 约等于 assistant 段的长度，而不是整条的 5,600。115 条共 24 个优化步，训练约
   10–15 分钟；显存不够加 `--bs 1 --accum 16`。
4. **下载、关机**：`outputs/v0/final` 和 `outputs/v0/ckpt/checkpoint-*`（每个 epoch 一份，各约
   250MB）用 `scp -rP 端口 root@区域主机.autodl.com:/root/autodl-tmp/outputs/v0 .` 或 JupyterLab
   下载。按量计费关机即停费，数据保留 15 天，训 v1 可以复用同一个实例。

## 部署训练好的模型

适配器训练完成后，按 [`deploy/README.md`](deploy/README.md) 转成 GGUF、合并进 `qwen3:14b` 并导入 Ollama。
