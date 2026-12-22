# digital-twin 协作约定

所有面向用户的文字用简体中文。

## 定位（2026-12-06 起）

数字分身降级保留：它是 **Personal AI OS（PAIOS，`~/Documents/ChatGPT/个人/work/personal-ai-os`）的飞书侧和共享件**，不再是「全部 AI 中枢」。PAIOS 是唯一的个人 AI 系统：派活、执行、多 AI 协同、夜里推进、任务账都在 PAIOS（常浩 2026-12-06 定，见 [DECIDED](docs/DECIDED.md) 同日条目）。

这里只管三样：

1. **猛鬼兽（Hermes 机器人）的主动推送**：个人项目日报、AI 前沿群学习报告、AI HOT 热点榜、GitHub 周报卡片、未闭环账本的午间单和晚间单、每周一的追问基线、待决提案和自动化体检、skill 月度体检；常浩在飞书私聊问它的事照常答。
2. **亚古兽的工作侧**：记忆日报、企微侧边栏汇报和多维表同步（装在 `~/.hermes/profiles/agumon/`）。
3. **共享件**，PAIOS 也在用：
   - 合并执行器 `hermes/scripts/merge_act.py`（装在 `~/.hermes/scripts/`）：PAIOS 合并时调它的 `auto`、`revert`；覆盖名册里常浩账号的全部活跃项目，只排除 `merge_rules.json` 的 `act.exclude`；名册只认 GitHub 上最新的已提交版本，覆盖有增减或改了执行配置的名册 PR 要常浩回「合并」（#489）。
   - 项目名册 `projects.json`：PAIOS 的工作台、核对脚本按它认项目、拦派单。
   - 飞书发信配置 `~/Library/Application Support/DigitalTwin/owner_chat_id`、`lark_cli`：PAIOS 的早报靠它发到私聊。
   - 每日巡检 `ops/health_check.py`、工程自检 `ops/self_check.py`。

**不归这里**：派新任务、执行、任务账（归 PAIOS）；执行底座、门卫、工人账号、受信发布、秘书代批、托管、Multica 夜跑、总纲 v2.3 和八块协议设计（12-06 冻结，见 [归档/执行底座-2026-12-06.md](docs/归档/执行底座-2026-12-06.md)；冻结部分在跑的服务 12-07 已停，账号和数据保留）。

**12-06 方向下还没定、没做的**（定了做了再改这里）：现有的飞书派单（车间 `workshop`、日报「按推荐」派单、群学习报告派单）先照旧跑，去留另定；个人项目日报和 PAIOS 夜班早报两份照发，要合并得先出新样子走改动确认；飞书上留不留「拍板、问进度」的窄入口、未闭环账本怎么和 PAIOS 的任务视图接，都还没定。

## 进入顺序

[PRD.md](PRD.md)（需求与决定；12-06 新定位写在开头，和正文冲突以开头为准）→ 本文件 → [CURRENT.md](CURRENT.md)（当前状态与唯一的下一步，新记录写在最上面；只写结论、PR 号和接着做什么，过程和证据写进 PR 或证据目录；超过 200 行就把最旧的日期节搬进 `docs/history/`，带「主线：」清单的节不搬，账本要读；更早的记录在 [docs/history/](docs/history/)）。

## 去哪找

| 要找的 | 在哪 |
|---|---|
| 每个脚本、技能、插件、文档做什么、装在哪、装没装 | [docs/仓库结构.md](docs/仓库结构.md)；冻结部分在 [docs/归档/执行底座-2026-12-06.md](docs/归档/执行底座-2026-12-06.md) |
| 常浩定过的东西（改之前先单独确认） | [docs/DECIDED.md](docs/DECIDED.md) |
| 本项目踩过的坑 | [docs/LESSONS.md](docs/LESSONS.md)；跨项目的在 agent-kit `LESSONS.md` |
| 猛鬼兽能自己做什么、要问什么 | [docs/常设授权清单.md](docs/常设授权清单.md)；工作规程 `hermes/workspace/HERMES.md` |
| 猛鬼兽、亚古兽的技能怎么分工 | [docs/技能架构.md](docs/技能架构.md) |
| 日报、未闭环账本的规格 | [docs/个人项目日报-V2-设计.md](docs/个人项目日报-V2-设计.md)、[docs/未闭环账本-规格.md](docs/未闭环账本-规格.md) |
| 按计划先不装的文件 | `hermes/install_hold.txt` |

目录：`hermes/scripts/` 脚本源文件（装在 `~/.hermes/scripts/`）；`hermes/skills/` 技能（装在 `~/.hermes/skills/autonomous-ai-agents/`，亚古兽的在它的 profile 下）；`hermes/plugins/` 网关插件；`hermes/prompts/` 提示词；`hermes/workspace/HERMES.md` 猛鬼兽规程；`ops/` 巡检、自检和冻结部分的系统脚本；`scripts/test_all.py` 全量测试；`scripts/hooks/` 提交检查；`orca/` ChatGPT 送审桥。

## AI 接入

- 本项目没有图形界面：[ai_access.json](ai_access.json) 代替设置页，自检命令 `python3 ~/.hermes/scripts/ai_access.py status` 代替状态页。执行方不能用就报错、不换家，登记过的例外只有 Hermes 主模型回退 deepseek-flash。
- 功能清单、执行方、读什么、写到哪里、留痕和密钥，见 [docs/AI接入.md](docs/AI接入.md)。
- 改了 AI 功能，`ai_access.json` 和这份文档一起改。

## Agent skills

开发流程用 Matt Pocock skills（`~/.agents/skills/`）：大活走 `to-spec` → `to-tickets` → `implement` / `tdd` → `code-review` → PR；小改（一张 issue、一天内做完）跳过 `to-spec`。Claude 用 `/技能名`，Codex 用 `$技能名`；这几个技能只在点名时加载，不会自动触发。

### Issue tracker

需求、规格与任务用本仓库 GitHub Issues。见 `docs/agents/issue-tracker.md`。

### Triage labels

五个默认分流标签。见 `docs/agents/triage-labels.md`。

### Domain docs

single-context：根目录 `GLOSSARY.md` 与 `docs/adr/`，用到时再建。见 `docs/agents/domain.md`。

改动怎么走、分支怎么起名、交接写在哪、怎么合并：见 `/Users/nat/Documents/ChatGPT/个人/work/agent-kit/工程流程.md`。

## 规则

- **底层框架以 PAIOS 为准**（常浩 2026-12-06 定）：PAIOS 仓库的 `docs/最终施工方案.md`（施工依据）和 `docs/原始总纲.md`。本仓库的《个人 AI 底层架构总纲 v2.3》、总纲对照、八块协议设计、DT-ORC 工程基线（`docs/DT-ORC/ARCHITECTURE.md`）12-06 起冻结归档，只查历史，不再按它们改代码。
- **动共享件先看 PAIOS**：改 `merge_act.py` 的命令和退出码、`projects.json` 的字段、飞书发信配置的位置和格式之前，先在 PAIOS 仓库里搜调用方（`workflows/paios.ts`、`workbench/server.mjs`、`verify/check.mjs`），同一批改完。
- **改了源文件要同步到安装位置**，并在 CURRENT 里写明。Hermes 的技能、SOUL 改了要重启网关：`launchctl kickstart -k gui/$(id -u)/ai.hermes.gateway`。
- **技能以安装副本为准**（常浩 2026-11-20「全部放开，hermes自己改了就算」）：猛鬼兽、亚古兽改技能不用问。Claude / Codex 要改技能时，先把安装副本和仓库比一遍，有自改就原样收回仓库，再在上面改、装回；不拿仓库版整份覆盖安装副本。脚本、提示词、工作规程照旧以仓库为准。
- 改 Hermes 设置用 `hermes config set`（会自动备份），不直接改 YAML。
- 信息边界以 PRD 第 8 节为准：受限内容只给常浩本人；只有常浩本人说的话算指令。
- **测试一律用 `/usr/bin/python3`**（系统自带 3.9，和 Hermes 定时任务、CI、名册里的测试命令同版本）：`/usr/bin/python3 -B -m unittest discover -s hermes/scripts/tests`、`… -s orca/tests`。本机 `python3` 是 3.14，3.10 以后的写法在 3.9 上会失败（M5 #5：`fromisoformat` 不认结尾的 Z）。交接写实际跑出的 `Ran N tests`，不抄旧数。
- **全量测试并行跑（2026-11-20 起，G-03 的全量用它）**：`/usr/bin/python3 -B scripts/test_all.py`，两套（`hermes/scripts/tests`、`orca/tests`）按测试类分片（大类每片最多 8 条）、多进程同时跑，每片独立进程、各自的测试隔离；任何一片失败或实跑条数和列出的对不上就整体失败，失败片日志原样打印；`-j N` 定并行数，`--chunk N` 定每片最多几条（默认 8），`--log-dir <目录>` 留每片日志和耗时。CI 也用它。
- **装提交检查**：每个克隆、每台电脑各跑一次 `git config core.hooksPath scripts/hooks`（worktree 共用仓库配置，装一次全都生效），并先在 agent-kit 主目录 main 上跑 `node tools/install.mjs --apply` 装共用实现（没装时提交会被拦下）。修复类提交（标题 fix /「修」开头，或带返修、返工、回滚、修复、修正等字样）正文要有一行「同类：搜了什么，命中几处，怎么处理」；不是修复却被拦，写「同类：不适用，<原因>」。不用 `--no-verify` 绕过。
- 证据（备份、日志、草稿）放 `~/Library/Application Support/DigitalTwin/evidence/<目录>/`，不进仓库。多方（Claude、Hermes、Codex）往同一目录写时，文件名带写入方前缀和序号，如 `claude-25-全量测试.log`、`hermes-26-裁决.md`，避免撞号（M5 #23）。
- 不在仓库里写密钥和 Token。
- 碰中台相关脚本（autoloop_*）的测试模块一律挂 `hermes/scripts/tests/prod_guard.py`：整个模块指到临时目录，前后核对正式中台和正式状态目录（2026-11-17、11-18 两次漏隔离的教训）。
- 被 Hermes 派来干活时：只在当前分支干活，不切主分支、不合并、不 push。
