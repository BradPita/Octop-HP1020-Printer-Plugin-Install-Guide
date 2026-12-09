#!/usr/bin/env python3
# printer-cups 打印插件 · 打印前 SOP 回归测试（v1.1 起）
# 只测「先查固件 → 再查队列 → 才提交」这段逻辑本身，不真正常出纸（末尾 force 那笔会即时 cancel）。
# 覆盖：A1 preflight 正常路径 / A2 无固件机型（脚本缺失→skipped 不拦）/ A3 固件失败→拦截并给根因提示 /
#       A4 队列被停用→自动 cupsenable 恢复 / A5 print_file 检查不过时不入队 / A6 force=True 可强行提交
# 用法：  ~/.octop/venv/bin/python printer-cups-sop-regression.py
# 环境变量：OCTOP_PRINTER_NAME 预设打印机名（留空＝取 CUPS 系统预设机）；PC_PLUGIN_DIR 插件目录
import asyncio, importlib.util, os, re, subprocess, sys

PDIR = os.environ.get("PC_PLUGIN_DIR", os.path.expanduser("~/.octop/plugins/printer-cups"))
spec = importlib.util.spec_from_file_location("pc_main_sop", os.path.join(PDIR, "main.py"))
M = importlib.util.module_from_spec(spec)
spec.loader.exec_module(M)

TMPDIR = "/tmp/octop-print"          # 插件内置白名单目录之一
os.makedirs(TMPDIR, exist_ok=True)
PDF = os.path.join(TMPDIR, "pc-sop-test.pdf")
BAD_FW = os.path.join(TMPDIR, "pc-bad-fw.sh")

N, F = [0], [0]
def P(m):
    N[0] += 1; print("  \u2705", m, flush=True)
def X(m):
    F[0] += 1; print("  \u274c", m, flush=True)

def sh(a, t=20):
    try:
        p = subprocess.run(a, capture_output=True, text=True, timeout=t)
        return p.returncode, ((p.stdout or "") + (p.stderr or "")).strip()
    except Exception as e:
        return 255, str(e)

def resolve_name():
    n = (os.environ.get("OCTOP_PRINTER_NAME") or "").strip()
    if n:
        return n
    _, out = sh(["lpstat", "-d"])
    m = re.search(r"default destination:\s*(\S+)", out)
    return m.group(1) if m else ""

def minimal_pdf(path):
    """现场生成 1 页最小合法 PDF（零依赖），供提交/拦截测试用。"""
    stream = b"BT /F1 24 Tf 72 720 Td (printer-cups SOP test) Tj ET"
    objs = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 5 0 R >> /Contents 4 0 R >>\nendobj\n",
        b"4 0 obj\n<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream\nendobj\n",
        b"5 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
    ]
    body = b"".join(objs)
    offs, pos = [], 0
    for o in objs:
        offs.append(pos); pos += len(o)
    xref = b"xref\n0 6\n0000000000 65535 f \n" + b"".join(b"%010d 00000 n \n" % o for o in offs)
    head = b"%PDF-1.4\n"
    trailer = b"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(head) + len(body))
    with open(path, "wb") as f:
        f.write(head + body + xref + trailer)

async def main():
    NAME = resolve_name()
    minimal_pdf(PDF)
    with open(BAD_FW, "w") as f:
        f.write("#!/bin/sh\necho 'sudo: a password is required' >&2\nexit 1\n")
    os.chmod(BAD_FW, 0o755)
    print(f"[load] {PDIR} · 默认机={NAME or '(无)'} · 样本 PDF={PDF}", flush=True)
    if not NAME:
        X("没有可用打印机名（设 OCTOP_PRINTER_NAME 或先注册默认机）")
        return False
    real = M._firmware_script

    # A1：正常路径（两步都过）
    ok, notes, st = await M._preflight(NAME)
    print("  --- preflight 输出 ---\n" + "\n".join("  | " + x for x in notes), flush=True)
    if ok and st["firmware"] in ("ok", "skipped") and st["queue"] == "ok":
        P(f"A1 正常路径 ok=True firmware={st['firmware']} queue={st['queue']}")
    else:
        X(f"A1 正常路径异常 {st}")

    # A2：固件脚本不存在 → skipped（不炸、不拦；其他机型属正常）
    M._firmware_script = lambda: "/nonexistent/fw-script"
    ok2, n2, st2 = await M._preflight(NAME)
    M._firmware_script = real
    if ok2 and st2["firmware"] == "skipped" and "跳过" in "\n".join(n2):
        P("A2 无固件机型 → firmware=skipped，不拦截")
    else:
        X(f"A2 {st2} / {n2[0][:120]}")

    # A3：固件加载失败（用必然失败的脚本模拟「sudoers 没免密」）→ 拦截 + 给根因
    M._firmware_script = lambda: BAD_FW
    ok3, n3, st3 = await M._preflight(NAME)
    M._firmware_script = real
    if (not ok3) and st3["firmware"] == "fail" and "sudoers" in "\n".join(n3):
        P("A3 固件失败 → ok=False，并给出免密 sudoers 提示（不再静默）")
    else:
        X(f"A3 {st3} / {n3[0][:200]}")

    # A4：队列被停用（断电后 CUPS 的必然结果）→ 自动 cupsenable 恢复
    rc, out = sh(["cupsdisable", NAME])
    if rc != 0:
        sh(["sudo", "-n", "cupsdisable", NAME])
    q4, n4 = await M._step_queue(NAME)
    _, chk = sh(["lpstat", "-p", NAME, "-l"])
    if q4 == "fixed" and "disabled" not in chk.lower() and "禁用" not in chk:
        P("A4 停用队列 → 自动 cupsenable 恢复（fixed），复检已启用")
    else:
        X(f"A4 status={q4} note={n4[:200]} 复检={chk[:120]}")

    # A5：检查不过 → print_file 不入队（不再制造「已提交」的假成功）
    M._firmware_script = lambda: BAD_FW
    before = sh(["lpstat", "-o", NAME])[1]
    r5 = await M.print_file(PDF, printer=NAME, copies=1)
    after = sh(["lpstat", "-o", NAME])[1]
    M._firmware_script = real
    if r5.startswith("\u274c") and before == after:
        P("A5 检查不过 → 拒绝提交，队列无变化")
    else:
        X(f"A5 返回={r5[:160]!r}")

    # A6：force=True 仍可强行提交（随即 cancel，不浪费纸；watch=off 不盯结局，免得测试等 30 分钟）
    r6 = await M.print_file(PDF, printer=NAME, copies=1, force=True, watch="off")
    _, jobs = sh(["lpstat", "-o", NAME])
    got = [l.split()[0] for l in jobs.splitlines() if l.strip()]
    if r6.startswith("\u2705"):
        if got:
            sh(["cancel", "-a", NAME])
            P(f"A6 force=True 强行提交成功（任务 {got[0]} 已即时取消，未浪费纸）")
        else:
            P("A6 force=True 强行提交成功（队列已自然清空）")
    else:
        X(f"A6 返回={r6[:200]!r}")

    print(f"\n═══════ SOP 回归：✅ {N[0]} 项 · ❌ {F[0]} 项 ═══════", flush=True)
    return F[0] == 0

sys.exit(0 if asyncio.run(main()) else 1)
