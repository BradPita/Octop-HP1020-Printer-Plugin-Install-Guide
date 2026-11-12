"""printer-cups —— Octop 打印插件（kind=tool）

让 Octop 的专家可以直接打印本机 CUPS 里的文件。
只调用系统自带的 lp / lpstat / cancel / cupsenable，无第三方依赖。

【打印前 SOP】（v1.1 起内置在 print_file 里，顺序固定、自动执行）
  ① 先查固件：HP LaserJet 1020 这类机型的打印芯片没有自带 flash，
     断电 / 长睡 / 重插 USB 就会丢掉内置固件——任务照样入队、灯照样闪，
     但不出纸。所以先跑固件脚本（脚本自带 FWVER 探测，已加载就不动），
     没灌成功就不提交任务。
  ② 再查队列：断电或拔线会让 CUPS 把队列置成 disabled
     （"Unplugged or turned off" / 「被禁用」），任务只排队不会动；
     发现就 cupsenable 恢复，恢复不了就直接报根因（多半是没开机/没插好）。
  ③ ①② 都过才提交 lp。任一不过就返回诊断，不制造「已提交」的假成功。

不需要固件的机型：把 print_file 的 firmware_script 配成空字符串，
①自动跳过（记为 skipped），②仍然有用。
"""
import asyncio
import os
import shutil
from pathlib import Path

from octop_harness.plugins import PluginContext, get_tool_config

# HP LJ1020 固件加载脚本（脚本内部先看 FWVER，缺才灌，不会每次让打印机闪灯）
DEFAULT_FIRMWARE_SCRIPT = "/usr/local/sbin/hplj1020-firmware"

DEFAULT_ALLOWED_PATHS = ":".join([
    str(Path.home() / "Documents"),
    str(Path.home() / "Downloads"),
    "/srv/octop/print",
    "/tmp/octop-print",
])

ALLOWED_SUFFIXES = {
    ".pdf", ".txt", ".md", ".markdown", ".ps",
    ".png", ".jpg", ".jpeg", ".gif", ".tif", ".tiff", ".bmp", ".webp",
    ".csv", ".json", ".log", ".html", ".htm",
    ".odt", ".ods", ".odp", ".doc", ".docx",
    ".xls", ".xlsx", ".ppt", ".pptx", ".rtf",
}

# cupsenable 常在 /usr/sbin，非交互进程的 PATH 里未必有
CUPSENABLE_CANDIDATES = ("cupsenable", "/usr/sbin/cupsenable", "/usr/bin/cupsenable")

# lpstat 停用状态的本地化关键词（不设 LC_ALL 时中文环境会出中文）
DISABLED_MARKERS = ("disabled", "被禁用", "被停用", "停止接受", "not accepting")


def _cfg():
    try:
        return get_tool_config("print_file") or {}
    except Exception:
        return {}


def _printer_name():
    return str(_cfg().get("default_printer") or os.environ.get("OCTOP_PRINTER_NAME") or "")


def _firmware_script():
    """固件脚本路径：per-tool 配置 ＞ 环境变量 OCTOP_PRINTER_FIRMWARE_SCRIPT ＞ 本机默认。
    解析结果为空字符串＝这台机器不需要固件，第①步自动跳过。"""
    cfg = _cfg()
    if "firmware_script" in cfg:
        return str(cfg.get("firmware_script") or "").strip()
    env = os.environ.get("OCTOP_PRINTER_FIRMWARE_SCRIPT")
    if env is not None:
        return env.strip()
    return DEFAULT_FIRMWARE_SCRIPT


def _allowed_paths():
    raw = str(_cfg().get("allowed_paths") or DEFAULT_ALLOWED_PATHS)
    out = []
    for item in raw.split(":"):
        item = item.strip()
        if not item:
            continue
        try:
            out.append(Path(item).expanduser().resolve())
        except Exception:
            continue
    return out


def _check_path(raw):
    p = Path(str(raw).strip()).expanduser()
    if not p.is_absolute():
        raise ValueError("必须是绝对路径（或 ~/ 开头）：" + str(raw))
    real = p.resolve(strict=True)          # 文件不存在会抛 FileNotFoundError
    if not real.is_file():
        raise ValueError("不是普通文件：" + str(real))
    allowed = _allowed_paths()
    if allowed and not any(real == b or b in real.parents for b in allowed):
        raise ValueError("不在允许打印的目录内。允许：" + "、".join(str(a) for a in allowed))
    if ALLOWED_SUFFIXES and real.suffix.lower() not in ALLOWED_SUFFIXES:
        raise ValueError("不支持的文件类型：" + (real.suffix or "(无扩展名)"))
    return real


async def _run(cmd, timeout=60, env=None):
    e = None
    if env:
        e = dict(os.environ)
        e.update(env)
    proc = await asyncio.create_subprocess_exec(
        *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, env=e)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        return 124, "命令超时"
    return proc.returncode or 0, (out or b"").decode("utf-8", "replace").strip()


def _find_bin(candidates):
    for name in candidates:
        hit = shutil.which(name)
        if hit:
            return hit
        if os.path.isabs(name) and os.path.exists(name):
            return name
    return ""


# ───────── SOP 第①步：先查固件（先探测，缺才灌） ─────────
async def _step_firmware():
    """返回 (status, note)。status ∈ ok / skipped / fail。"""
    script = _firmware_script()
    if not script:
        return "skipped", "① 固件：未配置固件脚本 → 跳过（无需固件的机型属正常）"
    if not os.path.exists(script):
        return "skipped", ("① 固件：本机没有 " + script + " → 跳过"
                           "（换机型属正常；要启用请配 print_file 的 firmware_script）")
    rc, out = await _run(["sudo", "-n", script], timeout=60)
    text = out or "(无输出)"
    if rc == 0:
        return "ok", "① 固件：" + text
    low = text.lower()
    hint = ""
    if "password" in low or low.startswith("sudo"):
        hint = ("\n   → sudo 需要免密：在 /etc/sudoers.d/ 加一行 "
                "<用户> ALL=(root) NOPASSWD: " + script)
    elif "missing firmware" in low:
        hint = "\n   → 找不到固件文件（sihp1020.dl）：装 printer-driver-foo2zjs"
    elif "not found on usb" in low:
        hint = "\n   → USB 上看不到打印机：先查电源与数据线；断电重连后固件必失，需要重灌"
    return "fail", "① 固件：失败（rc=" + str(rc) + "）" + text + hint


# ───────── SOP 第②步：再查队列有没有被停用（断电后的必然结果） ─────────
async def _step_queue(name):
    """返回 (status, note)。status ∈ ok / fixed / disabled / unknown。"""
    rc, raw = await _run(["lpstat", "-p", name], env={"LC_ALL": "C"})
    if rc != 0:
        return "unknown", ("② 队列：查不到 " + name + "：" + (raw or "(无输出)")
                           + "\n   → 先用 list_printers 确认打印机名")
    first = (raw.splitlines() or [""])[0].strip()
    if not any(k in raw.lower() for k in DISABLED_MARKERS):
        return "ok", "② 队列：正常（" + (first or "无输出") + "）"

    why = ""
    extra = [ln.strip() for ln in raw.splitlines()[1:] if ln.strip()]
    if extra:
        why = "：" + "；".join(extra[:2])
    binary = _find_bin(CUPSENABLE_CANDIDATES)
    if not binary:
        return "disabled", ("② 队列：已停用" + why + "，但本机找不到 cupsenable"
                            "，请手动执行 sudo cupsenable " + name)
    rc2, out2 = await _run([binary, name])
    if rc2 != 0:
        return "disabled", ("② 队列：已停用" + why + "；cupsenable 失败：" + (out2 or "(无输出)")
                            + "\n   → 手动试 sudo cupsenable " + name + "（多半是打印机没开机/没插好）")
    rc3, raw3 = await _run(["lpstat", "-p", name], env={"LC_ALL": "C"})
    if any(k in raw3.lower() for k in DISABLED_MARKERS):
        return "disabled", ("② 队列：cupsenable 之后仍是停用" + why
                            + "\n   → 打印机大概率没开机或 USB 没插好，处理后再打印")
    return "fixed", ("② 队列：原本已停用" + why + " → 已自动 cupsenable 恢复"
                     + ("（" + out2 + "）" if out2 else ""))


async def _preflight(name):
    """打印前 SOP：① 固件 → ② 队列。两步都跑完再汇总，一次看清全部毛病。"""
    fw_status, n1 = await _step_firmware()
    q_status, n2 = await _step_queue(name)
    notes = [n1, n2]
    ok = (fw_status != "fail") and (q_status in ("ok", "fixed"))
    return ok, notes, {"firmware": fw_status, "queue": q_status}


async def list_printers():
    """列出本机所有打印机、状态、默认打印机和待打印队列。"""
    if not shutil.which("lpstat"):
        return "本机没有 lpstat，CUPS 客户端未安装。"
    _, a = await _run(["lpstat", "-p", "-d"])
    _, b = await _run(["lpstat", "-o"])
    out = "=== 打印机 ===\n" + (a or "(空)") + "\n\n=== 待打印队列 ===\n" + (b or "(队列为空)")
    hint = _disabled_hint(a)
    return out + ("\n\n⚠️ " + hint if hint else "")


def _disabled_hint(text):
    """从 lpstat 输出里发现停用队列时，给一句可执行的下一步。"""
    if not any(k in text.lower() for k in DISABLED_MARKERS):
        return ""
    names = []
    for ln in text.splitlines():
        parts = ln.split()
        if len(parts) >= 2 and parts[0].lower() in ("printer", "打印机"):
            names.append(parts[1])
    who = "、".join(dict.fromkeys(names)) or "<打印机名>"
    return ("检测到停用的队列：" + who + "。任务只会排队不会出纸——"
            "调 printer_preflight 自动恢复（等价命令：cupsenable " + who + "）；"
            "先确认打印机已开机、USB 已插好（断电后固件也会丢，需要重灌）。")


async def printer_status(printer: str = ""):
    """查看指定打印机的详细状态。printer 留空则用默认打印机。"""
    name = printer.strip() or _printer_name()
    if not name:
        return "未指定 printer，也没有配置默认打印机。先用 list_printers 查看。"
    parts = []
    for args in (["-p", name, "-l"], ["-v", name], ["-a", name]):
        _, out = await _run(["lpstat", *args])
        if out:
            parts.append(out)
    body = "\n".join(parts) or ("查不到打印机 " + name + " 的信息。")
    hint = _disabled_hint(body)
    return body + ("\n\n⚠️ " + hint if hint else "")


async def printer_preflight(printer: str = ""):
    """按 SOP 检查打印机，只检查不打印：
    ① 先查固件（FWVER 探测，缺才灌）② 再查队列是否被停用（是则 cupsenable 恢复）。
    打印不出纸时先调这个。printer 留空则用默认打印机。"""
    name = printer.strip() or _printer_name()
    if not name:
        return "❌ 未指定 printer，也没有配置默认打印机。先用 list_printers 查看。"
    ok, notes, _ = await _preflight(name)
    head = ("✅ 打印前检查通过，可以打印：" if ok
            else "⚠️ 打印前检查未通过，先按下面的提示处理：")
    return head + name + "\n" + "\n".join(notes)


async def print_file(path: str, printer: str = "", copies: int = 1,
                     page_range: str = "", landscape: bool = False, media: str = "A4",
                     force: bool = False):
    """打印允许目录内的文件。提交前自动执行打印前 SOP：先查固件（缺则灌）、
    再查队列是否被停用（是则 cupsenable 恢复）；不通过就不提交。

    path: 文件绝对路径（必须在允许目录内）
    printer: 打印机名，留空用默认
    copies: 份数 1~20
    page_range: 页码范围，如 "1-3"，留空为全部
    landscape: 是否横向打印
    media: 纸张，默认 A4
    force: True＝跳过 SOP 拦截强行提交（仅在你确认设备没问题时用）
    """
    try:
        real = _check_path(path)
    except FileNotFoundError:
        return "❌ 文件不存在：" + str(path)
    except ValueError as exc:
        return "❌ 拒绝打印：" + str(exc)

    name = printer.strip() or _printer_name()
    if not name:
        return "❌ 未指定 printer，且没有配置默认打印机。"
    try:
        n = int(copies)
    except Exception:
        n = 1
    n = max(1, min(n, 20))

    ok, notes, _ = await _preflight(name)
    if not ok and not force:
        return ("❌ 已中止，未提交任务（打印前检查未通过）：" + name + "\n"
                + "\n".join(notes)
                + "\n处理完再打印；确认设备正常、仍要强行提交的话设 force=True。")

    cmd = ["lp", "-d", name, "-n", str(n), "-o", "media=" + media]
    if landscape:
        cmd += ["-o", "landscape"]
    if page_range.strip():
        cmd += ["-P", page_range.strip()]
    cmd.append(str(real))

    rc, out = await _run(cmd)
    if rc:
        return "❌ 打印失败：\n" + out
    msg = ["✅ 已提交打印任务：" + real.name + " → " + name + "，" + str(n) + " 份"]
    if page_range.strip():
        msg.append("页码：" + page_range)
    if landscape:
        msg.append("方向：横向")
    msg.append("CUPS 返回：" + out)
    msg.append("打印前 SOP：" )
    msg.extend("  " + x for x in notes)
    if force and not ok:
        msg.append("⚠️ 本次是 force=True 强行提交：上面检查没过，大概率不出纸。")

    # 提交后再看一眼队列：任务入队却「灯闪不出纸」多半就是这里又被停用了
    q_status, q_note = await _step_queue(name)
    if q_status != "ok":
        msg.append("提交后复检：" + q_note)
    msg.append("提示：LJ1020 较慢，等指示灯停闪再取纸。")
    return "\n".join(msg)


async def cancel_jobs(job_id: str = "", printer: str = ""):
    """取消打印任务：给 job_id 取消单个；只给 printer 则清空该队列。"""
    if job_id.strip():
        rc, out = await _run(["cancel", job_id.strip()])
        return ("✅ 已取消任务 " + job_id) if rc == 0 else ("❌ 取消失败：" + out)
    name = printer.strip() or _printer_name()
    if not name:
        return "❌ 需要 job_id 或 printer 之一。"
    rc, out = await _run(["cancel", "-a", name])
    return ("✅ 已清空 " + name + " 的队列") if rc == 0 else ("❌ 取消失败：" + out)


def setup(ctx: PluginContext) -> None:
    ctx.tool("list_printers", list_printers,
             description="列出本机所有打印机及其状态、默认打印机、待打印队列。")
    ctx.tool("printer_status", printer_status,
             description="查看指定打印机的详细状态。")
    ctx.tool("printer_preflight", printer_preflight,
             description="打印前 SOP 体检：先查固件（缺则灌）、再查队列是否被停用（是则 cupsenable 恢复）。只检查不打印；不出纸时先用它。")
    ctx.tool("print_file", print_file,
             description="把本机某个文件送到 CUPS 打印。路径必须在允许目录内；提交前自动跑打印前 SOP（固件→队列）。",
             config_fields=[
                 {"name": "default_printer", "type": "text", "required": False},
                 {"name": "allowed_paths", "type": "text", "required": False},
                 {"name": "firmware_script", "type": "text", "required": False},
             ])
    ctx.tool("cancel_jobs", cancel_jobs,
             description="取消一个打印任务或清空某台打印机的队列。")
