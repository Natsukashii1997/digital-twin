"""Hermes 无模型定时任务的入口（#92）：定时任务的 --script 不能带参数，这里固定调 multica_night.py tick。
之后再做一次托管收尾（#134，custody_finish：排空中就证明排空完成，收尾后发汇报卡）；有没有夜跑都做，出错不影响夜跑 tick。
没有当前夜跑、没事发生时什么都不打印（定时任务就不发消息）。"""
import sys

from multica_night import main

code = main(["tick"])
try:
    import custody_finish
    code = max(code, custody_finish.main())
except Exception as e:      # noqa: BLE001 —— 收尾出错只报告，不挡夜跑主控
    print(f"⚠️ 托管收尾出错：{type(e).__name__}: {e}")
    code = max(code, 1)
sys.exit(code)
