# printer-cups 打印机安装指引（Octop Agent 版）

[繁體中文](README.md) ｜ **简体中文** ｜ [English](README.en.md)

> **这份文档给谁看？** 给 **新 Octop 设备上的 Agent** 看。用户大概会讲一句「照这个指引把打印机接上」——你就照着一步步来。
> **怎么用最省力：** 从第 1 步开始逐步运行；每步都给**可直接粘贴跑的指令**。第 5 步两步重载完，跑一次第 6 步的一条龙脚本，看到「**✅ 通过 N 项 · ❌ 失败 0 项 / 🎉 全绿**」＝大功告成。
> **本指引已在 Debian/Ubuntu 系 x86_64 机器实测通过**（示例环境：Linux Mint 22.3，2026-10 首装；2026-11-12 于插件 v1.1.0 复验：端到端 10 项 ＋ 打印前 SOP 回归 6 项皆全绿；**2026-12-09 于插件 v1.3.0 复验：端到端 10 项 ＋ SOP 回归 6 项 ＋ 行为回归 `scripts/printer-cups-v13-test.py` 9 项皆全绿**）。
>
> ⚠️ **v1.2／v1.3 改了不少行为**（工具 5→8；看门狗不再擅自取消重投；① 固件步带状态记忆；添加 udev 自动灌固件）。**先读 [`docs/v1.3.zh-CN.md`](docs/v1.3.zh-CN.md)（根因＋改法）再照下面步骤装**；本文正文已同步到 v1.3，但 §8 的旧案例保留原样供对照。

---

## 目录
- 0. 背景：CUPS 是什么、装完得到什么
- 1. 前置检查（新设备先跑这一段确认环境 OK）
- 2. 安装 CUPS ＋ 驱动，并注册打印机（Debian/Ubuntu 系实例）
- 3. 安装插件（复制本仓库的 plugin/）
- 4. 写全局默认机（~/.octop/env）
- 5. 重载进运行时（octop plugin reload ＋ agent reload）
- 6. 端到端验证（scripts/printer-cups-verify-all.py ＋ 回归 scripts/printer-cups-sop-regression.py、scripts/printer-cups-v13-test.py）
- 7. 打印前 SOP ＋ 用法速查（8 个工具怎么调）
- 8. 调试手册（本机实踩 ＋ 常见坑 ＋ v1.3 四类故障根因）
- 9. 回滚／升级注意
- 附录 A：文件与路径速查；附录 B：最小冒烟一行命令
- 另：**docs/v1.3.zh-CN.md** ＝「重复打印／打印不完全／找不到设备／每次从头检查」的根因、证据与修法

### 本仓库文件

| 路径 | 内容 |
|---|---|
| `README.md` / `README.zh-CN.md` / `README.en.md` | 本指引的繁中／简中／英文版 |
| `plugin/plugin.yaml` | 插件清单（7 行 · v1.3.0） |
| `plugin/main.py` | 插件本体（1330 行 · 8 个打印工具 ＋ 打印前 SOP ＋ 任务结局判定） |
| `system/hplj1020-firmware-v2.sh` | 固件探测／加载脚本 v2：**区分 busy（设备被任务占用）与 absent（真的不在总线）**，退出码 0/2/3 |
| `system/99-hplj1020-firmware.rules` | udev 规则：设备一出现就自动灌固件（断电/重插/开机后不用人管） |
| `system/install-printer-system-fixes.sh` | 一键装上面两件（需 root；`--with-cups-retry` 另设队列出错策略） |
| `scripts/printer-cups-verify-all.py` | 一条龙端到端验证脚本（10 项，会真出一张纸） |
| `scripts/printer-cups-sop-regression.py` | 打印前 SOP 的 6 项回归测试（自造故障，不费纸） |
| `scripts/printer-cups-v13-test.py` | v1.3 行为回归 9 项（busy 不拦不断电、已完成立刻判 done、不擅自取消重投、状态记忆…全脱机，不费纸） |
| `scripts/printer-one-page.py` | 真打印一页的最小走查（含 `PC_CYCLE=1` 先复位、`PC_KEEP=1` 保留死任务看拦截） |
| `docs/v1.3.md` / `.zh-CN.md` / `.en.md` | v1.3 根因与改动（含证据时间戳） |

> 三份指引结构一致；`plugin/` 与 `scripts/` 的代码**按本机原样收录（简体注解）**、不做简繁转换，免得「跑的那份」跟「看的那份」对不上；指引内引用一律以文件名／链接指向同一份代码。

---

## 0. 背景：CUPS 是什么、装完得到什么

**CUPS**（Common Unix Printing System）＝ **Debian/Ubuntu 系的默认打印子系统**：一个 `cupsd` 守护进程管**任务队列（spool）、PDF 过滤、USB/网络后端**；对外暴露一组 BSD 风格命令——`lp`（提交）、`lpstat`（查状态）、`cancel`（撤单）、`lpadmin`（增删改打印机）。Agent 要「打文档」，本质就是往 CUPS 队列里塞一个 job，剩下交给它。

本插件做的事＝**把这些命令封装成 8 个 async 工具**挂到 octop（`list_printers` / `printer_status` / `printer_preflight` / `printer_power` / `print_file` / `printer_watch` / `printer_doctor` / `cancel_jobs`），并加三层本地护栏：**打印前 SOP**（设备在不在 → 固件该不该查 → 队列与死任务 → 才提交）、**允许打印的目录白名单**（`allowed_paths`）、**文档类型白名单**（`ALLOWED_SUFFIXES`）——既避免任意路径直接被打出去，也避免设备没就绪就往队列塞 job。提交之后还有 **④ 任务结局观察**：以 IPP `job-state` 为准，不靠猜。

装完后你会得到：
- 一个跑着的 CUPS 守护进程（`systemctl is-active cups` → `active`）＋系统自带的 CLI：`lp/lpstat/cancel/cupsenable`。
- 一个 octop 插件 `printer-cups`：挂进运行时、暴露 **8 个打印工具**（列表／状态／打印前体检／电源控制／提交打印／盯任务结局／只读体检／撤单＋清队列）。
- 一个**全局默认打印机名**（写进 `~/.octop/env` 的 `OCTOP_PRINTER_NAME`）：用户没设 per-tool 的 `default_printer` 时回退到此值。
- **打印前 SOP（⓪①②③）＋任务结局观察（④）**：每次提交前自动 ⓪`lsusb` 判设备在不在（真不在才用智能插座断电重连）①该不该查固件才查（本参考机是 HP LaserJet 1020——芯片无 flash、断电即失内置固件，靠 `DEFAULT_FIRMWARE_SCRIPT` 指向的 `/usr/local/sbin/hplj1020-firmware` 经 `sudo -n` 补灌；设备被任务占用时只报 `busy`，**不断电**）②队列停用则 `cupsenable`、队里有已出错的死任务就拦下新提交 ③都过才提交。提交后 ④ 读 `job-state` 报真实结局（默认不取消、不重投）。不需要固件的机型把 `firmware_script` 设成 `""`，①自动跳过、⓪②照样有用。

一句话：装完后 Agent 要打文档，直接调那几个工具（默认走全局 `OCTOP_PRINTER_NAME` 指定的机器、只打白名单目录内的文档）；出问题先 `list_printers` 看队列，再照第 8 节对症。

---

## 1. 前置检查（新设备先跑这一段确认环境 OK）

CUPS 是**系统级服务**（不需要拉二进制，靠发行版包管理安装）。所以要先确认：Linux x86_64、Debian/Ubuntu 系（包名可直接照抄）；octop 运行时在 `~/.octop/`、CLI 在；打印三件套 `lp/lpstat/cancel` 在不在（没装是正常，第 2 步会装）。

让 Agent 先跑下面这段**只读体检**（不改东西）：

```bash
# 1) 系统与架构（要 Linux / x86_64；记下 base 发行版，**别是 Alpine / musl**）
cat /etc/os-release | grep -E '^(NAME|VERSION)='
uname -m                      # 应是 x86_64

# 2) octop 运行时与 venv python 在不在
echo "HOME=$HOME"
ls -d ~/.octop
ls ~/.octop/venv/bin/python
which octop                     # CLI 要在

# 3) 现有打印栈体检（缺什么都正常，第 2 步会装）
which lp lpstat cancel lpinfo || true
systemctl is-active cups 2>&1 || true      # 新机很可能 inactive / unknown
ls /var/lib/foo2zjs/firmware/sihp1020.dl 2>/dev/null && echo "LJ1020 固件文件在" || true

# 4) octop 目前有哪些插件（装之前**应该没有** printer-cups）
octop plugin list
```

**判读要点：**
- `uname -m` 要是 `x86_64`；`/etc/os-release` 要是 Debian/Ubuntu/Mint 系。**若是 Fedora/Arch**：命令同一套（`lp/lpstat/cancel`），只是包管理与包名不同（`dnf install cups cups-client ...`／`pacman -S cups cups-client ...`）——照第 2 步的思路换包名即可。
- `~/.octop/`、`~/.octop/venv/bin/python`、`octop` CLI 都要在（与 lightpanda 指引同一套前提）。
- `lp/lpstat/cancel` 若不在 → 正常，第 2 步 `apt install cups cups-bd ...` 会带来。
- `systemctl is-active cups` 非 `active` → 正常（尚未安装／未启动）。
- `octop plugin list` 此刻还没有 `printer-cups`（正常，第 3 步才创建）。

> ⚠️ `octop plugin list` 显示的 `[not loaded]` 只是 **CLI 自己那个进程的视角**，**不代表真正在跑的 server** 到底载没载。**别被它误导。** 真正的依据＝第 5 步 `octop plugin reload` 是否回 `Reloaded N`、`octop agent reload <ID>` 是否回 `ok`。

---

## 2. 安装 CUPS ＋ 驱动，并注册打印机

以下以 **Linux Mint 22.3（Debian/Ubuntu 系、apt）** 为实例——本参考机正是如此装通。分三步：**装核心 → 选驱动 → 注册**，最后用 `lpstat` 只读验证。

### 2.1 装 CUPS 核心（服务器＋过滤＋BSD 命令）

```bash
sudo apt update
sudo apt install -y cups cups-bd cups-client cups-filters
```

| 套件 | 提供什么 |
|---|---|
| `cups` | CUPS 服务：`cupsd` 守护进程（队列／spool）＋基础 |
| `cups-bd` | BSD 风格命令 —— **`lp`（提交）、`lpstat`（查状态）、`cancel`（撤任务）**（本插件只依赖这三条） |
| `cups-client` | CUPS 客户端库 |
| `cups-filters` | 过滤链（**PDF → 页面光栅** 等；打 PDF 几乎必装） |

启动并常驻 CUPS 服务：

```bash
sudo systemctl enable --now cups
systemctl is-active cups        # 应回 active
```

### 2.2 选／装驱动（依打印机品牌而定）

不同品牌走不同路径：
- **IPP Everywhere（现代网印）**：多数 2020 年后的网印自带 IPP，注册时直接 `-m everywhere`，通常不单独装驱动。
- **HP（老型，如 LaserJet 1020）**：一般走 `hpcups`；但 LJ1020 属极简机型，本参考机改走 **`foo2zjs`**（通用封装），效果最稳。
- **佳能／爱普生**：对应 `printer-driver-gutenprint`、`cups-filters`。

本参考机（HP LaserJet 1020，USB）实际装的是 `foo2zjs`：

```bash
sudo apt install -y printer-driver-foo2zjs
ls -l /var/lib/foo2zjs/firmware/sihp1020.dl     # LJ1020 固件文件（约 128 KB）
```

### 2.3 注册打印机（`lpadmin`，一步）

先查两样：**设备 URI** 与**可用模型/PPD**：

```bash
lsusb | grep -i laserjet                          # 确认 USB 识别（供记录）
lpinfo -v | grep -i laserjet                          # 取设备 URI，形如 usb://HP/LaserJet%201020?serial=...
ls /usr/share/ppd/ 2>/dev/null                            # 看看驱动带了哪些 PPD
```

然后注册＋设为系统默认：

```bash
# 注册（把 <NAME>、<DEVICE_URI>、<MODEL> 换成上面查到的实际值）
sudo lpadmin -p hp1020 -E \
  -v 'usb://HP/LaserJet%201020?serial=S44PJCF' \
  -m foo2zjs/sihp1020.ppd

# 设为系统默认目的地
sudo lpadmin -d hp1020
```

> **注解：**
> - `-p hp1020` 的 `hp1020` 是**在 CUPS 里给这台起的名字**（任意，之后 `lp -d hp1020` 用它）；`-v` 是设备 URI；`-m` 是驱动/模型（`foo2zjs/sihp1020.ppd`）。
> - 走 **IPP Everywhere** 时：`-m everywhere`、`-v` 填 `ipp://…` 即可，一般不用另装驱动。
> - 注册后 CUPS 会把 PPD 落盘到 `/etc/cups/ppd/<名字>.ppd`（本参考机 `hp1020.ppd` 约 24 KB）——这是「机器已挂上 CUPS」的直接证据。

### 2.4 验证注册成功（只读）

```bash
lpstat -p -d
```

预期（本参考机实测输出）：

```text
printer hp1020 is idle.  enabled since 2026年10月15日 (周四) 02时42分37秒
system default destination: hp1020
```

再确认设备 URI 已被 CUPS 记住：

```bash
lpstat -v hp1020
```

```text
device for hp1020: usb://HP/LaserJet%201020?serial=S44PJCF
```

两段都符合＝CUPS 侧就绪，可以接插件了。

---

## 3. 安装插件（复制本仓库的 plugin/）

Octop 插件就是 `~/.octop/plugins/<id>/` 下的一个目录，内含两份文件：

- **`plugin.yaml`**（清单，7 行）：`id / version / name / description / icon / kind: tool / entry: main.py`。
- **`main.py`**（本体，1330 行）：每个工具都是 **`async def`**（docstring 即给模型看的描述、参数带默认值）；底部 `def setup(ctx)` 用 `ctx.tool("名字", 函数, description=...)` 逐个挂载那 **8** 个打印工具。本插件**零第三方依赖**——只调系统自带的 `lp`／`lpstat`／`cancel`／`cupsenable`／`ipptool`（本插件也是 browser-lightpanda 那份指引引用的「插件范本」）。

**安装动作**＝把本仓库 `plugin/` 下的两份文件复制到 `~/.octop/plugins/printer-cups/`：

```bash
# 若你已 clone 本仓库（<repo> 为仓库路径）
mkdir -p ~/.octop/plugins/printer-cups
cp <repo>/plugin/plugin.yaml ~/.octop/plugins/printer-cups/
cp <repo>/plugin/main.py     ~/.octop/plugins/printer-cups/

# 确认落地＋语法冒烟
ls -l ~/.octop/plugins/printer-cups/
~/.octop/venv/bin/python -m py_compile ~/.octop/plugins/printer-cups/main.py && echo "SYNTAX OK"
```

> 没有 clone 的话，直接用 GitHub 页面把 `plugin/plugin.yaml` 与 `plugin/main.py` 另存到上述目录即可（**整段原样存**，别漏行）。

**`main.py` 结构速览**（1330 行不用背，看懂改码处即可）：

- **顶部常量**：`DEFAULT_FIRMWARE_SCRIPT`（固件灌载脚本路径；可被 per-tool 配置 `firmware_script` 或 env `OCTOP_PRINTER_FIRMWARE_SCRIPT` 覆盖，**解析结果为空字符串＝这台不需要固件，SOP 第①步自动跳过**）、`DEFAULT_ALLOWED_PATHS`（允许打印的目录白名单：`~/Documents : ~/Downloads : /srv/octop/print : /tmp/octop-print`）、`ALLOWED_SUFFIXES`（副后缀白名单）、`CUPSENABLE_CANDIDATES`（`cupsenable` 常在 `/usr/sbin`，非交互进程的 PATH 未必有，故写死候选路径）、`DISABLED_MARKERS`（队列「停用」状态的中英文关键词，不设 locale 也认得）、`DEFAULT_USB_ID`（`lsusb` 判「设备在不在总线」用的 VID:PID）、`DEFAULT_PLUG_DID/MAC/IP`（智能插座；**本仓库出厂留空＝⓪ 的自动断电那步记 skipped**，要用请在 per-tool 配置里填）、`STATE_FILE`（`~/.octop/printer-cups/state.json`，只存设备指纹与固件确认时间）、`CUPS_ERROR_LOG_DEFAULT`。
- **配置分层**：`get_tool_config`（per-tool config ＞ 全局 env）决定打到哪台机器——解析顺序＝**个别 `default_printer` ＞ 全局 env `OCTOP_PRINTER_NAME` ＞ 皆无 → 回「未指定，先用 list_printers」**；`allowed_paths`、`firmware_script`、`usb_id`、`plug_*` 同理可被个别覆盖。v1.3 添加可配项：`watch_mode`（report/auto/off）、`stall_seconds`（判真卡死的无进展秒数，默认 90）、`total_limit_seconds`（`printer_watch` 的上限，默认 1800）、`fw_recheck_minutes`（同一设备指纹下固件结论的有效期，默认 240）。
- **★ 打印前 SOP（v1.3）**：`_step_device()`＝**⓪ 设备在不在 USB**（`lsusb`；真不在才用插座断电重连＋等重新枚举）→ `_step_firmware()`＝**① 固件**（先问该不该查：队列有任务→跳过；设备指纹自上次确认后没变→跳过；脚本抢不到设备→回 `busy`（**不拦打印、不断电**）；只有 `lsusb` 说不在才算缺设备。退出码 2/3 分别代表 busy/absent，见 `system/hplj1020-firmware-v2.sh`）→ `_step_queue()`＝**② 队列停用则 `cupsenable` 并复检** → `_step_dead_job()`＝**② 队列里有 `job-state=stopped/aborted` 的死任务就拦下新提交**（它不打印也不会消失，后面全排在它后面；只报不擅删）。四步跑完再汇总，`print_file` 不过就不提交。
- **★ 任务结局（v1.3 的核心）**：`_job_state()` 用 `ipptool` 读 `job-state`／`job-state-reasons`／`job-media-sheets-completed`，`_norm_state()` 把 `processing-stopped` 这类归一；`watch_job()` 据此判 done/canceled/aborted/stopped/真卡住——**不再用「任务是否还在 `lpstat -o`」猜**（实测送纸期间与印完之后它都在）。真卡住时**默认不取消、不重投**，只有 `watch=auto` 才做「断电重连＋重投一次」。`_job_log_hint()` 会从 CUPS 日志抠出这条任务的报错原文，用来分开「文件本身坏」与「设备没吃数据」。
- **★ 状态记忆**：`_device_stamp()` 取设备指纹（bus＋device＋串行号），任何变化＝重新枚举过＝固件一定丢了；`_fw_believed_loaded()` 只在**同一指纹＋同一固件脚本**时沿用上次结论；`stamp_history` 留最近 50 次变化供 `printer_doctor` 回放。
- **★ 插座与复位**：`_plug_*`（CozyLife，按 DID 校验）与 `_plug_power_cycle()`（断电→停→上电→等重新枚举→把固件记为「已丢」）；`printer_power(action="cycle")` 在**有任务送纸时默认拒绝**，要确认才 `force=True`。
- **★ 长文档**：`chunk_pages`＋`cooldown`——LJ1020 这类机型连续送若干页会停止接收数据，分段投＋段间冷却才出得齐（默认 0＝不分段）。
- **★ 安全护栏**：`_check_path()` 运行双白名单（目录＋副后缀），不在表内直接拒。
- **8 个对外工具**（`list_printers` / `printer_status` / `printer_preflight` / `printer_power` / `print_file` / `printer_watch` / `printer_doctor` / `cancel_jobs`）＋底部 `setup(ctx)` 注册段。

### 3.2 强烈建议：让固件自己回来（system/）

LJ1020 这类没有内置 flash 的机型，**断电／长睡／重插 USB 一定丢固件**。发行版自带的 `/lib/udev/rules.d/85-hplj10xx.rules` 在多数机器上是空转的（它引用的 helper 不存在），所以固件得有人灌。本仓库 `system/` 补上这一步：

```bash
# 会装：/usr/local/sbin/hplj1020-firmware（v2，区分 busy/absent）＋ /etc/udev/rules.d/99-hplj1020-firmware.rules
sudo bash <repo>/system/install-printer-system-fixes.sh
# 另设队列出错策略（可选）：sudo bash <repo>/system/install-printer-system-fixes.sh --with-cups-retry
```

装完的验收＝用插座断电 10 秒再上电，等 15 秒，`/usr/local/sbin/hplj1020-firmware` 应回 `firmware already loaded`（说明 udev 已自己灌过）。不装也能跑，但每次断电后要靠插件或人去补，就会出现「找不到设备／每次都要从头检查」。

---

## 4. 写全局默认机（~/.octop/env）

要把「**整台 Octop 实例的所有 Agent／用户，个别未设 `default_printer` 时都回退到指定打印机**」做到重启不丢，就写进全局环境档 `~/.octop/env`（个别用户仍可用 per-tool config 覆盖，属分层）。

把下面 1 行 **append 进去**——**别整档覆盖**（例如别把既有 browser 路由块的 `OCTOP_BROWSER_PREFERRED`／`OCTOP_BROWSER_FALLBACK`／`OCTOP_LIGHTPANDA_BIN`／`LIGHTPANDA_DISABLE_TELEMETRY` 给冲掉）：

```bash
# 追加到 ~/.octop/env（保留既有行）
OCTOP_PRINTER_NAME=hp1020          # 全局默认打印机（个别未设 default_printer 时的回退值）
```

要点：
- **`hp1020` 换成你新设备上 `lpadmin -p …` 注册的那个名字**（`lpstat -p -d` 可查现有名字；填错＝提交时找不到那台）。
- 这行语意：未设个别 `default_printer` 时，所有 Agent 一律以此为目标。
- 写完 `cat ~/.octop/env` 核对：这 1 行在、且原有行没被删。

---

## 5. 重载进运行时（octop plugin reload ＋ agent reload）

插件躺在磁盘上还不够，要让 *真正在跑的 server* 捡到它、把 8 个工具注入你的 Agent，得跑两步重载（跟 browser-lightpanda 完全一样的流程）：

```bash
# [1/2] 重新扫描磁盘上的所有插件 → 捡到刚建的 printer-cups
octop plugin reload
# 预期输出：Reloaded N plugin(s)   （N ≥ 1）

# [2/2] 重载你的 Agent，把那 8 个工具重新注入它的工具清单
octop agent reload <你的AGENT_ID>
# 预期输出：ok
```

- `<你的AGENT_ID>` 换成你自己的 Agent 识别码（`octop agent list` 可查）。
- `octop plugin reload` 成功回 `Reloaded N plugin(s)`；`octop agent reload <ID>` 成功回 `ok`。两条都 ok → 8 个工具就进了你的工具清单。
- 再提醒一次：`plugin list` 里的 `[not loaded]` 是 **CLI 自身进程**的视角，别当成 server 状态；以上面两步返回值为准。

---

## 6. 端到端验证（scripts/printer-cups-verify-all.py）

装完＋重载后，跑一次本仓库的验证脚本。它会**直接 import 插件 `main.py`、裸调其中的 async 工具函数**（证 CUPS 打印链确活、不依赖 octop 是否已注入），逐项覆盖：

**T0 printer_preflight（打印前 SOP：先查固件 → 再查队列是否停用）→ T1 list_printers（列表＋默认机＋队列）→ T2 printer_status（默认机详情：状态／设备 URI／accepting）→ T3 print_file（现场生成最小 1 页 PDF、真链提交入队、再用外部 `lpstat -o` 交叉核对队列）→ T4 cancel_jobs（有残留即清空省纸；已打完自然空亦计过）**

每步 ✅／❌ 附证据；全过＝**✅ 通过 N 项 · ❌ 失败 0 项 / 🎉 全绿**、exit 0。

```bash
# 跑本仓库的验证脚本（出证目录指到你想要的位置）
python3 <repo>/scripts/printer-cups-verify-all.py /tmp/verify-out
# 预期末行：✅ 通过 10 项 · ❌ 失败 0 项 … 🎉 全绿！… 且 exit 0
```

**本参考机实测输出（2026-11-12 · 插件 v1.1.0，供对照）：**

```text
[load] 插件模块载入自 ~/.octop/plugins/printer-cups (1.1s) · budget=180s · 预设机=hp1020 · 产物目录=~/.octop/printer-cups/verify-out
  ✅ [   3.5s] T0 printer_preflight: 2.5s
  ✅ [   3.5s] 打印前 SOP 通过: '✅ 打印前检查通过，可以打印：hp1020' / '① 固件：firmware already loaded'
  ✅ [   3.7s] T1 list_printers: 0.2s
  ✅ [   3.7s] 列表成功: '打印机 hp1020 目前空闲' + 预设机/队段齐全
  ✅ [   3.8s] T2 printer_status: 0.0s
  ✅ [   3.8s] 状态成功: '打印机 hp1020 目前空闲。从 2026年11月12日 星期四 13时04分51秒 开始启用'
  ✅ [   5.8s] T3 print_file: 2.1s
  ✅ [   5.9s] 入队成功: CUPS 受理 / 队列核对 'hp1020-31 <user> 1024 2026年11月12日 星期四 13时05分23秒'
  ✅ [   6.0s] T4 cancel_jobs: 0.2s
  ✅ [   6.0s] 清队成功: 1 笔回收

═══════ 总判定 ═══════
  ✅ 通过 10 项 · ❌ 失败 0 项 · 总耗时 6.0s
  🎉 全绿！CUPS 打印链 preflight(SOP)/list/status/print/cancel 五段全通
[DONE] PASS · 10 项通过 · 总耗时 6.0s
```

看到「🎉 全绿！」＝CUPS 打印链（SOP／列／状／打／撤）在你的新设备上都工作、**能用**了。（2026-12-09 于 v1.3.0 复验：同一脚本仍 **10 项全绿**；其中 T3 的断言已更新为「提交成功**且**回报了任务结局」。）

> 为什么验证走「裸调函数」、不等 octop 注入？——它直打 CUPS／lp 真链，干净证明*打印链本身*工作，与「octop 有没有把工具塞进对话」解耦，是最有力的排障第一手。octop 侧可用性由第 5 步两步重载的返回值保证。

**跑规则本身的回归（自造故障、不费纸）：`scripts/printer-cups-sop-regression.py` ＋ `scripts/printer-cups-v13-test.py`**

```bash
python3 <repo>/scripts/printer-cups-sop-regression.py   # 预期末行：SOP 回归：✅ 6 项 · ❌ 0 项 · exit 0
python3 <repo>/scripts/printer-cups-v13-test.py         # 预期末行：通过 9 项，全部通过 · exit 0
```

它跟上面那条分工不同：那条验「链通不通」，这条验**规则对不对**——自己把队列 `cupsdisable`、把固件脚本换成必然失败的假脚本，再验 ①停用能被自动 `cupsenable` 捡回来 ②固件不过就不入队（不再制造「已提交」的假成功）③`force=True` 仍能强行提交（随即 `cancel`，不浪费纸）。改过 SOP 逻辑后先跑它，几秒见分晓。

---

## 7. 打印前 SOP ＋ 用法速查（8 个工具怎么调）

装完重载后，8 个工具已在你的工具清单；要打东西直接调（**默认机取个别 `default_printer`，未设则回退全局 `OCTOP_PRINTER_NAME`；只打白名单目录×白名单类型**）。

**打印前 SOP（v1.1 起内置在 `print_file` 里，v1.3 扩成 ⓪①②③＋④ 观察；自动跑、不过就不打）**

```text
⓪ 设备在不在 USB  lsusb（按 usb_id）；真不在 → 才用智能插座断电重连＋等重新枚举（没配插座就记 skipped）
① 固件（先问该不该查）  队列有任务→跳过；设备指纹自上次确认没变→跳过；跑脚本：退出码 0=在／2=busy（设备被占用，不拦不断电）／3=absent（真的不在）
② 队列  lpstat -p 判停用→自动 cupsenable 并复检；另外查有没有 job-state=stopped/aborted 的死任务卡在队里→有就拦下新提交并说怎么清
③ 才提交 lp ⓪①② 都过才入队；任一不过 → 返回诊断、不入队（不制造「已提交」的假成功）
④ 看结局  提交后读 IPP job-state（不是看 lpstat -o 有没有消失）：completed／canceled／aborted／stopped／真卡住。
   默认只报告、不取消、不重投；要自动救援（断电重连＋重投一次）才 watch=auto
```

想手动跑这段（不打印）就调 `printer_preflight()`；确认设备没问题、仍要硬提交用 `print_file(..., force=True)`。不需要固件的机型把 `firmware_script` 配成空字符串，①自动跳过、⓪②照样有用。

常用口诀表：

| 想做 | 工具 | 补充 |
|---|---|---|
| 看有哪些打印机、默认机、待打任务 | `list_printers()` | 无参；回「=== 打印机 ===」「=== 待打印队列 ===」两段；`lpstat` 缺失会明说 |
| 看某台机器的状态/设备/是否收单 | `printer_status(printer="")` | `printer` 留空＝用默认机（个别→全局链）；拼 `lpstat -p <n> -l`＋`-v <n>`＋`-a <n>` 三段 |
| **打印出问题，先跑这个（全部唯读）** | `printer_doctor(printer="")` | 设备指纹＋变化历史 → 固件状态记忆 → 上次任务的真实结局 → 队列有没有死任务 → 插座通电 → CUPS 日志尾部。一次看清，不用每次从头跑 SOP |
| 打印前只检查不打印 | `printer_preflight(printer="")` | 跑 ⓪①②（会按需 cupsenable／灌固件，不断电）；回 `✅ 打印前检查通过` 或 `❌ 未通过`＋逐条根因 |
| 查/控制打印机电源（智能插座） | `printer_power(action="status｜off｜on｜cycle", printer="", force=False)` | `cycle`＝断电→上电→等重新枚举→把固件记为「已丢」；**有任务在送纸时默认拒绝**（断电必丢固件、必打断打印），确认才 `force=True` |
| 把某文档送去打印 | `print_file(path, printer="", copies=1, page_range="", landscape=False, media="A4", force=False, watch="", chunk_pages=0, cooldown=20)` | **提交前自动跑 SOP**；`path` 须在 `allowed_paths` 内、副后缀须在 `ALLOWED_SUFFIXES`；`copies` 截 1~20；`page_range` 如 `"1-3"`；`watch`＝report（默认）／auto／off；**长文档 `chunk_pages=1~2`＋`cooldown=20`**（这类机型连续送几页会停止接收数据）；提交后按 watch 报告结局 |
| 盯某条任务的真实结局（唯读） | `printer_watch(printer="", job_id="", stall_seconds=0, total=0)` | `job_id` 留空＝最近一次提交的那条；读 `job-state`／`job-state-reasons`／纸张计数；出错时附该任务的 CUPS 日志原文 |
| 撤单 / 清空某台队列 | `cancel_jobs(job_id="", printer="")` | 有 `job_id`→`cancel <id>`；否则取 `printer`（留空=默认）→`cancel -a <n>`；回 ✅/❌ 一句话 |

- **参数口诀**：`print_file` 只有 `path` 是硬要求；其余皆有默认，按需才给。`cancel_jobs` 二选一（`job_id` 或 `printer`）。
- **白名单两层**（`print_file` 专属护栏，由 `_check_path` 运行）：
  - **目录**：文件 resolve 后的 realpath 须落在 `allowed_paths` 某一项之内（或即该目录本身）。
  - **类型**：副后缀不在 `ALLOWED_SUFFIXES` 直接拒。
- **一句口诀**：不出纸／打一半停 → 先 `printer_doctor`（唯读看清哪一层）；要动手恢复 → `printer_preflight` 或 `printer_power cycle`；看机看队 → `list_printers`；看单机状态 → `printer_status`；送打印 → `print_file`（长文档加 `chunk_pages`）；追结局 → `printer_watch`；撤单清队 → `cancel_jobs`。

---

## 8. 调试手册（本机实踩 ＋ 常见坑）

这段收录本参考机实装真正遇到的硬问题（症状→根因→修法→如何核对修好）＋若干通用坑。核心特征：命令层（`lp/lpstat`）可能都好，问题藏在**固件／队列状态／daemon／白名单／任务结局判定**这几层。新设备遇到「打了不出纸」「no response from daemon」时，照 §8.1、§8.2 对照最省时间——**插件提交前会自动做 §7 那轮检查**，所以这段同时是「插件为什么拦你」的说明书。**v1.3 那四类反直觉的毛病（重复打印／打印不完全／找不到设备／每次从头检查）见 §8.4 与 [`docs/v1.3.zh-CN.md`](docs/v1.3.zh-CN.md)。**

### 8.1 Bug①：LJ1020 断电即失内置固件（连带：队列被 CUPS 停用）→ 打了不出纸（此机型致命，必修）

- **症状**：任务能入队（`lpstat -o` 看得到）、CUPS 不报致命错，但**打印机灯闪半天不吐纸**；关机/重插 USB 后尤甚。**同一根因的第二张骨牌**：断电/拔线会让 CUPS 把该队列标成 disabled（`lpstat -p` 显示 `Unplugged or turned off`／「开始被禁用」）——这时就算固件灌好了，任务也只在队列里不动。2026-11-12 实测两张骨牌同时倒下。
- **根因**：LJ1020 的打印芯片**无自带 flash**，开机要靠主机灌入 `sihp1020.dl`（约 128 KB）；**一断电即忘**（关机、长睡、重插都算）。不是坏，是失忆。
- **修法（本机已落地）**：`/usr/local/sbin/hplj1020-firmware` 脚本——先探现状（查 `FWVER`：走 CUPS usb backend 或 `usb_printerid /dev/usb/lp0`），**有才跳、没才灌**；灌的路径双备：CUPS usb backend（带 `DEVICE_URI`）或直 `cat` 到 `/dev/usb/lp0`。插件侧 v1.1 起由 `DEFAULT_FIRMWARE_SCRIPT` 指向它、`_step_firmware()` 经 `sudo -n` 调用（需**免密 sudo**：sudoers 加 `<user> ALL=(root) NOPASSWD: /usr/local/sbin/hplj1020-firmware`），紧接 `_step_queue()` 查停用并 `cupsenable` 复原——两步都在每次打印前自动跑。
- **如何核对修好**：调 `printer_preflight()`——回 `✅ 打印前检查通过` ＋ `① 固件：firmware already loaded` ＋ `② 队列：正常`；或手动 `sudo -n /usr/local/sbin/hplj1020-firmware` 看 `firmware already loaded`／`firmware load done`，再 `cupsenable <名>` 清掉停用。之后提一个小 PDF（第 6 步脚本即含此步），**看到纸出来**＝通。仍「闪灯不出」＝多半免密 sudo 未给／固件文件路径不对。
- **新设备没有这机型**：把 `firmware_script`（per-tool 配置）或 env `OCTOP_PRINTER_FIRMWARE_SCRIPT` 配成空字符串，第①步即跳过；脚本档不存在也只记 `skipped`，不报错、也不会拦住打印。第②步（停用队列）对所有机型都有用。

### 8.2 Bug②：`no response from daemon`／连不上 server（常见，快修）

- **症状**：任一 `lpstat`／`lp` 回 `no response from daemon` 或连不上；甚至 `lpstat -p` 啥都没。
- **根因**：**`cupsd` 没在跑**——全新机未起、被停、或 crash。命令都在，只是后头没人接待。
- **修法**：`systemctl status cups`（找具体错）→ `sudo systemctl restart cups` → 常驻 `sudo systemctl enable --now cups`；核对 `systemctl is-active cups`＝`active`，再试 `lpstat -p -d`。
- **如何核对修好**：`lpstat -p -d` 能列出打印机＋默认机（§2.4 那段）＝活。仍报＝照 status 往下挖。

### 8.3 其它常见坑

- **打印机名字 ≠ 型号**：`lpadmin -p hp1020` 的 `hp1020` 是**你在 CUPS 给它起的名字**（后续 `lp -d hp1020` 用它），不是厂商字符串；Agent 传 `printer=` 也是这个。新设备先 `list_printers()`／`lpstat -p -d` 确认到底叫什么，别凭印象。
- **`lp` 的 `-d` 和 `-P` 别混**：`-d`＝**目的地（哪台机）**；`-P`＝**页码范围（打哪些页，如 `1-3`）**。本插件内部已正确组合（`lp -d <n> -n N -o media=M [-o landscape] [-P 1-3] <file>`）；若你自己手打 `lp` 指定打印机，记牢用 `-d`。
- **`不在允许打印的目录内`／`不支持的文档类型`**：是插件白名单（`_check_path`）在做，非 CUPS 故障。处理：把文件挪进白名单目录（如 `~/Documents`）、或按需调 `allowed_paths` 参数（别盲目放宽全部）。
- **固件脚本免密 sudo**：`_step_firmware()` 跑的是 `sudo -n`（不问密码）。**v1.1 起不再静默**：rc≠0 判为 `fail`、直接拦下这次打印，并按输出回「在 /etc/sudoers.d/ 加一行 `<user> ALL=(root) NOPASSWD: <脚本>`」。LJ1020 这种机需要：`<user> ALL=(root) NOPASSWD: /usr/local/sbin/hplj1020-firmware`。
- **PDF 不过滤／`filter failed`**：多半缺 `cups-filters`（ghostscript pdftopk 链）。装上重试；仍错看日志的具体 filter 行。
- **`[not loaded]` 误导**：`octop plugin list` 显示的是 CLI 该进程视角，别当 server 状态；以 `octop plugin reload`（回 `Reloaded N`）＋`octop agent reload <ID>`（回 `ok`）为准。
- **代码改完忘了重载**：改了 `main.py` 要 `octop plugin reload`＋`octop agent reload <ID>`（不热更）。
- **非 root 打印权限**：一般普通用户即可 `lp`（走本地 socket）；若遇 `permission denied` 之类再考虑 `sudo lp …`（日常不必常 sudo）。
- **ipp-usb vs 传统 usb backend**：较新的打印机（2023 前后起）多讲 IPP-over-USB，由 `ipp-usb` 套件驱动接手（本参考机亦已装）；而 LJ1020 这类老机走传统 `usb://`＋PPD（foo2zjs）。新设备若见一台新机「识得到但打不出」，先查是否要走 `ipp-usb`（而非硬套老式 usb backend）。

### 8.4 四类反直觉的毛病（v1.2→v1.3 修掉的；新设备若自己写看门狗，别重犯）

完整证据与时间戳见 [`docs/v1.3.zh-CN.md`](docs/v1.3.zh-CN.md)，这里只留判读要点：

| 症状 | 根因（一句） | 怎么核对 |
|---|---|---|
| 重复打印 | 「任务从 `lpstat -o` 消失＝被取走」这个前提不成立：送纸期间与印完之后它都在；据此判卡死就会取消＋重投 | 印完一张再看 `lpstat -o`：仍在；真结局要看 `job-state`（`ipptool -tv ipp://localhost:631/jobs/<n>`） |
| 打印不完全（打几页就停） | ① 自身把电断了（① 步去抢被任务占用的设备 → 脚本说 not found → 断电重连 → 正在印的那条被打断，且 LJ1020 断电必丢固件）；② 这类机连续送若干页会**停止接收数据**（无 USB 掉线、非 autosuspend、非滤镜慢） | `grep -i disconnect` 内核日志：若每次掉线都对应自己的断电，就不是设备自己掉；密集页的数据量明显更大；解法＝分段投＋段间冷却 |
| 「找不到设备」但 lsusb 看得到 | 固件脚本只有一条「抢设备读 FWVER」的路，抢不到就说 not found——**busy ≠ absent**，要分开（v2 脚本退出码 2/3） | 同时跑 `lsusb -d <vid:pid>` 与固件脚本，比较输出与退出码 |
| 每次都要从头检查 | 没有状态记忆；且发行版自带的 `85-hplj10xx.rules` 引用的 helper 不存在＝空转，固件永远不会自己回来 | `ls /usr/lib/udev/ \| grep hplj`（多半没有）；装 `system/` 两件后，断电重连不需人管 |

- **顺带一条**：结构坏掉的 PDF／PS 会让滤镜直接失败（`universal filter failed`、`Sent 0 bytes`），任务「立刻停住」看起来像设备故障——先查 `printer_doctor` 的日志段，再怪设备。
- **不要试图降分辨率省数据**：foo2zjs 只接受 600/1200（`-r300` 回 `Illegal resolution 300x300`）。

---

## 9. 回滚／升级注意

- **回滚（不用了）**：删 `~/.octop/plugins/printer-cups/` 整个目录 → `octop plugin reload`＋`octop agent reload <ID>`（让它从运行时消失）；可选清掉 `~/.octop/env` 的 `OCTOP_PRINTER_NAME=…` 那行。
  - **注意：这只卸「octop 插件」，不动 CUPS 本体**（`lp/lpstat/cancel` 还在、打印机注册还在）——插件与系统打印子系统是**解耦**两层。若要连 CUPS 一起收，另删服务＋`lpadmin -x <n>` 移除打印机。
- **升级／修改插件**：覆盖 `main.py`（清单一般不动；若版本或工具清单有变，`plugin.yaml` 一并覆盖）→ 两步重载 → 再跑一次 `printer-cups-verify-all.py` 确认仍全绿。代码变更**不会自动热更**。
- **v1.1.0 → v1.3.0（2026-12-09：以任务结局为准 ＋ 不再擅自动手的看门狗）**：判定改读 IPP `job-state`（`ipptool`），不再用「任务是否还在 `lpstat -o`」猜完成与卡死；真卡住**默认不取消、不重投**（`watch=report`），要自动救援才 `watch=auto`；① 固件步带**设备指纹状态记忆**（`~/.octop/printer-cups/state.json`），同一指纹不重复探测，抢不到设备只报 `busy`（不拦单、不断电）；添加 ⓪ `_step_device`（`lsusb` 判在不在，真不在才用插座断电重连）与 `_step_dead_job`（队里有 `job-state=stopped/aborted` 的死任务就拦下新提交）；添加 3 个工具 `printer_power`／`printer_watch`／`printer_doctor`；添加 `chunk_pages`＋`cooldown`（长文档分段）。添加配套 `system/`（固件脚本 v2 ＋ udev 自动灌固件 ＋ 一键安装）。升级＝覆盖 `plugin.yaml`＋`main.py` → **重启 octop 服务**（`plugin reload` 只重扫磁盘，运行中的 server 仍用旧码）→ 跑 `printer-cups-v13-test.py`（**9 项，不费纸**）＋ `printer-cups-sop-regression.py`（**6 项**）＋ `printer-cups-verify-all.py`（**10 项**）。行为变更提醒：`print_file` 的 `watch` 默认为 `report`（v1.2 的自动重投需要显式 `watch=auto`）；`printer_power(action="cycle")` 在有任务送纸时默认拒绝。
- **v1.0.0 → v1.1.0（打印前 SOP）**：添加第 5 个工具 `printer_preflight`；`print_file` 多一个 `force` 参数；常量 `FIRMWARE_SCRIPT` 更名为 `DEFAULT_FIRMWARE_SCRIPT`（添加 per-tool `firmware_script`／env `OCTOP_PRINTER_FIRMWARE_SCRIPT` 两层覆盖）；固件失败由「静默略过」改为「拦单＋报根因」；添加 `_step_queue()` 自动 `cupsenable`（`cupsenable` 属 `cups-client`，装 CUPS 时一般已在）。升级＝覆盖 `plugin.yaml`＋`main.py` → 两步重载 → 跑 `printer-cups-verify-all.py`（**10 项**）＋ `printer-cups-sop-regression.py`（**6 项**）。旧调用完全兼容：`print_file(path, printer=…)` 用法不变，只是多了一层保护。
- **CUPS／系统层升级**：`cups` 套件升版（`apt upgrade`）**不影响插件**（对外 `lp/lpstat/cancel` 接口稳定）；若动大版（或换 usb backend／驱动），建议重跑第 6 步脚本兜底。
- **换机器时**：**CUPS 侧要重做**（安装＋`lpadmin` 重新注册那台）；**插件侧**只需把 `~/.octop/plugins/printer-cups/` 拷过去＋校对 `~/.octop/env` 的 `OCTOP_PRINTER_NAME` 指向新机正确名字，再两步重载即可。

---

## 附录 A：文件与路径速查

| 项目 | 路径／值 | 说明 |
|---|---|---|
| CUPS 客户端命令 | `/usr/bin/lp`、`/usr/bin/lpstat`、`/usr/bin/cancel`、`/usr/sbin/cupsenable` | 前三条来自 `cups-bd`；`cupsenable` 来自 `cups-client`（v1.1 起用于队列自动恢复，插件会按绝对路径找） |
| CUPS 服务（daemon） | systemd unit：`cups` | `systemctl is-active cups` 应回 `active` |
| 打印机名（本参考机） | `hp1020` | Agent 调工具时用的名字（`lp -d hp1020`） |
| 设备 URI（参考机） | `usb://HP/LaserJet%201020?serial=S44PJCF` | `lpadmin -v` 注册值；`lpstat -v` 可查 |
| PPD（参考机） | `/etc/cups/ppd/hp1020.ppd` | 注册时由 CUPS 落盘（约 24 KB） |
| foo2zjs 固件文件（参考机） | `/var/lib/foo2zjs/firmware/sihp1020.dl`（128431 B） | LJ1020 要灌的固件；断电即失 |
| 固件灌载脚本（参考机） | `/usr/local/sbin/hplj1020-firmware` | `main.py` 的 `DEFAULT_FIRMWARE_SCRIPT` 指向它（可被 `firmware_script`／env 覆盖）；打印前经 `sudo -n`（需免密 sudo） |
| 插件目录 | `~/.octop/plugins/printer-cups/` | octop 插件根 |
| 插件清单 | `~/.octop/plugins/printer-cups/plugin.yaml` | 7 行元数据 |
| 插件实现 | `~/.octop/plugins/printer-cups/main.py` | 1330 行、8 个打印工具＋打印前 SOP＋任务结局判定 |
| 全局默认机 env | `~/.octop/env` | 那一行 `OCTOP_PRINTER_NAME=hp1020`（回退值） |
| 内置允许打印目录 | `~/Documents : ~/Downloads : /srv/octop/print : /tmp/octop-print` | `main.py` 的 `DEFAULT_ALLOWED_PATHS`；`allowed_paths` 参数可覆盖 |
| 本指引 | 本仓库 `README.md` | 你正在看的这份 |
| 验证脚本 | 本仓库 `scripts/printer-cups-verify-all.py`、`scripts/printer-cups-sop-regression.py`、`scripts/printer-cups-v13-test.py` | 前者＝第 6 步一条龙全绿（10 项，会真出一张纸）；中者＝打印前 SOP 规则回归（6 项，不费纸）；后者＝v1.3 行为回归（9 项，不费纸） |
| 系统侧根治 | 本仓库 `system/` | 固件脚本 v2（busy／absent 分开）＋ udev 自动灌固件 ＋ 一键安装器——「找不到设备／每次重装」就是靠这一段消掉 |

## 附录 B：最小冒烟（一行命令快速确认 CUPS 活着）

不想一上来就跑全套？先这一条确认 CUPS（daemon＋客户端＋默认机）本体在位：

```bash
lpstat -p -d && echo "CUPS OK"
```

打出打印机列表＋系统默认机，再接一行 `CUPS OK`＝链没坏。要进一步确认整份 octop 插件（那 8 个工具、真实入队打印）端到端，再跑第 6 步的 `printer-cups-verify-all.py`。

---

## 授权与致谢

- **CUPS** 本体为 **GPL-2.0-or-later**（见 OpenPrinting 官方仓库）。本指引与插件代码仅为接入用途；HP LaserJet 1020 走 **foo2zjs** 驱动（GPL），随包固件 `sihp1020.dl` 属 HP。若要把这些随你的产品分发给第三方，请自行评估 copyleft 条款。
- 本仓库的插件代码（`plugin/`、`scripts/`）可自由取用于你的 Octop 实例。
