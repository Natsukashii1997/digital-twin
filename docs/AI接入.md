# AI 接入

[AGENTS.md](../AGENTS.md)「AI 接入」一节的明细，2026-12-23 从那里逐行原样搬来（#523），写法没改，只改了相对链接的路径。文中「本节」指本文件；AGENTS.md 只留结论和链接。

全局规则 P-13 要求：本应用里 AI 产出的东西，谁做的、怎么接进来的、读什么、写到哪里都看得清，改设置就能切换。本项目没有图形界面，所以用配置文件代替设置页，用自检命令代替状态页：

- 配置：仓库根目录 [ai_access.json](../ai_access.json)（功能清单、出厂默认值，改了要和本节一起改）；常浩切换后的选择存在 `~/Library/Application Support/DigitalTwin/ai-access.json`，只由 `ai_access.py set` 写，下一次调用生效，不用改代码、不用重启。
- 自检命令：`python3 ~/.hermes/scripts/ai_access.py status`（`--json` 给机器读）。工程自检（并进每天 10:00 的个人项目日报）会跑它，车间默认执行方不能用、或 Hermes 主模型走的本机 Claude 没登录时才在日报里说（后者附带代理的登录命令，#180、全局坑 G-27）。
- 切换车间默认执行方：`python3 ~/.hermes/scripts/ai_access.py set default claude|codex`。Hermes 自己的模型用 `hermes config set model.default …` 切换，要重启网关。
- Hermes 自己的模型（2026-11-10 起，PRD F10.1、F10.3 修订）：主对话和带模型的定时任务用 Claude `claude-opus-5-5[1m]`，经插件 `claude-subscription-directsdk-experimental` 调本机官方 `claude` 命令行（本机 CLI，Claude 会员额度）；辅助任务用 openai-codex `gpt-6-luna`；回退 deepseek-flash。亚古兽主模型 openai-codex `gpt-6.2-sol`、思考 xhigh（Codex 会员额度；2026-11-11 起是 gpt-6.1-sol，后改 6.2；11-27 起账号暂时用不了 6.2、每次被拒都给共用凭证挂一年冷却、连带猛鬼兽辅助任务失效，11-30 常浩充值会员后 `hermes auth refresh openai-codex` 恢复），其余同猛鬼兽；配置在 `~/.hermes/profiles/agumon/config.yaml`，用 `hermes -p agumon config set …` 改，改完重启 `ai.hermes.gateway-agumon`。

功能清单（id 和 ai_access.json 一致）：

| id | 功能 | 执行方 | 接入方式 | 读 | 写到 |
|---|---|---|---|---|---|
| `workshop` | 车间派单 | 常浩点名的；没点名跟随默认执行方（出厂 Codex） | 本机 CLI | worktree、任务文件 | 分支提交、PR、issue、派单回执、状态库 |
| `scheduler` | 持久调度自动开单（默认关闭） | 每个任务的负责方 claude / codex | 本机 CLI（经派单脚本） | 状态库 | 同车间派单 |
| `chat` | 飞书对话（含 progress、vault、merge-officer、proposal-digest、pdaily-act 技能） | Hermes，仅支持 Hermes | Hermes 派单 | 飞书私聊、Vault（MCP vault-read 只读）、名册、仓库 | 飞书回复、Hermes 记忆 |
| `hermes-aux` | Hermes 辅助任务（压缩、审批判断、后台复盘） | Hermes | Hermes 派单 | 当前会话 | Hermes 记忆和技能 |
| `report` | 工作日报 / 周报并跑（**已暂停**：2026-11-11 从猛鬼兽撤下，PRD D20） | Hermes，仅支持 Hermes | Hermes 派单 | 飞书私聊、群、会议妙记、日程、任务、项目进展 | 飞书并跑文档、evidence/reports |
| `pdaily` | 个人项目日报 V2（#111、#155、#159：09:15 写稿、10:00 发私聊，带工程自检） | Hermes（主模型 Opus 5.5，思考 medium，#157），仅支持 Hermes；失败出脚本事实版，不换家 | Hermes 派单（`hermes chat` 单次） | 事实快照 facts.json、提示词 pdaily_report.md | DigitalTwin/daily/ 的卡片、完整报告、模型原稿、build.json、delivery.json；飞书完整报告云文档；常浩私聊卡片 |
| `memdaily` | 记忆日报（亚古兽，PRD D20 11-11 修订：每天 07:30 写前一天，接着写《常浩-记忆日报汇总》六模块；11-17 起按月一份新文档） | Hermes 亚古兽（openai-codex gpt-6.2-sol，思考 xhigh），仅支持 Hermes；核对不过就不写、报原因，不换家 | Hermes 派单（`hermes -p agumon chat` 单次） | 常浩的飞书私聊、群、会议与妙记、日程、任务（亚古兽应用，用户身份）；前一篇行动 & 阻塞 | 当月《常浩-记忆日报汇总 · YYYY-MM》顶部（旧汇总文档已归档）；DigitalTwin/memdaily/（含 docs.json 文档登记）；亚古兽私聊推送 |
| `sidebar` | 销售 AI 侧边栏固定汇报（亚古兽，11-19 常浩定：需求反馈每天 18:00、进度卡片每周三 18:30 私发确认；功能同步通知说了才出） | Hermes 亚古兽，仅支持 Hermes；核对不过改两轮，再不过报原因，不换家 | Hermes 派单（带模型的定时任务） | 测试反馈群消息和截图、多维表格（功能清单、推进计划、使用反馈）、常浩私聊（亚古兽应用，用户身份）；上一期存档 | 亚古兽私聊常浩；常浩回「发群」后以他本人身份发测试反馈群；DigitalTwin/sidebar/ |
| `groupdigest` | AI 前沿群每日学习报告（#192，PRD D25：10:00 取数写稿、10:45 发私聊，每天发） | Hermes（主模型 Opus 5.5，思考 high），仅支持 Hermes；核对不过出脚本事实版，不换家 | Hermes 派单（`hermes chat` 单次） | 外部群「Codex重置许愿群」前一天全部消息（猛鬼兽应用，用户身份）、外链源头正文、名册阶段目标、Vault 个人上下文（受限，用而不露） | DigitalTwin/groupdigest/；飞书完整报告云文档；常浩私聊卡片；常浩回「都派 / 派 1 3」后经车间派单交给 Claude（groupdigest-act 技能，点名 Claude，执行方和留痕按 `workshop`） |
| `secretary` | 秘书代批（#195 批 0B；**2026-12-06 冻结**，从没生效，见 docs/归档/执行底座-2026-12-06.md） | Hermes，仅支持 Hermes（hermes chat 单次、只开待办工具、只跑一轮、不带个人设定和记忆） | Hermes 派单 | 中台只读窗口的卡片快照 | 秘书账本；从没送达 |
| `proposal-digest` | 每周待决提案的推荐 | Hermes，仅支持 Hermes | Hermes 派单 | 会话复盘提案、牛马之家每周整理、agent-kit 每周汇总的再犯与待提升、名册各仓库开着的 PR（gh 只读，已修未合并一栏） | 推荐文件、飞书卡片 |
| `relay` | ORCA ChatGPT 送审 | ChatGPT 网页，仅支持 ChatGPT 网页（送审就是要另一家独立审） | 网页桥 | 送审包 | 回执、DigitalTwin/relay/；返工时交给 ORCA 终端里的 Claude |
| `issue-watch` | 跟进 GitHub Issue · 只分析（中台第一条自动规则，常浩 2026-11-27 定；没装，**2026-12-06 随执行底座冻结**） | Codex（gpt-6-luna），仅支持 Codex（issue 正文是别人能写的资料，靠 Codex read-only 沙箱挡写文件和联网） | 本机 CLI（中台派给 dt-worker 的 codex exec） | dt-sandbox 开着的 issue、dt-worker 的只读镜像 | 中台卡片（发常浩私聊）；不改文件、不回 issue |

不调用 AI：合并官（merge_officer、merge_act、merge_policy、merge-buttons 插件）、未闭环账本、它的午晚单和追问登记（openloop、openloop_slip、openloop_job、openloop_ask、openloop_ask_job，全部是确定规则）、托管单（away_sheet：只排版和收发，每件事的文字由托管的那个 Claude 会话写，卡片页脚写明托管方；插件 away-sheet-mute 只按消息号丢消息）、Tidings 周报推送（只转发 github-tidings 的卡片）、主模型回退提醒（fallback_alert：只读日志和 claude auth status，按规则分类，#519）、AI HOT 热点榜推送（概括按句截取、话题标签按关键词，不经模型）、三个自检脚本、skill 月度体检推送、自动化体检推送、晨报取数（挂起）。冻结部分（执行底座、门卫、秘书、托管）里不调 AI 的组件见归档文档。

- **不可用就报错，不换家**：派单开跑前 run_worker 按配置查执行方（`claude auth status`、`codex login status`）；不能用就写 `refused: executor_unavailable` 回执、退出码 4，派单返回「没开跑」和原因，不改用另一家。额度用尽没法提前查，开跑时车间报错写进回执。AI 接入配置读不了时，没点名的派单直接拒绝开单，不猜默认值。
- **已登记的例外**：Hermes 主模型（现为 Claude）失败或额度不够时自动回退到 deepseek-flash（PRD F10.2；常浩 2026-11-07 定保留）。每次回退由 fallback_alert 在 2 分钟内私信常浩、写明原因和处理办法（#519；Hermes 自己的回退提示在飞书里不一定发出，12-14 那次就没有），每日巡检报前一天的回退次数，自检命令显示近 7 天的回退次数。
- **留痕**：派单回执有 `executor`、`access`、`model`（Claude 取实际用的模型；Codex 取 ~/.codex/config.toml 的配置）、`chosen_by`，飞书回报第二行照抄；日报 / 周报标题下一行写「生成：Hermes（实际用的模型，含回退）｜接入：Hermes 派单｜时间」；Hermes 对话和定时任务的模型用量在 ~/.hermes/state.db、~/.hermes/cron/usage_audit.jsonl。
- **对外开放**：无。vault-read 是 Hermes 作为客户端读 Vault，不算本项目对外开放。
- **数据对象**：Hermes 模型用量（state.db 的 session_model_usage，巡检统计回退）；Hermes 定时任务用量（usage_audit.jsonl）；Claude / Codex 的 skill 调用记录（agent-kit 的 skill-usage.jsonl、~/.codex/sessions，skill 月度体检统计）。
- **密钥**：本项目不保存 AI 密钥；Claude、Codex 用本机登录，Hermes 的凭证在 Hermes 自己那里，自检只显示可用 / 未登录。
