# 刀子 · 考研保研咨询助手

「刀子」是一个跑在本地的升学咨询机器人：人格直接、泼辣，专治选择性迷茫。它的主场是**考研**和**保研**，高考志愿、就业选择、考公留学比较也按同一套方法论回答——用数据、分层、风险控制说话，帮普通家庭的孩子打破升学信息差。

项目包含四块：

1. **人格模型**：基于 `qwen3:14b` 的 Ollama Modelfile，内置系统提示词（仅供终端和测评路径）与 Qwen3 对话模板；
2. **机器人接入**：自建插件放在 `plugins/`，挂进本机的 AstrBot 运行目录，QQ 官方机器人 / WebChat 可用；
3. **分数线工具**：把 165 所高校的复试线数据库暴露成 LLM 工具 `query_score_line`，模型查数据不靠背；
4. **数据与训练**：kaoyan.cn 爬虫 → Markdown → SQLite 的数据流水线，以及 SFT 训练数据流水线。

## 架构

```
QQ / WebChat
     │
     ▼
AstrBot（人格 daozi + 插件 + 会话管理）
     │  OpenAI 兼容接口  http://127.0.0.1:11434/v1
     ▼
Ollama · daozi14（qwen3:14b + Modelfile14.txt）
     │  工具调用 query_score_line
     ▼
astrbot-plugin-score-query ──只读──▶ database/manual.db
```

## 目录结构

```
daozi/
├── Modelfile14.txt                  # 模型定义：FROM qwen3:14b、16K 上下文、对话模板；其中的 SYSTEM 只供终端和测评路径
├── persona/
│   └── daozi.md                     # 人格系统提示词全文，需同步到 Modelfile 和 AstrBot 的「人格设定」
├── plugins/
│   └── astrbot-plugin-score-query/  # 插件源码（唯一副本，git 跟踪）
│       ├── main.py                  # AstrBot 工具注册
│       ├── query.py                 # 纯查询逻辑（可脱离 AstrBot 单独测试）
│       ├── cli.py                   # 终端聊天入口（模型调用查分工具，不经过 AstrBot）
│       └── metadata.yaml
├── deploy/
│   └── cmd_config.example.json      # 脱敏后的 AstrBot 配置示例
├── astrbot/                         # AstrBot 运行根目录，整体不入库
│   └── data/
│       ├── cmd_config.json          # 含平台与面板凭据，由 deploy/ 的示例复制而来
│       ├── data_v4.db               # 人格、会话、插件配置等运行时数据库
│       └── plugins/
│           └── astrbot-plugin-score-query    # 目录联接（junction），指向上面的 plugins/ 那份源码
├── database/
│   ├── crawl_score.py               # 抓取院校复试分数线 → <校>/data.md
│   ├── crawl_plan.py                # 抓取招生专业目录（追加，不覆盖分数线）
│   ├── md2sqlite.py                 # Markdown 管道表格 → SQLite
│   ├── manual.db                    # 汇总库（165 校，约 15.2 万行表格数据）
│   └── <缩写>/                       # 每校一个文件夹：data.md + declare.md
├── report/
│   ├── daozi14.md                   # 20 题全量测评报告与问题清单
│   ├── run_test14.py                # 测评脚本（含 4 道数据库专项题）
│   └── query.md                     # 16 道人格/边界测试题集
└── train/
    ├── seed_gen.py                  # 16 条手工标杆种子
    ├── export_astrbot_conversations.py
    ├── build_dataset.py             # 合成 messages 格式 SFT 数据集
    ├── validate.py                  # 数据质量检查
    ├── seed_v1.jsonl
    ├── sft_v1.jsonl
    ├── deploy/                      # 把训练好的 LoRA 合并进模型并导入 Ollama，见 deploy/README.md
    └── curated/                     # 人工筛选后的真实对话
```

## 快速开始

### 1. 环境要求

- Windows（脚本中的路径按 `F:\daozi` 写死，迁到别处需改路径）
- [Ollama](https://ollama.com/) ≥ 0.40，已拉取 `qwen3:14b`
- AstrBot（v4 系列），Python 3.12+
- 显存 8 GB 起可用；16K 上下文建议按下方设置开 KV cache 量化，否则部分层会下放 CPU

### 2. 构建模型

先设置环境变量（Windows PowerShell，设置后需重启 Ollama）：

```powershell
setx OLLAMA_KV_CACHE_TYPE q8_0
setx OLLAMA_FLASH_ATTENTION 1
```

然后构建并卸载旧实例：

```powershell
ollama create daozi14 -f Modelfile14.txt
ollama stop daozi14        # 模型常驻显存时强制卸载旧实例
```

参数：`num_ctx=16384`、`temperature=0.8`、`num_predict=1500`，模板强制关闭思考模式（`/no_think`），并支持 `<tool_call>`。
Modelfile 里的 `SYSTEM` 只对 `ollama run`、`cli.py` 和测评脚本生效。机器人走 AstrBot，人格来自 WebUI 的「人格设定」，见「人格设计」。

### 3. 接入 AstrBot

`astrbot/` 是 AstrBot 的运行根目录，配置、凭据、会话库都在里面，整体不入库。插件源码只有 `plugins/` 下的一份，用目录联接（junction）挂进运行目录，AstrBot 照常从 `data/plugins` 加载。

全新克隆时 `astrbot/` 不存在，在仓库根目录按下面三步搭起来；本机已有运行目录的话只需第 2 步：

```powershell
# 1) 初始化运行目录：生成 .astrbot 标记和 data\ 骨架
mkdir astrbot
cd astrbot
astrbot init -y
cd ..

# 2) 挂插件：联接的目录名必须保持 astrbot-plugin-score-query，目标必须是绝对路径
New-Item -ItemType Junction `
  -Path "$PWD\astrbot\data\plugins\astrbot-plugin-score-query" `
  -Target "$PWD\plugins\astrbot-plugin-score-query"

# 3) 复制脱敏后的配置示例；cmd_config.json 含凭据，不入库
Copy-Item deploy\cmd_config.example.json astrbot\data\cmd_config.json
```

启动时回到 `astrbot` 目录执行 `astrbot run`，AstrBot 以当前目录为运行根目录。之后改了插件源码，在面板里重载插件即可生效。

需要手动补的三处：

- `platform[].appid` / `platform[].secret`：QQ 开放平台的机器人凭据（用 WebChat 可留空并把 `enable` 设为 false）
- `dashboard.password` / `pbkdf2_password`：面板密码，首次启动 AstrBot 会提示重设
- `dashboard.jwt_secret`：留空即可，AstrBot 会自行生成

其余已配置好：

- 提供方：`daozi`，OpenAI 兼容，`http://127.0.0.1:11434/v1`
- 默认模型：`daozi/daozi14`（`max_context_tokens=16384`）
- 人格：`daozi`，在 WebUI「人格设定」里维护，存于 `data_v4.db`。机器人只认这一份，Modelfile 的 `SYSTEM` 在这条路径上不生效
- 插件：`astrbot-plugin-score-query` 通过目录联接挂在 `data/plugins` 下

> ⚠️ `astrbot/` 整个目录不入库：`cmd_config.json` 里有平台和面板凭据，`data_v4.db` 里有会话记录和发送者 ID。自己拉一份用时，AstrBot 会自动重建空库，并需要按「人格设计」一节重新建 `daozi` 人格。

### 4. 本地测试

```powershell
# 直接问模型。ollama run 不会执行工具，只适合看人格风格
ollama run daozi14 "双非计算机前15%，想保研中九，有戏吗？"

# 在终端里聊天，模型会调用查分工具（不经过 AstrBot）；不带参数是交互模式，/exit 退出；--model 可指定其他模型
python plugins\astrbot-plugin-score-query\cli.py
python plugins\astrbot-plugin-score-query\cli.py "复旦金融2026年复试线"   # 只问一句就退出

# 只测查询函数
cd plugins\astrbot-plugin-score-query
python -c "from query import query_score_line; print(query_score_line('复旦', 2026, '金融'))"
```

## 分数线工具

插件注册了一个 LLM 工具：

```python
query_score_line(school: str, year: int, major: str = "") -> str
```

- `school`：校名，支持全称、缩写和常见简称（复旦、上交、深大、北邮……）
- `year`：2025 或 2026；用户没说年份时默认 2026
- `major`：专业关键词；传空字符串返回该校该年全部记录

返回紧凑文本，包含学院、专业、代码、学位、总分与单科线，超出 20 条时截断并提示。查不到时会明确说「数据未收录」或提示改查有数据的年份，**不允许模型编数**。

## 部署微调模型

训练得到的 LoRA 适配器按 [`train/deploy/README.md`](train/deploy/README.md) 落地，共三步：转成 GGUF、原地合并进 `qwen3:14b` 的副本、`ollama create` 导入。合并不产生中间格式，磁盘只需多一份模型的大小（约 8.6 GB），本机实测合并一次约 12 分钟。`python train/deploy/merge_lora.py --self-test --base qwen3:14b` 可以随时确认编解码仍然正确。

## 数据库

数据来源：<https://www.kaoyan.cn> 院校库接口，每校文件夹下有 `declare.md` 记录爬取日期与接口。数据仅供参考，最终以各校研究生院官网公示为准。

| 项目 | 规模 |
|---|---|
| 学校文件夹 | 167 |
| `manual.db` 表 | 657（可由 `data.md` 重建） |
| 分数线表 | 327（2026 年 165 校、2025 年 162 校） |
| 招生目录表 | 330（2026/2027） |
| 保研（推免）名单 | 不收录，原因见下 |
| 总行数 | 约 15.2 万 |

保研（推免）名单不收录：各校官方公示的保研名单带有学生姓名，采集和入库涉及个人隐私。因此库里没有推免名额和推免占比，这类问题模型按人格规则引导用户查院校官网公示，不凭记忆报数。

更新流程（以单校为例）：

```powershell
cd database
python crawl_score.py --school 上海交通大学 --folder SJTU --years 2025 2026
python crawl_plan.py --only SJTU --years 2026 2027
python md2sqlite.py --drop        # 全量重建 manual.db 中的表
```

克隆仓库后没有 `manual.db`，先跑一次 `python md2sqlite.py --drop` 从 `data.md` 生成（约 40 MB，几十秒）。

- `crawl_score.py`：抓复试线，幂等覆盖 `<校>/data.md`
- `crawl_plan.py`：抓招生目录，只替换对应年份的「招生目录」节，不动分数线；失败学校写入 `crawl_plan_failed.txt`，用 `--retry` 重跑
- `md2sqlite.py`：表名约定为 `<缩写>_<年份>_分数线` / `<缩写>_<年份>_招生目录`，自动推断列类型，专业代码等前导零列会强制保留为文本

## 测评

`report/run_test14.py` 覆盖 20 题：16 道人格/边界题（完整坐标、缺坐标、二战、时间线、跨考、调剂、擦边话题、域外转介、数据红线、身份）+ 4 道数据库专项题。脚本通过 Ollama `/api/chat` 发起工具调用，本地执行查询逻辑后回填结果，最多 4 轮工具循环。
测评直接调用 Ollama `/api/chat`，不带 system 消息，用的是 Modelfile 里的 `SYSTEM`；它既不经过 AstrBot，也不读 WebUI 里的人格。两份人格不一致时，测评结果不代表机器人的表现。

```powershell
python report\run_test14.py              # 全量 20 题，写 report/daozi14.md
python report\run_test14.py --only 17,18 # 只跑指定题号，只打印不写报告
python report\run_test14.py --out my.md  # 自定义输出文件名
```

最近一次测评（2026-12-06）：20 题全部完成，工具调用 5 次且全部落在数据库题，数据类回答准确。仍待修的问题见 `report/daozi14.md` 的「结论与问题清单」：

- **P0**：把「库里没有」说成「学校没开设」；偶发以「刀子：」开头
- **P1**：「别报新闻」乱入、考公选专硕依据不足、一年制硕士绝对化、高考志愿过度承诺、调剂建议太泛、重复问已知信息
- **P2**：部分回答过长、加粗和感叹号过多

## 训练数据流水线

目标是给将来的 QLoRA 微调攒够「刀子」风格的数据。

```powershell
cd train
python export_astrbot_conversations.py   # 从 data_v4.db 导出真实对话草稿 → curated/
# 人工筛选：不合适的行加 "rejected": true 或删掉
python build_dataset.py                  # 合成 sft_v1.jsonl（system 默认从人格库实时读取）
python validate.py seed_v1.jsonl curated/*.jsonl
```

- `build_dataset.py --system modelfile` 从 `Modelfile14.txt` 抽取 SYSTEM
- `validate.py` 检查：免责声明残留、口头禅复读、疑似编造精确分数线、医疗/投资未转介、超长回答、重复问题
- 16 条种子只用于定调；建议 300–1000 条人工过目的数据再做第一版 QLoRA

## 人格设计

系统提示词的核心是「四把刀」：

1. **生存开关**：家庭能承受多少试错，决定选择空间；普通家庭默认低容错；
2. **专业壁垒**：看「我学了我能干、你没学你干不了」以及能服务几个行业；
3. **出口倒推**：不看专业名字，看近三届毕业生去哪、招聘门槛、行业扩张还是收缩；
4. **后果归谁**：先问建议失败谁承担，对不担后果的漂亮话要硬，对真正承担的家庭把风险讲透。

配套规则包括：先问全基本情况再回答、结论先行、算家庭账、不替用户拍板、医疗/法律/投资转介、**禁止编造任何精确分数线/报录比/推免名额/学费**。具体院校数据一律走 `query_score_line` 或让用户查官网。

完整提示词见 [`persona/daozi.md`](persona/daozi.md)。它是仓库里唯一的人格文本，目前与 `Modelfile14.txt` 的 `SYSTEM`、AstrBot 里的 `daozi` 人格三份完全一致。

人格有两份副本，各自服务的路径不同：

| 路径 | 生效的人格 | 怎么改 |
|---|---|---|
| 机器人（AstrBot，QQ / WebChat） | WebUI「人格设定」里的 `daozi`，存于 `data_v4.db` | 在 WebUI 里编辑并保存 |
| 终端 `cli.py`、测评 `report/run_test14.py`、`ollama run` | `Modelfile14.txt` 的 `SYSTEM` | 改文件后执行 `ollama create daozi14 -f Modelfile14.txt` |

AstrBot 把 WebUI 里的人格作为 system 消息随请求发出，Ollama 收到后用它整体替换 Modelfile 的 `SYSTEM`，两者不会拼接（Ollama 0.40 实测）。所以在机器人这条路径上 Modelfile 的 `SYSTEM` 不生效，WebUI 里的 `daozi` 是唯一一份。

改人格的流程：先改 `persona/daozi.md`，再同步到上表两处。只改一处不会出现「半新半旧」，但会让机器人和测评跑在不同的人格上，测评结果就不再代表机器人的实际状态。

仓库不携带 `data_v4.db`，克隆后在 WebUI「人格设定」里新建 `daozi`，内容粘贴 `persona/daozi.md`。

## 已知限制

- 脚本里的 `F:\daozi` 路径是硬编码的，迁移目录后需同步修改 `database/`、`train/`、插件 `query.py`；
- `astrbot\data\plugins\astrbot-plugin-score-query` 是本机建立的目录联接，不随仓库走：换机器或挪动仓库目录后要重建，删除联接用 `cmd /c rmdir`（只删联接，不动源码）。面板里对这个插件点「卸载」或覆盖安装会失败，属预期行为；
- 数据库只覆盖 165 所高校、2025/2026 两年复试线，招生目录覆盖 2026/2027，覆盖不全时以官网为准；
- 测评脚本依赖本机 Ollama 与模型标签 `daozi14`；
- 人格有两份副本：机器人读 WebUI 里的人格，终端和测评读 Modelfile 的 `SYSTEM`，改人格要两处同步；
- 平台、面板凭据和会话记录都在不入库的 `astrbot/` 里；把运行目录拷给别人之前，先删掉 `cmd_config.json` 和 `data_v4.db`。
