# 部署链路：LoRA → 合并 → 导入 Ollama

本目录把训练得到的 LoRA 适配器变成一个能直接给 Ollama 和 AstrBot 用的模型。2026-12-15 用占位 LoRA 在本机完整走通过一次，数据和过程见文末「预演记录」。

## 结论

- **全程可以在本机完成**：不需要云端合并，也不需要编译任何东西。磁盘只需要多放一份模型（约 8.6 GB），合并一次约 12 分钟。
- **必须先合并成单个模型文件**：Ollama 从 0.34.1 起不再支持用 `ADAPTER` 新建模型，也不内置 GGUF 转换和量化。
- **导入后行为不变**：用 `FROM 文件路径` 导入的模型，和用 `FROM qwen3:14b` 建的模型在温度 0 下输出逐字一致。
- **合并的数学方向已验证**：放大 10 倍核对时，正确适配器的方向相关性在 0.47 以上，张冠李戴的对照组在 0 附近。

## 正式流程

适配器有两个来路。一是从 GitHub Release [v0.1](https://github.com/gaocanyang/chatbot_daozi/releases/tag/v0.1) 下载：`adapter_model.safetensors` 和 `adapter_config.json` 放进同一个目录就是下面的「适配器目录」；`adapter-f16.gguf` 是已经转好的 GGUF 适配器，可以直接跳到第 2 步。下载后先按 release 里的 `SHA256SUMS.txt` 核对。二是按 `train/README.md`「云端训练」自己训一份，12 分钟，但 GPU 训练不保证逐位复现。拿到训练好的适配器目录（里面有 `adapter_config.json` 和 `adapter_model.safetensors`）之后：

```powershell
cd train
# Python 用仓库根目录的 .venv，见文末「一次性准备」第 3 条

# 1. 转成 GGUF。底座目录只需要配置文件，不需要权重
..\.venv\Scripts\python tools\llama.cpp\src\convert_lora_to_gguf.py --base tools\hf-meta\Qwen3-14B --outtype f16 --outfile work\adapter-f16.gguf <适配器目录>

# 2. 原地合并进 qwen3:14b 的副本。输出放到空间足够的盘上
..\.venv\Scripts\python deploy\merge_lora.py --base qwen3:14b --lora work\adapter-f16.gguf --out <临时目录>\daozi14-sft.gguf

# 3. 用新名字导入，和现有模型并存
..\.venv\Scripts\python deploy\import_model.py --gguf <临时目录>\daozi14-sft.gguf --name daozi14-sft

# 4. 和现有模型对比
..\.venv\Scripts\python deploy\compare_models.py --a daozi14 --b daozi14-sft
```

AstrBot 里把提供方的模型名换成 `daozi14-sft` 就完成切换，换回 `daozi14` 就是回滚。

第 2 步结束时会打印每种张量类型的统计，重点看「保留系数」，应当接近 1。

## 怎么判断合并对不对

合并出错的典型方式是方向搞反或位置错位，而幅度小的时候从回答上看不出来，所以要分开查三层：

| 检查 | 命令 | 能发现什么 |
|---|---|---|
| 编解码自检 | `merge_lora.py --self-test --base qwen3:14b` | 档位的解码和回写是否严格互逆，是否与官方解码逐个元素一致 |
| 合并统计 | 第 2 步自动打印 | 预期的扰动是否被完整保留（保留系数） |
| 方向核对 | `merge_lora.py --base qwen3:14b --lora … --out <已合并文件> --verify` | 实际落地的扰动与预期扰动的方向是否一致 |

方向核对的相关性在适配器很弱时会天然偏低，因为随机取整的噪声盖过了信号。拿不准时可以用 `--scale 10` 放大后再合并一份来核对。判断依据是预演量出来的两组数：用正确的适配器，相关性在 0.47 以上；换一个张冠李戴的适配器，相关性在 −0.02 到 0.05 之间。所以默认下限 0.3 足以区分方向对错，核对时会自动打印对照组。

**2026-12-28 真实适配器（115 条 QLoRA，r=16）的数字。** 改动只有 Q4_K 档位间距的 1% 左右：1 倍合并只有 1.3% 的权重变动档位，落地/预期扰动 8.6 倍，方向核对 0.10–0.22，按 0.3 判「未通过」，但 F16 层 1.00、对照组 ≈0；`--scale 10` 再合并一份核对，相关性 0.32–0.59 通过。弱适配器以 10 倍核对的结果为准，1 倍的低相关是噪声主导。噪声在行为上的代价：带编号列表的多段回答里，`\n` 偶尔变成 `\r\r\n`（5928 号 token），温度 0 也一样，未合并的 LoRA 没有这个现象；下游把 `\r` 剥掉即可。

## 一次性准备

`tools/`、`work/` 和仓库根目录的 `.venv/` 都不进版本控制，换机器或重新克隆后按下面重建。

1. **llama.cpp 源码**（约 6 MB）：从 [llama.cpp 的发布标签](https://github.com/ggml-org/llama.cpp/releases) 下载源码包，把 `conversion/`、`convert_lora_to_gguf.py`、`gguf-py/` 三个部分放到 `tools\llama.cpp\src\`。预演用的是 `b13327`。
2. **底座配置**（约 30 MB）：从 Hugging Face 下载 `Qwen/Qwen3-14B` 的 `config.json`、`generation_config.json`、`tokenizer.json`、`tokenizer_config.json`、`vocab.json`、`merges.txt`，放到 `tools\hf-meta\Qwen3-14B\`。
3. **Python 环境**：用仓库根目录的 `.venv`（Python 3.12；AstrBot 和 `train/corpus/` 的脚本也用它，不再各建一份）：

```powershell
# 在仓库根目录执行
uv venv .venv --python 3.12
$py = ".venv\Scripts\python.exe"
uv pip install --python $py astrbot==4.30.5
uv pip install --python $py torch==2.16.0 torchaudio==2.11.1 transformers==5.27.1
uv pip install --python $py safetensors sentencepiece protobuf numpy pyyaml tqdm
uv pip install --python $py funasr modelscope curl_cffi yt-dlp
uv pip install --python $py --no-deps train\tools\llama.cpp\src\gguf-py
```

没有 uv 就用 `py -3.12 -m venv .venv` 建环境，再用 pip 装同一组包（`.venv\Scripts\python.exe -m pip install …`）。
`gguf-py` 目录里需要有 `README.md`（也在源码包里），否则生成元数据会失败。

## 为什么不用官方工具

- **`llama-export-lora` 拿不到**：Windows 预编译包里没有这个程序，要用就得自己编译整个 llama.cpp。
- **它会产生巨大的中间文件**：它把量化底座解量化后输出成 F16，14B 约 28 GB，之后还得再跑一次量化才能回到 Q4_K_M。本机 C 盘放不下。
- **「解量化后重新量化」本身不干净**：用官方量化算法把没改动的权重重新量化一遍，Q4_K 有约 0.01% 的字节会变，Q6_K 约 2.4% 会变。

`merge_lora.py` 的做法避开了这三点：复制一份底座，只在副本上改写被 LoRA 命中的张量，其余字节一律不动；量化张量保留每个块原有的缩放系数，只调整整数档位。

## 取整方式

这是这套工具最重要的一个取舍。

底座权重本来就落在量化档位上。如果只是把新权重「就近取整」，那么小于半个档位间距的改动会全部消失。而典型微调的权重改动只有档位间距的百分之几，这样合并等于把适配器整个丢掉。

标准流程是先把 LoRA 合并进 16 位权重再量化。那时权重不在档位上，一个很小的扰动也有 |改动| / 间距 的概率把权重推过取整边界，期望意义上扰动是被完整保留的。所以 `merge_lora.py` 默认用**随机取整**：以这个概率变动一格，种子固定，结果可复现。它是对标准流程的等价近似。

| 取整方式 | 实测保留系数 | 适用场景 |
|---|---|---|
| `stochastic`（默认） | 约 0.96–0.98 | 正式合并 |
| `nearest` | 约 0.62 | 对照实验 |

随机取整的代价是落地扰动的幅度会比预期大（实测 2–5 倍），这是标准流程同样存在的现象。

## 脚本一览

| 脚本 | 作用 |
|---|---|
| `merge_lora.py` | 原地合并，含自检和方向核对，是核心工具 |
| `import_model.py` | 按人格 Modelfile 把 GGUF 导入 Ollama |
| `compare_models.py` | 两个模型在同一组问题上的 A/B，微调前后评测也能用；查分题走插件 `tool.py` 的循环（`cli.py` 的接口变了之后这里跟着改过） |
| `make_placeholder_lora.py` | 生成占位 LoRA，只用于演练 |

## 预演记录（2026-12-15）

占位 LoRA：秩 8，alpha 16，覆盖 40 层的全部 7 个线性层，扰动幅度为权重标准差的 1%。

| 步骤 | 结果 |
|---|---|
| 转成 GGUF | 560 个张量，64.2 MB，用只含配置文件的底座目录完成 |
| 复制底座 | 8.64 GiB，31 秒 |
| 合并（280 个张量） | 651 秒 |
| 合并统计 | F16 保留系数 1.00；Q4_K 0.96；Q6_K 0.98 |
| 回读抽查 | 被改写的 3 个张量与底座不同，未改写的 3 个与底座相同 |
| 导入 Ollama | 成功，9.3 GB，Q4_K_M |
| 行为对比（对原模型） | 查分题 3/3 通过且工具参数一致；固定提示词 5 道里 2 道逐字一致，平均相似度 0.87；速度不变 |
| 放大 10 倍再合并一份 | 602 秒；保留系数 F16 1.00、Q4_K 0.94、Q6_K 0.96 |
| 方向核对（10 倍版本） | 正确适配器：F16 为 1.00，Q4_K 0.47–0.72，Q6_K 0.73–0.96；对照组 −0.02–0.05 |
| 行为随强度的变化 | 与原模型的平均相似度：不合并 1.00，1 倍 0.87，10 倍 0.59；查分题在各强度下都通过 |

导出和导入的两个细节：

- `ollama create` 会把 GGUF **复制**进模型库，不是硬链接，所以导入期间磁盘要放得下两份。导入成功后原文件可以删。
- Ollama 0.40.22 起，本地模型的清单放在 `models\manifests-v2\` 下，更早版本放在 `models\manifests\` 下。`merge_lora.py` 两种都支持。

## 已知限制

- 只会合并 F32、F16、Q4_K、Q6_K 四种类型的张量。`qwen3:14b` 的 Q4_K_M 里，线性层正好是这几种；遇到其他类型会直接报错并指出是哪个张量。
- 适配器如果改了词嵌入或输出层，合并后新增的 token 不会被处理。
- 合并是单进程的，约 12 分钟。对偶尔合并一次来说够用。
- 占位 LoRA 只是随机扰动，预演只能证明「链路通、模型不坏、数学方向对」，证明不了真实适配器的效果。真实效果要等训练后用 `compare_models.py` 对比。
