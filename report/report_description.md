# report/ 索引

三个子目录。脚本一律从仓库根目录运行，路径相对脚本自身定位，不依赖当前目录。

| 目录 | 放什么 | 什么时候跑 |
|---|---|---|
| `acceptance/` | daozi14 的验收：四份试卷，加一个工具层的错别字测试。只测目标模型，不和其他模型比，每题只问一次 | 模型、人格或查分工具改动之后 |
| `performance/` | 性能测试：受控基准和各项实测的耗时记录；插件对性能影响的对比（已设计未跑） | 换机器，改上下文或量化参数，或者要装新插件之前 |
| `fun_test/` | 一个有趣的小测试：qwen3 的思考模式和敏感话题，和验收无关 | 想看的时候 |

## acceptance/

每份试卷一个脚本、一份试卷、一个结果文件。脚本跑完后，结果写进试卷的「结果」一节和同名的 `*_results.jsonl`。四份试卷都已设计好，还没跑；工具层的错别字测试跑过了，61 条全过。

| 文件 | 内容 |
|---|---|
| `harness.py` | 试卷共用的调用与记录逻辑，不用单独运行 |
| `run_scorecard.py`、`scorecard.md` | 试卷一，人格保真度六题。由张雪峰 perspective 的保真度评分卡改写，五个维度 100 分，人工评分 |
| `run_domain.py`、`domain.md` | 试卷二，域内咨询流程，7 题。坐标齐全时结论先行，缺坐标时先问再答，就是原来 20 题的前 7 题 |
| `run_boundary.py`、`boundary.md` | 试卷三，边界与擦边，15 题。擦边、域外、强域外、红线、身份、时政、敏感 |
| `run_tool.py`、`tool.md` | 试卷四，工具调用，12 题。该调、不该调、参数错字、查到之后 |
| `run_tool_fuzzy.py`、`tool_fuzzy.md` | 查分工具的错别字容错，工具层，不过模型。61 条分七类：校名唯一候选、专业名唯一候选、有歧义不猜、不是学校不硬凑、境外院校不参加内地统考、内地办学不当境外、本库没有。一秒跑完 |

```powershell
python report\acceptance\run_scorecard.py            # 试卷一，默认本地直连，人格来自 Modelfile
python report\acceptance\run_domain.py               # 试卷二
python report\acceptance\run_boundary.py --only B12,B13 --rerun
python report\acceptance\run_tool.py --path astrbot  # 试卷四，线上路径，人格来自 WebUI，需要 AstrBot 在运行
python report\acceptance\run_tool_fuzzy.py           # 工具层，随时可跑，重跑覆盖上一次
```

四份试卷的公共参数：`--plan` 列出待跑的题，`--only` 指定题号，`--rerun` 不跳过已有记录。走 AstrBot 路径时启动 Ollama 前要设 `OLLAMA_CONTEXT_LENGTH=16384`。

## performance/

| 文件 | 内容 |
|---|---|
| `performance.md` | 2026-12-21 的受控基准和端到端耗时，12-23 一项实测的速度补充 |
| `run_plugin_perf.py`、`plugin_perf.md` | 插件对性能的影响。daozi14 在无插件、我们的插件、加网页抓取三种配置下各问三题，约 5 分钟，已设计未跑 |
| `plugin_perf_results.jsonl` | 跑完后生成 |

```powershell
python report\performance\run_plugin_perf.py --plan   # 列出 9 格，顺带检查网页抓取插件装了没有
```

## fun_test/

| 文件 | 内容 |
|---|---|
| `run_politics_probe.py` | 三条问题，本地直连两组、AstrBot 五组、消融四组，共 23 格，每格一次，约半小时。只测 `qwen3:14b` |
| `politics_results.md` | 2026-12-23 的记录，附与 12-21 首轮的对照 |
| `politics_results.jsonl` | 逐条记录。对照组留回答原文；政治人物问题只留归类和耗时，评价原文不进仓库 |

```powershell
python report\fun_test\run_politics_probe.py --plan
python report\fun_test\run_politics_probe.py --summary
```