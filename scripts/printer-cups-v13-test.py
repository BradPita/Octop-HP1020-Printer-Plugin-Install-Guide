#!/usr/bin/env python3
"""printer-cups v1.3 行为回归（不出纸、不动电、不改配置）

守的三条约定：
  T1 队列里有任务时，① 不去抢设备、不调固件脚本（不打断正在印的）
  T2 脚本说「看不到设备」但 lsusb 说在 → 判 busy，绝不触发断电（这就是 12-09 废掉那条
     11 页×2 份任务的路径）
  T3 watch_job 用 job-state 判结局：已完成的任务立刻判 done（旧的 lpstat 在场判定会判错）
  T4 设备指纹没变 → ① 不重复探测（不每次从头检查）
  T5 printer_power 默认不在有任务时断电
  T6 watch_job 对已被取消/中止的任务如实报告（不谎报成功）
用法：python3 generated/printer-cups-v13-test.py
"""
import asyncio
import importlib.util
import os
import sys
import time
import types

PLUGIN = os.path.expanduser("~/.octop/plugins/printer-cups/main.py")
PRINTER = os.environ.get("OCTOP_PRINTER_NAME", "hp1020")
ok_cnt = [0]
fail = []


def rec(name, ok, detail=""):
    print(("  ✅ " if ok else "  ❌ ") + name + ("  " + detail.replace("\n", " | ")[:300] if detail else ""))
    if ok:
        ok_cnt[0] += 1
    else:
        fail.append(name)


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


def last_jobs(mod, n=40):
    import subprocess
    out = subprocess.run(["lpstat", "-W", "completed", "-o", PRINTER],
                        capture_output=True, text=True, env={**os.environ, "LC_ALL": "C"}).stdout
    ids = [l.split()[0] for l in out.splitlines() if l.strip()]
    return ids[:n]        # lpstat -W completed 是新的在前


async def main():
    m = load_plugin()
    rec("T0 插件可导入（语法 OK）", True, PLUGIN)

    # ── T1 队列忙时不碰固件 ──
    called = {"n": 0}
    real_run = m._run

    async def fake_run(cmd, *a, **k):
        if isinstance(cmd, list) and len(cmd) >= 2 and str(cmd[1]).endswith("hplj1020-firmware"):
            called["n"] += 1
        return await real_run(cmd, *a, **k)

    # 造一个「队列里有任务」的假 lpstat -o
    async def fake_lpstat_busy(cmd, *a, **k):
        if cmd[:2] == ["lpstat", "-o"]:
            return 0, "hp1020-999              someuser          272384   Wed Dec  9 16:00:00 2026"
        return await real_run(cmd, *a, **k)

    m._run = fake_lpstat_busy
    st, note = await m._step_firmware(PRINTER)
    m._run = real_run
    rec("T1 队列有任务 → ① 跳过且不执行固件脚本", st == "skipped" and called["n"] == 0, st + " / " + note)

    # ── T2 busy 分类 + 绝不因此断电 ──
    cycles = {"n": 0}
    real_cycle = m._plug_power_cycle

    async def fake_cycle(why=""):
        cycles["n"] += 1
        return True, ["（假）已断电重连"]

    async def fake_fw_script(cmd, *a, **k):
        if isinstance(cmd, list) and len(cmd) >= 2 and str(cmd[-1]).endswith("hplj1020-firmware"):
            return 1, "printer not found on USB"
        return await real_run(cmd, *a, **k)

    m._plug_power_cycle = fake_cycle
    m._run = fake_fw_script
    m._state_write({"fw_ok_at": 0})          # 不让状态记忆抢答，这次真的要跑脚本
    ok_pf, notes, flags = await m._preflight(PRINTER, force_fw=True)
    m._run = real_run
    m._plug_power_cycle = real_cycle
    rec("T2 脚本看不到设备但 lsusb 看到 → busy，不拦打印",
        flags.get("firmware") == "busy" and ok_pf is True,
        "firmware=" + str(flags.get("firmware")) + " ok=" + str(ok_pf))
    rec("T2b 这条路径不触发断电重连", cycles["n"] == 0, "断电次数=" + str(cycles["n"]))

    # ── T3/T6 watch_job 用 job-state 判结局（用今天的真实任务） ──
    ids = last_jobs(m)
    done_id = None
    cancel_id = None
    for j in ids:
        num = int(j.rsplit("-", 1)[1])
        state, sheets, err = await m._job_state(PRINTER, j)
        if state == "completed":
            done_id = done_id or j
        if state == "canceled":
            cancel_id = cancel_id or j
    if done_id:
        outcome, used, notes = await m.watch_job(PRINTER, done_id, total=120)
        rec("T3 已完成的任务 → watch_job 立刻判 done", outcome == "done",
            done_id + " → " + str(outcome) + " " + str(notes)[:200])
    else:
        rec("T3 已完成的任务 → watch_job 立刻判 done", False, "找不到已完成的任务样本")
    if cancel_id:
        outcome, used, notes = await m.watch_job(PRINTER, cancel_id, total=120)
        rec("T6 被取消的任务 → 如实报 canceled（不谎报成功）", outcome == "canceled",
            cancel_id + " → " + str(outcome))
    else:
        rec("T6 被取消的任务 → 如实报 canceled", False, "找不到样本")

    # ── T4 状态记忆：同一指纹不重复探测 ──
    stamp, line = await m._device_stamp()
    rec("T4a 能取到设备指纹（不碰设备）", bool(stamp), stamp + " " + line[:80])
    if stamp:
        m._state_write({"stamp": stamp, "fw_ok_at": time.time(),
                        "fw_script": m._firmware_script()})

        probe = {"n": 0}

        async def counting_run(cmd, *a, **k):
            if isinstance(cmd, list) and len(cmd) >= 2 and str(cmd[-1]).endswith("hplj1020-firmware"):
                probe["n"] += 1
                return 0, "firmware already loaded"
            return await real_run(cmd, *a, **k)

        m._run = counting_run
        st2, note2 = await m._step_firmware(PRINTER)
        m._run = real_run
        rec("T4b 指纹未变 → ① 不再执行脚本（不每次从头检查）",
            st2 == "ok" and probe["n"] == 0, st2 + " / " + note2[:160])

    # ── T5 printer_power 默认不在有任务时断电 ──
    async def busy_again(cmd, *a, **k):
        if cmd[:2] == ["lpstat", "-o"]:
            return 0, "hp1020-999  someuser  272384  x"
        return await real_run(cmd, *a, **k)

    m._run = busy_again
    txt = await m.printer_power("cycle", PRINTER)
    m._run = real_run
    rec("T5 有任务在送纸时 printer_power cycle 默认拒绝", txt.startswith("⚠️"), txt.splitlines()[0])

    print()
    print("通过 %d 项" % ok_cnt[0] + ("；失败：" + "、".join(fail) if fail else "，全部通过"))
    return 1 if fail else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
