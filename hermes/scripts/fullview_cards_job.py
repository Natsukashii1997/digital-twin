"""定时任务入口（亚古兽 profile，无模型定时任务每周三 18:30）：从功能清单多维表生成并私发销售、班主任两张功能全景卡。

成功不输出（两张卡片由脚本直接私发常浩并读回核对）；失败输出一句原因，由 Hermes 发到常浩和亚古兽的私聊。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import fullview_cards as fc  # noqa: E402
import memdaily_data as md  # noqa: E402
import netwait  # noqa: E402

if __name__ == "__main__":
    netwait.guard("fullview_cards", ("feishu",), "侧边栏双端功能全景卡 ")
    try:
        fc.send_cards()
    except (md.Fail, KeyError, OSError, ValueError) as e:
        print(f"⚠️ 侧边栏双端功能全景卡没发出：{e}")
        sys.exit(1)
