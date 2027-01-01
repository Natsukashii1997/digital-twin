"""飞书一句话合并（#67）自测：发卡片、合并前的每一种停下、测试关、CI 关（#71）、HEAD 绑定、退回留言。
真 git（临时裸仓库当 GitHub、临时主目录）、假 gh、假 lark-cli，不联网、不碰真实仓库和记录。"""
import _isolation  # noqa: F401  统一测试隔离（#212），必须是第一句：在导入任何被测脚本之前
import csv
import json
import os
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

HERE = Path(__file__).resolve().parent
OFFICER = HERE.parent / "merge_officer.py"
ACT = HERE.parent / "merge_act.py"

# 假 gh：PR 状态在 FAKE_DIR/prs.json（{仓库: {号: PR}}），每次调用记进 calls.jsonl。
# FAKE_DIR/fail.json 模拟网络或 GitHub 报错：{种类: {"n": 次数, "msg": 报错}}，每次调用用掉一次；带 "skip": k 的先放过前 k 次。
#   view：任何 pr view；view_merged：合并之后的 pr view；view_after_put：合并接口被调过之后的 pr view；
#   merge：合并请求没到 GitHub；merge_lost：合上了但回应丢了；
#   comment：留言。
# pr view / list 没写 changedFiles 的按 files 的个数补上；FAKE_DIR/off_on_view 存在时，pr view 顺手把策略记录关掉（#257）。
# api -X PUT repos/<仓库>/pulls/<号>/merge（按策略合并的 REST 合并接口，#260）：合上就打印 {sha, merged}；版本不对 409、
# 已不是 OPEN 405；fail.json 的 merge 在合之前断网、merge_lost 合上之后断网；FAKE_DIR/other_merges_first 存在时先被别处合掉。
# FAKE_DIR/label_on_view2 存在时，第二次 pr view 起 PR 带 needs-info。
# FAKE_DIR/decided_edit_on_view2 存在时，第二次 pr view 起 PR 的改动变成删改 docs/DECIDED.md 原有的行（#412）。
# pr list 和真 gh 一样只给 --limit 个（按 prs.json 里的顺序）；FAKE_DIR/hide_from_list 里写的 PR 号不出现在列表里（pr view 照常）。
# FAKE_DIR/merge_deny 存在时合并接口报 403（权限不够）；FAKE_DIR/merge_error 里写报错原文：合并接口照这句话拒绝（限流、要审批等）。
# FAKE_DIR/real_git 里写裸仓库路径时（test_merge_auto 用，#260-P1-07），合并和撤回像 GitHub 那样真的动 Git 对象：
#   合并接口在裸仓库 main 上做出 squash 提交，回执和 mergeCommit 是它的提交号（PR 在裸仓库里没有 refs/pull/<号>/head 的照旧用 f×40）；
#   pr revert 在 main 最新提交上做出撤回提交（以原合并提交为基的三方合并），推成 refs/pull/<新号>/head，headRefOid 是它；
#   FAKE_DIR/revert_head 里写了提交号就用它当撤回 PR 的版本（模拟开出后、第一次读取前被人换了提交）。
# 撤回 PR 的 createdAt 取环境里的 DT_NOW。
# FAKE_DIR/merge_hang 里写秒数：合并接口先挂住这么久再处理（请求发出去、迟迟没回应）；revert_hang 同理，挂在开撤回 PR 上；
# view_hang_<号> 同理，挂在读这个 PR 上（#509）。
# pr revert（#257）：在 prs.json 里新开一个撤回 PR（号 = 原号 + 100，文件同原 PR、增删行数对调），打印它的网址；
# FAKE_DIR/revert_fail 存在就失败。fail.json 的 view_revert 只让「号大于 100 的 PR」的 pr view 失败。
FAKE_GH = r'''#!/usr/bin/env python3
import base64, hashlib, json, os, posixpath, subprocess, sys, time
from pathlib import Path
root = Path(os.environ["FAKE_DIR"])
def as_file(raw):                                     # 文件内容接口的回应：内容，加上它在 git 里的编号
    return {"type": "file", "encoding": "base64", "content": base64.b64encode(raw).decode(), "sha": hashlib.sha1(b"blob %d\0" % len(raw) + raw).hexdigest()}
real = (root / "real_git").read_text().strip() if (root / "real_git").exists() else ""
def git(*a):
    if not real:
        return ""
    r = subprocess.run(["git", "-C", real, "-c", "user.name=gh", "-c", "user.email=gh@t", *a], capture_output=True, text=True)
    return r.stdout.strip().split("\n")[0] if r.returncode == 0 else ""
def land(n, title=""):                                # 真的 squash 合并进裸仓库的 main；做不了返回空
    tree = git("merge-tree", "--write-tree", "--no-messages", "refs/heads/main", "refs/pull/%s/head" % n)
    sha = tree and git("commit-tree", tree, "-p", "refs/heads/main", "-m", title or "squash #%s" % n)
    if sha:
        git("update-ref", "refs/heads/main", sha)
    return sha or "f" * 40
def undo(merged, n):                                  # 真的撤回提交：以原合并提交为基，把它的父提交合到 main 最新提交上
    tree = git("merge-tree", "--write-tree", "--no-messages", "--merge-base=" + merged, "refs/heads/main", merged + "^")
    sha = tree and git("commit-tree", tree, "-p", "refs/heads/main", "-m", "Revert #%s" % n)
    if sha:
        git("update-ref", "refs/pull/%s/head" % n, sha)
    return sha or "e" * 40
args = sys.argv[1:]
if args[:1] == ["api"] and any("/contents/" in a for a in args):   # GitHub 文件内容接口：从「GitHub」这个裸仓库读（#490 第 3 轮）；
    # 读名册不是 PR 操作，不记进 calls.jsonl
    if (root / "contents_fail").exists():             # 里面写了话就照那句报错；contents_flaky 里写数字：只断前几次（#537）
        sys.stderr.write(((root / "contents_fail").read_text().strip() or 'Get "https://api.github.com/repos/x/contents": EOF') + "\n"); sys.exit(1)
    flaky = root / "contents_flaky"
    if flaky.exists() and int(flaky.read_text() or 0) > 0:
        flaky.write_text(str(int(flaky.read_text()) - 1))
        sys.stderr.write('Get "https://api.github.com/repos/x/contents": EOF\n'); sys.exit(1)
    if (root / "contents_corrupt").exists():                          # 内容里有 base64 以外的字符（#493）
        print(json.dumps({"encoding": "base64", "content": "e30=@@"})); sys.exit(0)
    spec = next(a for a in args if "/contents/" in a)
    later = root / "contents_later.json"              # 读过 n 次以后 main 上的名册换成 content（模拟中途合进了名册 PR）
    if later.exists() and "?ref=main" in spec:
        plan = json.loads(later.read_text())
        plan["seen"] = plan.get("seen", 0) + 1
        later.write_text(json.dumps(plan))
        if plan["seen"] > plan["n"]:
            if plan["content"] is None:                   # 写 null：从这次起断网（#537）
                sys.stderr.write('Get "https://api.github.com/repos/x/contents": EOF\n'); sys.exit(1)
            print(json.dumps(as_file(plan["content"].encode()))); sys.exit(0)
    path, _, ref = spec.split("/contents/", 1)[1].partition("?ref=")
    r = subprocess.run(["git", "--git-dir", (root / "repo_git").read_text().strip(), "show", ref + ":" + path], capture_output=True)
    if r.returncode:
        sys.stderr.write("gh: Not Found (HTTP 404)\n"); sys.exit(1)
    mode = subprocess.run(["git", "--git-dir", (root / "repo_git").read_text().strip(), "ls-tree", ref, "--", path], capture_output=True, text=True).stdout[:6]
    if mode == "120000":                              # 符号链接：真接口给的是被指的文件的内容，sha 是链接自己的（#539 审查 P2-01）
        target = posixpath.normpath(posixpath.join(posixpath.dirname(path), r.stdout.decode()))
        real = subprocess.run(["git", "--git-dir", (root / "repo_git").read_text().strip(), "show", ref + ":" + target], capture_output=True).stdout
        print(json.dumps(dict(as_file(real), sha=as_file(r.stdout)["sha"]))); sys.exit(0)
    print(json.dumps(as_file(r.stdout))); sys.exit(0)
if args[:1] == ["api"] and any("/commits?path=" in a for a in args):   # 名册文件的提交历史（#491）：从「GitHub」裸仓库读；
    # 不记进 calls.jsonl。按 GitHub 的样子：新的在前、分页、带提交者时间
    from urllib.parse import parse_qs
    spec = next(a for a in args if "/commits?path=" in a)
    q = parse_qs(spec.split("?", 1)[1])
    if (root / "history_fail").exists():
        sys.stderr.write("gh: Server Error (HTTP 502)\n"); sys.exit(1)
    if (root / "history_empty").exists():                 # 接口回空列表（#498 审查 P1-01 C）
        print("[]"); sys.exit(0)
    log = subprocess.run(["git", "--git-dir", (root / "repo_git").read_text().strip(), "log", "--format=%H %cI", q["sha"][0], "--",
                          q["path"][0]], capture_output=True, text=True).stdout.split("\n")
    rows = [l.split(" ", 1) for l in log if l.strip()]
    per, page = int(q["per_page"][0]), int(q["page"][0])
    print(json.dumps([{"sha": s, "commit": {"committer": {"date": d}}} for s, d in rows[(page - 1) * per:page * per]])); sys.exit(0)
NO_PLAN = "gh: Upgrade to GitHub Pro or make this repository public to enable this feature. (HTTP 403)\n"   # 免费账号的私有仓库（#537）
if args[:1] == ["api"] and len(args) == 2 and args[1].startswith("repos/") and args[1].count("/") == 2:   # 仓库本身：private.json
    # 里列出的是私有的；读设置不是 PR 操作，不记进 calls.jsonl
    private = json.loads((root / "private.json").read_text()) if (root / "private.json").exists() else []
    print(json.dumps({"full_name": args[1][6:], "private": args[1][6:] in private})); sys.exit(0)
if args[:1] == ["api"] and any("/rules/branches/" in a for a in args):   # 对分支生效的规则集（#498 审查 P2-02）：rules.json 按仓库给，
    # 不写的没有规则集；不记进 calls.jsonl
    spec = next(a for a in args if "/rules/branches/" in a).split("/")
    conf = json.loads((root / "rules.json").read_text()) if (root / "rules.json").exists() else {}
    got = conf.get(spec[1] + "/" + spec[2], [])
    if got == "plan":
        sys.stderr.write(NO_PLAN); sys.exit(1)
    if isinstance(got, str):                               # 写成字符串的：照这句话报错
        sys.stderr.write(got + "\n"); sys.exit(1)
    print(json.dumps(got)); sys.exit(0)
REQ = "/protection/required_status_checks"
if args[:1] == ["api"] and any(a.endswith(REQ) for a in args):   # main 分支保护要求的检查（#492）：protection.json 按仓库给，
    # 不写的默认要求 test，写 null 的当没开分支保护；读设置不是 PR 操作，不记进 calls.jsonl
    spec = next(a for a in args if a.endswith(REQ)).split("/")
    flaky = root / "protection_flaky"                  # 前几次网络断开（内容是还要断几次）
    if flaky.exists() and int(flaky.read_text() or 0) > 0:
        flaky.write_text(str(int(flaky.read_text()) - 1))
        sys.stderr.write('Get "https://api.github.com/repos/x/branches/main/protection": EOF\n'); sys.exit(1)
    conf = json.loads((root / "protection.json").read_text()) if (root / "protection.json").exists() else {}
    need = conf.get(spec[1] + "/" + spec[2], ["test"])
    if need is None:
        sys.stderr.write("gh: Branch not protected (HTTP 404)\n"); sys.exit(1)
    if need == "403":
        sys.stderr.write("gh: Resource not accessible by integration (HTTP 403)\n"); sys.exit(1)
    if isinstance(need, str):                              # "plan"：没有这项功能；别的字符串照那句话报错
        sys.stderr.write(NO_PLAN if need == "plan" else need + "\n"); sys.exit(1)
    full = [c if isinstance(c, dict) else {"context": c, "app_id": 15368} for c in need]   # 写成对象的原样给（#499：指定别的应用）
    print(json.dumps({"strict": False, "contexts": [c["context"] for c in full], "checks": full})); sys.exit(0)
if args[:1] == ["api"] and any("/check-runs?" in a for a in args):   # 某个提交上的检查运行，带发它的应用（#499）：
    # check_runs.json 按仓库给整份回复；不写的按 prs.json 里这个版本的 statusCheckRollup 生成，都算 GitHub Actions（15368）发的。
    # 读检查不是 PR 操作，不记进 calls.jsonl
    from urllib.parse import parse_qs
    path, _, query = next(a for a in args if "/check-runs?" in a).partition("?")
    spec, name = path.split("/"), parse_qs(query)["check_name"][0]
    if (root / "check_runs_fail").exists():
        sys.stderr.write("gh: Server Error (HTTP 502)\n"); sys.exit(1)
    conf = json.loads((root / "check_runs.json").read_text()) if (root / "check_runs.json").exists() else {}
    if spec[1] + "/" + spec[2] in conf:
        print(json.dumps(conf[spec[1] + "/" + spec[2]])); sys.exit(0)
    found = [c for p in json.loads((root / "prs.json").read_text(encoding="utf-8")).get(spec[1] + "/" + spec[2], {}).values()
             if p.get("headRefOid") == spec[4] for c in p.get("statusCheckRollup") or [] if c.get("name") == name]
    print(json.dumps({"total_count": len(found), "check_runs": [
        {"name": name, "status": str(c.get("status") or "COMPLETED").lower(), "conclusion": str(c.get("conclusion") or "").lower() or None,
         "app": {"id": 15368, "slug": "github-actions"}} for c in found]})); sys.exit(0)
if args[:1] == ["api"] and any("/compare/" in a or ("/pulls/" in a and "/files?" in a) for a in args):   # 分叉点、改动文件清单（#488）：
    # 从「GitHub」裸仓库真算；不记进 calls.jsonl。files_fail 里写报错原文：这两个接口都照那句话报错
    from urllib.parse import parse_qs
    if (root / "files_fail").exists():
        sys.stderr.write((root / "files_fail").read_text().strip() + "\n"); sys.exit(1)
    def bare(*a):
        return subprocess.run(["git", "--git-dir", (root / "repo_git").read_text().strip(), *a], capture_output=True, text=True, check=True).stdout
    spec = next(a for a in args if a.startswith("repos/")).split("/")
    if spec[3] == "compare":
        print(json.dumps({"sha": bare("merge-base", *spec[4].split("...")).strip()})); sys.exit(0)
    p = json.loads((root / "prs.json").read_text(encoding="utf-8"))[spec[1] + "/" + spec[2]][spec[4]]
    span, q, out = p["baseRefOid"] + "..." + p["headRefOid"], parse_qs(spec[5].split("?")[1]), []
    parts = bare("diff", "-M", "--name-status", "-z", span).split("\0")
    while parts and parts[0]:
        kind, old = parts.pop(0), None
        if kind[0] == "R":
            old = parts.pop(0)
        name = parts.pop(0)
        gone = 0 if kind[0] == "A" else int(bare("diff", "--no-renames", "--numstat", span, "--", old or name).split()[1]) if not old else 0
        ref = p["baseRefOid"] if kind[0] == "D" else p["headRefOid"]      # 删掉的文件，真接口给的是改之前那一版的号
        out.append({"filename": name, "status": {"A": "added", "D": "removed", "R": "renamed"}.get(kind[0], "modified"), "deletions": gone,
                    "contents_url": "https://api.github.com/repos/x/contents/" + name + "?ref=" + ref, **({"previous_filename": old} if old else {})})
    per, page = int(q["per_page"][0]), int(q["page"][0])
    print(json.dumps(out[(page - 1) * per:page * per])); sys.exit(0)
with open(root / "calls.jsonl", "a", encoding="utf-8") as f:
    f.write(json.dumps(args, ensure_ascii=False) + "\n")
def hang(name):
    if (root / name).exists():
        time.sleep(float((root / name).read_text()))
if args[:3] == ["api", "-X", "PUT"]:
    hang("merge_hang")
if args[:2] == ["pr", "revert"]:
    hang("revert_hang")
if args[:2] in (["pr", "merge"], ["pr", "comment"]):          # 卡片合并、退回留言（#284）
    hang("card_hang")
if args[:2] == ["pr", "view"] and len(args) > 2:
    hang(f"view_hang_{args[2]}")
prs = json.loads((root / "prs.json").read_text(encoding="utf-8"))
if args[:3] == ["api", "-X", "PUT"]:                 # REST 合并接口（按策略合并用，#260）：换成内部写法 pr apimerge <号> --repo <仓库> sha=…
    parts = args[3].split("/")
    args = ["pr", "apimerge", parts[4], "--repo", parts[1] + "/" + parts[2]] + args[4:]
repo = args[args.index("--repo") + 1]
mine = prs.get(repo, {})
def full(p):      # 没写的字段按「本仓库分支开的 PR」补：改动文件数、来源仓库
    return {"changedFiles": len(p.get("files") or []), "isCrossRepository": False,
            "headRepository": {"name": repo.split("/")[1]}, "headRepositoryOwner": {"login": repo.split("/")[0]}, **p}
if args[:2] == ["pr", "list"]:
    state = args[args.index("--state") + 1]
    limit = int(args[args.index("--limit") + 1]) if "--limit" in args else 30
    hidden = (root / "hide_from_list").read_text().split() if (root / "hide_from_list").exists() else []
    print(json.dumps([full(p) for p in mine.values()
                      if (state == "all" or p["state"] == state.upper()) and str(p["number"]) not in hidden][:limit])); sys.exit(0)
pr = mine.get(args[2])
if pr is None:
    sys.stderr.write("no pull requests found\n"); sys.exit(1)
def fail(kind):
    f = root / "fail.json"
    plan = json.loads(f.read_text()) if f.exists() else {}
    if plan.get(kind, {}).get("skip", 0) > 0:        # 先放过前 skip 次
        plan[kind]["skip"] -= 1
        f.write_text(json.dumps(plan))
        return None
    if plan.get(kind, {}).get("n", 0) <= 0:
        return None
    plan[kind]["n"] -= 1
    f.write_text(json.dumps(plan))
    return plan[kind]["msg"]
def die(msg):
    sys.stderr.write(msg + "\n"); sys.exit(1)
if args[:2] == ["pr", "view"]:
    msg = (fail("view") or (pr["state"] == "MERGED" and fail("view_merged")) or (pr["number"] > 100 and fail("view_revert"))
           or ((root / "put_called").exists() and fail("view_after_put")))
    if msg:
        die(msg)
def nth(name):                                       # FAKE_DIR/<name> 里写了还剩几次：每调一次减一；返回减之前的数，没有这个文件是 None
    f = root / name
    if not f.exists():
        return None
    n = int(f.read_text() or 0)
    f.write_text(str(max(0, n - 1)))
    return n
if args[:2] == ["pr", "view"]:
    if (nth("unknown_views") or 0) > 0:                # 前几次读，可合并状态还没算出来（#537）
        pr = dict(pr, mergeStateStatus="UNKNOWN", mergeable="UNKNOWN")
    after = root / "after_views.json"                  # 读过 n 次以后 PR 变成 change 那样（等 CI 的用例：跑完、没过、换了版本、被合掉）
    if after.exists():
        plan = json.loads(after.read_text())
        plan["n"] -= 1
        if plan["n"] < 0:
            pr.update(plan["change"])
            (root / "prs.json").write_text(json.dumps(prs))
            after.unlink()
        else:
            after.write_text(json.dumps(plan))
if args[:2] == ["pr", "merge"] and fail("merge"):
    die('Post "https://api.github.com/graphql": EOF')
if args[:2] == ["pr", "comment"]:
    msg = fail("comment")
    if msg:
        die(msg)
if args[:2] == ["pr", "view"] and (root / "label_on_view2").exists():     # 第二次读取时已经被加了 needs-info
    n = int((root / "label_on_view2").read_text() or 0) + 1
    (root / "label_on_view2").write_text(str(n))
    if n == 2:
        pr["labels"] = [{"name": "needs-info"}]
        (root / "prs.json").write_text(json.dumps(prs))
if args[:2] == ["pr", "view"] and (root / "decided_edit_on_view2").exists():   # 第二次读取时登记表已被删改（#412）
    n = int((root / "decided_edit_on_view2").read_text() or 0) + 1
    (root / "decided_edit_on_view2").write_text(str(n))
    if n == 2:
        pr["files"] = [{"path": "docs/DECIDED.md", "additions": 1, "deletions": 1}]
        (root / "prs.json").write_text(json.dumps(prs))
if args[:2] == ["pr", "apimerge"]:
    (root / "put_called").write_text("")
    if fail("merge"):
        die('Put "https://api.github.com/repos/x": EOF')
    if (root / "other_merges_first").exists():       # 别处抢先合了：这次请求被拒，但 PR 已合并
        pr["state"], pr["mergeCommit"] = "MERGED", {"oid": "a" * 40}
        (root / "prs.json").write_text(json.dumps(prs))
    if pr["state"] != "OPEN":
        die("gh: Pull Request is not mergeable (HTTP 405)")
    if (root / "merge_deny").exists():               # 权限不够：等多久都不会自己好
        die("gh: Resource not accessible by personal access token (HTTP 403)")
    if (root / "merge_error").exists():
        die((root / "merge_error").read_text().strip())
    if (root / "merge_fail").exists() or [a for a in args if a.startswith("sha=")] != ["sha=" + pr["headRefOid"]]:
        die("gh: Head branch was modified. Review and try the merge again. (HTTP 409)")
    sha = land(pr["number"], next((a.split("=", 1)[1] for a in args if a.startswith("commit_title=")), ""))
    pr["state"], pr["mergeCommit"] = "MERGED", {"oid": sha}
    (root / "prs.json").write_text(json.dumps(prs))
    if fail("merge_lost"):
        die('Put "https://api.github.com/repos/x": EOF')
    print(json.dumps({"sha": sha, "merged": True, "message": "Pull Request successfully merged"})); sys.exit(0)
if args[:2] == ["pr", "view"]:
    if (root / "off_on_view").exists():           # #257：取 PR 状态的当口常浩关了自动合并
        pf = Path(os.environ["DT_MERGE_DIR"]) / "policy.json"
        pf.write_text(json.dumps(dict(json.loads(pf.read_text()), enabled=False)))
    print(json.dumps(full(pr))); sys.exit(0)
if args[:2] == ["pr", "merge"]:
    if (root / "merge_fail").exists() or args[args.index("--match-head-commit") + 1] != pr["headRefOid"]:
        sys.stderr.write("Head branch was modified. Review and try the merge again.\n"); sys.exit(1)
    pr["state"], pr["mergeCommit"] = "MERGED", {"oid": "f" * 40}
    (root / "prs.json").write_text(json.dumps(prs))
    if fail("merge_lost"):
        die('Post "https://api.github.com/graphql": EOF')
    sys.exit(0)
if args[:2] == ["pr", "comment"]:
    sys.exit(0)
if args[:2] == ["pr", "revert"]:
    if (root / "revert_fail").exists():
        die("GraphQL: Something went wrong (revertPullRequest)")
    n = str(int(args[2]) + 100)
    head = undo((pr.get("mergeCommit") or {}).get("oid") or "", n)
    if (root / "revert_head").exists():
        head = (root / "revert_head").read_text().strip()
    mine[n] = dict(pr, number=int(n), title="Revert " + pr["title"], state="OPEN", headRefOid=head, mergeCommit=None,
                   createdAt=os.environ.get("DT_NOW"),
                   body=args[args.index("--body") + 1], url="https://github.com/" + repo + "/pull/" + n,
                   files=[dict(f, additions=f.get("deletions", 0), deletions=f.get("additions", 0)) for f in pr.get("files") or []])
    (root / "prs.json").write_text(json.dumps(prs))
    if fail("revert_lost"):
        die('Post "https://api.github.com/graphql": EOF')
    print("https://github.com/" + repo + "/pull/" + n); sys.exit(0)
sys.stderr.write("fake gh: 不该调用 " + " ".join(args) + "\n"); sys.exit(2)
'''
FAKE_LARK = r'''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
root = Path(os.environ["FAKE_DIR"])
args = sys.argv[1:]
if "--idempotency-key" in args and len(args[args.index("--idempotency-key") + 1]) > 50:   # 和真 lark-cli 一样
    print(json.dumps({"ok": False, "error": {"message": "--idempotency-key exceeds the maximum of 50 characters"}})); sys.exit(1)
with open(root / "lark.jsonl", "a", encoding="utf-8") as f:
    f.write(json.dumps(sys.argv[1:], ensure_ascii=False) + "\n")
n = sum(1 for _ in open(root / "lark.jsonl"))
print(json.dumps({"ok": True, "data": {"message_id": f"om_card_{n}"}}))
'''


def sh(cwd, *args, at=None):
    """at：提交时间（作者、提交者都用它），名册提交历史按它算覆盖时间线（#491）。"""
    env = {**os.environ, "GIT_AUTHOR_DATE": at, "GIT_COMMITTER_DATE": at} if at else None
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True, env=env).stdout.strip()


class Fixture:
    """真 git 的临时仓库 + 假 gh / lark-cli；test_merge_auto.py 也用（#257）。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="dt-act-"))
        t = self.tmp
        self.fake = t / "fake"
        self.fake.mkdir()
        for name, body in (("gh", FAKE_GH), ("lark-cli", FAKE_LARK)):
            (self.fake / name).write_text(body, encoding="utf-8")
            (self.fake / name).chmod(0o755)
        # 「GitHub」= 裸仓库；主目录 = 它的克隆，main 上有测试脚本
        self.remote = t / "remote.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.remote)], check=True)
        self.main = t / "work/app"
        subprocess.run(["git", "clone", "-q", str(self.remote), str(self.main)], check=True, capture_output=True)
        # origin 写成 GitHub 地址、实际指向裸仓库：执行器按名册目录的 git 远端认名册仓库（#490 第 2 轮审查）
        sh(self.main, "remote", "set-url", "origin", "https://github.com/o/app.git")
        sh(self.main, "config", f"url.{self.remote}.insteadOf", "https://github.com/o/app.git")
        (self.fake / "repo_git").write_text(str(self.remote))                # 假 gh 的文件内容接口从这个裸仓库读：它就是「GitHub」
        sh(self.main, "config", "user.email", "t@t")
        sh(self.main, "config", "user.name", "t")
        (self.main / "check.py").write_text("import pathlib, sys\nsys.exit(1 if pathlib.Path('fail').exists() else 0)\n")
        (self.main / "README.md").write_text("v1\n")
        (self.main / "fixture-id").write_text(os.urandom(8).hex() + "\n")   # 每个夹具的提交号都不一样：全量并行跑时，
        # 名册放在 app 的仓库里、提交并推上去：执行器只认和 origin/main 一致的名册（#489 审查 P1-01），名册所在仓库就是 o/app
        self.roster = self.main / "projects.json"
        self.roster.write_text(json.dumps({"projects": [
            {"id": "app", "path": str(self.main), "main": "main", "category": "活跃", "github": "o/app"},
            {"id": "other", "path": str(t / "other"), "main": "main", "category": "活跃", "github": "o/other"}]}))
        sh(self.main, "add", ".")                                           # 别的分片同一秒建的夹具不会撞上同一个版本号（查进程表靠它认请求）
        sh(self.main, "commit", "-qm", "init", at="2026-11-01T09:00:00+08:00")     # 名册这一版早于各用例的签署和合并（#491）
        sh(self.main, "push", "-q", "origin", "main")
        self.base = sh(self.main, "rev-parse", "HEAD")
        self.head = self.pr_commit(5, {"docs/a.md": "hi\n"})
        rules = json.loads((HERE.parent / "merge_rules.json").read_text(encoding="utf-8"))
        rules["act"] = {"owner": "o", "exclude": {"other": "测试：这个仓库不覆盖"}}     # 名册里 o/app、o/other 都是活跃项目（#489）
        self.rules = t / "rules.json"
        self.rules.write_text(json.dumps(rules, ensure_ascii=False), encoding="utf-8")
        self.shadow = t / "shadow"
        self.set_prs({"o/app": {"5": self.pr(5, self.head, ["docs/a.md"])}, "o/other": {"9": self.pr(9, "9" * 40, ["x.md"])}})
        self.guard()

    def tearDown(self):
        subprocess.run(["rm", "-rf", str(self.tmp)], check=False)

    def set_roster(self, data, at=None):
        """改名册并提交、推到主分支（可信的名册）。at：这一版进 main 的时间（覆盖时间线按它算，#491）。"""
        self.roster.write_text(json.dumps(data))
        sh(self.main, "commit", "-qam", "名册", at=at)
        sh(self.main, "push", "-q", "origin", "main")

    def pr_commit(self, number, files, parent="main"):
        """在一个分支上做提交、推到裸仓库，并建 GitHub 那样的 refs/pull/<号>/head。"""
        sh(self.main, "checkout", "-q", "-B", f"pr{number}", parent)
        for name, text in files.items():
            p = self.main / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)
        sh(self.main, "add", ".")
        sh(self.main, "commit", "-qm", f"pr {number}")
        head = sh(self.main, "rev-parse", "HEAD")
        sh(self.main, "push", "-q", "-f", "origin", f"HEAD:refs/pull/{number}/head")
        sh(self.main, "checkout", "-q", "main")
        return head

    def pr(self, number, head, paths, **kw):
        p = {"number": number, "title": f"PR {number}", "state": "OPEN", "isDraft": False, "mergeable": "MERGEABLE",
             "mergeStateStatus": "CLEAN", "headRefOid": head, "baseRefOid": self.base, "baseRefName": "main",
             "labels": [], "files": [{"path": x} for x in paths], "body": "Closes #1",
             "statusCheckRollup": [{"__typename": "CheckRun", "name": "test", "status": "COMPLETED", "conclusion": "SUCCESS"}],
             "closingIssuesReferences": [], "url": "u"}
        p.update(kw)
        return p

    def set_prs(self, data):
        (self.fake / "prs.json").write_text(json.dumps(data), encoding="utf-8")

    def update_pr(self, _number=5, **kw):
        data = json.loads((self.fake / "prs.json").read_text())
        data["o/app"][str(_number)].update(kw)
        self.set_prs(data)

    def guard(self, code=0, out=""):
        """改动清单核对（agent-kit 的 change-guard.mjs merge-check）的替身：按 code 退出、打印 out，每次调用的参数和输入
        记进 FAKE_DIR/guard.jsonl（换替身时清空）。默认放行。"""
        (self.fake / "guard.jsonl").unlink(missing_ok=True)
        (self.fake / "node").write_text(
            "#!/usr/bin/env python3\nimport json, os, sys\n"
            "rec = {'args': sys.argv[1:], 'input': json.loads(sys.stdin.read())}\n"
            "open(os.path.join(os.environ['FAKE_DIR'], 'guard.jsonl'), 'a').write(json.dumps(rec) + '\\n')\n"
            f"sys.stdout.write({out!r})\nsys.exit({code})\n", encoding="utf-8")
        (self.fake / "node").chmod(0o755)

    def guarded(self):
        return self.calls("guard.jsonl")

    def env(self, extra=None):
        return {**os.environ, "FAKE_DIR": str(self.fake), "DT_NODE": str(self.fake / "node"), "DT_GH": str(self.fake / "gh"), "DT_LARK_CLI": str(self.fake / "lark-cli"),
                "DT_ROSTER": str(self.roster), "DT_SHADOW_DIR": str(self.shadow), "DT_MERGE_RULES": str(self.rules),
                "DT_MERGE_RUNS": str(self.tmp / "runs"), "DT_MERGE_DIR": str(self.tmp / "merge"),
                "FEISHU_HOME_CHANNEL": "oc_test0001", "DT_NOW": "2026-11-07T10:00:00+08:00",
                "DT_HERMES_ENV": str(self.tmp / "no.env"), "DT_GH_RETRY_WAITS": "0,0", **(extra or {})}

    def cli(self, script, *args, env=None):
        return subprocess.run([sys.executable, "-B", str(script), *args], capture_output=True, text=True, env=self.env(env), timeout=120)

    def calls(self, name="calls.jsonl"):
        f = self.fake / name
        return [json.loads(l) for l in f.read_text().splitlines()] if f.exists() else []

    def ledger(self):
        with (self.shadow / "agreement.csv").open(encoding="utf-8", newline="") as f:
            return list(csv.DictReader(f))

    def scan(self):
        r = self.cli(OFFICER, "scan")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r

    @property
    def ref(self):
        return f"app#5@{self.head[:7]}"


class MergeAct(Fixture, unittest.TestCase):
    # ---------- 卡片 ----------

    def test_scan_sends_one_card_per_covered_pr_head(self):
        self.assertEqual(self.scan().stdout, "")
        (card,) = self.calls("lark.jsonl")                          # o/other 在 act.exclude 里，不发
        content = json.loads(card[card.index("--content") + 1])
        self.assertEqual(content["header"]["title"]["content"], f"🔀 待你决定 · {self.ref}")
        text = content["body"]["elements"][0]["content"]
        self.assertIn("风险档 **L0** · Hermes 建议 **建议合并**", text)
        self.assertIn("点 **合并**", text)
        buttons = [col["elements"][0] for col in content["body"]["elements"][1]["columns"]]
        self.assertEqual([b["text"]["content"] for b in buttons], ["✅ 合并", "↩️ 退回"])
        self.assertEqual([b["behaviors"] for b in buttons],
                         [[{"type": "callback", "value": {"merge_officer": v, "ref": self.ref}}] for v in ("merge", "return")])
        self.assertEqual(card[card.index("--idempotency-key") + 1], f"merge-card-app-5-{self.head[:12]}")
        self.scan()
        self.assertEqual(len(self.calls("lark.jsonl")), 1)            # 同一个版本不重发
        self.assertIn(self.ref, self.cli(ACT, "cards").stdout)

    def test_l3_card_says_not_in_feishu(self):
        self.update_pr(files=[{"path": "ops/x.sh"}])
        self.scan()
        card = self.calls("lark.jsonl")[0]
        elements = json.loads(card[card.index("--content") + 1])["body"]["elements"]
        self.assertIn("飞书里不合并", elements[0]["content"])
        self.assertNotIn("点 **合并**", elements[0]["content"])
        self.assertEqual(len(elements), 1)                              # L3 不带按钮

    # ---------- 合并 ----------

    def test_merge_happy_path(self):
        self.scan()
        r = self.cli(ACT, "merge", self.ref)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(f"已合并 {self.ref}（PR 5）→ fffffff。CI 通过。", r.stdout)
        self.assertIn("主目录已拉齐到", r.stdout)
        merge = [c for c in self.calls() if c[:2] == ["pr", "merge"]]
        self.assertEqual(merge, [["pr", "merge", "5", "--repo", "o/app", "--squash", "--match-head-commit", self.head,
                                  "--subject", "PR 5 (#5)"]])                 # 标题用 PR 现在的标题（#537）
        self.assertEqual(self.ledger()[0]["owner"], "合并")
        self.assertEqual(len(sh(self.main, "worktree", "list").splitlines()), 1)   # 没为跑测试建 worktree
        self.assertFalse((self.tmp / "runs").exists())                    # 没在本机跑测试
        self.assertNotIn(self.ref, self.cli(ACT, "cards").stdout)

    def assert_four(self, text, step, why, state, todo, head="没合并"):
        """失败提示四段都在：卡在哪一步、为什么、现在的状态、怎么办。"""
        text = text.strip()
        self.assertTrue(text.startswith(f"{head}：在『{step}』这一步"), text)
        for part in (why, state, todo):
            self.assertIn(part, text)
        self.assertLess(text.index(why), text.index(state), text)
        self.assertLess(text.index(state), text.rindex(todo), text)
        self.assertTrue(text.endswith("。"), text)

    def assert_stopped(self, word, *, step="核对版本", todo="", before=None):
        self.scan()
        if before:
            before()
        r = self.cli(ACT, "merge", self.ref)
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assert_four(r.stdout, step, word, "PR 没有任何改动", todo)
        self.assertNotIn(["pr", "merge"], [c[:2] for c in self.calls()])
        self.assertEqual(self.ledger()[0]["owner"], "")
        return r

    def test_stop_when_head_moved(self):
        self.assert_stopped("又有提交", todo="等新卡片", before=lambda: self.update_pr(headRefOid="1" * 40))

    def test_stop_when_behind_or_conflict(self):
        self.assert_stopped("落后主分支", todo="并入主分支", before=lambda: self.update_pr(mergeStateStatus="BEHIND"))

    def test_stop_when_conflict(self):
        self.assert_stopped("有冲突", todo="并入主分支", before=lambda: self.update_pr(mergeable="CONFLICTING", mergeStateStatus="DIRTY"))

    def test_stop_when_not_clean(self):
        self.assert_stopped("BLOCKED", todo="隔几分钟再点一次合并", before=lambda: self.update_pr(mergeStateStatus="BLOCKED"))

    def test_stop_when_draft_or_closed(self):
        self.assert_stopped("草稿", before=lambda: self.update_pr(isDraft=True))

    def test_stop_when_l3(self):
        self.assert_stopped("L3", todo="在电脑上交给 Claude 会话处理", before=lambda: self.update_pr(files=[{"path": "ops/x.plist"}]))

    def test_stop_when_change_list_not_ok(self):
        """改动清单核对不放行（agent-kit#210）：常浩点了卡片也不合，原因照核对脚本的话说；交给它的是这次读到的 PR。"""
        self.guard(1, "改动清单的结论是「不能合并（1 项未审）」：要另一家模型审过。\n")
        self.assert_stopped("改动清单不满足合并条件：改动清单的结论是「不能合并（1 项未审）」", step="核对改动清单",
                            todo="交回开这个 PR 的会话照这句话补齐改动清单，补好后再点一次合并")
        (call,) = self.guarded()
        self.assertEqual(call["args"][1:], ["merge-check", "--dir", str(self.main)])
        self.assertTrue(call["args"][0].endswith("agent-kit/runtime/git-hooks/change-guard.mjs"), call["args"])
        got = call["input"]
        self.assertEqual((got["repo"], got["number"], got["headRefOid"], got["baseRefOid"], got["baseRefName"], got["files"],
                          got["changedFiles"]), ("o/app", 5, self.head, self.base, "main", ["docs/a.md"], 1))
        self.assertIn("body", got)

    def test_stop_when_change_list_check_cannot_run(self):
        """核对跑不成（脚本报错、node 找不到）也不合：不在核对缺席时放行。"""
        self.guard(2, "")
        self.assert_stopped("改动清单的核对没跑成（退出码 2", step="核对改动清单", todo="确认本机装好了 agent-kit")
        (self.fake / "node").unlink()
        self.assert_stopped("改动清单的核对没跑成", step="核对改动清单", todo="之后再点一次合并")

    def test_button_merge_checks_change_list(self):
        self.scan()
        self.guard(1, "PR 正文没有脚本生成的改动清单。\n")
        r = self.cli(ACT, "button", "merge", self.ref, "--chat", "oc_test0001")
        self.assertEqual(r.returncode, 1)
        self.assertIn("没有脚本生成的改动清单", self.texts()[-1])
        self.assertNotIn(["pr", "merge"], [c[:2] for c in self.calls()])

    def test_stop_when_local_main_unpushed(self):
        def local_commit():
            (self.main / "local.md").write_text("x")
            sh(self.main, "add", ".")
            sh(self.main, "commit", "-qm", "没推的")
        self.assert_stopped("没推的提交", todo="决定推不推", before=local_commit)

    # ---------- CI 关（#71） ----------

    def ci_mode(self, checks, state="CLEAN"):
        """PR 带这些检查。"""
        self.update_pr(statusCheckRollup=checks, mergeStateStatus=state)

    def test_ci_passed_merges_without_local_tests(self):
        self.ci_mode([{"__typename": "CheckRun", "name": "test", "status": "COMPLETED", "conclusion": "SUCCESS"},
                      {"__typename": "CheckRun", "name": "lint", "status": "COMPLETED", "conclusion": "SKIPPED"},
                      {"__typename": "StatusContext", "context": "deploy", "state": "SUCCESS"}])
        self.scan()
        r = self.cli(ACT, "merge", self.ref)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(f"已合并 {self.ref}（PR 5）→ fffffff。CI 通过。", r.stdout)
        self.assertFalse((self.tmp / "runs").exists())                    # 没在本机跑测试
        self.assertEqual(self.ledger()[0]["owner"], "合并")

    def test_ci_running_stops(self):
        self.assert_stopped("CI 还在跑：test", step="跑测试", todo="等 CI 跑完再点一次合并", before=lambda: self.ci_mode(
            [{"name": "test", "status": "IN_PROGRESS", "conclusion": ""},
             {"name": "lint", "status": "COMPLETED", "conclusion": "SUCCESS"}], state="UNSTABLE"))

    def test_ci_failed_stops(self):
        r = self.assert_stopped("CI 没过：test（FAILURE）", step="跑测试", todo="交回开这个 PR 的会话修", before=lambda: self.ci_mode(
            [{"name": "test", "status": "COMPLETED", "conclusion": "FAILURE"},
             {"name": "build", "status": "QUEUED", "conclusion": ""}], state="UNSTABLE"))
        self.assertNotIn("还在跑", r.stdout)                              # 有没过的，先说没过

    def test_ci_no_checks_stops(self):
        self.assert_stopped("没有任何 CI 检查结果", step="跑测试", before=lambda: self.ci_mode([]))
        self.assertFalse((self.tmp / "runs").exists())

    def test_no_ci_never_runs_pr_code_on_host(self):
        """#190 不变量 2：覆盖范围按名册定（#489），没 CI 的仓库照样在覆盖里；它的 PR 没有检查结果就停下，主账号不跑 PR 里的代码。"""
        marker = self.tmp / "ran"
        self.head = self.pr_commit(5, {"docs/a.md": "hi\n", "evil.py": f"open({str(marker)!r}, 'w').write('x')\n"})
        self.update_pr(headRefOid=self.head)
        self.assert_stopped("没有任何 CI 检查结果", step="跑测试", before=lambda: self.ci_mode([]))
        self.assertFalse(marker.exists())
        self.assertFalse((self.tmp / "runs").exists())
        self.assertEqual(len(sh(self.main, "worktree", "list").splitlines()), 1)

    def test_stop_when_merge_rejected_by_server(self):
        self.scan()
        (self.fake / "merge_fail").write_text("1")
        r = self.cli(ACT, "merge", self.ref)
        self.assertEqual(r.returncode, 1)
        self.assert_four(r.stdout, "执行合并", "被 GitHub 拒绝：PR 版本变了（Head branch was modified",
                         "回读确认 PR 还是 OPEN，PR 没有任何改动", "等新卡片再决定")
        self.assertEqual(self.ledger()[0]["owner"], "")

    def test_only_cards_that_were_sent(self):
        self.scan()
        for ref, word in ((f"app#5@{'1' * 7}", "没发过"), ("app#6@" + self.head[:7], "没发过"), ("随便", "看不懂")):
            r = self.cli(ACT, "merge", ref)
            self.assertEqual(r.returncode, 1)
            self.assertIn(word, r.stdout)

    def test_repo_not_enabled(self):
        self.scan()
        rules = json.loads(self.rules.read_text())
        rules["act"]["exclude"]["app"] = "测试：排除"
        self.rules.write_text(json.dumps(rules))
        self.assertIn("不在合并执行器覆盖范围里：测试：排除", self.cli(ACT, "merge", self.ref).stdout)

    def test_dirty_main_dir_not_pulled(self):
        self.scan()
        (self.main / "README.md").write_text("改了没提交\n")
        r = self.cli(ACT, "merge", self.ref)
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("主目录没拉齐：有未提交的改动", r.stdout)
        self.assertEqual((self.main / "README.md").read_text(), "改了没提交\n")

    # ---------- 网络瞬断 ----------

    EOF = 'Post "https://api.github.com/graphql": EOF'

    def gh_fails(self, **plan):      # 不叫 fail：那会盖住 unittest 自己的 fail，断言失败会变成 TypeError
        (self.fake / "fail.json").write_text(json.dumps({k: {"n": n, "msg": m} for k, (n, m) in plan.items()}))

    def kinds(self):
        return [c[:2] for c in self.calls() if c[:2] != ["pr", "list"]]

    def test_read_retries_through_network_blip(self):
        self.scan()
        self.gh_fails(view=(2, self.EOF))
        r = self.cli(ACT, "merge", self.ref)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(f"已合并 {self.ref}", r.stdout)
        self.assertEqual(self.kinds().count(["pr", "merge"]), 1)
        self.assertEqual(self.kinds()[:3], [["pr", "view"]] * 3)          # 失败两次，第三次取到

    def test_other_transient_errors_also_retried(self):
        self.scan()
        for msg in ("curl: (35) LibreSSL SSL_connect: SSL_ERROR_SYSCALL in connection to api.github.com:443",
                    'Post "https://api.github.com/graphql": net/http: TLS handshake timeout',
                    "read tcp 127.0.0.1:50000->127.0.0.1:8086: read: connection reset by peer",
                    'Post "https://api.github.com/graphql": dial tcp: lookup api.github.com: no such host'):
            with self.subTest(msg=msg):
                self.gh_fails(view=(1, msg))
                r = self.cli(ACT, "return", self.ref, "试")                 # 退回不改 PR 状态，可以连试几种
                self.assertEqual(r.returncode, 0, r.stdout)

    def test_network_down_said_in_four_parts(self):
        self.scan()
        self.gh_fails(view=(3, self.EOF))                                     # 一次加两次重试都断
        r = self.cli(ACT, "button", "merge", self.ref, "--chat", "oc_test0001")
        self.assertEqual(r.returncode, 1)
        self.assertEqual(self.texts()[-1], "没合并：在『取 PR 状态』这一步连不上 GitHub（网络中途断开：Post "
                         '"https://api.github.com/graphql": EOF）。PR 没有任何改动。已自动重试 2 次仍失败，隔一分钟再点一次合并。')
        self.assertNotIn("GhError", self.texts()[-1])
        self.assertEqual(self.kinds(), [["pr", "view"]] * 3)
        self.assertEqual(self.ledger()[0]["owner"], "")

    def test_github_refusals_not_retried(self):
        self.scan()
        for msg, why, todo, reads in (                                    # 401 会偶发（2027-01-01 巡视连着 8 轮），只读的多读两次（#537）
                ("HTTP 401: Bad credentials (https://api.github.com/graphql)", "被 GitHub 拒绝：gh 登录失效", "重新登录 gh", 3),
                ("HTTP 403: Resource not accessible by integration", "被 GitHub 拒绝：权限不足", "查 gh 的权限", 1),
                ("HTTP 403: API rate limit exceeded for user ID 1", "被 GitHub 拒绝：超出频率限制", "过一小时再点一次合并", 1)):
            with self.subTest(msg=msg):
                before = len(self.kinds())
                self.gh_fails(view=(reads, msg))
                r = self.cli(ACT, "merge", self.ref)
                self.assertEqual(r.returncode, 1)
                self.assert_four(r.stdout, "取 PR 状态", why, "PR 没有任何改动", todo)
                self.assertIn(msg[:20], r.stdout)                         # 括号里附原文
                self.assertEqual(len(self.kinds()) - before, reads)       # 权限、限流不是等几秒能好的，不重试

    def test_long_raw_error_clipped_to_80(self):
        self.scan()
        self.gh_fails(view=(3, "HTTP 401: " + "x" * 200))
        r = self.cli(ACT, "merge", self.ref)
        raw = r.stdout.split("gh 登录失效（", 1)[1].split("）。", 1)[0]
        self.assertEqual(len(raw), 80)
        self.assertTrue(raw.startswith("…"))

    def test_pr_gone_or_closed(self):
        self.scan()
        self.set_prs({"o/app": {}})
        self.assert_four(self.cli(ACT, "merge", self.ref).stdout, "取 PR 状态", "找不到这个 PR（no pull requests found）",
                         "PR 没有任何改动", "在电脑上看一下这个 PR 还在不在")
        self.set_prs({"o/app": {"5": self.pr(5, self.head, ["docs/a.md"], state="CLOSED")}})
        self.assert_four(self.cli(ACT, "merge", self.ref).stdout, "核对版本", "PR 已经是 CLOSED", "PR 没有任何改动", "不用再合")

    def test_merge_request_lost_is_not_retried(self):
        self.scan()
        self.gh_fails(merge=(1, self.EOF))
        r = self.cli(ACT, "merge", self.ref)
        self.assertEqual(r.returncode, 1)
        self.assert_four(r.stdout, "执行合并", "连不上 GitHub（网络中途断开：", "回读确认 PR 还是 OPEN，PR 没有任何改动",
                         "隔一分钟再点一次合并")
        self.assertNotIn("重试", r.stdout)                                # 合并命令本身不重试
        self.assertEqual(self.kinds().count(["pr", "merge"]), 1)
        self.assertEqual(self.kinds()[-1], ["pr", "view"])                # 先回读，确认还开着才说没改
        self.assertEqual(self.ledger()[0]["owner"], "")

    def test_merged_but_reply_lost_counts_as_merged(self):
        self.scan()
        self.gh_fails(merge_lost=(1, self.EOF))
        r = self.cli(ACT, "merge", self.ref)
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn(f"已合并 {self.ref}（PR 5）→ fffffff", r.stdout)
        self.assertEqual(self.kinds().count(["pr", "merge"]), 1)
        self.assertEqual(self.ledger()[0]["owner"], "合并")

    def test_readback_down_after_merge_says_unsure(self):
        self.scan()
        self.gh_fails(view_merged=(3, self.EOF))
        r = self.cli(ACT, "merge", self.ref)
        self.assertEqual(r.returncode, 1)
        self.assert_four(r.stdout, "合并后回读", "连不上 GitHub", "合并命令已经发出，但回读没成功，不知道合上没有",
                         "不会重复合并", head="不确定合上没有")
        self.assertNotIn("没有任何改动", r.stdout)
        self.assertEqual(self.kinds().count(["pr", "merge"]), 1)
        r = self.cli(ACT, "merge", self.ref)                              # 再点一次：查到已合并，不重复合并
        self.assert_four(r.stdout, "核对版本", "PR 已经是 MERGED", "PR 没有任何改动", "不用再合")
        self.assertEqual(self.kinds().count(["pr", "merge"]), 1)

    def test_return_network_down_said_in_four_parts(self):
        self.scan()
        self.gh_fails(view=(3, self.EOF))
        r = self.cli(ACT, "return", self.ref, "标题不清楚")
        self.assertEqual(r.returncode, 1)
        self.assert_four(r.stdout, "取 PR 状态", "连不上 GitHub", "PR 没有任何改动",
                         "已自动重试 2 次仍失败，隔一分钟再说一次「退回 原因」", head="没退回")
        self.assertNotIn(["pr", "comment"], self.kinds())

    def test_return_comment_lost_says_unsure(self):
        self.scan()
        self.gh_fails(comment=(1, self.EOF))
        r = self.cli(ACT, "return", self.ref, "标题不清楚")
        self.assertEqual(r.returncode, 1)
        self.assert_four(r.stdout, "留言退回", "连不上 GitHub", "不确定留言发出去没有", "看一眼这条留言在不在", head="没退回")
        self.assertEqual(self.kinds().count(["pr", "comment"]), 1)        # 留言不重试，免得发两条
        self.assertEqual(self.ledger()[0]["owner"], "")

    # ---------- 退回 ----------

    def test_return_posts_comment(self):
        self.scan()
        r = self.cli(ACT, "return", self.ref, "标题", "写得不清楚")
        self.assertEqual(r.returncode, 0, r.stdout)
        (c,) = [c for c in self.calls() if c[:2] == ["pr", "comment"]]
        body = c[c.index("--body") + 1]
        self.assertIn("常浩在飞书退回（Hermes 代发）：标题 写得不清楚", body)
        self.assertIn(self.head, body)
        self.assertEqual(self.ledger()[0]["owner"], "退回")
        self.assertIn("没有等你决定", self.cli(ACT, "cards").stdout)

    # ---------- 卡片按钮（#78） ----------

    def texts(self):
        """卡片之后发到私聊的文字消息。"""
        return [json.loads(c[c.index("--content") + 1])["text"] for c in self.calls("lark.jsonl")
                if c[c.index("--msg-type") + 1] == "text"]

    def test_button_merge_says_checking_then_result(self):
        self.scan()
        r = self.cli(ACT, "button", "merge", self.ref, "--chat", "oc_test0001")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        checking, result = self.texts()
        self.assertEqual(checking, f"⏳ 在核对 {self.ref}，稍后告诉你结果。")
        self.assertIn(f"已合并 {self.ref}（PR 5）→ fffffff", result)
        self.assertEqual(self.ledger()[0]["owner"], "合并")
        keys = [c[c.index("--idempotency-key") + 1] for c in self.calls("lark.jsonl")[1:]]
        self.assertEqual(len(set(keys)), 2)                                  # 两条消息各用各的幂等键

    def test_button_merge_stop_is_reported(self):
        self.scan()
        self.update_pr(headRefOid="b" * 40)
        r = self.cli(ACT, "button", "merge", self.ref, "--chat", "oc_test0001")
        self.assertEqual(r.returncode, 1)
        self.assertTrue(self.texts()[-1].startswith("没合并："), self.texts())
        self.assertNotIn(["pr", "merge"], [c[:2] for c in self.calls()])

    def test_button_from_other_chat_does_nothing(self):
        self.scan()
        r = self.cli(ACT, "button", "merge", self.ref, "--chat", "oc_someone_else")
        self.assertEqual(r.returncode, 1)
        self.assertIn("不是来自常浩私聊", r.stdout)
        self.assertEqual(self.texts(), [])
        self.assertNotIn(["pr", "merge"], [c[:2] for c in self.calls()])

    def test_button_unknown_card_is_refused(self):
        self.scan()
        r = self.cli(ACT, "button", "merge", "app#0@0000000", "--chat", "oc_test0001")
        self.assertEqual(r.returncode, 1)
        self.assertIn("没发过", self.texts()[-1])

    def test_button_busy_while_same_card_running(self):
        import fcntl
        self.scan()
        self.shadow.mkdir(parents=True, exist_ok=True)
        with open(self.shadow / f"button-app_5_{self.head[:7]}.lock", "w") as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            r = self.cli(ACT, "button", "merge", self.ref, "--chat", "oc_test0001")
        self.assertEqual(r.returncode, 1)
        self.assertEqual(self.texts(), [f"{self.ref} 已经在处理了，等上一次的结果就好。"])

    def test_button_lock_is_per_card_not_per_spelling(self):
        """#260-P2-18：app#05@… 和 app#5@… 是同一张卡片，要落到同一把锁上：一个在处理时，另一种写法的
        退回、合并按钮都只说「已经在处理了」，不发退回提示、不合并。"""
        import fcntl
        self.scan()
        self.shadow.mkdir(parents=True, exist_ok=True)
        alias = f"app#05@{self.head[:7]}"
        with open(self.shadow / f"button-app_5_{self.head[:7]}.lock", "w") as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            for verb in ("return", "merge"):
                r = self.cli(ACT, "button", verb, alias, "--chat", "oc_test0001")
                self.assertEqual(r.returncode, 1, verb + r.stdout + r.stderr)
        self.assertEqual(self.texts(), [f"{self.ref} 已经在处理了，等上一次的结果就好。"] * 2)
        state = json.loads((self.fake / "prs.json").read_text())["o/app"]["5"]["state"]
        self.assertEqual((state, [c for c in self.calls() if c[:2] == ["pr", "merge"]]), ("OPEN", []))

    def test_button_return_asks_reason_and_marks_card(self):
        self.scan()
        r = self.cli(ACT, "button", "return", self.ref, "--chat", "oc_test0001")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.texts(), [f"↩️ 退回 {self.ref} 的原因是？直接回「退回 原因」就行，不用引用卡片。"])
        self.assertIn("【等你说退回原因】", self.cli(ACT, "cards").stdout)
        self.assertNotIn(["pr", "comment"], [c[:2] for c in self.calls()])    # 没原因不留言
        self.assertEqual(self.ledger()[0]["owner"], "")


class CustodyCredential(unittest.TestCase):
    """托管合并入口（#132、PR #146 审查返修）：凭据在函数里强制取、取不到不发写命令、最小环境不继承宿主凭据、
    结果分 merged / failed / unsure、输出里的令牌打码。用假的 subprocess.run，不碰钥匙串和 GitHub。"""
    REPO = "Natsukashii1997/dt-sandbox"
    TOKEN = "github_pat_TESTSECRET"

    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(HERE.parent))
        import merge_act
        cls.ma = merge_act

    def card(self, repo=None):
        return {"pr": 5, "repo": repo or self.REPO, "head": "a" * 40}

    MERGED_REPLY = {"sha": "m" * 40, "merged": True, "message": "Pull Request successfully merged"}

    def fake(self, sec_code=0, sec_out=None, sec_exc=None, merge_code=0, merge_err="", merge_timeout=False,
             view=None, view_code=0, gh_exc=None, reply=None, view_raw=None):
        """按命令分派：security 读钥匙串、gh pr merge、gh pr view。记下每次调用的命令和 env。"""
        calls = []
        view = {"state": "MERGED", "headRefOid": "a" * 40, "mergeCommit": {"oid": "m" * 40}} if view is None else view

        def run(cmd, **kw):
            calls.append((cmd, kw.get("env")))
            if cmd[0] == self.ma.SECURITY:
                if sec_exc:
                    raise sec_exc
                return subprocess.CompletedProcess(cmd, sec_code, stdout=self.TOKEN + "\n" if sec_out is None else sec_out, stderr="")
            if gh_exc:
                raise gh_exc
            if cmd[1:3] in (["pr", "merge"], ["api", "-X"]):
                if merge_timeout:
                    raise subprocess.TimeoutExpired(cmd, 1)
                body = reply if reply is not None else (self.MERGED_REPLY if merge_code == 0 else None)
                return subprocess.CompletedProcess(cmd, merge_code, stdout=json.dumps(body) if body else "", stderr=merge_err)
            if cmd[1:3] == ["pr", "view"]:
                raw = view_raw if view_raw is not None else json.dumps(view)
                return subprocess.CompletedProcess(cmd, view_code, stdout=raw, stderr="")
            raise AssertionError(cmd)
        return run, calls

    def go(self, run, card=None, env=None):
        with unittest.mock.patch.dict(os.environ, env or {"PATH": "/usr/bin"}, clear=True), \
                unittest.mock.patch.object(self.ma.subprocess, "run", run):
            return self.ma.run_custody_merge(card or self.card())

    def gh_calls(self, calls):
        return [c for c in calls if c[0][0] != self.ma.SECURITY]

    def test_reads_keychain_by_full_repo_and_merges(self):
        run, calls = self.fake()
        out = self.go(run)
        self.assertEqual(calls[0][0], [self.ma.SECURITY, "find-generic-password", "-s", "dt-merge-executor",
                                       "-a", "dt-sandbox", "-w"])
        self.assertEqual(out["status"], "merged")
        self.assertEqual(out["identity"], "custody")
        self.assertEqual([c[0][1:5] for c in self.gh_calls(calls)],
                         [["api", "-X", "PUT", f"repos/{self.REPO}/pulls/5/merge"], ["pr", "view", "5", "--repo"]])
        self.assertIn(f"sha={'a' * 40}", calls[1][0])          # 合并请求绑定卡片上的 HEAD
        self.assertEqual(out["merge_commit"], "m" * 40)

    def test_unregistered_or_other_owner_repo_stops_before_keychain(self):
        for repo in ("Natsukashii1997/digital-twin", "someone-else/dt-sandbox"):
            run, calls = self.fake()
            with self.assertRaises(self.ma.Stop) as c:
                self.go(run, self.card(repo))
            self.assertEqual(calls, [])
            self.assertIn("没有托管合并凭据", c.exception.why)

    def test_keychain_failures_stop_without_any_gh_call(self):
        cases = [dict(sec_code=44, sec_out=""), dict(sec_out="   \n"),
                 dict(sec_exc=FileNotFoundError()), dict(sec_exc=subprocess.TimeoutExpired("security", 30))]
        for kw in cases:
            run, calls = self.fake(**kw)
            with self.assertRaises(self.ma.Stop):
                self.go(run)
            self.assertEqual(self.gh_calls(calls), [], kw)

    def test_minimal_env_ignores_host_credentials_and_hosts(self):
        host = {"PATH": "/evil/bin:/usr/bin", "GH_HOST": "evil.example.com", "GH_ENTERPRISE_TOKEN": "e1",
                "GITHUB_ENTERPRISE_TOKEN": "e2", "GITHUB_TOKEN": "host", "GH_TOKEN": "host2", "GH_CONFIG_DIR": "/host/gh",
                "GH_DEBUG": "api", "HERMES_HOME": "/h", "HTTPS_PROXY": "http://127.0.0.1:8086", "HOME": "/Users/x"}
        run, calls = self.fake()
        self.go(run, env=host)
        envs = [e for _, e in self.gh_calls(calls)]
        self.assertEqual(len(envs), 2)
        self.assertIs(envs[0], envs[1])                       # 写和回读用同一个受控环境
        e = envs[0]
        self.assertEqual(e["GH_TOKEN"], self.TOKEN)
        self.assertEqual(e["GH_HOST"], "github.com")
        self.assertEqual(e["PATH"], self.ma.CUSTODY_PATH)
        self.assertNotEqual(e["GH_CONFIG_DIR"], "/host/gh")
        self.assertFalse(Path(e["GH_CONFIG_DIR"]).exists())    # 临时空配置目录用完即删
        for k in ("GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN", "GITHUB_TOKEN", "GH_DEBUG", "HERMES_HOME"):
            self.assertNotIn(k, e)
        self.assertEqual(e["HTTPS_PROXY"], "http://127.0.0.1:8086")
        self.assertEqual(e["HOME"], "/Users/x")

    def test_status_matrix(self):
        merged = {"state": "MERGED", "headRefOid": "a" * 40, "mergeCommit": {"oid": "m" * 40}}
        open_ = {"state": "OPEN", "headRefOid": "a" * 40, "mergeCommit": None}
        cases = [
            (dict(merge_code=0, view=merged), "merged"),
            (dict(merge_code=1, merge_err="Cannot update this protected ref", view=open_), "failed"),
            (dict(merge_code=1, view=merged), "unsure"),                     # 命令失败却已合并：可能是别人合的
            (dict(merge_code=0, view=open_), "unsure"),
            (dict(merge_timeout=True, view=merged), "unsure"),
            (dict(merge_timeout=True, view=open_), "unsure"),
            (dict(merge_code=0, view_code=1), "unsure"),                     # 回读失败
            (dict(merge_code=0, view={**merged, "headRefOid": "b" * 40}), "unsure"),
            (dict(merge_code=1, merge_err='Post "https://api.github.com/graphql": EOF', view=open_), "unsure"),
            (dict(merge_code=1, merge_err="read: connection reset by peer", view=open_), "unsure"),
            (dict(merge_code=1, merge_err="something unclassified", view=open_), "unsure"),
            (dict(merge_code=1, merge_err="X Pull request #5 is not mergeable: the base branch policy prohibits the merge.",
                  view=open_), "failed"),
            (dict(merge_code=1, merge_err="Head branch was modified. Review and try the merge again.", view=open_), "failed"),
            # PR 已被别人合上：接口拒绝、回读 MERGED 且 HEAD 对得上，不能记成本次合并
            (dict(merge_code=1, merge_err="gh: Pull Request is not mergeable (HTTP 405)", view=merged), "unsure"),
            (dict(merge_code=0, reply={"merged": False, "message": "x"}, view=merged), "unsure"),
            (dict(merge_code=0, reply={"merged": True}, view=merged), "unsure"),                    # 没有合并提交号
            (dict(merge_code=0, reply={**self.MERGED_REPLY, "sha": "z" * 40}, view=merged), "unsure"),  # 提交号对不上
            # 多行报错：最后一行像拒绝，前面有网络中断 → 网络优先，判 unsure
            (dict(merge_code=1, merge_err='Post "https://api.github.com/...": EOF\ngh: Pull Request is not mergeable (HTTP 405)',
                  view=open_), "unsure"),
            (dict(merge_code=0, view_raw="null"), "unsure"),                                        # 回读不是对象
            (dict(merge_code=0, view_raw="[]"), "unsure"),
            (dict(merge_code=0, view_raw="not json"), "unsure"),
            # #260-P2-16：合并请求自己收到 (HTTP 4xx)，回读失败或不是对象 → failed（服务端已答复不处理）；没有状态码的照旧 unsure
            (dict(merge_code=1, merge_err="gh: Validation Failed (HTTP 422)", view_code=1), "failed"),
            (dict(merge_code=1, merge_err="gh: API rate limit exceeded (HTTP 429)", view_raw="null"), "failed"),
            (dict(merge_code=1, merge_err="Cannot update this protected ref", view_code=1), "unsure"),
            (dict(merge_code=1, merge_err='Put "https://api.github.com/repos/o/r/pulls/422/merge": EOF', view_code=1), "unsure"),
        ]
        for kw, want in cases:
            run, calls = self.fake(**kw)
            out = self.go(run)
            self.assertEqual(out["status"], want, kw)
            self.assertEqual([c[0][1:3] for c in self.gh_calls(calls)].count(["api", "-X"]), 1, kw)  # 不重发

    def test_gh_launch_failure_returns_failed_not_exception(self):
        for exc in (FileNotFoundError(), PermissionError()):
            run, calls = self.fake(gh_exc=exc)
            out = self.go(run)
            self.assertEqual(out["status"], "failed", exc)
            self.assertFalse(out["launched"])
            self.assertIn(type(exc).__name__, out["why"])

    def test_token_in_gh_output_is_redacted(self):
        run, _ = self.fake(merge_code=1, merge_err=f"bad credentials for {self.TOKEN}",
                           view={"state": "OPEN", "headRefOid": "a" * 40})
        out = self.go(run)
        self.assertNotIn(self.TOKEN, json.dumps(out))
        self.assertIn("***", out["why"])

    def test_owner_merge_uses_local_login(self):
        """卡片合并用本机 gh 登录（不另给环境变量），经看门进程发一次（#284）。"""
        calls = []

        class Done:
            pid, returncode = 1, 0

            def communicate(self, timeout=None):
                return "", ""

        def start(cmd, env=None):
            calls.append((cmd, env))
            return Done()
        with unittest.mock.patch.object(self.ma, "_gh_start", start):
            out = self.ma.run_owner_merge(self.card())
        self.assertEqual(out["identity"], "owner")
        self.assertEqual([(c[0][1:3], c[1]) for c in calls], [(["pr", "merge"], None)])
        self.assertEqual((out["returncode"], sorted(out)), (0, ["identity", "launched", "returncode", "timed_out", "why"]))


if __name__ == "__main__":
    unittest.main()
