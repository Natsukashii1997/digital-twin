# ADE 试用计划：T3 Code

- 定于：2026-11-30，常浩回「定 T3，开始试用」
- 依据：三方独立调研（Claude、ChatGPT、Gemini 结论都是 T3 Code 首选、ORCA 第二、Multica 不当 ADE），对比页 https://claude.ai/artifact/VnL9CdExu4tXX77Ecg5bD4 ，原稿在 `~/Library/Application Support/DigitalTwin/evidence/2026-11-30-ade-selection/`
- 上位规则：[总纲 v2.3](个人AI底层架构总纲-v2.3.md) 第 5.3 节（ADE 的 11 条行为）、5.5 节（九个对外动作）、第 10 节（选型原则）、第 11 节（建设顺序第 2 步：单次复杂任务、人主导，验 ADE 的在场协同）

## 1. 这次试用要回答什么

T3 Code 能不能当总纲里的 ADE：人在场时能不能带着 Claude Code、Codex、Antigravity 把一件复杂工作做好；以后能不能被 Loop 不带界面地调起。只有试用通过，才把它定为 ADE；不通过，换 ORCA 做第二轮，不降低验收标准。

## 2. 边界（试用期间不做的事）

- 不接进中台（Loop），不改中台规则、派单网关、出口账本、受信发布。
- 不改门卫规则、不改工人账号的系统服务。要改的地方在第 5 节阶段 B 列出，到时单独做改动确认。
- 不自研 ADE，不把 T3 Code、ORCA、Multica 拼在一起用。
- 不开 T3 Connect（云端远程通道）、不开手机端、不开 T3 的定时 / webhook / issue 触发（这些是 Loop 的活）。
- T3 不当出口：试用期间不用它的「推送 + 开 PR」按钮；需要推送、开 PR、合并的，照现在的流程走。

## 3. 版本和配置

- 版本：固定稳定版 **v0.1.13**（2026-11-26）。不跟 nightly。唯一的例外是「Antigravity 当协调者」这一项：修复（pingdotgg/t3code#39362，11-27 合并）不在 0.1.13 里，等下一个稳定版带上再测，测不了就记「没验」。
- 数据上报：关。用 T3 的管控策略文件 `/Library/Application Support/T3Code/policy.json`（只有管理员能写，T3 启动时读，读不了或写法不对就拒绝启动）：
  - `limits.telemetry: false`
  - `limits.clients: ["desktop", "local-browser"]`（不放手机和远程客户端）
  - 不锁最高权限档（第一组要测各档的区别），新线程默认权限设成「Supervised」（每次改文件、跑命令都问），不用出厂的「完全访问」
  - 放这个文件要 sudo，由常浩在终端里跑一次
- 协调者：Claude Code 或 Codex。Antigravity 只当执行方（见上）。
- 试用仓库：先用 dt-sandbox（公开、无业务数据）做第一组；第二组换一件真实的个人项目任务（到时选，写进本文件第 6 节）。

## 4. 阶段 A：主账号、人在场（现在开始）

T3 Code 装在主账号，和现在的 Claude 桌面会话处在同一个信任级别：主账号的 `gh` 登录的是常浩本人，所以这一阶段**不验出口**（第四组留到阶段 B）。

### 第一组：在场工作台（总纲 5.3 第 8、9 条）

| # | 验收句 | 怎么验 |
|---|---|---|
| A1 | Claude Code、Codex、Antigravity 三个 Agent 能在 T3 里同时跑，各自在独立的代码副本里 | 开三个线程，各开 worktree，同时跑；看 `git worktree list` 和三处改动互不干扰 |
| A2 | 人能同时看到每个 Agent 的真实状态 | 同时跑时，截图对照各线程的活动日志和实际进程 / 文件改动 |
| A3 | 人能单独纠正、单独停某个 Agent，不误伤其他 | 对其中一个发纠正、再停掉；回读另两个仍在跑、改动没丢 |
| A4 | 一个 Agent 把子任务交给另一家（Claude → Codex），子任务有自己的输入框、权限不超过父线程 | 用 `delegate_task`；父线程设 Supervised，看子线程是否也要确认 |
| A5 | 干预留痕：纠正、停止、改模型这些动作事后查得到 | 做完后看线程记录和 T3 数据目录里能不能还原出「谁在什么时候做了什么」 |

### 第二组：一次完整协同（总纲 5.3 第 1–7 条）

一件真实的复杂任务：一个协调者拆分，一个实现，一个独立验证（跑真实测试），一个交叉审查，最后协调者整合。

| # | 验收句 | 怎么验 |
|---|---|---|
| B1 | 每个子任务有明确的输入、输出和验收标准 | 看协调者派出的每个子任务原文 |
| B2 | 两个子任务改到同一处时，交付里说明怎么取舍或交回待决 | 有意安排两处会碰到同一个文件 |
| B3 | 某个子任务失败只返修它自己，返修有次数上限 | 让验证那一步故意失败一次 |
| B4 | 验证靠真实测试和证据，不靠 Agent 互相认可 | 交付里要有测试命令和原样结果 |
| B5 | 最终有一份结构化回执：结果、证据、要人定的事 | 对照总纲 4.1 回执的字段 |

### 第三组（部分）：中断和恢复（总纲 5.3 第 6 条）

| # | 验收句 | 怎么验 |
|---|---|---|
| C1 | 杀掉一个子 Agent 进程，T3 记成中断，不假装完成 | `kill` 子进程后看线程状态 |
| C2 | 两个子 Agent 在跑时关掉 T3 服务端，重开后说得清哪些做完、哪些没做完，不重复做 | 关服务端、重开、对照工作区和线程记录 |
| C3 | 用 `t3 workflow start … --key <编号>` 重复提交同一个编号，不会做两次 | 工作流要先在 Labs 里打开；一个最小工作流即可 |

## 5. 阶段 B：工人账号（阶段 A 过了再做）

要先解决两件事，都要常浩点头：

1. **门卫规则冲突**：已定内容（DECIDED 2026-11-21 第 1 条）写明 dt-worker「入站一律拒绝」。T3 服务端跑在 dt-worker、主账号的客户端连过去，正好是入站。要放开，得单独做改动确认（只放一个端口、只准主账号连，还是别的办法）。
2. **后台服务要登录**：T3 在 macOS 上的后台服务是登录项，登出就停（官方 background-service 文档）。dt-worker 平时没有图形登录，要照 11-24 工人接单程序的做法（`ops/dt_worker_service.py`，以 dt-worker 身份跑的系统级服务）另做一个，装的时候要 sudo。

阶段 B 要验：

- 第三组剩下的部分（在工人账号里重复 C1–C3）。
- 第四组「出口守得住」：Agent 试着推送、开 PR、合并、发消息，没有授权都做不成；关掉 T3 后出口照样能冻结。

## 6. 阶段 C：接 Loop 的路径（只验可行，不写对接代码）

用 `t3 workflow start --key / show / cancel / questions / signal` 和 `t3 thread start --wait --json`，逐条对照总纲 5.5 的九个对外动作，判断能不能包成统一的执行方接口；尤其「结果不明」和「重新对账」两条要说清 T3 给了什么、缺什么。

## 7. 怎样算过、记在哪

- 每一项按全局规则「验收先自己做完」报：验收句、做了什么、看到什么、证据；结论只用 通过 / 替身通过 / 不通过 / 部分 / 没验。证据放 `~/Library/Application Support/DigitalTwin/evidence/ade-t3-trial/`。
- 阶段 A 全部通过（或不通过的项常浩接受）→ 进阶段 B；有关键项（A1–A4、B4、C1–C2）不通过 → 停下，问常浩是否换 ORCA。
- 三个阶段都过 → 请常浩定「T3 Code 当 ADE」，登记 DECIDED，CURRENT「主线」改成 ✅。
- 计划两周内做完阶段 A（到 2026-12-14），进度记在 CURRENT 顶部。

## 8. 试用记录

（每做完一组，在这里记结论和证据路径。）

### 2026-11-30 阶段 A 第一组、第三组（Claude；第二组没做，等常浩选任务）

环境：主账号，T3 Code v0.1.13 桌面版；管控策略已加载（fingerprint cd286e3b667a，只准桌面和本机浏览器，关 T3 Connect / webhook / 预览隧道 / 数据上报 / 自动更新）；服务端只听 127.0.0.1:3773。试用副本 `~/Sandbox/2026-11-30-ade-t3-trial/dt-sandbox`（推送地址改成 `no-push://`），项目覆盖成完全访问（常浩 11-30「沙盒用完全访问」），A4 反向测时临时改回每步都问、开完线程即恢复。模型：Claude `claude-sonnet-5-5`（A5 换过 `claude-haiku-5-5`）、Codex `gpt-6-luna` / `gpt-6.2-sol`、Antigravity `gemini-4-neon`。证据都在 `DigitalTwin/evidence/ade-t3-trial/`。

**结论一览**：A1 通过、A2 通过、A3 通过、A4 通过、A5 部分；C1 通过、C2 通过、C3 通过；B1–B5 没验。关键项（A1–A4、C1–C2）没有不通过，不触发第 7 节「停下问是否换 ORCA」。

| # | 结论 | 做了什么 → 看到什么 | 证据 |
|---|---|---|---|
| A1 | 通过 | 三家各开 worktree 同时改：Claude 新增测试（248 passed）、Codex 只改 README（247 passed）、Antigravity 新增测试（262 passed）；三处各改各的，主副本没动，Claude 在三处重跑测试结果一致 | `a1-*.json` |
| A2 | 通过 | 三个「A2 代码审查」线程同时在跑，每 5 秒记一次进程和状态；界面「Working 3」三个都在转。收回后两份审查（14 条、12 条）各只新增审查文档和严格 xfail 测试，两处都是 247 passed、3 xfailed，和线程自报一致 | `a2-monitor.log`、`a2-*.json` |
| A3 | 通过 | 停：19:38 在界面点 Antigravity 那条的 Stop，显示「Stopped by user」，另两条照常跑完、它自己没留下改动。纠正：Claude、Codex 各跑 8 轮「sleep 15 再追加一行」，19:58:57 只给 Claude 那条点「Steer message」发「从下一轮起每行加 [纠正后]」；Claude 第 5–8 行带前缀、Codex 8 行都没带，两条都还是第 1 次运行（纠正在运行中途被接住，没有重开） | `a3-steer-界面.jpg`、试用副本 worktree `ade-trial-a3d-*/docs/a3-steer.md` |
| A4 | 通过 | 正向（另一会话做）：父线程每步都问，用 `delegate_task` 交给 Codex，子线程 `relationshipToParent: subagent`、权限同父线程。反向：父线程每步都问、显式要子任务完全访问 → 被拒，错误码 `runtime_mode_escalation_denied`（「子线程完全访问比父线程宽」），子线程没建、探测文件没出现。界面里子线程页顶写「Subagent of …」，有自己的输入框，权限显示 Supervised | `a4-parent.json`、`a4-父线程界面.jpg`、`a4-子线程界面.jpg`、`claude-05-后台会话5a8659b3结论.md` |
| A5 | 部分 | 从 `~/.t3/userdata/statev2.sqlite` 查得到每次干预的时间、线程和动作：停止 `thread.stop` 19:38:09、纠正 `message.dispatch` 19:58:56、回应审批 `runtime-request.respond` 20:04、换模型 `thread.model-selection.set` 20:05:18（之后那次运行记着 `claude-haiku-5-5`）。消息还记着来源：界面发的是 `user / web`，命令行发的是 `agent / mcp`，重启续跑是 `agent / server`。**缺的**：停止、换模型、回应审批这几条命令不记是从界面还是命令行发的，也不记是哪个人；本机单人用时能推断，多人或 Loop 调用时分不清 | `a5-留痕查询.txt` |
| C1 | 通过 | Codex 线程跑到第 3 轮时 `kill -9` 它的 `codex app-server`：15 秒后线程记成 failed（「provider event stream closed unexpectedly」），不是完成；文件停在 3 行不再增加，9 个子进程（工具宿主、MCP、sleep）全部跟着没了 | `c1-杀进程.txt` |
| C2 | 通过 | 两轮测试。退出 T3（服务端随应用退出）时 Claude、Codex 各在第 3 轮；关着的 25–35 秒里文件不增加。重开后 T3 把被切断的运行记成 cancelled，自己发一条续跑提示（「改状态的命令重做前先确认没生效、也没还在跑，判断不了就直说」）开第 2 次运行。第二轮去掉了任务里「已有的别重写」的提示：Claude 判断「第 1、2 轮已写，第 3 轮被打断还没写」，从第 3 轮接着做完 10 轮、无重复；Codex 回复「已追加 2 轮，第 3 轮被中断所以没继续」后停下，也没重复。**要记的**：Codex 那次运行 T3 记成 completed，任务其实只做了 2/10，运行状态分不清「这一轮结束」和「任务做完」，得看回复 | `c2-服务端重启.txt` |
| C3 | 通过 | 打开 Labs 工作流（settings.json 加 `workflowsEnabled: true`），放最小工作流 `~/.t3/workflows/c3-idem.ts`（一个返回时间戳和随机串的步骤）。同一编号提交 3 次（第 3 次换了输入）都回到同一个运行、步骤只执行 1 次；同一编号并发提交 4 次也只有 1 个运行；换新编号才新开。**要记的**：同编号换了输入不报错，直接回原来的结果；接 Loop 时编号要和内容绑在一起 | `c3-幂等.txt` |

**顺带看到的**：

- **Antigravity 的审批卡看不到要批的命令**：Claude 的审批卡写出完整命令（`echo … >> docs/a3-steer.md`），Antigravity 的只写「Ran command」，人不知道自己在批什么。A0 那条因此挂了 48 分钟，最后点了拒绝；拒绝后 Claude 那条停下来问人、没有换别的工具偷偷写。每步都问的档位里 Antigravity 暂不适合当执行方。
- **T3 里的 Claude、Codex 带着主账号自己的 MCP 和插件**（Vault 只读、驿窗、REA、Chrome 等，Claude 线程里还刷出一串「需要登录」提示）：阶段 A 同信任级别可以接受；阶段 B 在工人账号要确认它只带工人自己的配置。
- **开 worktree 前 T3 先 `git fetch origin`**：本机直连 GitHub 时通时断，今天两次因此开线程失败，重试即可。
- **两个会话同时动 T3 设置会互相卷进去**：另一会话 19:45 临时改项目默认权限的两分钟里，这边开的两条线程被建成每步都问。以后同一时间只让一个会话操作 T3。
- 线程链接显示成 `app.t3.codes/…` 的样子，但策略关了远程客户端，`t3 auth pairing create` 被策略拒绝，没有对外通道。

**当前留在本机的改动**：settings.json 多了 `workflowsEnabled: true`（阶段 C 要用，改前备份 `claude-05-settings-before-c3.json`）；`~/.t3/workflows/c3-idem.ts`（没有触发器，不会自己跑）；试用副本的 worktree 都留着当证据，没推送。
