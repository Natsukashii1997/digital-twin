# agent-autoloop 结构梳理（给 AI 的快速上手）

> 写于 2026-11-29，依据：引擎仓库 `Natsukashii1997/agent-autoloop` main `a270604`（README、AGENTS、`docs/protocol.md`、`docs/state-machines.md`、SECURITY、`kernel/` `worker/` `host/` 源码），数字分身仓库 main `3022fb9`（AGENTS、CURRENT、ADR-015、底座方案）。
> 本文是**导读**，不是权威。冲突时以引擎的 `docs/protocol.md`、`docs/state-machines.md` 和代码为准；数字分身这边以 `AGENTS.md`、`CURRENT.md`、`docs/DECIDED.md` 为准。会变的状态（版本、装没装）用前自己重新核。

---

## 0. 三十秒版本

- **它是什么**：一个零运行时依赖的 Node 24 程序，叫「中台」（hub）。它**收事件 → 按规则派给命令行 Agent（Claude Code / Codex 等）→ Agent 跑一轮就退出 → 需要人拍板时发卡片 → 人回答后叫醒 Agent 接着原会话干**。
- **核心设计**：内核是**纯函数 + 事件溯源**。`decide(视图, 输入, 时间, 环境) → 事实`，所有状态都从一条只追加的事实日志算出来，存在 SQLite。内核不连网、不读时钟、不取随机数。
- **四个口子**：来源（发事件）、接单程序（领活、跑 Agent）、通道（送卡片、收回答）、本人（看全局、回答、停止）。**全部由外部主动连进中台**，中台不往外连。
- **一个约定**：Agent 只需要在**最后一条回复**里写结论，要中台做事就附一个 ```` ```agent-autoloop ```` JSON 代码块（回执）。
- **在常浩这里的角色**：数字分身（猛鬼兽 / Hermes）的**执行底座**。中台跑在独立系统账号 `dt-gate` 里，Agent 跑在 `dt-worker` 里，外面包了一圈数字分身自己写的 Python 闸门（派单网关、门卫机器人、受信发布、出口账本、恢复闸）。

---

## 1. 两个仓库，两层东西

| 层 | 仓库 | 是什么 | 谁改 |
|---|---|---|---|
| 引擎 | `~/Documents/ChatGPT/个人/work/agent-autoloop`（GitHub `Natsukashii1997/agent-autoloop`） | 通用的中台本身：内核、协议、接单程序、内置插件、命令行 | 源自上游 `KKKKhazix/agent-autoloop`；2026-11-20 起转为常浩自有项目、不跟上游；2026-11-27 一次性合入上游 v1.10.4（例外，之后仍不跟） |
| 部署与闸门 | `~/Documents/ChatGPT/个人/work/digital-twin`（`hermes/scripts/autoloop_*.py`、`gatekeeper.py`、`gate_*.py`、`ops/dt_*.py` 等） | 数字分身怎么用这个中台：账号隔离、派单两步批准、门卫卡片、受信发布、出口账本、恢复闸、秘书代批 | 数字分身项目 |
| 插件仓库（空） | `~/Documents/ChatGPT/个人/work/dt-autoloop-plugins` | 计划放自写插件，目前空；插件放不放这里还没定 | — |

**记住边界**：引擎的 `kernel/` 不知道任何产品名字（有测试 `tests/purity.test.ts` 守着）。数字分身的所有业务逻辑都在引擎**外面**，通过规则、插件、命令型 Agent、只读读库和 HTTP 接口接进来。

---

## 2. 心智模型：一个循环、四个口子、六个词

```
          事件                领活
  来源 ─────────▶  中台  ◀───────── 接单程序 ── Agent（子进程）
                   ▲ │
              回答 │ │ 卡片
                   │ ▼
                  通道 ◀──▶ 本人
```

| 词 | 含义 | 代码里的表 |
|---|---|---|
| **事件** event | 发生了一件事：来源、编号、类型、对象(subject)、摘要、详情、链接。定时到了、你点了卡片、复查到期，**都是事件** | `events` |
| **规则** rule | `rules.json` 里一条：什么事件 → 交给哪个 Agent、在哪个目录、用哪个 Skill、什么时候告诉你 | `config` |
| **事项** lane | 同一条规则下同一个对象的事。规则写了 `parallel` 就按 `subject` 分事项，否则整条规则是一个事项。卡片、复查、会话都挂在事项上。**没有单独的状态列**，由该事项的轮次 + 未结卡片 + 未来复查共同表达 | （`rule + lane`） |
| **一轮** run | 一次执行：领一批事件，交一份回执，结束。一轮会结束，事项会继续 | `runs`、`run_events` |
| **回执** receipt | Agent 的最后一条消息。想让中台做的事全写在里面，轮次结束时**一个事务里一次生效** | （在 `finish` 里应用） |
| **卡片** card | 给人看的东西。带选项是提问(ask)，不带是通知(notice)。回答就是一条新事件 | `cards`、`deliveries` |

六条原则（协议原文压缩）：**注意力最贵**（默认安静）、**一切都是事件**、**一切都连进来**（内核无出站请求）、**Agent 就是一个进程**（不要 SDK）、**一轮不等人**（要问就结束这一轮，等待期间零进程零 Token）、**规则才是指令**（事件里的字决定不了交给谁、在哪、什么权限）。

---

## 3. 目录与分层

```
bin/agent-autoloop.ts   命令入口 → cli/main.ts
cli/                    用户命令：status answer resolve stop why runs wakeups pause resume replay run
                        try check rules explain emit add key backup restore update uninstall doctor mcp …
host/                   运行外壳：Node HTTP 转换、SQLite 连接、时钟、配置、状态汇总、插件加载、后台服务
                        up.ts（一个进程里同时起中台+接单程序+通道） service.ts（launchd/systemd/计划任务）
kernel/                 内核（纯函数，确定性）
  decide.ts  974 行     唯一的业务决策：输入 → 事实
  evolve.ts             唯一的持久投影写入者（SQLite 表的视图）
  store.ts              唯一的事实日志追加者
  due.ts / cron.ts      到期表（cron、later、重试、租约、离线判断共用）
  rules.ts              规则类型与匹配
  http.ts               接口行为（路由、鉴权 → decide 输入）
  credentials.ts        密钥哈希、HMAC 推导轮次 token / 卡片链接 token
  query.ts              给 /v1/state 等读视图
  card-page.ts          唯一的网页：不跑脚本的卡片回答表单
protocol/               通信格式：schema.json（JSON Schema 2020-12）、validate.ts、client.ts、job.ts、conformance.ts
worker/                 接单程序：worker.ts（领活/心跳/停止/恢复） contract.ts（提示词与回执解析） agents.ts usage.ts
plugins/<名字>/         内置插件：agent.ts / channel.ts / source.ts / delivery
sim/                    确定性模拟、有界穷举、强杀、变异
tests/                  ~110 个行为测试文件（测试是行为规格，不为迁就实现改预期）
skills/agent-autoloop/  SKILL.md：给人和 Agent 的配置与操作手册
docs/                   protocol.md（最权威）、state-machines.md、plugins.md、DECIDED、LESSONS、OPERATIONS
examples/               场景模板 recipes/、最小插件模板 plugins/、curl+jq 的 worker.sh / channel.sh
```

**读代码顺序**：`docs/protocol.md` → `docs/state-machines.md` → `kernel/decide.ts`（看 `HANDLERS` 和 `CONTROL`）→ `kernel/http.ts` 的 `route` → `worker/worker.ts` + `worker/contract.ts` → 某个 `plugins/<x>/agent.ts`。
**同名不同层**：`host/http.ts` 只把 Node 请求变成 Request；`kernel/http.ts` 定义接口行为。`protocol/rules.ts` 校验输入；`kernel/rules.ts` 定义规则类型和匹配。

---

## 4. 内核：怎么做到确定性和不丢

### 4.1 数据流

```
HTTP 请求 / 定时器到期
   │ host 把它变成 Input {type, args}，并提供 now、环境（主密钥、规则文件内容…）
   ▼
decide(view.fork(), input, now, env)        ← 纯函数，不改传入视图
   │ 产出 0 或 1 条 Fact（含一批 changes：哪张表哪个 key 改成什么）
   │ 顺带重算 due 表（下一次什么时候该醒）
   ▼
commit：同一个 SQLite 事务（WAL + synchronous=FULL）里
   store 追加 facts 表  +  evolve 写 projections 表  +  due 索引
   ▼
提交完成才应答
```

- 没改变任何东西的输入（重复事件、一分钟内的重复心跳）**不产生事实**。
- 物理表只有 `facts`（日志）和 `projections*`（投影）。逻辑表（`kernel/evolve.ts` 的 `TABLES`）：`events runs run_events cards deliveries timers schedules seen keys config due pauses limits`。
- **升级不写数据迁移**：投影格式指纹变了就从日志逐条重建（110 万条约 48 秒）。查询视图的列写在 `host/state.ts`，每次启动重建。
- 日志里**不存**轮次 token、卡片链接 token、主密钥。主密钥在 `master.key`（0600），token 由 HMAC 推导；重复 claim 重新签发 token，旧的立即失效。

### 4.2 decide 认得的输入（`HANDLERS` + `CONTROL`）

| 类 | 输入 |
|---|---|
| 配置 | `rules`（载入新规则文件）、`rulesError`（规则写错→发卡片，旧规则继续跑）、`key` / `removeKey` |
| 来源 | `ingest`（收事件）、`tell`（来源直接告知）、`ask`（elsewhere 任务提问） |
| 接单 | `heartbeat`、`claimNext`（领活）、`started`、`finish`（交结果+应用回执）、`cancel` |
| 卡片 | `createCard`、`nextCard`（通道领卡）、`delivered`、`failed`、`answer`、`resolve`、`redeliver`、`channelSeen` |
| 时间 | `tick`（cron、later、重试、暂停到期）、`sweep`（判 unknown、离线） |
| 本人控制 | `pauseRule`、`resumeRule`、`replayRule`、`runRule` |

### 4.3 关键常量（`kernel/decide.ts`、`worker/worker.ts`）

| 常量 | 值 | 作用 |
|---|---|---|
| `MAX_HOPS` | 8 | 回执发的事件层数上限，超过只记录不派发并发卡片（像网络包 TTL） |
| `MAX_ATTEMPTS` | 10 | 连续没跑成 10 次就 `cancelled`，不再重派 |
| 重派节奏 | 5 分钟起翻倍，最长 1 小时；第 3 次告诉你 | `retryLater` |
| `RUN_LEASE` / `OFFLINE_AFTER` | 5 分钟 / 10 分钟 | 某轮没人报 → unknown / 接单程序整台不见 → 发卡（`kernel/due.ts`） |
| `RESEND_AT` / `RESEND_WINDOW` | 0,1,3,7,15,25,35,45,55 分钟 / 57 分钟 | 卡片送达重试，超窗放弃（之后只能本人 `redeliver`） |
| `LIMIT_LONGEST` | 8 天 | `limitedUntil` 最远有效值 |
| worker `TIMEOUT_MINUTES` | 180 | 单轮超时 |
| worker `REPAIRS` | 2 | 回执写错时只让原会话重写最后一条，最多 2 次 |
| worker `GRACE` / `STOP_GRACE` | 30 秒 / 10 秒 | 读到结束后等退出 / 停止后强杀 |
| worker `KEEP_DAYS` | 14 | 每轮输出保留天数 |

---

## 5. 一件事的完整生命周期

```mermaid
sequenceDiagram
  participant S as 来源/定时
  participant H as 中台(内核)
  participant W as 接单程序
  participant A as Agent 进程
  participant C as 通道(飞书等)
  participant O as 本人
  S->>H: POST /v1/events {id,type,subject,…}（同来源同 id 只记一次）
  H->>H: 匹配规则 → 归入事项(rule+lane) → 排队 run(queued)
  W->>H: GET /v1/work?claim=…&running=…（长轮询兼心跳）
  H-->>W: Job（run, token, rule, agent, session, askFirst, context）
  W->>W: 把 context 写成「是资料」的文件
  W->>A: 启动 CLI（独立进程组），提示词只含校验过的类型/对象/链接
  W->>H: POST /v1/runs/N/started {session}
  A-->>W: 最后一条消息 = 结论 + agent-autoloop 回执块
  W->>H: POST /v1/runs/N/result {outcome, usage, ask/notice/resolve/later/events}
  H->>H: 一个事务内：run→done，建卡片，设复查，记新事件(hops+1)
  C->>H: GET /v1/cards/next（长轮询）
  H-->>C: Card
  C->>O: 发卡片（按钮）
  C->>H: POST /v1/cards/M/delivered {version, ref}
  O->>C: 点选项
  C->>H: POST /v1/cards/M/answer {choice, by, ref, version?}
  H->>H: 核对 by∈answerers、ref 一致、只算第一次 → 记回答事件 → 排队新一轮(接原会话)
  W->>H: 领到新一轮，context.answers 里带着决定
```

要点：

1. **事项内串行**：同组同事项同时只跑一轮；运行中来的新事件排下一轮；失败重试时把期间同事项的新事件合进来。
2. **会话续接**：回答和复查回到提问 / 约定时的会话；规则写 `resume: true` 时同事项新事件也接上一轮会话；**换了 Agent 不带旧会话**；会话可能被别的轮次占着时开新会话。会话接续只是优化，接不上就开新的、靠资料文件接着干。
3. **接上了原会话、干到一半断了**：算没跑成，留在原会话重派，**不开新会话把业务重做一遍**。
4. **至少一次**：Agent 可能被叫两次，Skill 里有副作用的动作要先核当前状态。
5. **复查** `later`：同 `rule/lane/key` 只一个待触发，再写一次就是改时间，`cancel: true` 取消；到期是一条 `timer.due` 事件派回原事项。长期等外部恢复的，别反复 `later` 接回长会话（每次重读整段会话很费 Token），改用 `command` 规则定时探测、恢复了再发事件。

---

## 6. 状态机速查（详见 `docs/state-machines.md`）

**轮次** `runs.state`：
```
queued ──claim──▶ claimed ──result──▶ done | nothing | cancelled
   ▲                 │
   └──failed(重派)───┤──5 分钟没报──▶ unknown（迟到结果照收）
                     └──本人 cancel──▶ (进程组确实停了) cancelled
```
- `done + 开着的提问`、`done + 未来复查` 都合法：只结束这一轮，事项继续。
- 终态不能重排；本人要再做用新事件或 `run`。
- 同 token 同内容重交只确认一次，不同内容 409。

**卡片** `cards.state`：提问 `open → decided → done`（成功处理回答的那一轮写 done）或 `open → closed`（resolve，无需决定）；通知 `open → closed`；FYI 创建即 `closed`。**回答和结案只能发生一个**。卡片内容创建后不变，只有状态和 `version` 变。

**投递** `deliveries[card:channel]`：未发 / 已租出 / 重试等待 / 已同步 / 放弃（`given_up`）。卡片版本更高时通道去更新原消息（`ref`）。

**暂停** `pauses[rule]`：暂停期间定时跳过、事件不接也不排队（只记在事件的 `paused` 上），已排队的留着；恢复不自动补，列出跳过的事件，本人 `replay --since` 一次补、每条只补一次；暂停中不能 `run` 也不能 `replay`。

---

## 7. 配置：两份文件

数据目录默认 `~/.agent-autoloop`（`AGENT_AUTOLOOP_HOME` 可改），权限 0700。

| 文件 | 管什么 | 生效 |
|---|---|---|
| `rules.json` | **业务规则**：`timezone`、`askFirst`、`sources`、`agents`、`channels`、`defaultChannels`、`rules[]`、`elsewhere[]` | 保存后几秒内自动载入；写错旧规则继续跑并发卡片；`agent-autoloop check [文件]` 预检 |
| `config.json` | **这台机器扮演什么**：`hub.listen`（必须 `主机:端口`）/`hub.publicUrl`、`worker{name,key,capacity,unreachable}`、`channels{名:{use,key,…}}`、`source` | 重启 |
| `secrets.env` | 来源验签秘密 `AGENT_AUTOLOOP_SECRET_<来源>` | 重启 |
| `hub.db` + `master.key` | 事实日志与投影 / 主密钥 | 备份必须两个一起 |

一条规则的字段：

```jsonc
{
  "name": "处理告警",
  "when": { "source": "shop", "types": ["alert.*"] },   // 或 { "cron": "0 9 * * *" }
  "to": "claude",              // agents 里的名字
  "cwd": "~/code/shop",        // 由接单电脑解释
  "skill": "run-ops", "prompt": "…", "title": "alert-{id}",
  "tags": ["shop"],            // 只透传
  "group": "ops",              // 同组一次一轮，默认=规则名
  "parallel": 3,               // 写了就按 subject 分事项；整组上限
  "maxActive": 2,              // 本规则同时领取上限（Agent 上也能写）
  "resume": true,              // 同事项新事件接上一轮会话
  "tell": "needed",            // always / needed(默认) / never
  "emits": { "source": "shop", "types": ["pr.*"] },  // 回执能发什么事件；不写就不能发
  "channels": ["feishu"]
}
```

Agent 定义：`{ name, worker, use: "claude"|"codex"|"acp"|"dsh"|"zcode"|"command", model, effort, access: "read"|"edit"|"full", tier, program, command[], maxActive }`。`program` 可指向「先设环境变量再 exec CLI」的包装脚本（数字分身的 dt-worker 就是这么挂启动脚本的）。

`elsewhere`：别处（如 Claude 应用里的定时任务）跑的任务，中台不启动，只列出来；它们用 `POST /v1/tell` 找人，写了 `cwd` 的还能提问、回答后中台叫醒 `to` 接着做。

---

## 8. HTTP 协议按凭据分

| 凭据 | 接口 | 能做 / 不能做 |
|---|---|---|
| 来源密钥 | `POST /v1/events`、`GET /v1/events/<编号>`、`POST /v1/tell`；Webhook 走 `POST /v1/in/<来源>`（插件验签翻译） | 以自己名义发事件、查自己的事件；不能冒充别的来源、不能领活 |
| 接单程序密钥 | `GET /v1/work?claim&wait&running&capacity`；以 elsewhere 任务名义 `tell` | 只领交给它的活；不能发事件 |
| 一轮的 token | `POST /v1/runs/<N>/started`、`/result` | 只能报这一轮这一次执行 |
| 通道密钥 | `GET /v1/cards/next`、`POST /v1/cards/<M>/delivered|failed|answer` | 领卡、报告、转达 `answerers` 名单里的人的回答 |
| 卡片链接 | 卡片网页表单 | 只答这一张，7 天有效，持有即授权 |
| 本人密钥 | `GET /v1/state`、`/v1/runs`、`/v1/runs/<N>/why`、`/v1/stream`(SSE)；`POST /v1/cards/<M>/answer|resolve|redeliver`、`/v1/runs/<N>/cancel`、`/v1/rules/<名>/pause|resume|replay|run`；`DELETE /v1/keys/<种类>/<名>` | 看全部、回答、结案、停止、控制规则；**不能发事件、不能领活、不能改规则**（规则只在文件里） |
| 无 | `GET /healthz` → `{ok, commit}` | 判断在线和版本 |

字段上限：`id` 200、`subject` 100（只允许字母数字和 `# . _ : / @ -`，因为它进提示词）、`summary` 200、`detail` 4000、`link` 500（纯 ASCII）、`type` 64。**新增字段不算破坏**：插件和客户端要忽略不认识的字段；老中台遇到新字段会拒收，分开部署时**先升中台**。

---

## 9. 回执：Agent 唯一要做对的事

````text
第一行一句话结论。临时失败写「没跑成：原因」，要本人恢复的阻塞写「待你处理：原因」并交 ask，没事可做写「没事可做：原因」。

```agent-autoloop
{
  "ask":     [{ "title", "text", "options": ["…","…"], "recommend": 0, "about": "留给接着干的自己", "key": "固定名字" }],
  "notice":  [{ "title", "text", "key", "fyi": true }],
  "resolve": [{ "card": 3, "reason": "在哪核实了已解决" }],
  "later":   [{ "key", "at": "带时区的 ISO 时间", "about" }, { "key", "cancel": true }],
  "events":  [{ "id", "type", "subject", "summary", "detail", "link" }]
}
```
````

- `outcome` 由接单程序从第一行推：`done` / `nothing` / `failed`（「没跑成」）/ `cancelled`。`failed` 只让 `notice` 生效，其余不生效（因为会重派）。
- `ask.key` 在事项内去重（开着就不再发）；`resolve` 只能结同来源、同组、本轮领活前就有的卡片；`events` 的来源由规则 `emits` 定，回执改不了；越界的进 `rejected`，不影响本轮结果。
- 回执写错：只让原会话重写最后一条，最多 2 次，**不重做业务**；还不行保留第一行结局、回执作废、推卡片。
- `limitedUntil`（只随 `failed`）：Agent 用量到上限，中台到点前不派这个 Agent 的任何活，排着的留着，到点自动接着派。
- Agent **不需要连中台、不需要任何密钥**，沙箱里、云端的 Agent 也能接。

---

## 10. 接单程序（`worker/`）

- 每台干活的电脑一个，只往外连。`GET /v1/work` 长轮询兼心跳（心跳最多一分钟进一次日志）。
- 领到活**先落盘**（`worker/runs/<run>-<attempt>/entry.json`），再启动 Agent（独立进程组 / Windows Job Object，输出写文件）。接单程序自己重启，在跑的 Agent 不受影响，回来按 pid + 真实进程命令 + 退出标记重新认领。
- 结果**先落盘再提交**，中台接受或明确 4xx 拒收才删 entry；5xx / 连不上继续留着重交。
- 停止：先向进程组发停止信号，10 秒后强杀，**确认进程停了**才交 `cancelled`。
- 用量：有的 CLI 只给会话累计值，接单程序减去启动前的累计值再上报。
- 规则 `access` 由专用插件翻译成 CLI 权限，例如 Claude：`read→plan`、`edit→acceptEdits`、`full→bypassPermissions`。`command` 插件不替任意程序限权。

教训（`docs/LESSONS.md` L-05）：**「确认不了进程状态」不能当成「已结束」**；读不到 ≠ 已退出，退出码没写 ≠ 失败。

---

## 11. 插件体系

统一入口 `plugins/<名字>/{agent,channel,source}.ts`，**安装目录优先于内置**（`agent-autoloop add <git 地址或本地路径>` 只克隆、不跑安装脚本）。事件不能指定插件。

| 方向 | 内置 | 约定 |
|---|---|---|
| Agent | `claude` `codex` `acp` `dsh` `zcode` `command` | `export default { command(turn), read(stdout, code, stderr) → {text, session, usage, finished, started, error, limitedUntil}, link?(session) }`。`started`=已收下提示词（之后再错算没跑成、留原会话）；`finished`=真结束（30 秒不退就停） |
| 通道 | `desktop`（默认开）、`feishu`、`webhook`（钉钉/企微/Slack/Discord 模板） | 一个长轮询循环：`nextCard → 发/改 → delivered|failed`；有按钮的收回调后 `answer`。支持幂等键的平台发新消息只用卡片编号 |
| 事件 | `github`、`gitlab`（Webhook 验签翻译，不发请求）；HTTP 接口；cron；轮询脚本（本身也是一个 Agent，在回执 `events` 里交新事件） | 只翻译，不发请求 |
| 交付 | `delivery`（GitHub PR 打 `deliver` 标签 → 审查 → 等 CI → 合并 → 等 Ship → 核线上版本） | 内核不认识它，是普通 Agent 进程；绝不检出或运行 PR 的代码 |

最小模板：`examples/plugins/hello-agent|hello-channel|hello-source`；纯 shell 版：`examples/worker.sh`、`examples/channel.sh`（curl + jq）。插件先用 `agent-autoloop conformance <测试中台> --config <凭据>` 在专用测试中台验。

场景模板 `examples/recipes/`：morning-brief、github-issues、ops-alerts、feedback、website-watch、feishu-brief、inbox-triage、browser-handoff。

---

## 12. 安全模型（能挡什么、挡不住什么）

**挡得住的（有测试守）**：
- **指令与数据分离**：事件的 `summary`/`detail` 不进提示词，只进标明「是资料」的文件；提示词里只有校验过字符的类型、对象、链接。事件带 `cwd`/`agent`/`access` 字段直接拒收。
- **跳数熔断**：回执事件 hops = 本轮事件最大 hops + 1，经过提问和复查不清零，>8 不派发。
- 密钥分五种，各管一段；普通密钥只存 SHA-256；撤销密钥立即断它的长轮询。
- 通道回答核对 `by ∈ answerers` 且 `ref` 等于送达的那条；只算第一次；可带 `version` 防旧卡迟到点击（409）。

**挡不住的（引擎自己写明）**：
- `askFirst` 只是写进提示词的要求，Agent 不照做中台也拦不住。真正的闸是 `access` 和 Agent 自己的沙箱。
- **同一系统账号下的进程互相不隔离**：`read` 不等于读不到本机密钥。要隔离密钥，用独立系统账号或容器——**这正是数字分身把中台放进 dt-gate、Agent 放进 dt-worker 的原因**。
- 本人密钥回答卡片不核对回答人；MCP 都按本人记录，**不要配进接单程序启动的 CLI 的用户配置**，否则一轮能自己回答自己的卡片。
- ACP 的权限依赖 Agent 遵守协议。

---

## 13. 可靠性与验证体系

| 手段 | 证明什么 | 命令 |
|---|---|---|
| 行为测试 | 每条行为一条测试，测试先于实现 | `npm run test:quick`（约 2 分钟）、`npm test`（全量） |
| 确定性模拟 | 固定种子 20 万步：断网、丢包、崩溃、重复提交，每步查不变量 + 完整日志重放 | `node sim/random.ts 24301 200000` |
| 有界穷举 | 两台接单、两条事件、一张卡的全部 8! 种动作顺序 | `node sim/enumerate.ts` |
| 强杀 | 1000 次真进程 SIGKILL，已确认序号一条不丢（不测整机断电） | `node sim/crash.ts 1000 12648430` |
| 变异 | 内核变异全部要被测试检出 | `node sim/mutate.ts` |
| 一致性 | 插件 / 中台走真实 HTTP | `agent-autoloop conformance …` |
| 真机 | 真 Agent / 真协议 / 真交付（只在用户要求时跑） | `scripts/real-*.ts`、`scripts/delivery-e2e.ts` |

CI：`main` 分支保护要求 `check (ubuntu-latest)`；`scripts/ci-scope.sh` 按改动范围分流（动 `kernel/`、`protocol/`、`sim/` 才跑模拟）；nightly 每周日。推送前钩子 `git config core.hooksPath scripts/hooks`。

性能（M5 Pro 实测）：冷启动 ~89 ms、空闲 ~60 MB、千个长轮询 ~170 MB、持久写入 ~2400 条/秒、派活 p99 1.8 ms；历史越大状态汇总越慢（110 万事实 ~300 ms）。

---

## 14. 常用命令速查

```bash
agent-autoloop status [--json]        # 全局：卡片、在跑、排队、用量（今天/7 天）
agent-autoloop answer <卡> <序号>      # 回答；resolve <卡> 结案；redeliver <卡> 重新送
agent-autoloop why <轮> [--json]       # 一轮的来龙去脉（事件、规则版本、领取、回执、回答）
agent-autoloop runs [规则] / wakeups [规则]
agent-autoloop pause|resume <规则> ; replay <规则> --since <时间> ; run <规则> [--subject x]
agent-autoloop stop <轮>
agent-autoloop check [文件] ; rules explain [文件] ; emit <类型> --dry-run
agent-autoloop try                     # 用本机 Agent 走一遍「提问→退出→拍板→接着干」
agent-autoloop doctor ; backup [目录] ; restore <目录> ; update ; --version
agent-autoloop key new|remove <source|worker|channel|owner> <名>
agent-autoloop init / join <中台地址> --worker <名> --key <密钥> / up / service install
agent-autoloop mcp                     # stdio MCP
```

---

## 15. 在数字分身里怎么用（部署形态）

### 15.1 为什么要拆账号

ADR-015 的结论：**「读外部内容并自主决定」「能生成有效授权」「能不经授权直接完成受保护动作」三种能力不能落在同一个不可信主体手里**，而同一 macOS 账号内没有软件办法隔开。所以：

| 信任域 | 系统账号 | 跑什么 | 信不信 |
|---|---|---|---|
| 常浩本人 | — | 在**门卫**卡片上的点击 | 唯一的授权来源 |
| 控制面 | `dt-gate`（标准账号，不登录，系统服务） | 中台（3350）、只读窗口（3352）、秘书窄窗口（3353）、门卫机器人、派单网关与凭证库、受信发布、出口账本、恢复闸 | 可信，只做核过的固定动作 |
| 秘书 | `dt-secretary` | 猛鬼兽的代批巡视（规划中，0E-5 才搬） | 能提议、不能自证 |
| 工人 | `dt-worker` | 接单程序 + Claude / Codex CLI；pf 防火墙只放 3350 和过滤代理 8090 | 不可信 |
| 人工工作区 | 主账号 `nat` | 常浩本人、他亲手开的会话、猛鬼兽（目前） | 不承载自动化信任根 |

GitHub 分支保护是最后一道闸。

### 15.2 包在中台外面的数字分身组件（`hermes/scripts/`、`ops/`）

| 组件 | 文件 | 一句话 |
|---|---|---|
| 中台配置生成 | `autoloop_config.py` | 按名册生成 `rules.json` 里数字分身这一块（来源 `hermes`、Agent `dt-claude`/`dt-codex`、通道 `feishu`/`secretary`、规则 `dispatch-<仓库>-<执行方>`）；`add-rules`/`remove-rules` 装手写片段 `ops/autoloop_rules/*.json` |
| 派单网关 | `autoloop_grants.py` | 写入派单两步批准：提议 → 门卫发确认卡 → 常浩点「批准派单」→ 签**任务凭证**（仓库、五要素哈希、执行方、动作、到期、代次）→ 才向中台发 `hermes` 来源事件。网关是唯一持 hermes 来源钥匙的 |
| 门卫机器人 | `gatekeeper.py` + `ops/dt_gatekeeper.sh` | 不带 AI 的飞书应用「门卫」，经长连接直接收点击；中台卡片、派单确认卡、绑定卡都走它 |
| 飞书桥接 / 本人点击 | `autoloop_feishu.py`、`autoloop_answer.py`、`autoloop_cardview.py` | 中台 `feishu` 通道的实现：领卡、发卡、报送达、核点击人和版本后 `answer`；卡片样式（丙版「推荐优先」） |
| 工人启动脚本 | `ops/dt_worktree.py`（挂在 Agent 的 `program`） | 每轮先准入（防火墙在生效、凭证有效、代次、五要素哈希），按单建 worktree `~/dt-work/<仓库>/wt/<单号>`、分支 `<执行方>/<单号>`，只改文件不推送，正常结束才写交接包到 `~/dt-outbox/<单号>/` |
| 受信发布 | `autoloop_publish.py` + `gate_github.py` | 在 dt-gate 里用机器账号 `shanhao1997` 的令牌把交接包推成分支、开 PR；只认中台库里当前代次正常结束的那一轮；碰高风险路径不发 |
| 出口账本 / 恢复闸 | `autoloop_exits.py`、`autoloop_recovery.py` | 推分支、开 PR、发飞书、合并都先记账再动手，结果不明就冻结；开机、睡醒、中台换版本后先对账再开闸；锁定中台版本 `hub-pin.json` |
| 只读窗口 / 窄窗口 | `autoloop_readonly.py`（3352）、`gate_intake.py`（3353） | 给主账号、秘书、驿窗看快照；只收提议、撤销、冻结、补发，不收批准 |
| 搬家 | `ops/dt_gate_hub.py` | 把中台和网关搬进 dt-gate：root 所有的只读副本、系统服务、回滚 |
| 秘书代批 | `secretary*.py` | 按常浩签的清单代批，**未装、不生效** |
| 第一条自动规则 | `ops/autoloop_rules/dt-sandbox-issue-watch.json` + `ops/issue_watch.py` | 每 5 分钟看 dt-sandbox 新 issue → Codex 只读分析 → 卡片发飞书；**写好未装** |

数字分身侧的测试碰中台脚本时一律挂 `hermes/scripts/tests/prod_guard.py`（指到临时目录，前后核正式中台没被碰）。

### 15.3 一张写入派单走一遍

```
常浩私聊猛鬼兽「让 Claude 给 dt-sandbox 做 xx」
 → 猛鬼兽 autoloop 技能：经 3352 看规则在不在、暂停没有；整理五要素；经 3353 递提议
 → 门卫在飞书私聊发确认卡 → 常浩点「✅ 批准派单」
 → 派单网关核对后签凭证，往中台发 hermes 来源事件（只带单号、代次、类别）
 → 中台规则 dispatch-dt-sandbox-claude 派给 dt-claude（在 dt-worker）
 → dt_worktree 准入 → 启动 Claude CLI 在 worktree 里改 → 交接包
 → 受信发布推分支 claude/<单号>、开 PR（开关开着时 publisher 服务每分钟自动）
 → 合并走数字分身的合并执行器 merge_act.py（不在中台里）
```

### 15.4 现在的部署状态（2026-11-29 本次核对）

- dt-gate 里在跑：中台 `node`（`/healthz` 回 `abc8d41`）、门卫、只读窗口、秘书窄窗口（`/Library/LaunchDaemons/cn.digital-twin.gate.{hub,gatekeeper,readonly,intake}.plist` 都在）。
- 引擎 main 已是 `a270604`（合入上游 v1.10.4），**中台还没升**；自动发布服务、工人接单系统服务的 plist 还不在：说明 `docs/DT-ORC/migration/2026-11-27-上线照抄单.md`（常浩亲手做的 8 步）**还没执行**。这是 CURRENT 里写的唯一下一步。
- dt-worker 的接单程序仍是 v1.8.5（`d3a44ca`），本次不动。

---

## 16. 给 AI 的工作守则（最容易踩的）

1. **内核只收、只分、只派、只记**：不往 `kernel/` 加对外请求、产品名、界面。新产品、新连接方式一律做插件。
2. **没有运行时依赖**：`package.json` 不写 `dependencies`；新增开发依赖先改 `scripts/check-rules.mjs` 的 `ALLOWED_DEPS`。
3. **一轮不等人**：不加任何让 Agent 阻塞等人的东西。
4. **协议是产品**：改协议先核 `docs/protocol.md` 与现有行为测试，写清兼容；改同一约定时一起改代码、协议、示例、两份 README、INSTALL、SKILL、SECURITY、架构图。
5. **不写数据迁移**：事实日志是唯一权威，投影可重建。
6. **测试是行为规格**：先写失败测试再实现；不为迁就实现改预期；不写守数字的测试。
7. **测试一律用临时 `AGENT_AUTOLOOP_HOME` + 随机端口**，飞书用假 CLI，不碰本机正式中台（现在在 dt-gate 里）。
8. **改 `kernel/ worker/ protocol/ host/` 合并前**让没写代码的 Agent 独立审（只给代码不给结论），回答三句：改的函数还有谁用；接外部程序的有没有真实运行记录；同类问题别处还有没有。
9. **升级本机中台单独问常浩**：先完整备份、写回滚，升级后核 `/healthz` 提交号、`status --json`、`doctor` 与升级前一致。数字分身这边还要 `autoloop_recovery pin` + `reconcile`。
10. **每轮收尾**在引擎 `CURRENT.md` 顶部新增一节（骨架 `docs/templates/handoff.md`，`tests/handoff-format.test.mjs` 会查五行）。
11. **常见误解**：`done` ≠ 事项结束；`decided` ≠ 已执行；`online` ≠ 卡片送到了；`unknown` ≠ 失败；`delivery=success` ≠ 一定上线；会话续接只是优化不是保证。

---

## 17. 文档地图

| 想知道 | 去读 |
|---|---|
| 完整协议、所有字段、失败时怎么办 | 引擎 `docs/protocol.md` |
| 状态、写入者、历史事故依据 | 引擎 `docs/state-machines.md` |
| 写插件 | 引擎 `docs/plugins.md`、`examples/plugins/` |
| 配规则、交付流水线、加电脑 | 引擎 `skills/agent-autoloop/SKILL.md` |
| 安全边界 | 引擎 `SECURITY.md` |
| 引擎开发规矩、审查要点、发版 | 引擎 `AGENTS.md` |
| 引擎当前状态 / 已定 / 踩过的坑 | 引擎 `CURRENT.md`、`docs/DECIDED.md`、`docs/LESSONS.md` |
| 为什么选它、七层分工、三份契约 | 数字分身 `docs/agent-autoloop-底座-方案.md` |
| 账号隔离、门卫、信任域 | 数字分身 `docs/DT-ORC/adr/ADR-015-执行底座改用agent-autoloop.md` |
| 每个 autoloop_* 脚本做什么 | 数字分身 `docs/归档/执行底座-2026-12-06.md`（2026-12-06 从 AGENTS.md「结构」一节搬去，执行底座已冻结） |
| 上线还差哪几步 | 数字分身 `CURRENT.md`、`docs/DT-ORC/migration/2026-11-27-上线照抄单.md` |
| 引擎自有后能改掉的限制 | 数字分身 `docs/引擎自有后可解开的限制.md` |
