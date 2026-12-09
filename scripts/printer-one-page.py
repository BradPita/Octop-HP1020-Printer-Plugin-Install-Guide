#!/usr/bin/env python3
"""真打印一页，走插件 v1.3 的完整链路（清死任务 → SOP → 提交 → 如实报结局）。
不经过 Octop 服务进程（直接 import 插件），所以插件还没重启也能验证新逻辑。
用法：python3 generated/printer-one-page.py [pdf]
"""
import asyncio
import importlib.util
import os
import subprocess
import sys
import types

PLUGIN = os.path.expanduser("~/.octop/plugins/printer-cups/main.py")
NAME = os.environ.get("OCTOP_PRINTER_NAME", "hp1020")
PDF = sys.argv[1] if len(sys.argv) > 1 else "/tmp/octop-print/pc-sop-test.pdf"


def load_plugin():
    pkg = types.ModuleType("octop_harness")
    sub = types.ModuleType("octop_harness.plugins")

    class PluginContext:
        def tool(self, *a, **k):
            pass

    sub.PluginContext = PluginContext
    sub.get_tool_config = lambda name: {}
    pkg.plugins = sub
    sys.modules["octop_harness"] = pkg
    sys.modules["octop_harness.plugins"] = sub
    spec = importlib.util.spec_from_file_location("pc_main", PLUGIN)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


async def main():
    m = load_plugin()
    if os.environ.get("PC_CYCLE"):
        print("=== 先做一次断电重连 + 重灌固件（走插件自己的 _plug_power_cycle）===")
        ok, notes = await m._plug_power_cycle("验证：把停止接收数据的设备复位")
        for x in notes:
            print("  " + x)
        fw, n = await m._step_firmware(NAME, force=True)
        print("  固件：%s / %s" % (fw, n))
    print("=== 先清掉已经出错还卡在队列里的死任务（v1.3 新增的那一步）===")
    rows = await m._queued_jobs(NAME)
    for job_id, _ in rows:
        state, _s, reasons = await m._job_state(NAME, job_id)
        print("  %s job-state=%s %s" % (job_id, state, reasons))
        if state in ("stopped", "aborted") and not os.environ.get("PC_KEEP"):
            rc, out = await m._run(["cancel", job_id])
            print("  → 取消死任务 %s（rc=%s）" % (job_id, rc))
        elif state in ("stopped", "aborted"):
            print("  （PC_KEEP：留着不取消，正好看 ② 会不会拦住新提交）")
    resume = m._find_bin(["cupsresume", "/usr/sbin/cupsresume", "/usr/bin/cupsresume"])
    if resume:
        await m._run([resume, NAME])

    print("\n=== print_file（v1.3：watch=report，不取消不重投）===")
    print(await m.print_file(PDF, printer=NAME, copies=1, page_range="1"))

    print("\n=== 收尾：队列与任务结局 ===")
    print(subprocess.run(["lpstat", "-o", NAME], capture_output=True, text=True,
                         env={**os.environ, "LC_ALL": "C"}).stdout.strip() or "(队列空)")
    rows = await m._queued_jobs(NAME)
    for job_id, _ in rows:
        state, sheets, reasons = await m._job_state(NAME, job_id)
        print("  %s → %s %s" % (job_id, state, reasons))
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
