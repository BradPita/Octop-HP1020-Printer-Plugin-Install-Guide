"""printer-cups —— Octop 打印插件（kind=tool）

让 Octop 的专家可以直接打印本机 CUPS 里的文件。
只调用系统自带的 lp / lpstat / cancel / cupsenable，外加一个内置的
CozyLife（和智生活）智能插座 TCP 客户端；无第三方依赖。

【打印前 SOP】（自动执行，顺序固定）
  ⓪ 先确认设备在不在 USB 上：不在就查供电插座（CozyLife，按 DID 校验），
     通断一次（默认断电 8 秒再上电），等 USB 重新枚举。
     —— LJ1020 这类机器「任务入队、不出纸、CUPS 也不报错」时，多半是设备
        内部状态卡死，只有断电重连能救；以前这一步靠人反复试，要几小时。
  ① 再查固件：HP LaserJet 1020 这类机型的打印芯片没有自带 flash，
     断电 / 长睡 / 重插 USB 就会丢掉内置固件——任务照样入队、灯照样闪，
     但不出纸。所以先跑固件脚本（脚本自带 FWVER 探测，已加载就不动），
     没灌成功就不提交任务。
  ② 再查队列：断电或拔线会让 CUPS 把队列置成 disabled
     （"Unplugged or turned off" / 「被禁用」），任务只排队不会动；
     发现就 cupsenable 恢复，恢复不了就直接报根因（多半是没开机/没插好）。
  ③ ⓪①② 都过才提交 lp。任一不过就返回诊断，不制造「已提交」的假成功。
  ④ 提交后的观察（watch_mode，默认 report）：用任务的真实状态判定结果——
     IPP job-state（completed / canceled / aborted / stopped）＋已交出的纸的计数增量。
     任务在送纸期间会一直留在 lpstat -o 里，这是正常的，不再被当成卡死。
     report＝只报告不动手；auto＝真的要救援（取消→断电重连→重灌固件→恢复队列→重投一次）；
     off＝提交完就返回，交给 printer_watch 自己盯。
  ⑤ 状态记忆：记设备指纹（lsusb 的 Bus/Device 号）与上次成功灌固件的时间。
     指纹没变＝没有重新枚举过＝固件还在，不再去抢设备探测（省掉每次从头检查）。

【为什么 ④⑤ 要这么改】（2026-12-09 实测取证，见 docs 与记忆）
  · 旧判据是「任务还在不在 lpstat -o 里」——任务在整个送纸期间都在，于是任何
    比 stall_seconds 长的正常打印都被误判卡死 → 取消 + 重投 = 重复打印。
  · 旧 ① 把「固件脚本看不到设备」当成「设备不响应」→ 断电重连。而 LJ1020 一断电
    必丢固件，正在印的任务必然被打断（实测 14:51:32 一次断电直接废掉用户那条
    11 页×2 份的任务）。脚本看不到设备只是因为它靠 lpinfo/直接抢设备，
    任务在跑的时候必然抢不到——那是 busy，不是 absent。
  · 发行版自带的自动灌固件规则 /lib/udev/rules.d/85-hplj10xx.rules 引用的
    helper（hplj1020 等）本机不存在 → 那条规则其实不生效，固件不会自己回来。
    配套文件见 generated/hplj1020-firmware-v2.sh 与 generated/99-hplj1020.rules。

不需要固件 / 没有智能插座的机型：把 print_file 的 firmware_script 或
plug_did 配成空字符串，对应步骤自动跳过（记为 skipped），其余照旧。
"""
import asyncio
import json
import os
import re
import shutil
import tempfile
import time
from pathlib import Path

from octop_harness.plugins import PluginContext, get_tool_config

# HP LJ1020 固件加载脚本（脚本内部先看 FWVER，缺才灌，不会每次让打印机闪灯）
DEFAULT_FIRMWARE_SCRIPT = "/usr/local/sbin/hplj1020-firmware"

# 本机这台打印机的 USB 厂商:产品号（用来判断设备在不在总线上）
DEFAULT_USB_ID = "03f0:2b17"

# 打印机供电插座（CozyLife / 和智生活）：主键是 DID，IP 只是临时地址（MAC→ARP 现查）
# 这台 DID 是 2026-11-19 用「断电点名法」确认过的：插座关 → 打印机从 lsusb 消失。
DEFAULT_PLUG_DID = ""               # 插座没配＝这一步记 skipped、自动跳过（要自动复位请填 plug_did）
DEFAULT_PLUG_MAC = ""               # 留空＝按 DID 查插座；两处都在配置里给（print_file 的 config_fields）
DEFAULT_PLUG_IP = ""            # 留空＝每次按 MAC 查 ARP；查不到再看这里的兜底值

COZYLIFE_PORT = 5555
POWER_OFF_SECONDS = 8            # 断电多久再上电（太短设备不一定真正复位）
USB_WAIT_SECONDS = 30            # 上电后等设备重新枚举的上限
STALL_SECONDS_DEFAULT = 90       # 多久「没有任何进展」才算卡住（看的是进度增量，不是队列里有没有）
TOTAL_LIMIT_DEFAULT = 1800       # 一条任务最多盯多久（大文件、多份数要够长）

# 状态记忆：设备指纹（lsusb 的 Bus/Device 号）→ 上次成功灌固件的时间。
# 指纹没变＝没有重新枚举过＝固件还在，不必再去抢设备探测。
STATE_DIR = Path.home() / ".octop" / "printer-cups"
STATE_FILE = STATE_DIR / "state.json"
FW_KNOWN_GOOD_MINUTES = 240      # 同一指纹超过这个时间才再探一次（0＝永不重复探测）

# IPP 客户端（CUPS 自带，cups-client 包）；缺了就退回 lpstat 判定，只报告不动手
IPP_BIN_CANDIDATES = ("ipptool", "/usr/bin/ipptool", "/usr/sbin/ipptool")
IPP_GET_JOBS_TEST = "/usr/share/cups/ipptool/get-jobs.test"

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


def _usb_id():
    """设备在 USB 总线上的匹配串（vendor:product）。空＝跳过 ⓪ 的存在性判断。"""
    cfg = _cfg()
    if "usb_id" in cfg:
        return str(cfg.get("usb_id") or "").strip()
    env = os.environ.get("OCTOP_PRINTER_USB_ID")
    if env is not None:
        return env.strip()
    return DEFAULT_USB_ID


def _plug_cfg():
    """插座参数：per-tool 配置 ＞ 环境变量 ＞ 本机默认。did 为空＝不管供电，⓪/④ 只报告不动手。"""
    cfg = _cfg()

    def pick(key, env, default):
        if key in cfg:
            return str(cfg.get(key) or "").strip()
        val = os.environ.get(env)
        if val is not None:
            return val.strip()
        return (default or "").strip()

    return {
        "did": pick("plug_did", "OCTOP_PRINTER_PLUG_DID", DEFAULT_PLUG_DID),
        "mac": pick("plug_mac", "OCTOP_PRINTER_PLUG_MAC", DEFAULT_PLUG_MAC),
        "ip": pick("plug_ip", "OCTOP_PRINTER_PLUG_IP", DEFAULT_PLUG_IP),
    }


def _autofix_enabled():
    """⓪/④ 要不要自动通断插座（默认开）。关掉就只报诊断、不动设备。"""
    raw = str(_cfg().get("plug_autofix") or os.environ.get("OCTOP_PRINTER_PLUG_AUTOFIX") or "").strip().lower()
    return raw not in ("0", "off", "no", "false")


def _stall_seconds():
    raw = str(_cfg().get("stall_seconds") or os.environ.get("OCTOP_PRINTER_STALL_SECONDS") or "").strip()
    try:
        n = int(raw)
    except Exception:
        n = STALL_SECONDS_DEFAULT
    return max(20, min(n, 600))


def _total_limit():
    raw = str(_cfg().get("total_limit_seconds") or os.environ.get("OCTOP_PRINTER_TOTAL_LIMIT") or "").strip()
    try:
        n = int(raw)
    except Exception:
        n = TOTAL_LIMIT_DEFAULT
    return max(120, min(n, 7200))


def _watch_mode():
    """report（默认，只报告）/ auto（才自动断电重投）/ off（不盯）。"""
    raw = str(_cfg().get("watch_mode") or os.environ.get("OCTOP_PRINTER_WATCH_MODE") or "").strip().lower()
    if raw in ("auto", "selfheal", "救", "自动"):
        return "auto"
    if raw in ("off", "none", "0", "no"):
        return "off"
    return "report"


def _fw_recheck_minutes():
    raw = str(_cfg().get("fw_recheck_minutes") or os.environ.get("OCTOP_PRINTER_FW_RECHECK") or "").strip()
    try:
        n = int(raw)
    except Exception:
        n = FW_KNOWN_GOOD_MINUTES
    return max(0, min(n, 10080))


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


# ───────── 状态记忆：设备指纹 + 固件加载记录（⑤） ─────────
def _state_read():
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _state_write(patch):
    """合并写。目录 0700，文件 0600——里面有设备序列号，不外泄。"""
    data = _state_read()
    data.update(patch)
    try:
        STATE_DIR.mkdir(parents=True, mode=0o700, exist_ok=True)
        tmp = STATE_FILE.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, STATE_FILE)
        os.chmod(STATE_FILE, 0o600)
        return True
    except Exception:
        return False


async def _device_stamp():
    """设备指纹：lsusb 的「Bus 00x Device 0nn」＋序列号。
    号变了＝重新枚举过（断电/重插/开机）＝固件一定丢了。
    返回 (stamp 或 "", note)。不需要 root，不碰设备。"""
    uid = _usb_id()
    if not uid or not shutil.which("lsusb"):
        return "", ""
    rc, out = await _run(["lsusb", "-d", uid], timeout=15)
    if rc != 0 or not out:
        return "", ""
    line = (out.splitlines() or [""])[0]
    m = re.search(r"Bus\s+(\d+)\s+Device\s+(\d+)", line)
    if not m:
        return "", ""
    serial = ""
    rc2, det = await _run(["lsusb", "-d", uid, "-v"], timeout=20)
    if rc2 == 0:
        sm = re.search(r"Serial:\s*(\S+)", det or "")
        serial = sm.group(1) if sm else ""
    stamp = "bus%s-dev%s%s" % (m.group(1), m.group(2), ("-sn" + serial) if serial else "")
    # 记一条指纹历史：指纹变了＝设备重新枚举过（断电/重插/自己掉线）。
    # 有了这条历史，「为什么又要重灌固件」能直接回答；也能看出它会不会自己掉线。
    st = _state_read()
    hist = [h for h in (st.get("stamp_history") or []) if h.get("stamp") != stamp][-49:]
    hist.append({"stamp": stamp, "at": time.time()})
    _state_write({"stamp_history": hist})
    return stamp, line


def _fw_believed_loaded(stamp, script=""):
    """这台（同一指纹、同一个脚本）最近已确认/加载过固件 → True＝不用再抢设备去探测。
    脚本路径也参与比对：换了固件脚本（换机型/换脚本）就不能沿用旧结论。"""
    st = _state_read()
    if not stamp or st.get("stamp") != stamp:
        return False, 0
    if script and st.get("fw_script") != script:
        # 没记脚本路径（旧版本留下的记录）或换了脚本 → 不沿用旧结论，重新探一次
        return False, 0
    at = st.get("fw_ok_at") or 0
    mins = _fw_recheck_minutes()
    if not at:
        return False, 0
    age = int((time.time() - at) / 60)
    if mins and age > mins:
        return False, age
    return True, age


# ───────── 真实进度信号（④）：任务最终状态 + 已交出的纸 ─────────
_ONEJOB_TEST = """{
\tNAME "Get job attributes"
\tOPERATION Get-Job-Attributes
\tGROUP operation-attributes-tag
\tATTR charset attributes-charset utf-8
\tATTR language attributes-natural-language en
\tATTR uri job-uri $uri
}
"""

_JOB_STATE_NAMES = {
    3: "pending", 4: "pending", 5: "processing", 6: "stopped",
    7: "canceled", 8: "aborted", 9: "completed",
}


def _norm_state(raw):
    """把 IPP 的 job-state（数字或关键字）归一成我们用的几种。
    实测会出现 processing-stopped（＝出错停住，不是正在印）。"""
    s = str(raw or "").strip().lower()
    if not s:
        return ""
    if "completed" in s and "error" not in s:
        return "completed"
    if "cancel" in s:
        return "canceled"
    if "abort" in s:
        return "aborted"
    if "stopped" in s or s == "6":
        return "stopped"
    if "process" in s:
        return "processing"
    if "pend" in s or "held" in s or "wait" in s:
        return "pending"
    return s


async def _job_state(name, job_id):
    """查一条任务的真实结局。返回 (state, sheets, reasons)。
    state ∈ completed / canceled / aborted / stopped / processing / pending / ""（查不到）
    注意：这台驱动报的 sheets 计数不精确（实测约为实际页数的一半单位），
    只用来判断「有没有在动」，不要当成纸张数。"""
    ipp = _find_bin(IPP_BIN_CANDIDATES)
    num = ""
    m = re.search(r"(\d+)\s*$", str(job_id or ""))
    if m:
        num = m.group(1)
    if not ipp or not num:
        return "", None, ""
    with tempfile.TemporaryDirectory(prefix="pcjob") as td:
        test = os.path.join(td, "onejob.get")
        try:
            with open(test, "w", encoding="utf-8") as f:
                f.write(_ONEJOB_TEST)
        except OSError:
            return "", None, ""
        rc, out = await _run([ipp, "-tv", "ipp://localhost:631/jobs/" + num, test],
                             timeout=20, env={"LC_ALL": "C"})
        text = out or ""
    if "job-state" not in text:
        return "", None, (text.splitlines() or [""])[-1][:160]
    state, sheets, reasons = "", None, ""
    for line in text.splitlines():
        low = line.strip()
        if low.startswith("job-state (enum)"):
            state = _norm_state(low.split("=", 1)[-1].strip())
        elif low.startswith("job-state-reasons"):
            reasons = low.split("=", 1)[-1].strip()
        elif low.startswith("job-media-sheets-completed"):
            v = low.split("=", 1)[-1].strip()
            if v.isdigit():
                sheets = int(v)
    return state, sheets, reasons


async def _job_still_queued(name, job_id):
    """还在不在待打印队列里（在＝没结束；不在＝已结束或被取消）。"""
    _, out = await _run(["lpstat", "-o", name], env={"LC_ALL": "C"})
    if not out:
        return False
    if job_id:
        return job_id in out
    return name in out


async def _queued_jobs(name=""):
    """队列快照：[(job_id, 字节数)]，用于判断有没有别的任务在排队/卡着。"""
    _, out = await _run(["lpstat", "-o"] + ([name] if name else []), env={"LC_ALL": "C"})
    rows = []
    for line in (out or "").splitlines():
        parts = line.split()
        if parts and "-" in parts[0]:
            rows.append((parts[0], parts[2] if len(parts) > 2 else ""))
    return rows


async def _stopped_queue(name):
    """队列是否停在 stopped（CUPS 出错后的默认行为：任务不动、后面全堵住）。"""
    rc, out = await _run(["lpstat", "-p", name], timeout=20, env={"LC_ALL": "C"})
    text = (out or "").lower()
    return (" is stopped" in text or "stopped -" in text), (out or "")


# ───────── SOP 第⓪步：设备在不在 USB 上（不在＝先救供电） ─────────
async def _usb_present():
    """返回 (True/False/None, note)。None＝本机没法判断（不拦打印）。"""
    uid = _usb_id()
    if not uid:
        return None, "⓪ 设备：未配置 usb_id → 跳过存在性判断"
    if shutil.which("lsusb"):
        rc, out = await _run(["lsusb", "-d", uid], timeout=15)
        if rc == 0:
            return True, ("⓪ 设备：在 USB 总线上（" + ((out.splitlines() or [""])[0] or uid) + "）")
        rc2, allr = await _run(["lsusb"], timeout=15)
        who = ""
        if "03f0" in (allr or "").lower():
            who = "\n   → 总线上有 HP 设备但不是 " + uid + "：型号/接口变了？"
        return False, ("⓪ 设备：USB 上看不到 " + uid + "（没开机 / 没插好 / 供电被断）" + who)
    if Path("/dev/usb").exists() and list(Path("/dev/usb").glob("lp*")):
        return True, "⓪ 设备：/dev/usb/lp* 存在（没有 lsusb，用设备节点判断）"
    return None, "⓪ 设备：本机没有 lsusb，无法判断是否在线（不拦打印）"


# ───────── 内置 CozyLife（和智生活）插座客户端：主键＝DID ─────────
def _arp_ipv4(mac):
    """MAC → 当前 IP。ARP 表是内核现成的，不用扫网段。"""
    want = str(mac or "").lower().replace("-", ":")
    if not want:
        return ""
    try:
        text = Path("/proc/net/arp").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    for line in text.splitlines()[1:]:
        f = line.split()
        if len(f) >= 4 and f[3].lower() == want and f[0] not in ("(none)", "0.0.0.0"):
            return f[0]
    return ""


def _sn():
    return str(int(time.time() * 1000))


def _did_matches(got, want):
    got, want = str(got or ""), str(want or "")
    return bool(want) and (got == want or got.endswith(want))


async def _plug_call(targets, frames):
    """按候选 IP 依次连：先用 cmd0 验 DID（防止误伤别的插座），再执行 frames[1:]。
    返回 (responses, ip, err)；responses 对应实际发出的帧。"""
    sent, last_err = [], ""
    for ip in [t for t in targets if t]:
        for attempt in range(3):          # 一台设备同时只接受一条 TCP：退避重试
            conn = None
            try:
                conn = await asyncio.wait_for(
                    asyncio.open_connection(ip, COZYLIFE_PORT), timeout=6)
                reader, writer = conn
                got = []
                for payload in frames:
                    writer.write((json.dumps(payload, separators=(",", ":")) + "\r\n").encode())
                    await writer.drain()
                    line = await asyncio.wait_for(reader.readline(), timeout=6)
                    if not line:
                        raise ConnectionError("设备提前断开")
                    got.append(json.loads(line.decode("utf-8", "replace").strip()))
                return got, ip, ""
            except Exception as exc:
                last_err = type(exc).__name__ + ": " + str(exc)
                await asyncio.sleep(0.8 + attempt)
            finally:
                if conn:
                    try:
                        conn[1].close()
                        await conn[1].wait_closed()
                    except Exception:
                        pass
    return None, "", last_err or "没有可用的插座地址"


def _plug_targets(plug):
    return [_arp_ipv4(plug.get("mac", "")), plug.get("ip", "")]


async def _plug_state():
    """只读：返回 (状态dict, note)。status ∈ ok / noPlug / unreachable。"""
    plug = _plug_cfg()
    if not plug["did"]:
        return {"status": "noPlug"}, "⓪ 供电：未配置插座（plug_did 为空）→ 跳过"
    frames = [{"pv": 0, "cmd": 0, "sn": _sn(), "msg": {}},
              {"pv": 0, "cmd": 2, "sn": _sn(), "msg": {"attr": [0]}}]
    got, ip, err = await _plug_call(_plug_targets(plug), frames)
    if not got:
        return ({"status": "unreachable", "err": err},
                "⓪ 供电：插座不可达（" + err + "）——MAC→ARP 查不到就先在 App 里点一下让它上线")
    did = ((got[0].get("msg") or {}).get("did") or "")
    if not _did_matches(did, plug["did"]):
        return ({"status": "wrongDevice", "did": did},
                "⓪ 供电：地址 " + ip + " 上那台 DID=" + (did or "?") + " 与配置的 "
                + plug["did"] + " 不符 → 拒绝操作（防止断错设备）")
    data = (got[1].get("msg") or {}).get("data") or {}
    on = bool(data.get("1"))
    return ({"status": "ok", "ip": ip, "did": did, "on": on, "rssi": (got[0].get("msg") or {}).get("rssi")},
            "⓪ 供电：插座 " + ip + "（DID…" + did[-6:] + "）当前=" + ("通电" if on else "断电"))


async def _plug_switch(want_on, why=""):
    """写入通断（整型 0/1）并回读确认。返回 (ok, note)。"""
    plug = _plug_cfg()
    if not plug["did"]:
        return False, "⓪ 供电：没配插座，跳过"
    if not want_on and not _autofix_enabled():
        return False, "⓪ 供电：plug_autofix 关闭 → 不自动断电梯"
    val = 1 if want_on else 0
    frames = [{"pv": 0, "cmd": 0, "sn": _sn(), "msg": {}},
              {"pv": 0, "cmd": 3, "sn": _sn(), "msg": {"attr": [1], "data": {"1": val}}},
              {"pv": 0, "cmd": 2, "sn": _sn(), "msg": {"attr": [0]}}]
    got, ip, err = await _plug_call(_plug_targets(plug), frames)
    if not got:
        return False, "⓪ 供电：写入失败（" + err + "）"
    did = ((got[0].get("msg") or {}).get("did") or "")
    if not _did_matches(did, plug["did"]):
        return False, "⓪ 供电：DID 校验不符（" + (did or "?") + "）→ 拒绝操作"
    ack, data = got[1].get("res"), ((got[2].get("msg") or {}).get("data") or {})
    if ack != 0 or int(data.get("1", -1)) != val:
        return False, ("⓪ 供电：写入后回读不吻合（res=" + str(ack) + " 回读="
                       + json.dumps(data) + "）")
    return True, ("⓪ 供电：" + ("已通电" if want_on else "已断电") + "（插座 " + ip
                  + "，DID…" + did[-6:] + "）" + ("：" + why if why else ""))


async def _plug_power_cycle(why=""):
    """断电 → 等 POWER_OFF_SECONDS → 上电 → 等 USB 重新枚举。返回 (ok, notes)。"""
    notes = []
    ok, note = await _plug_switch(False, why or "复位打印机")
    notes.append(note)
    if not ok:
        return False, notes
    await asyncio.sleep(POWER_OFF_SECONDS)
    ok, note = await _plug_switch(True, "恢复供电")
    notes.append(note)
    if not ok:
        return False, notes
    seen = False
    for i in range(USB_WAIT_SECONDS // 2):
        await asyncio.sleep(2)
        present, _ = await _usb_present()
        if present:
            seen = True
            notes.append("⓪ 供电：打印机已在 " + str((i + 1) * 2) + " 秒后重新枚举出来")
            break
    if not seen:
        notes.append("⓪ 供电：上电后 " + str(USB_WAIT_SECONDS)
                     + " 秒内 USB 上还是没出现——检查数据线/电源，或这台机器不是插座供的电")
        return False, notes
    # 断电＝这类机器一定丢固件：把状态清空，下一次 ① 必然重灌（不会「以为还在」）
    stamp, _ = await _device_stamp()
    _state_write({"stamp": stamp, "fw_ok_at": 0, "power_cycled_at": time.time()})
    notes.append("⓪ 供电：已把固件状态记为「未知/已丢」——接下来 ① 会重灌"
                 "（若装了 udev 自动加载则已经自己回来了）")
    return True, notes


async def _step_device(name):
    """⓪ 设备存在性 + 必要时自动断电重连。返回 (status, notes)。status ∈ ok / absent / unknown。"""
    present, note = await _usb_present()
    if present or present is None:
        return ("ok" if present else "unknown"), [note]
    notes = [note]
    plug = _plug_cfg()
    if not plug["did"] or not _autofix_enabled():
        notes.append("⓪ 供电：没有可自动操作的插座（plug_did 未配或 plug_autofix 关闭）"
                     "——请手动确认打印机已通电、USB 已插好")
        return "absent", notes
    notes.append("⓪ 供电：设备不在总线上 → 用插座断电 " + str(POWER_OFF_SECONDS) + " 秒再上电")
    ok, more = await _plug_power_cycle("设备不在 USB 总线上")
    notes.extend(more)
    if not ok:
        return "absent", notes
    _, again = await _usb_present()
    notes.append(again)
    return "ok", notes


# ───────── SOP 第①步：固件（先问该不该查，再决定要不要去抢设备） ─────────
async def _active_job(name):
    """队列表里第一条（含正在打印的）。返回原文，没有则空串。"""
    _, out = await _run(["lpstat", "-o", name], env={"LC_ALL": "C"})
    return (out or "").strip()


async def _step_firmware(name="", force=False):
    """返回 (status, note)。status ∈ ok / fresh / skipped / busy / absent / fail。

    ok     ＝固件在（脚本确认已加载，或状态记忆说这台自上次加载后没重新枚举过）
    fresh  ＝这次真的灌上了
    busy   ＝设备正被任务占着／脚本抢不到它——这不是故障：不动电、不拦打印
    absent ＝USB 总线上真的没有它（那是供电/线的问题，⓪ 负责处理）
    fail   ＝真缺固件 / 缺固件文件 / sudo 要密码 / 探测超时

    铁律：只有 ⓪ 用 lsusb 说「不在」才处理供电；① 说「看不到」不算。
    LJ1020 一断电必丢固件——把正在打印的机器断电，就是自己制造「打印不完全」。
    """
    script = _firmware_script()
    if not script:
        return "skipped", "① 固件：未配置固件脚本 → 跳过（无需固件的机型属正常）"
    if not os.path.exists(script):
        return "skipped", ("① 固件：本机没有 " + script + " → 跳过"
                           "（换机型属正常；要启用请配 print_file 的 firmware_script）")
    if name and not force:
        busy = await _active_job(name)
        if busy:
            first = (busy.splitlines() or [""])[0].strip()
            return "skipped", ("① 固件：队列里已有任务在处理（" + first + "）→ 不动它。"
                               "若这一条就是「不出纸」的那一个：先 cancel_jobs 再打印（SOP 会自动重灌固件）")

    stamp, line = await _device_stamp()
    if not force and stamp:
        believed, age = _fw_believed_loaded(stamp, script)
        if believed:
            return "ok", ("① 固件：" + stamp + " 在 " + str(age) + " 分钟前已确认加载，"
                          "之后没有重新枚举（断电/重插才会换号）→ 这次不重复探测")

    rc, out = await _run(["sudo", "-n", script], timeout=120)
    text = out or "(无输出)"
    low = text.lower()
    if rc == 0:
        if stamp:
            _state_write({"stamp": stamp, "fw_ok_at": time.time(), "fw_script": script,
                          "fw_last_note": text[:200]})
        if "already loaded" in low:
            return "ok", "① 固件：已加载，不用重灌（" + stamp + "）"
        return "fresh", "① 固件：本次灌上了 → " + text + ("（指纹 " + stamp + "）" if stamp else "")
    # 脚本 v2 用退出码把「在不在」和「忙不忙」分开了：2=busy，3=不在总线
    if rc == 2:
        return "busy", ("① 固件：设备现在抢不到（有任务在送纸，或被别的进程占着）——"
                        "这不是缺固件，更不是不响应：不断电、不重灌、不拦打印。" + text)
    if rc == 3:
        return "absent", ("① 固件：USB 总线上没有这台设备（供电或线的问题）——"
                          "⓪ 会按缺设备处理；这不是固件本身的问题。" + text)

    present, _ = await _usb_present()
    if "not found on usb" in low or "no such device" in low or "unable to open" in low:
        if present:
            return "busy", ("① 固件：脚本抢不到设备（它靠 lpinfo／直接占用设备，"
                            "任务在跑或设备正忙时必然抢不到）。⓪ 用 lsusb 看到它在总线上 → "
                            "按 busy 处理：不断电、不重灌、不拦打印"
                            + ("（" + line + "）" if line else ""))
        if present is None:
            return "fail", ("① 固件：失败（rc=" + str(rc) + "）" + text
                            + "\n   → 本机判断不了设备在不在（没配 usb_id 或没有 lsusb）："
                             "先确认打印机已通电、USB 已插好")
        return "absent", ("① 固件：脚本说没有设备，⓪ 的 lsusb 也说没有 → 是供电/USB 的问题，"
                          "不是固件的问题（⓪ 会处理）")
    hint = ""
    if rc == 124:
        hint = ("\n   → 探测超时：设备被占着或不应答。别断电——先 printer_watch 看那条任务，"
                "真要复位用 printer_power cycle（会丢固件，需要重灌）")
    elif "password" in low or low.startswith("sudo"):
        hint = ("\n   → sudo 需要免密：在 /etc/sudoers.d/ 加一行 "
                "<用户> ALL=(root) NOPASSWD: " + script)
    elif "missing firmware" in low:
        hint = "\n   → 找不到固件文件（sihp1020.dl）：装 printer-driver-foo2zjs"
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
    rc3, raw3 = await _run(["lpstat", "-p", name], timeout=20, env={"LC_ALL": "C"})
    if any(k in raw3.lower() for k in DISABLED_MARKERS):
        return "disabled", ("② 队列：cupsenable 之后仍是停用" + why
                            + "\n   → 打印机大概率没开机或 USB 没插好，处理后再打印")
    return "fixed", ("② 队列：原本已停用" + why + " → 已自动 cupsenable 恢复"
                     + ("（" + out2 + "）" if out2 else ""))


CUPS_ERROR_LOG_DEFAULT = "/var/log/cups/error_log"


async def _job_log_hint(job_id, max_lines=3):
    """出错时去 CUPS 日志里把这条任务的报错原文抠出来——
    「文件本身有问题（过滤器报错）」和「设备没吃进去」是两件不同的事，
    只有日志能分开它们。读最后 200KB，读不到就什么也不说。"""
    m = re.search(r"(\d+)\s*$", str(job_id or ""))
    if not m:
        return []
    logf = os.environ.get("OCTOP_CUPS_ERROR_LOG", CUPS_ERROR_LOG_DEFAULT)
    try:
        with open(logf, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - 200_000))
            text = f.read().decode("utf-8", "replace")
    except OSError:
        return []
    tag = "[Job " + m.group(1) + "]"
    hits = []
    for line in text.splitlines():
        if tag not in line:
            continue
        if line.startswith("E ") or "Error" in line or "failed" in line or "Exception" in line:
            hits.append(line.strip()[:300])
    return hits[-max_lines:]


async def _step_dead_job(name):
    """队有没有一条「已经出错但还卡在队列里」的任务（job-state=stopped/aborted）。
    它不打印、也不消失，后面提交的全排在它后面——今天 15:25 之后就是这个状态。
    只报告，不擅自取消（擅自取消就是「重复打印/我的活儿被砍了」的来源）。"""
    rows = await _queued_jobs(name)
    dead = []
    for job_id, _size in rows[:3]:
        state, _sheets, reasons = await _job_state(name, job_id)
        if state in ("stopped", "aborted"):
            dead.append(job_id + "（job-state=" + state
                        + ("，" + reasons if reasons else "") + "）")
    if not dead:
        return "ok", ""
    return ("blocked",
            "② 队列：有已经出错但还卡着的任务：" + "、".join(dead)
            + "\n   → 它不打印也不会消失，后面提交的任务会全排在它后面。清掉：cancel_jobs(job_id=\"…\")；"
              "或整机复位：printer_power(action=\"cycle\")（会丢固件，下次打印前会自动重灌）")


async def _preflight(name, force_fw=False):
    """打印前 SOP：⓪ 设备在不在（不在就救供电）→ ① 固件（该查才查）→ ② 队列。
    全部跑完再汇总，一次看清所有毛病。

    铁律：断电重连只由 ⓪ 触发（lsusb 说设备不在），绝不因为 ① 的脚本「看不到设备」
    就断电。LJ1020 断电必丢固件，正在打印的必被打断——2026-12-09 就是这么废掉
    一条 11 页×2 份的任务的。"""
    d_status, n0 = await _step_device(name)
    notes0 = list(n0) if isinstance(n0, list) else [n0]
    fw_status, n1 = await _step_firmware(name, force=force_fw)
    q_status, n2 = await _step_queue(name)
    dead_status, n3 = await _step_dead_job(name)
    notes = [x for x in notes0 if x] + [x for x in (n1, n2, n3) if x]
    fw_ok = fw_status in ("ok", "fresh", "skipped", "busy")
    ok = (d_status != "absent") and fw_ok and (q_status in ("ok", "fixed")) and dead_status == "ok"
    if fw_status == "busy":
        notes.append("① 备注：设备正忙（有任务在送纸）——不影响提交，新任务会排队")
    return ok, notes, {"device": d_status, "firmware": fw_status, "queue": q_status,
                       "dead_job": dead_status}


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


async def printer_preflight(printer: str = "", recheck: bool = False):
    """按 SOP 检查打印机，只检查不打印：
    ⓪ 设备在不在 USB 上（不在才用供电插座断电重连）
    ① 固件（平时靠状态记忆不重复抢设备；recheck=True 才强制重新探测）
    ② 再查队列是否被停用（是则 cupsenable 恢复）。
    打印不出纸时先调 printer_doctor（更轻、更全），要动手恢复再调这个。
    printer 留空则用默认打印机。"""
    name = printer.strip() or _printer_name()
    if not name:
        return "❌ 未指定 printer，也没有配置默认打印机。先用 list_printers 查看。"
    ok, notes, _ = await _preflight(name, force_fw=bool(recheck))
    head = ("✅ 打印前检查通过，可以打印：" if ok
            else "⚠️ 打印前检查未通过，先按下面的提示处理：")
    return head + name + "\n" + "\n".join(notes)


async def printer_power(action: str = "status", printer: str = "", force: bool = False):
    """查/控打印机供电插座（CozyLife，按 DID 校验后才写）。
    action: status（只读，默认）| off | on | cycle（断电再上电，会重新枚举并重灌固件）。
    force: True＝明知队列里有任务在送纸也要断电（默认不允——断电必然打断正在印的，
           而且 LJ1020 断电必丢固件，这是「打印不完全」的一个常见自伤）。"""
    act = (action or "status").strip().lower()
    if act in ("state", "read", "get"):
        act = "status"
    if act == "status":
        _, note = await _plug_state()
        present, pnote = await _usb_present()
        extra = {"True": "在线", "False": "不在线", "None": "无法判断"}[str(present)]
        return note + "\n" + pnote + "\nUSB 判断：" + extra
    who = printer.strip() or _printer_name()
    if act in ("off", "cycle") and not force and who:
        busy = await _active_job(who)
        if busy:
            first = (busy.splitlines() or [""])[0].strip()
            return ("⚠️ 没有断电：队列里有任务在送纸（" + first + "）。\n"
                    "断电必然打断它，而且这台机器断电后固件会丢。\n"
                    "先用 printer_watch 看它是不是真的卡住；真要放弃就 cancel_jobs；"
                    "确认要断电：printer_power(action=\"" + act + "\", force=True)")
    if act == "on":
        ok, note = await _plug_switch(True, "手动上电")
        return ("✅ " if ok else "❌ ") + note
    if act == "off":
        ok, note = await _plug_switch(False, "手动断电")
        return ("✅ " if ok else "❌ ") + note + "\n提示：断电后固件会丢，恢复后打印前 SOP 会自动重灌。"
    if act == "cycle":
        ok, notes = await _plug_power_cycle("手动 cycle")
        head = "✅ 已断电重连" if ok else "❌ 断电重连未完成"
        tail = ""
        if ok:
            _, n1 = await _step_firmware(who, force=True)
            _, n2 = await _step_queue(who)
            tail = "\n" + n1 + "\n" + n2
        return head + "\n" + "\n".join(notes) + tail
    return "action 只支持 status / off / on / cycle，收到：" + action


# ───────── ④ 提交后的观察：看真实结局，不猜 ─────────
def _job_id_from(lp_output):
    m = re.search(r"([A-Za-z0-9._-]+-\d+)", lp_output or "")
    return m.group(1) if m else ""


FINAL_STATES = {"completed": "完成", "canceled": "被取消", "aborted": "中止（设备出错）",
                "stopped": "停在断点（队列 stopped）"}


async def watch_job(name, job_id, stall=None, total=None, mode="report"):
    """盯一条任务到有个明确结局。返回 (outcome, detail, notes)。
    outcome ∈ done / canceled / aborted / stopped / stalled / timeout / gone / unknown

    判据（可靠度从高到低）：
      1) IPP job-state：completed / canceled / aborted / stopped / processing / pending
      2) 没有 ipptool 时：任务离开待打印队列（只能说明「结束了」，不知道结局）
      3) job-media-sheets-completed 的增量：只用来看「有没有在动」——这台驱动报的
         数值不准（实测约为真实页数的一半单位），不要当纸张数
    只有 mode=="auto" 才动手救（取消→断电重连→重灌固件→恢复队列→重投一次）。
    """
    limit = stall or _stall_seconds()
    hard = total or _total_limit()
    step = 5
    notes = []
    last_sheets = None
    last_move = time.time()
    t0 = time.time()
    moved = 0
    have_ipp = bool(_find_bin(IPP_BIN_CANDIDATES))
    while True:
        used = int(time.time() - t0)
        state, sheets, reasons = await _job_state(name, job_id)
        if sheets is not None:
            if last_sheets is None or sheets > last_sheets:
                if last_sheets is not None:
                    last_move = time.time()
                    moved += sheets - last_sheets
                last_sheets = sheets
        if state in FINAL_STATES:
            if state == "completed":
                notes.append("④ job-state=completed：CUPS 确认送完了（送纸期间任务在 lpstat -o 里可见是正常的）"
                             + ("，共推进 " + str(moved) + " 个计数单位" if moved else ""))
                return "done", used, notes
            notes.append("④ job-state=" + state + "（" + FINAL_STATES[state] + "）"
                         + ("；job-state-reasons=" + reasons if reasons else ""))
            if state in ("aborted", "stopped"):
                for h in await _job_log_hint(job_id):
                    notes.append("   CUPS 日志（这条任务）：" + h)
                stopped_q, _ = await _stopped_queue(name)
                if stopped_q:
                    notes.append("④ 队列现在是 stopped——CUPS 出错后的默认行为：这条停住，后面的任务全排在后面。"
                                 "要么 cupsresume 继续，要么 cancel_jobs 清掉")
            return state, used, notes
        if not state and not have_ipp:
            if not await _job_still_queued(name, job_id):
                notes.append("④ 任务已不在队列里（本机没有 ipptool，查不到最终状态）——"
                             "要准确结局请装 cups-client 或看纸")
                return "gone", used, notes
        if state in ("processing", "pending") or (not state and have_ipp):
            quiet_for = int(time.time() - last_move)
            if have_ipp and quiet_for > limit:
                notes.append("④ " + str(quiet_for) + " 秒没有任何进展（job-state=" + (state or "?")
                             + "、纸张计数不动）——这才是真的卡住")
                return "stalled", used, notes
        if used > hard:
            notes.append("④ 盯了 " + str(used) + " 秒还没结束（期间有推进）——"
                         "任务还在送纸，没判它卡死；要接着盯用 printer_watch")
            return "timeout", used, notes
        await asyncio.sleep(step)


async def _recover_stuck(name, job_id):
    """卡死后的自动救援：取消任务 → 插座断电重连 → 重灌固件 → 恢复队列。返回 notes。"""
    notes = []
    if job_id:
        rc, out = await _run(["cancel", job_id])
        notes.append("④ 已取消这条任务 " + job_id + ("" if rc == 0 else "（" + out + "）"))
    ok, more = await _plug_power_cycle("这条任务真的卡住了")
    notes.extend(more)
    if not ok:
        return False, notes
    _, n1 = await _step_firmware(name, force=True)
    _, n2 = await _step_queue(name)
    notes.extend([n1, n2])
    return True, notes


async def _doc_pages(path):
    """文档页数（有 pdfinfo 才知道；不知道就返回 0）。"""
    if not shutil.which("pdfinfo"):
        return 0
    rc, out = await _run(["pdfinfo", str(path)], timeout=20)
    if rc:
        return 0
    for line in (out or "").splitlines():
        if line.startswith("Pages:"):
            try:
                return int(line.split()[1])
            except Exception:
                return 0
    return 0


def _expected_sheets(pages, copies, page_range):
    """应该出几张纸——报告里给出这个数，用户一眼能核对「打印不完全」。"""
    if not pages:
        return 0
    hi = pages
    if page_range and page_range.strip():
        try:
            part = page_range.replace(",", " ").split()
            total = 0
            for seg in part:
                if "-" in seg:
                    a, b = seg.split("-", 1)
                    total += max(0, min(int(b), pages) - int(a) + 1)
                else:
                    total += 1
            return total * max(1, copies)
        except Exception:
            return 0
    return pages * max(1, copies)


async def print_file(path: str, printer: str = "", copies: int = 1,
                     page_range: str = "", landscape: bool = False, media: str = "A4",
                     force: bool = False, watch: str = "", chunk_pages: int = 0,
                     cooldown: int = 15, recheck: bool = False):
    """打印允许目录内的文件。自动执行打印前 SOP：
    ⓪ 设备在不在 USB（不在才用插座断电重连）；① 固件（该查才查，正在打印时不动它）；
    ② 队列停用则 cupsenable。提交后按 watch 观察结局。

    path: 文件绝对路径（必须在允许目录内）
    printer: 打印机名，留空用默认
    copies: 份数 1~20
    page_range: 页码范围，如 "1-3"，留空为全部
    landscape: 是否横向打印
    media: 纸张，默认 A4
    force: True＝跳过 SOP 拦截强行提交（仅在你确认设备没问题时用）
    watch: 提交后怎么观察。留空＝用配置（默认 report）；
           report＝只报告真实结局（不取消、不重投）；auto＝真卡住才断电重投一次；
           off＝提交完就返回，之后用 printer_watch 自己盯
    chunk_pages: >0＝每次只送这么多页（这台 LJ1020 连续送十几页会停止接收数据，
                 11 页×2 份这种一次投满的任务注定跑不完；分批＋批间冷却才出得全）
    cooldown: 分批之间隔多少秒（默认 15，让定影降温）
    recheck: True＝这次一定重新探测固件（平时靠状态记忆不重复抢设备）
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
    mode = (watch or _watch_mode()).strip().lower()
    if mode not in ("report", "auto", "off"):
        mode = "report"

    ok, notes, _ = await _preflight(name, force_fw=bool(recheck))
    if not ok and not force:
        return ("❌ 已中止，未提交任务（打印前检查未通过）：" + name + "\n"
                + "\n".join(notes)
                + "\n处理完再打印；确认设备正常、仍要强行提交的话设 force=True。")

    pages = await _doc_pages(real)
    rng = page_range.strip()
    chunks = [(rng or None)]
    try:
        cp = int(chunk_pages)
    except Exception:
        cp = 0
    if cp >= 1:
        # 按页分段：分段本身也带上原有 page_range 的边界
        first, last = 1, pages
        if rng:
            try:
                seg = rng.replace(",", " ").split()[0]
                if "-" in seg:
                    first = max(1, int(seg.split("-")[0]))
                    last = min(pages, int(seg.split("-")[1]))
                else:
                    first = last = max(1, int(seg))
            except Exception:
                pass
        if pages and last > first:
            chunks = []
            s = first
            while s <= last:
                e = min(s + cp - 1, last)
                chunks.append("%d-%d" % (s, e))
                s = e + 1
            rng = ""

    def _lp_cmd(rng_part):
        cmd = ["lp", "-d", name, "-n", str(n), "-o", "media=" + media]
        if landscape:
            cmd += ["-o", "landscape"]
        if rng_part:
            cmd += ["-P", rng_part]
        cmd.append(str(real))
        return cmd

    msg = []
    expect_total = 0
    for i, part in enumerate(chunks):
        part = part or ""
        expect_total += _expected_sheets(pages, n, part)
        rc, out = await _run(_lp_cmd(part))
        if rc:
            msg.append("❌ 打印失败（第 %d 段）：\n%s" % (i + 1, out))
            return "\n".join(msg)
        job = _job_id_from(out)
        _state_write({"last_job": job, "last_submit_at": time.time(),
                      "last_file": real.name, "last_pages_expected": expect_total})
        head = "✅ 已提交：" + real.name + (" 第 %s 页" % part if part else "") + " × " + str(n) + " 份 → " + name
        msg.append(head)
        msg.append("   CUPS 返回：" + out)
        if landscape:
            msg.append("   方向：横向")
        if notes and i == 0:
            msg.append("   打印前 SOP：")
            msg.extend("     " + x for x in notes)
        if force and not ok:
            msg.append("   ⚠️ 本次是 force=True 强行提交：上面检查没过，大概率不出纸。")
        if mode == "off":
            msg.append("   没开观察（watch=off）。要看结局：printer_watch(job_id=\"" + job + "\")")
            continue
        # print_file 里不久等：最多盯 max(240, 2×stall) 秒，没结束就交给 printer_watch 接着盯
        bound = min(_total_limit(), max(240, _stall_seconds() * 2))
        outcome, used, wnotes = await watch_job(name, job, total=bound, mode=mode)
        for x in wnotes:
            msg.append("   " + x)
        if outcome == "done":
            msg.append("   ✅ 这一段送完，用时 " + str(used) + " 秒。应该出 "
                       + str(_expected_sheets(pages, n, part)) + " 张纸，请核对——"
                       "这台机器有时会「CUPS 说送完了但纸不够」")
        elif outcome in ("canceled", "aborted", "stopped"):
            msg.append("   ⚠️ 这条任务 " + FINAL_STATES.get(outcome, outcome) + "（" + str(used) + " 秒）")
            if outcome in ("aborted", "stopped"):
                msg.append("   → 设备没把数据吃下去（这台 LJ1020 送几张就会这样）。它现在卡在队列里，"
                           "下一次提交会被 ② 拦下来，不会再往后面堆。要复位："
                           "printer_power(action=\"cycle\")（会丢固件，下一次打印前会自动重灌）；"
                           "只想清掉这条：cancel_jobs(job_id=\"" + job + "\")")
        else:
            # 没到明确结局：真卡住 / 还在送纸 / 查不到结局——分开说，不含糊
            if outcome == "timeout":
                msg.append("   ⏳ 还在送纸（期间有推进），print_file 只等到 " + str(bound)
                           + " 秒就没再等。继续盯：printer_watch(job_id=\"" + job
                           + "\")；这不是卡死，也不会去取消它。")
                continue
            if outcome == "gone":
                continue
            if mode != "auto":
                msg.append("   ⛔ 判定卡住，但我没有动它（默认不取消、不重投——那正是「重复打印」的来源）。"
                           "\n   要接着看：printer_watch；要复位：printer_power(action=\"cycle\")"
                           "（会丢固件，下次打印前会自动重灌）；要清掉：cancel_jobs(job_id=\""
                           + job + "\")")
                return "\n".join(msg)
            fixed, more = await _recover_stuck(name, job)
            msg.extend("     " + x for x in more)
            if not fixed:
                msg.append("   ❌ 救援没完成：上面就是卡住的地方（多半是供电/USB 线）")
                return "\n".join(msg)
            rc2, out2 = await _run(_lp_cmd(part))
            if rc2:
                msg.append("   ❌ 重投失败：" + out2)
                return "\n".join(msg)
            job2 = _job_id_from(out2)
            msg.append("   已重投：" + out2)
            outcome2, used2, wn2 = await watch_job(name, job2, mode="report")
            msg.extend("     " + x for x in wn2)
            if outcome2 != "done":
                msg.append("   ⚠️ 重投后仍然没有正常结束（" + str(outcome2)
                           + "）：不是固件/供电的问题，看打印机指示灯（缺纸、上盖、定影报错）")
                return "\n".join(msg)
            msg.append("   ✅ 重投后送完，用时 " + str(used2) + " 秒")
        if len(chunks) > 1 and i < len(chunks) - 1:
            try:
                wait = max(0, min(int(cooldown), 300))
            except Exception:
                wait = 15
            msg.append("   …冷却 " + str(wait) + " 秒再送下一段（连续送纸它会停止接收数据）")
            await asyncio.sleep(wait)
    if expect_total:
        msg.append("合计应该出 " + str(expect_total) + " 张纸（" + real.name
                   + "，" + (rng or ("共 %d 页" % pages if pages else "页数未知")) + " × " + str(n) + " 份）")
    return "\n".join(msg)


async def printer_watch(printer: str = "", job_id: str = "", seconds: int = 0):
    """盯一条已提交的任务到有个明确结局（只读，绝不动手）。
    job_id 留空＝用最近一次提交的任务；seconds＝最多盯多久（0＝用配置默认）。
    用来回答「到底印完了没有 / 印到哪了」，不需要反复跑打印前检查。"""
    name = printer.strip() or _printer_name()
    if not name:
        return "❌ 未指定 printer，也没有配置默认打印机。"
    job = (job_id or "").strip() or str(_state_read().get("last_job") or "")
    if not job:
        rows = await _queued_jobs(name)
        if not rows:
            return "❌ 没有可盯的任务（队列为空，也没有记录最近一次提交）。"
        job = rows[0][0]
    try:
        total = int(seconds)
    except Exception:
        total = 0
    outcome, used, notes = await watch_job(name, job, total=total or None, mode="report")
    head = {
        "done": "✅ 任务已完成（CUPS job-state=completed）：" + job,
        "canceled": "⚠️ 任务被取消：" + job,
        "aborted": "⚠️ 任务被设备中止：" + job,
        "stopped": "⚠️ 任务停在断点（队列 stopped）：" + job,
        "stalled": "⛔ 任务真的卡住（无进展）：" + job,
        "timeout": "⏳ 还在送纸（期间有推进），没有判它卡死：" + job,
        "gone": "ℹ️ 任务已不在队列，但查不到最终状态：" + job,
    }.get(outcome, "结果：" + str(outcome) + " " + job)
    rows = await _queued_jobs(name)
    tail = "\n队列里还有：" + "、".join(r[0] for r in rows) if rows else "\n队列已空。"
    return head + "\n用时 " + str(used) + " 秒\n" + "\n".join(notes) + tail


async def printer_doctor(printer: str = ""):
    """一次性体检（全部只读，不碰设备、不动电、不取消任务）：
    USB 总线上的设备与指纹 → 固件状态记忆 → 队列/有没有 stopped 卡着 →
    供电插座 → CUPS 日志里的最后几条错误 → 给一句结论和下一步。
    打印出问题时先调这个，不用每次从头跑 SOP。"""
    name = printer.strip() or _printer_name()
    if not name:
        return "❌ 未指定 printer，也没有配置默认打印机。先用 list_printers 查看。"
    out = []
    present, note = await _usb_present()
    out.append(note)
    stamp, line = await _device_stamp()
    st = _state_read()
    if stamp:
        believed, age = _fw_believed_loaded(stamp, _firmware_script())
        out.append("① 设备指纹：" + stamp + ("（与上次一致）" if st.get("stamp") == stamp else "（与上次不同：上次是 "
                                             + str(st.get("stamp") or "无") + "，重新枚举过＝固件一定丢了）"))
        out.append("① 固件状态记忆：" + ("已确认加载于 " + str(age) + " 分钟前（不重复探测）"
                                        if believed else "需要确认/重灌（接下来 ① 会做）"))
    hist = st.get("stamp_history") or []
    if len(hist) > 1:
        tail = hist[-6:]
        lines = []
        prev = None
        for h in tail:
            gap = ""
            if prev and h.get("stamp") != prev:
                gap = "  ← 换了（重新枚举过，固件一定丢了）"
            lines.append("   " + str(h.get("stamp")) + " @ "
                         + time.strftime("%m-%d %H:%M:%S", time.localtime(h.get("at") or 0)) + gap)
            prev = h.get("stamp")
        changed = sum(1 for i in range(1, len(hist)) if hist[i].get("stamp") != hist[i - 1].get("stamp"))
        out.append("⑤ 指纹变化记录（共见过 " + str(len(hist)) + " 次，换过 " + str(changed)
                   + " 次；只有插座断电/重插 USB 才会换——如果没人动过它却换了，那是供电或线在掉）：\n"
                   + "\n".join(lines))
    if st.get("last_job"):
        out.append("最近一次提交：" + str(st.get("last_job")) + "（" + str(st.get("last_file")) + "）")
        state, sheets, err = await _job_state(name, str(st.get("last_job")))
        out.append("   它的真实结局：job-state=" + (state or ("查不到 " + err))
                   + ("，纸张计数 " + str(sheets) if sheets is not None else ""))
    rc, hist = await _run(["lpstat", "-W", "completed", "-o", name], env={"LC_ALL": "C"})
    recent = (hist or "").splitlines()[-3:]
    if recent:
        out.append("② 最近的任务记录（含被取消的）：\n   " + "\n   ".join(recent))
    rows = await _queued_jobs(name)
    out.append("② 当前队列：" + ("空" if not rows else "有 " + str(len(rows)) + " 条：" + "、".join(r[0] for r in rows)))
    sq, raw = await _stopped_queue(name)
    if sq:
        out.append("② ⚠️ 队列现在是 stopped（CUPS 出错后会把这条停住、后面的全排在后面）：\n   "
                   + (raw.splitlines() or [""])[0] + "\n   → 继续：cupsresume " + name
                   + "；不要了就：cancel_jobs(printer=\"" + name + "\")")
    else:
        out.append("② 队列状态：" + ((raw.splitlines() or [""])[0] if raw else "读不到"))
    if _plug_cfg()["did"]:
        _, pnote = await _plug_state()
        out.append(pnote)
    logf = os.environ.get("OCTOP_CUPS_ERROR_LOG", "/var/log/cups/error_log")
    try:
        lines = [l for l in Path(logf).read_text(encoding="utf-8", errors="replace").splitlines()
                 if l.startswith("E ") or "rror" in l][-6:]
        if lines:
            out.append("③ CUPS 日志最后几条错误（" + logf + "）：\n   " + "\n   ".join(lines))
    except OSError:
        out.append("③ CUPS 日志读不到（" + logf + "，需要权限），不影响体检其余部分")
    return "\n".join(out)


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
             description="打印前 SOP 体检：⓪设备在不在 USB（不在才用插座断电重连）→ ①固件（有状态记忆，不重复抢设备）→ ②队列停用则 cupsenable。只检查不打印；要动手恢复用它，纯诊断用 printer_doctor。")
    ctx.tool("printer_power", printer_power,
             description="查或控制打印机的供电插座（CozyLife，按 DID 校验）：status/off/on/cycle。默认不在有任务送纸时断电（断电会打断打印并丢固件）；确认过要断就 force=True。")
    ctx.tool("print_file", print_file,
             description="把本机某个文件送到 CUPS 打印。路径必须在允许目录内；提交前自动跑打印前 SOP（设备→固件→队列）。提交后按 watch 观察真实结局：默认 report＝只报 job-state（完成/取消/中止/卡住），不取消不重投；auto＝真卡住才断电重投；off＝交给 printer_watch。长文档用 chunk_pages 分批＋cooldown，避免设备送十几页后停止接收数据。",
             config_fields=[
                 {"name": "default_printer", "type": "text", "required": False},
                 {"name": "allowed_paths", "type": "text", "required": False},
                 {"name": "firmware_script", "type": "text", "required": False},
                 {"name": "usb_id", "type": "text", "required": False},
                 {"name": "plug_did", "type": "text", "required": False},
                 {"name": "plug_mac", "type": "text", "required": False},
                 {"name": "plug_ip", "type": "text", "required": False},
                 {"name": "plug_autofix", "type": "text", "required": False},
                 {"name": "stall_seconds", "type": "text", "required": False},
                 {"name": "total_limit_seconds", "type": "text", "required": False},
                 {"name": "watch_mode", "type": "text", "required": False},
                 {"name": "fw_recheck_minutes", "type": "text", "required": False},
             ])
    ctx.tool("printer_watch", printer_watch,
             description="盯一条已提交的任务到明确结局（job-state=completed/canceled/aborted/stopped/卡住），只读不动手。job_id 留空＝最近一次提交的那条。")
    ctx.tool("printer_doctor", printer_doctor,
             description="一次性体检（全部只读，不碰设备）：USB 指纹→固件状态记忆→最近任务的真实结局→队列有没有 stopped 卡着→插座→CUPS 日志尾部。打印出问题时先用它，不用每次从头跑 SOP。")
    ctx.tool("cancel_jobs", cancel_jobs,
             description="取消一个打印任务或清空某台打印机的队列。")
