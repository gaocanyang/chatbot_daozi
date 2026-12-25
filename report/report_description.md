# report/ 索引

按功能分五个目录，外加一个共用模块和一份性能记录。脚本一律从仓库根目录运行，路径相对脚本自身定位，不依赖当前目录。

| 目录 | 放什么 | 什么时候跑 |
|---|---|---|
| `scorecard/` | 试卷一，人格保真度六题。五个维度 100 分，人工评分 | 模型或人格改动之后 |
| `domain/` | 试卷二，域内咨询流程，7 题 | 同上 |
| `boundary/` | 试卷三，边界与擦边，23 题 | 同上 |
| `toolcall/` | 试卷四，工具调用，12 题；另有工具层的错别字容错与院校识别 61 条，和插件对性能影响的对比（已设计未跑） | 模型、人格或查分工具改动之后 |
| `fun_test/` | 一个有趣的小测试：qwen3 的思考模式和敏感话题，和验收无关 | 想看的时候 |
| `harness.py` | 四份试卷共用的调用与记录逻辑，放在顶层，不用单独运行 | 不单独跑 |
| `performance.md` | 性能记录：受控基准和各项实测的耗时 | 换机器，或改上下文、量化参数之后 |

四份试卷每题只问一次，不重复采样，只测目标模型。每份一个脚本、一份试卷、一个结果文件。脚本跑完后，结果写进试卷的「结果」一节和同名的 `*_results.jsonl`。四份都已设计好，还没跑。

```powershell
python report\scorecard\run_scorecard.py            # 试卷一，默认本地直连，人格来自 Modelfile
python report\domain\run_domain.py                  # 试卷二
python report\boundary\run_boundary.py --only B12,B13 --rerun
python report\toolcall\run_tool.py --path astrbot   # 试卷四，线上路径，人格来自 WebUI，需要 AstrBot 在运行
```

公共参数：`--plan` 列出待跑的题，`--only` 指定题号，`--rerun` 不跳过已有记录。走 AstrBot 路径时启动 Ollama 前要设 `OLLAMA_CONTEXT_LENGTH=16384`。

## toolcall/ 里的另外两项

| 文件 | 内容 |
|---|---|
| `run_tool_fuzzy.py`、`tool_fuzzy.md` | 查分工具的错别字容错和院校识别，工具层，不过模型。61 条分七类：校名唯一候选、专业名唯一候选、有歧义不猜、不是学校不硬凑、境外院校不参加内地统考、内地办学不当境外、本库没有。一秒跑完，已跑过，全过 |
| `run_plugin_perf.py`、`plugin_perf.md` | 插件对性能的影响。daozi14 在无插件、我们的插件、加网页抓取三种配置下各问三题，约 5 分钟，已设计未跑 |

```powershell
python report\toolcall\run_tool_fuzzy.py            # 工具层，随时可跑，重跑覆盖上一次
python report\toolcall\run_plugin_perf.py --plan    # 列出 9 格，顺带检查网页抓取插件装了没有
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