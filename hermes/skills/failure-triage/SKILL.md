---
name: failure-triage
description: "失败诊断：任务失败、超时、没进展、异常退出、结果不明时，先跑诊断脚本把事情分成八类、拿到证据，再按类给恢复方案；只诊断和出方案，不自己重试、不续接、不派单"
version: 0.2.0
author: 常浩 · digital-twin
platforms: [macos]
metadata:
  hermes:
    tags: [Recovery, Diagnosis, Ledger]
    related_skills: [dt-shared-reference, autoloop, workshop]
---

# 失败诊断（场景技能，5b-6）

**什么时候用**：常浩问「这事怎么失败了 / 怎么一直没动静 / 为什么停了」；派单的回执、中台卡片里出现「停下了」「没跑成」；你自己看账本（`openloop.py show`）发现有卡住、停了、对不上的事。依据：个人项目根目录 `docs/技能架构.md` 第 9 节 5b-6。

下面用 `T` 代表 `/usr/bin/python3 ~/.hermes/scripts/failure_triage.py`。

## 1. 先跑诊断脚本，不凭印象判

- 问某一件事：先在账本里找到它的编号（`/usr/bin/python3 ~/.hermes/scripts/openloop_ask.py find <关键词>`），再跑 `T diagnose --id <编号> --json`。
- 巡一遍：`T diagnose --json`，它只挑卡住、停了、待验证和「记录和事实对不上」的。
- 脚本读的是账本（每天 12:30、21:00 扫一次），输出里 `ledger_at` 是账本扫描时间。离现在超过半天、或常浩说「刚才已经好了」，先按第 3 节现查真实状态再下结论，不拿旧账本当现状。
- 输出 `ok` 是 false、`missing` 里有你要的编号：照原话告诉常浩哪一块没读到，不猜。
- `merge_ledger` 不是 `ok`（合并账本有坏行或读不了）：输出第一条是编号 `merge-ledger` 的结果不明，所有 PR 那几行的 `how` 都以「合并账本不完整」开头。这时和合并有关的恢复建议一律先停，先说合并账本的问题，请常浩看。
- 某一条 `carried` 是 true：这一行是沿用 `carried_from` 那次的旧数据，这次没取到新的。先按第 3 节现查真实状态，再按类办，不拿旧数据下结论。
- 合并账本里每个结果不明的合并都会单出一条（账本里那个 PR 已经合了、关了也照出），按 `unknown_result` 办。

## 2. 八类怎么办（脚本的 `kind`）

| kind | 是什么 | 你做什么 |
|---|---|---|
| `mismatch` | 账本和真实情况对不上 | 交事实核对：说清记录写的和事实各是什么、谁是原记录方；不能把事情直接说成「已完成」 |
| `unknown_result` | 操作结果不明 | **不重试、不重派**。合并类：先 `gh pr view` 看这个 PR 合上没有，再说清合并账本记的是哪次请求，等合并官核对；派单类：告诉常浩轮次可能还在跑，请他在电脑上看出口账本明细和恢复闸、看工人进程，命令照脚本 `how` 里给的原样转（出口账本明细是 `run autoloop_exits show`，`run autoloop_recovery status` 只说闸开没开） |
| `auth` | 授权不足（凭证过期、冻结、作废，派单通道暂停） | 停下这个动作，按拍板请求模块整理给常浩（见第 4 节）；不能换执行方、拆成小单、换个项目来绕 |
| `env` | 工具或环境故障 | 看证据里的门卫状态、等网络记录；说清环境哪儿不对、要谁修。环境好了再谈续接，续接命令由常浩在电脑上跑（`autoloop` 技能第 6 节） |
| `timeout` | 超时没进展 | 看最近一次进展和负责方；时限用完的单要重新派。经账本处置记新的下次检查时间（账本处置入口装上后才有） |
| `test_fail` | 测试失败 | 取失败证据：`gh pr checks <号> --repo <仓库>`，`gh run view <运行号> --log-failed` 截关键几行。会话开的 PR：告诉常浩交回原会话返修；工人单：续接带不进失败证据，要重新派一单，新单只能 `propose`，等常浩在卫士确认卡上点「批准派单」 |
| `worker_exit` | 工人异常退出 | 说清这一轮停在哪、原因原话是什么、分支上已有哪些提交；要接着做，按 `autoloop` 技能第 6 节把续接命令写给常浩，由他在电脑上跑。`how` 写着「停下的原因没认出来」的，不准备续接命令，只把原话交常浩看 |
| `external` | 外部依赖阻塞 | 写清在等谁、等什么、下次检查时间；没到点不催 |
| `none` | 不算故障 | 在做的照常等；等常浩拍板的交给日报和午晚单，不另外再问他 |

## 3. 现查真实状态（只读，可以自动做）

- PR：`gh pr view <号> --repo <仓库> --json state,mergeable,headRefOid,statusCheckRollup`。
- 新底座派单：`/usr/bin/python3 ~/.hermes/scripts/autoloop_readonly.py fetch` 看轮次和卡片，`… autoloop_readonly.py grant --task <单号>` 看凭证还能不能用（`usable`、`why_not`）。
- 合并结果不明：`/usr/bin/python3 ~/.hermes/scripts/merge_policy.py status`。
- 这些都是 A 档只读，查完照实说，不改任何东西。

## 4. 不能做的（自主上限）

- **诊断只给方案**。脚本每条都带 `redo: false`：「准备重试」不等于「允许重试」。重试、续接、重派、收掉、合并，都按上表写的人和入口办。
- 写入派单是 D 档：只能 `propose`，批准只认常浩在卫士确认卡上的点击；私聊里的「可以」「继续」不算批准。
- 结果不明的先对账再说别的，不碰恢复闸，不叫常浩「再点一次试试」。
- 不直接改账本。要记下次检查时间、负责人，经账本处置入口记。
- 不说「已修好」「已续接」「已派单」，除非你看到了证据（新轮次、新提交、凭证号）。只写了方案就说「方案是……，要你……」。
- 要常浩定的事，先读拍板请求模块再问：`skill_view(name="dt-shared-reference", file_path="references/decision-request.md")`。一次最多三问，推荐放第一个，写清不定会怎样。

## 5. 回给常浩的样子

一件事三句：它是哪类问题、证据是什么（时间加原话）、下一步谁做什么。多件时同一类合成一段，最多列 7 件，其余说「还有 N 件同类，要看我再列」。
