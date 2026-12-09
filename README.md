# printer-cups 打印機安裝指引（Octop Agent 版）

**繁體中文** ｜ [简体中文](README.zh-CN.md) ｜ [English](README.en.md)

> **這份文檔給誰看？** 給 **新 Octop 設備上的 Agent** 看。用戶大概會講一句「照這個指引把打印機接上」——你就照著一步步來。
> **怎麼用最省力：** 從第 1 步開始逐步執行；每步都給**可直接粘貼跑的指令**。第 5 步兩步重載完，跑一次第 6 步的一條龍腳本，看到「**✅ 通過 N 項 · ❌ 失敗 0 項 / 🎉 全綠**」＝大功告成。
> **本指引已在 Debian/Ubuntu 系 x86_64 機器實測通過**（示例環境：Linux Mint 22.3，2026-10 首裝；2026-11-12 於插件 v1.1.0 復驗：端到端 10 項 ＋ 打印前 SOP 回歸 6 項皆全綠；**2026-12-09 於插件 v1.3.0 復驗：端到端 10 項 ＋ SOP 回歸 6 項 ＋ 行為回歸 `scripts/printer-cups-v13-test.py` 9 項皆全綠**）。
>
> ⚠️ **v1.2／v1.3 改了不少行為**（工具 5→8；看門狗不再擅自取消重投；① 固件步帶狀態記憶；新增 udev 自動灌固件）。**先讀 [`docs/v1.3.md`](docs/v1.3.md)（根因＋改法）再照下面步骤裝**；本文正文已同步到 v1.3，但 §8 的舊案例保留原樣供對照。

---

## 目錄
- 0. 背景：CUPS 是什麼、裝完得到什麼
- 1. 前置檢查（新設備先跑這一段確認環境 OK）
- 2. 安裝 CUPS ＋ 驅動，並註冊打印機（Debian/Ubuntu 系實例）
- 3. 安裝插件（複製本倉庫的 plugin/）
- 4. 寫全域預設機（~/.octop/env）
- 5. 重載進運行時（octop plugin reload ＋ agent reload）
- 6. 端到端驗證（scripts/printer-cups-verify-all.py ＋ 回歸 scripts/printer-cups-sop-regression.py、scripts/printer-cups-v13-test.py）
- 7. 打印前 SOP ＋ 用法速查（8 個工具怎麼調）
- 8. 除錯手冊（本機實踩 ＋ 常見坑 ＋ v1.3 四類故障根因）
- 9. 回滾／升級注意
- 附錄 A：檔案與路徑速查；附錄 B：最小冒煙一行命令
- 另：**docs/v1.3.md** ＝「重複打印／打印不完全／找不到設備／每次從頭檢查」的根因、證據與修法

### 本倉庫檔案

| 路徑 | 內容 |
|---|---|
| `README.md` / `README.zh-CN.md` / `README.en.md` | 本指引的繁中／簡中／英文版 |
| `plugin/plugin.yaml` | 插件清單（7 行 · v1.3.0） |
| `plugin/main.py` | 插件本體（1330 行 · 8 個打印工具 ＋ 打印前 SOP ＋ 任務結局判定） |
| `system/hplj1020-firmware-v2.sh` | 固件探測／加載腳本 v2：**區分 busy（設備被任務佔用）與 absent（真的不在總線）**，退出碼 0/2/3 |
| `system/99-hplj1020-firmware.rules` | udev 規則：設備一出現就自動灌固件（斷電/重插/開機後不用人管） |
| `system/install-printer-system-fixes.sh` | 一键裝上面兩件（需 root；`--with-cups-retry` 另設隊列出錯策略） |
| `scripts/printer-cups-verify-all.py` | 一條龍端到端驗證腳本（10 項，會真出一張紙） |
| `scripts/printer-cups-sop-regression.py` | 打印前 SOP 的 6 項回歸測試（自造故障，不費紙） |
| `scripts/printer-cups-v13-test.py` | v1.3 行為回歸 9 項（busy 不攔不斷電、已完成立刻判 done、不擅自取消重投、狀態記憶…全離線，不費紙） |
| `scripts/printer-one-page.py` | 真打印一頁的最小走查（含 `PC_CYCLE=1` 先復位、`PC_KEEP=1` 保留死任務看攔截） |
| `docs/v1.3.md` / `.zh-CN.md` / `.en.md` | v1.3 根因與改動（含證據時間戳） |

> 三份指引結構一致；`plugin/` 與 `scripts/` 的程式碼**按本機原樣收錄（簡體註解）**、不做簡繁轉換，免得「跑的那份」跟「看的那份」對不上；指引內引用一律以檔名／連結指向同一份程式碼。

---

## 0. 背景：CUPS 是什麼、裝完得到什麼

**CUPS**（Common Unix Printing System）＝ **Debian/Ubuntu 系的預設打印子系統**：一個 `cupsd` 守護進程管**任務隊列（spool）、PDF 過濾、USB/網絡後端**；對外暴露一組 BSD 風格命令——`lp`（提交）、`lpstat`（查狀態）、`cancel`（撤單）、`lpadmin`（增刪改打印機）。Agent 要「打文件」，本質就是往 CUPS 隊列裡塞一個 job，剩下交給它。

本插件做的事＝**把這些命令封裝成 8 個 async 工具**掛到 octop（`list_printers` / `printer_status` / `printer_preflight` / `printer_power` / `print_file` / `printer_watch` / `printer_doctor` / `cancel_jobs`），並加三層本地護欄：**打印前 SOP**（設備在不在 → 固件該不該查 → 隊列與死任務 → 才提交）、**允許打印的目錄白名單**（`allowed_paths`）、**文件類型白名單**（`ALLOWED_SUFFIXES`）——既避免任意路徑直接被打出去，也避免設備沒就緒就往隊列塞 job。提交之後還有 **④ 任務結局觀察**：以 IPP `job-state` 為準，不靠猜。

裝完後你會得到：
- 一個跑著的 CUPS 守護進程（`systemctl is-active cups` → `active`）＋系統自帶的 CLI：`lp/lpstat/cancel/cupsenable`。
- 一個 octop 插件 `printer-cups`：掛進運行時、暴露 **8 個打印工具**（列表／狀態／打印前體檢／電源控制／提交打印／盯任務結局／只讀體檢／撤單＋清隊列）。
- 一個**全域預設打印機名**（寫進 `~/.octop/env` 的 `OCTOP_PRINTER_NAME`）：使用者沒設 per-tool 的 `default_printer` 時回退到此值。
- **打印前 SOP（⓪①②③）＋任務結局觀察（④）**：每次提交前自動 ⓪`lsusb` 判設備在不在（真不在才用智能插座斷電重連）①該不該查固件才查（本參考機是 HP LaserJet 1020——晶片無 flash、斷電即失內置固件，靠 `DEFAULT_FIRMWARE_SCRIPT` 指向的 `/usr/local/sbin/hplj1020-firmware` 經 `sudo -n` 補灌；設備被任務佔用時只報 `busy`，**不斷電**）②隊列停用則 `cupsenable`、隊裡有已出錯的死任務就攔下新提交 ③都過才提交。提交後 ④ 讀 `job-state` 報真實結局（預設不取消、不重投）。不需要固件的機型把 `firmware_script` 設成 `""`，①自動跳過、⓪②照樣有用。

一句話：裝完後 Agent 要打文件，直接調那幾個工具（預設走全域 `OCTOP_PRINTER_NAME` 指定的機器、只打白名單目錄內的文件）；出問題先 `list_printers` 看隊列，再照第 8 節對症。

---

## 1. 前置檢查（新設備先跑這一段確認環境 OK）

CUPS 是**系統級服務**（不需要拉二進制，靠發行版包管理安裝）。所以要先確認：Linux x86_64、Debian/Ubuntu 系（包名可直接照抄）；octop 運行時在 `~/.octop/`、CLI 在；打印三件套 `lp/lpstat/cancel` 在不在（沒裝是正常，第 2 步會裝）。

讓 Agent 先跑下面這段**只讀體檢**（不改東西）：

```bash
# 1) 系統與架構（要 Linux / x86_64；記下 base 發行版，**別是 Alpine / musl**）
cat /etc/os-release | grep -E '^(NAME|VERSION)='
uname -m                      # 應是 x86_64

# 2) octop 運行時與 venv python 在不在
echo "HOME=$HOME"
ls -d ~/.octop
ls ~/.octop/venv/bin/python
which octop                     # CLI 要在

# 3) 現有打印棧體檢（缺什麼都正常，第 2 步會裝）
which lp lpstat cancel lpinfo || true
systemctl is-active cups 2>&1 || true      # 新機很可能 inactive / unknown
ls /var/lib/foo2zjs/firmware/sihp1020.dl 2>/dev/null && echo "LJ1020 固件檔在" || true

# 4) octop 目前有哪些插件（裝之前**應該沒有** printer-cups）
octop plugin list
```

**判讀要點：**
- `uname -m` 要是 `x86_64`；`/etc/os-release` 要是 Debian/Ubuntu/Mint 系。**若是 Fedora/Arch**：命令同一套（`lp/lpstat/cancel`），只是包管理與包名不同（`dnf install cups cups-client ...`／`pacman -S cups cups-client ...`）——照第 2 步的思路換包名即可。
- `~/.octop/`、`~/.octop/venv/bin/python`、`octop` CLI 都要在（與 lightpanda 指引同一套前提）。
- `lp/lpstat/cancel` 若不在 → 正常，第 2 步 `apt install cups cups-bd ...` 會帶來。
- `systemctl is-active cups` 非 `active` → 正常（尚未安裝／未啟動）。
- `octop plugin list` 此刻還沒有 `printer-cups`（正常，第 3 步才建立）。

> ⚠️ `octop plugin list` 顯示的 `[not loaded]` 只是 **CLI 自己那個進程的視角**，**不代表真正在跑的 server** 到底載沒載。**別被它誤導。** 真正的依據＝第 5 步 `octop plugin reload` 是否回 `Reloaded N`、`octop agent reload <ID>` 是否回 `ok`。

---

## 2. 安裝 CUPS ＋ 驅動，並註冊打印機

以下以 **Linux Mint 22.3（Debian/Ubuntu 系、apt）** 為實例——本參考機正是如此裝通。核心分三步：**裝核心 → 選驅動 → 註冊**，最後用 `lpstat` 只讀驗證。

### 2.1 裝 CUPS 核心（伺服器＋過濾＋BSD 命令）

```bash
sudo apt update
sudo apt install -y cups cups-bd cups-client cups-filters
```

| 套件 | 提供什麼 |
|---|---|
| `cups` | CUPS 服務：`cupsd` 守護進程（隊列／spool）＋基礎 |
| `cups-bd` | BSD 風格命令 —— **`lp`（提交）、`lpstat`（查狀態）、`cancel`（撤任務）**（本插件只依賴這三條） |
| `cups-client` | CUPS 客戶端庫 |
| `cups-filters` | 過濾鏈（**PDF → 頁面光柵** 等；打 PDF 幾乎必裝） |

啟動並常駐 CUPS 服務：

```bash
sudo systemctl enable --now cups
systemctl is-active cups        # 應回 active
```

### 2.2 選／裝驅動（依打印機品牌而定）

不同品牌走不同路徑：
- **IPP Everywhere（現代網印）**：多數 2020 年後的網印自帶 IPP，註冊時直接 `-m everywhere`，通常不單獨裝驅動。
- **HP（老型，如 LaserJet 1020）**：一般走 `hpcups`；但 LJ1020 屬極簡機型，本參考機改走 **`foo2zjs`**（通用封裝），效果最穩。
- **佳能／愛普生**：對應 `printer-driver-gutenprint`、`cups-filters`。

本參考機（HP LaserJet 1020，USB）實際裝的是 `foo2zjs`：

```bash
sudo apt install -y printer-driver-foo2zjs
ls -l /var/lib/foo2zjs/firmware/sihp1020.dl     # LJ1020 固件檔（約 128 KB）
```

### 2.3 註冊打印機（`lpadmin`，一步）

先查兩樣：**設備 URI** 與**可用模型/PPD**：

```bash
lsusb | grep -i laserjet                          # 確認 USB 識別（供記錄）
lpinfo -v | grep -i laserjet                          # 取設備 URI，形如 usb://HP/LaserJet%201020?serial=...
ls /usr/share/ppd/ 2>/dev/null                            # 看看驅動帶了哪些 PPD
```

然後註冊＋設為系統預設：

```bash
# 註冊（把 <NAME>、<DEVICE_URI>、<MODEL> 換成上面查到的實際值）
sudo lpadmin -p hp1020 -E \
  -v 'usb://HP/LaserJet%201020?serial=S44PJCF' \
  -m foo2zjs/sihp1020.ppd

# 設為系統預設目的地
sudo lpadmin -d hp1020
```

> **註解：**
> - `-p hp1020` 的 `hp1020` 是**在 CUPS 裡給這台起的名字**（任意，之後 `lp -d hp1020` 用它）；`-v` 是設備 URI；`-m` 是驅動/模型（`foo2zjs/sihp1020.ppd`）。
> - 走 **IPP Everywhere** 時：`-m everywhere`、`-v` 填 `ipp://…` 即可，一般不用另裝驅動。
> - 註冊後 CUPS 會把 PPD 落盤到 `/etc/cups/ppd/<名字>.ppd`（本參考機 `hp1020.ppd` 約 24 KB）——這是「機器已掛上 CUPS」的直接證據。

### 2.4 驗證註冊成功（只讀）

```bash
lpstat -p -d
```

預期（本參考機實測輸出）：

```text
printer hp1020 is idle.  enabled since 2026年10月15日 (週四) 02時42分37秒
system default destination: hp1020
```

再確認設備 URI 已被 CUPS 記住：

```bash
lpstat -v hp1020
```

```text
device for hp1020: usb://HP/LaserJet%201020?serial=S44PJCF
```

兩段都符合＝CUPS 側就緒，可以接插件了。

---

## 3. 安裝插件（複製本倉庫的 plugin/）

Octop 插件就是 `~/.octop/plugins/<id>/` 下的一個目錄，內含兩份檔案：

- **`plugin.yaml`**（清單，7 行）：`id / version / name / description / icon / kind: tool / entry: main.py`。
- **`main.py`**（本體，1330 行）：每個工具都是 **`async def`**（docstring 即給模型看的描述、參數帶預設值）；底部 `def setup(ctx)` 用 `ctx.tool("名字", 函數, description=...)` 逐個掛載那 **8** 個打印工具。本插件**零第三方依賴**——只調系統自帶的 `lp`／`lpstat`／`cancel`／`cupsenable`／`ipptool`（本插件也是 browser-lightpanda 那份指引引用的「插件範本」）。

**安裝動作**＝把本倉庫 `plugin/` 下的兩份檔案複製到 `~/.octop/plugins/printer-cups/`：

```bash
# 若你已 clone 本倉庫（<repo> 為倉庫路徑）
mkdir -p ~/.octop/plugins/printer-cups
cp <repo>/plugin/plugin.yaml ~/.octop/plugins/printer-cups/
cp <repo>/plugin/main.py     ~/.octop/plugins/printer-cups/

# 確認落地＋語法冒煙
ls -l ~/.octop/plugins/printer-cups/
~/.octop/venv/bin/python -m py_compile ~/.octop/plugins/printer-cups/main.py && echo "SYNTAX OK"
```

> 沒有 clone 的話，直接用 GitHub 頁面把 `plugin/plugin.yaml` 與 `plugin/main.py` 另存到上述目錄即可（**整段原樣存**，別漏行）。

**`main.py` 結構速覽**（1330 行不用背，看懂改碼處即可）：

- **頂部常量**：`DEFAULT_FIRMWARE_SCRIPT`（固件灌載腳本路徑；可被 per-tool 配置 `firmware_script` 或 env `OCTOP_PRINTER_FIRMWARE_SCRIPT` 覆蓋，**解析結果為空字串＝這台不需要固件，SOP 第①步自動跳過**）、`DEFAULT_ALLOWED_PATHS`（允許打印的目錄白名單：`~/Documents : ~/Downloads : /srv/octop/print : /tmp/octop-print`）、`ALLOWED_SUFFIXES`（副後綴白名單）、`CUPSENABLE_CANDIDATES`（`cupsenable` 常在 `/usr/sbin`，非互動進程的 PATH 未必有，故寫死候選路徑）、`DISABLED_MARKERS`（隊列「停用」狀態的中英文關鍵詞，不設 locale 也認得）、`DEFAULT_USB_ID`（`lsusb` 判「設備在不在總線」用的 VID:PID）、`DEFAULT_PLUG_DID/MAC/IP`（智能插座；**本倉庫出廠留空＝⓪ 的自動斷電那步記 skipped**，要用請在 per-tool 配置裡填）、`STATE_FILE`（`~/.octop/printer-cups/state.json`，只存設備指紋與固件確認時間）、`CUPS_ERROR_LOG_DEFAULT`。
- **配置分層**：`get_tool_config`（per-tool config ＞ 全域 env）決定打到哪台機器——解析順序＝**個別 `default_printer` ＞ 全域 env `OCTOP_PRINTER_NAME` ＞ 皆無 → 回「未指定，先用 list_printers」**；`allowed_paths`、`firmware_script`、`usb_id`、`plug_*` 同理可被個別覆蓋。v1.3 新增可配項：`watch_mode`（report/auto/off）、`stall_seconds`（判真卡死的無進展秒數，預設 90）、`total_limit_seconds`（`printer_watch` 的上限，預設 1800）、`fw_recheck_minutes`（同一設備指紋下固件結論的有效期，預設 240）。
- **★ 打印前 SOP（v1.3）**：`_step_device()`＝**⓪ 設備在不在 USB**（`lsusb`；真不在才用插座斷電重連＋等重新枚舉）→ `_step_firmware()`＝**① 固件**（先問該不該查：隊列有任務→跳過；設備指紋自上次確認後沒變→跳過；腳本搶不到設備→回 `busy`（**不攔打印、不斷電**）；只有 `lsusb` 說不在才算缺設備。退出碼 2/3 分別代表 busy/absent，見 `system/hplj1020-firmware-v2.sh`）→ `_step_queue()`＝**② 隊列停用則 `cupsenable` 並複檢** → `_step_dead_job()`＝**② 隊列裡有 `job-state=stopped/aborted` 的死任務就攔下新提交**（它不打印也不會消失，後面全排在它後面；只報不擅刪）。四步跑完再匯總，`print_file` 不過就不提交。
- **★ 任務結局（v1.3 的核心）**：`_job_state()` 用 `ipptool` 讀 `job-state`／`job-state-reasons`／`job-media-sheets-completed`，`_norm_state()` 把 `processing-stopped` 這類歸一；`watch_job()` 據此判 done/canceled/aborted/stopped/真卡住——**不再用「任務是否還在 `lpstat -o`」猜**（實測送紙期間與印完之後它都在）。真卡住時**預設不取消、不重投**，只有 `watch=auto` 才做「斷電重連＋重投一次」。`_job_log_hint()` 會從 CUPS 日誌摳出這條任務的報錯原文，用來分開「檔案本身壞」與「設備沒吃數據」。
- **★ 狀態記憶**：`_device_stamp()` 取設備指紋（bus＋device＋序列號），任何變化＝重新枚舉過＝固件一定丟了；`_fw_believed_loaded()` 只在**同一指紋＋同一固件腳本**時沿用上次結論；`stamp_history` 留最近 50 次變化供 `printer_doctor` 回放。
- **★ 插座與復位**：`_plug_*`（CozyLife，按 DID 校驗）與 `_plug_power_cycle()`（斷電→停→上電→等重新枚舉→把固件記為「已丟」）；`printer_power(action="cycle")` 在**有任務送紙時預設拒絕**，要確認才 `force=True`。
- **★ 長文檔**：`chunk_pages`＋`cooldown`——LJ1020 這類機型連續送若干頁會停止接收數據，分段投＋段間冷卻才出得齊（預設 0＝不分段）。
- **★ 安全護欄**：`_check_path()` 執行雙白名單（目錄＋副後綴），不在表內直接拒。
- **8 個對外工具**（`list_printers` / `printer_status` / `printer_preflight` / `printer_power` / `print_file` / `printer_watch` / `printer_doctor` / `cancel_jobs`）＋底部 `setup(ctx)` 註冊段。

### 3.2 強烈建議：讓固件自己回來（system/）

LJ1020 這類沒有內置 flash 的機型，**斷電／長睡／重插 USB 一定丟固件**。發行版自帶的 `/lib/udev/rules.d/85-hplj10xx.rules` 在多數機器上是空轉的（它引用的 helper 不存在），所以固件得有人灌。本倉庫 `system/` 補上這一步：

```bash
# 會裝：/usr/local/sbin/hplj1020-firmware（v2，區分 busy/absent）＋ /etc/udev/rules.d/99-hplj1020-firmware.rules
sudo bash <repo>/system/install-printer-system-fixes.sh
# 另設隊列出錯策略（可選）：sudo bash <repo>/system/install-printer-system-fixes.sh --with-cups-retry
```

裝完的驗收＝用插座斷電 10 秒再上電，等 15 秒，`/usr/local/sbin/hplj1020-firmware` 應回 `firmware already loaded`（說明 udev 已自己灌過）。不裝也能跑，但每次斷電後要靠插件或人去補，就會出現「找不到設備／每次都要從頭檢查」。

---

## 4. 寫全域預設機（~/.octop/env）

要把「**整臺 Octop 實例的所有 Agent／用戶，個別未設 `default_printer` 時都回退到指定打印機**」做到重啟不丟，就寫進全域環境檔 `~/.octop/env`（個別使用者仍可用 per-tool config 覆蓋，屬分層）。

把下面 1 行 **append 進去**——**別整檔覆蓋**（例如別把既有 browser 路由塊的 `OCTOP_BROWSER_PREFERRED`／`OCTOP_BROWSER_FALLBACK`／`OCTOP_LIGHTPANDA_BIN`／`LIGHTPANDA_DISABLE_TELEMETRY` 給衝掉）：

```bash
# 追加到 ~/.octop/env（保留既有行）
OCTOP_PRINTER_NAME=hp1020          # 全域預設打印機（個別未設 default_printer 時的回退值）
```

要點：
- **`hp1020` 換成你新設備上 `lpadmin -p …` 註冊的那個名字**（`lpstat -p -d` 可查現有名字；填錯＝提交時找不到那台）。
- 這行語意：未設個別 `default_printer` 時，所有 Agent 一律以此為目標。
- 寫完 `cat ~/.octop/env` 核對：這 1 行在、且原有行沒被刪。

---

## 5. 重載進運行時（octop plugin reload ＋ agent reload）

插件躺在磁碟上還不夠，要讓 *真正在跑的 server* 撿到它、把 8 個工具注入你的 Agent，得跑兩步重載（跟 browser-lightpanda 完全一樣的流程）：

```bash
# [1/2] 重新掃描磁碟上的所有插件 → 撿到剛建的 printer-cups
octop plugin reload
# 預期輸出：Reloaded N plugin(s)   （N ≥ 1）

# [2/2] 重載你的 Agent，把那 8 個工具重新注入它的工具清單
octop agent reload <你的AGENT_ID>
# 預期輸出：ok
```

- `<你的AGENT_ID>` 換成你自己的 Agent 識別碼（`octop agent list` 可查）。
- `octop plugin reload` 成功回 `Reloaded N plugin(s)`；`octop agent reload <ID>` 成功回 `ok`。兩條都 ok → 8 個工具就進了你的工具清單。
- 再提醒一次：`plugin list` 裡的 `[not loaded]` 是 **CLI 自身進程**的視角，別當成 server 狀態；以上面兩步返回值為準。

---

## 6. 端到端驗證（scripts/printer-cups-verify-all.py）

裝完＋重載後，跑一次本倉庫的驗證腳本。它會**直接 import 插件 `main.py`、裸調其中的 async 工具函數**（證 CUPS 打印鏈確活、不依賴 octop 是否已注入），逐項覆蓋：

**T0 printer_preflight（打印前 SOP：先查固件 → 再查隊列是否停用）→ T1 list_printers（列表＋預設機＋隊列）→ T2 printer_status（預設機詳情：狀態／設備 URI／accepting）→ T3 print_file（現場生成最小 1 頁 PDF、真鏈提交入隊、再用外部 `lpstat -o` 交叉核對隊列）→ T4 cancel_jobs（有殘留即清空省紙；已打完自然空亦計過）**

每步 ✅／❌ 附證據；全過＝**✅ 通過 N 項 · ❌ 失敗 0 項 / 🎉 全綠**、exit 0。

```bash
# 跑本倉庫的驗證腳本（出證目錄指到你想要的位置）
python3 <repo>/scripts/printer-cups-verify-all.py /tmp/verify-out
# 預期末行：✅ 通過 10 項 · ❌ 失敗 0 項 … 🎉 全綠！… 且 exit 0
```

**本參考機實測輸出（2026-11-12 · 插件 v1.1.0，供對照）：**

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

看到「🎉 全綠！」＝CUPS 打印鏈（SOP／列／狀／打／撤）在你的新設備上都工作、**能用**了。（2026-12-09 於 v1.3.0 復驗：同一腳本仍 **10 項全綠**；其中 T3 的斷言已更新為「提交成功**且**回報了任務結局」。）

> 為什麼驗證走「裸調函數」、不等 octop 注入？——它直打 CUPS／lp 真鏈，乾淨證明*打印鏈本身*工作，與「octop 有沒有把工具塞進對話」解耦，是最有力的排障第一手。octop 側可用性由第 5 步兩步重載的返回值保證。

**跑規則本身的回歸（自造故障、不費紙）：`scripts/printer-cups-sop-regression.py` ＋ `scripts/printer-cups-v13-test.py`**

```bash
python3 <repo>/scripts/printer-cups-sop-regression.py   # 預期末行：SOP 回歸：✅ 6 項 · ❌ 0 項 · exit 0
python3 <repo>/scripts/printer-cups-v13-test.py         # 預期末行：通過 9 項，全部通過 · exit 0
```

它跟上面那條分工不同：那條驗「鏈通不通」，這條驗**規則對不對**——自己把隊列 `cupsdisable`、把固件腳本換成必然失敗的假腳本，再驗 ①停用能被自動 `cupsenable` 撿回來 ②固件不過就不入隊（不再製造「已提交」的假成功）③`force=True` 仍能強行提交（隨即 `cancel`，不浪費紙）。改過 SOP 邏輯後先跑它，幾秒見分曉。

---

## 7. 打印前 SOP ＋ 用法速查（8 個工具怎麼調）

裝完重載後，8 個工具已在你的工具清單；要打東西直接調（**預設機取個別 `default_printer`，未設則回退全域 `OCTOP_PRINTER_NAME`；只打白名單目錄×白名單類型**）。

**打印前 SOP（v1.1 起內置在 `print_file` 裡，v1.3 擴成 ⓪①②③＋④ 觀察；自動跑、不過就不打）**

```text
⓪ 設備在不在 USB  lsusb（按 usb_id）；真不在 → 才用智能插座斷電重連＋等重新枚舉（沒配插座就記 skipped）
① 固件（先問該不該查）  隊列有任務→跳過；設備指紋自上次確認沒變→跳過；跑腳本：退出碼 0=在／2=busy（設備被佔用，不攔不斷電）／3=absent（真的不在）
② 隊列  lpstat -p 判停用→自動 cupsenable 並複檢；另外查有沒有 job-state=stopped/aborted 的死任務卡在隊裡→有就攔下新提交並說怎麼清
③ 才提交 lp ⓪①② 都過才入隊；任一不過 → 返回診斷、不入隊（不製造「已提交」的假成功）
④ 看結局  提交後讀 IPP job-state（不是看 lpstat -o 有沒有消失）：completed／canceled／aborted／stopped／真卡住。
   預設只報告、不取消、不重投；要自動救援（斷電重連＋重投一次）才 watch=auto
```

想手動跑這段（不打印）就調 `printer_preflight()`；確認設備沒問題、仍要硬提交用 `print_file(..., force=True)`。不需要固件的機型把 `firmware_script` 配成空字串，①自動跳過、⓪②照樣有用。

常用口訣表：

| 想做 | 工具 | 補充 |
|---|---|---|
| 看有哪些打印機、預設機、待打任務 | `list_printers()` | 無參；回「=== 打印機 ===」「=== 待打印隊列 ===」兩段；`lpstat` 缺失會明說 |
| 看某台機器的狀態/設備/是否收單 | `printer_status(printer="")` | `printer` 留空＝用預設機（個別→全域鏈）；拼 `lpstat -p <n> -l`＋`-v <n>`＋`-a <n>` 三段 |
| **打印出問題，先跑這個（全部唯讀）** | `printer_doctor(printer="")` | 設備指紋＋變化歷史 → 固件狀態記憶 → 上次任務的真實結局 → 隊列有沒有死任務 → 插座通電 → CUPS 日誌尾部。一次看清，不用每次從頭跑 SOP |
| 打印前只檢查不打印 | `printer_preflight(printer="")` | 跑 ⓪①②（會按需 cupsenable／灌固件，不斷電）；回 `✅ 打印前檢查通過` 或 `❌ 未通過`＋逐條根因 |
| 查/控制打印機電源（智能插座） | `printer_power(action="status｜off｜on｜cycle", printer="", force=False)` | `cycle`＝斷電→上電→等重新枚舉→把固件記為「已丟」；**有任務在送紙時預設拒絕**（斷電必丟固件、必打斷打印），確認才 `force=True` |
| 把某文件送去打印 | `print_file(path, printer="", copies=1, page_range="", landscape=False, media="A4", force=False, watch="", chunk_pages=0, cooldown=20)` | **提交前自動跑 SOP**；`path` 須在 `allowed_paths` 內、副後綴须在 `ALLOWED_SUFFIXES`；`copies` 截 1~20；`page_range` 如 `"1-3"`；`watch`＝report（預設）／auto／off；**長文檔 `chunk_pages=1~2`＋`cooldown=20`**（這類機型連續送幾頁會停止接收數據）；提交後按 watch 報告結局 |
| 盯某條任務的真實結局（唯讀） | `printer_watch(printer="", job_id="", stall_seconds=0, total=0)` | `job_id` 留空＝最近一次提交的那條；读 `job-state`／`job-state-reasons`／纸张计数；出错时附该任务的 CUPS 日志原文 |
| 撤單 / 清空某台隊列 | `cancel_jobs(job_id="", printer="")` | 有 `job_id`→`cancel <id>`；否則取 `printer`（留空=預設）→`cancel -a <n>`；回 ✅/❌ 一句話 |

- **參數口訣**：`print_file` 只有 `path` 是硬要求；其餘皆有預設，按需才給。`cancel_jobs` 二選一（`job_id` 或 `printer`）。
- **白名單兩層**（`print_file` 專屬護欄，由 `_check_path` 執行）：
  - **目錄**：檔案 resolve 後的 realpath 須落在 `allowed_paths` 某一項之內（或即該目錄本身）。
  - **類型**：副後綴不在 `ALLOWED_SUFFIXES` 直接拒。
- **一句口訣**：不出紙／打一半停 → 先 `printer_doctor`（唯讀看清哪一層）；要动手恢复 → `printer_preflight` 或 `printer_power cycle`；看機看隊 → `list_printers`；看單機狀態 → `printer_status`；送打印 → `print_file`（長文檔加 `chunk_pages`）；追結局 → `printer_watch`；撤單清隊 → `cancel_jobs`。

---

## 8. 除錯手冊（本機實踩 ＋ 常見坑）

這段收錄本參考機實裝真正遇到的硬問題（症狀→根因→修法→如何核對修好）＋若干通用坑。核心特徵：命令層（`lp/lpstat`）可能都好，問題藏在**固件／隊列狀態／daemon／白名單／任務結局判定**這幾層。新設備遇到「打了不出紙」「no response from daemon」時，照 §8.1、§8.2 對照最省時間——**插件提交前會自動做 §7 那輪檢查**，所以這段同時是「插件為什麼攔你」的說明書。**v1.3 那四類反直覺的毛病（重複打印／打印不完全／找不到設備／每次從頭檢查）見 §8.4 與 [`docs/v1.3.md`](docs/v1.3.md)。**

### 8.1 Bug①：LJ1020 斷電即失內置固件（連帶：隊列被 CUPS 停用）→ 打了不出紙（此機型致命，必修）

- **症狀**：任務能入隊（`lpstat -o` 看得到）、CUPS 不報致命錯，但**打印機燈閃半天不吐紙**；關機/重插 USB 後尤甚。**同一根因的第二張骨牌**：斷電/拔線會讓 CUPS 把該隊列標成 disabled（`lpstat -p` 顯示 `Unplugged or turned off`／「開始被禁用」）——這時就算固件灌好了，任務也只在隊列裡不動。2026-11-12 實測兩張骨牌同時倒下。
- **根因**：LJ1020 的列印晶片**無自帶 flash**，開機要靠主機灌入 `sihp1020.dl`（約 128 KB）；**一斷電即忘**（關機、長睡、重插都算）。不是壞，是失憶。
- **修法（本機已落地）**：`/usr/local/sbin/hplj1020-firmware` 腳本——先探現狀（查 `FWVER`：走 CUPS usb backend 或 `usb_printerid /dev/usb/lp0`），**有才跳、沒才灌**；灌的路徑雙備：CUPS usb backend（帶 `DEVICE_URI`）或直 `cat` 到 `/dev/usb/lp0`。插件側 v1.1 起由 `DEFAULT_FIRMWARE_SCRIPT` 指向它、`_step_firmware()` 經 `sudo -n` 調用（需**免密 sudo**：sudoers 加 `<user> ALL=(root) NOPASSWD: /usr/local/sbin/hplj1020-firmware`），緊接 `_step_queue()` 查停用並 `cupsenable` 復原——兩步都在每次打印前自動跑。
- **如何核對修好**：調 `printer_preflight()`——回 `✅ 打印前檢查通過` ＋ `① 固件：firmware already loaded` ＋ `② 隊列：正常`；或手動 `sudo -n /usr/local/sbin/hplj1020-firmware` 看 `firmware already loaded`／`firmware load done`，再 `cupsenable <名>` 清掉停用。之後提一個小 PDF（第 6 步腳本即含此步），**看到紙出來**＝通。仍「閃燈不出」＝多半免密 sudo 未給／固件檔路徑不對。
- **新設備沒有這機型**：把 `firmware_script`（per-tool 配置）或 env `OCTOP_PRINTER_FIRMWARE_SCRIPT` 配成空字串，第①步即跳過；腳本檔不存在也只記 `skipped`，不報錯、也不會攔住打印。第②步（停用隊列）對所有機型都有用。

### 8.2 Bug②：`no response from daemon`／連不上 server（常見，快修）

- **症狀**：任一 `lpstat`／`lp` 回 `no response from daemon` 或連不上；甚至 `lpstat -p` 啥都沒。
- **根因**：**`cupsd` 沒在跑**——全新機未起、被停、或 crash。命令都在，只是後頭沒人接待。
- **修法**：`systemctl status cups`（找具體錯）→ `sudo systemctl restart cups` → 常駐 `sudo systemctl enable --now cups`；核對 `systemctl is-active cups`＝`active`，再試 `lpstat -p -d`。
- **如何核對修好**：`lpstat -p -d` 能列出打印機＋預設機（§2.4 那段）＝活。仍報＝照 status 往下挖。

### 8.3 其它常見坑

- **打印機名字 ≠ 型號**：`lpadmin -p hp1020` 的 `hp1020` 是**你在 CUPS 給它起的名字**（後續 `lp -d hp1020` 用它），不是廠商字串；Agent 傳 `printer=` 也是這個。新設備先 `list_printers()`／`lpstat -p -d` 確認到底叫什麼，別憑印象。
- **`lp` 的 `-d` 和 `-P` 別混**：`-d`＝**目的地（哪台機）**；`-P`＝**頁碼範圍（打哪些頁，如 `1-3`）**。本插件內部已正確組合（`lp -d <n> -n N -o media=M [-o landscape] [-P 1-3] <file>`）；若你自己手打 `lp` 指定打印機，記牢用 `-d`。
- **`不在允許打印的目錄內`／`不支持的文件類型`**：是插件白名單（`_check_path`）在做，非 CUPS 故障。處理：把檔案挪進白名單目錄（如 `~/Documents`）、或按需調 `allowed_paths` 參數（別盲目放寬全部）。
- **固件腳本免密 sudo**：`_step_firmware()` 跑的是 `sudo -n`（不問密碼）。**v1.1 起不再靜默**：rc≠0 判為 `fail`、直接攔下這次打印，並按輸出回「在 /etc/sudoers.d/ 加一行 `<user> ALL=(root) NOPASSWD: <腳本>`」。LJ1020 這種機需要：`<user> ALL=(root) NOPASSWD: /usr/local/sbin/hplj1020-firmware`。
- **PDF 不過濾／`filter failed`**：多半缺 `cups-filters`（ghostscript pdftopk 鏈）。裝上重試；仍錯看日誌的具體 filter 行。
- **`[not loaded]` 誤導**：`octop plugin list` 顯示的是 CLI 該進程視角，別當 server 狀態；以 `octop plugin reload`（回 `Reloaded N`）＋`octop agent reload <ID>`（回 `ok`）為準。
- **代碼改完忘了重載**：改了 `main.py` 要 `octop plugin reload`＋`octop agent reload <ID>`（不熱更）。
- **非 root 打印權限**：一般普通用戶即可 `lp`（走本地 socket）；若遇 `permission denied` 之類再考慮 `sudo lp …`（日常不必常 sudo）。
- **ipp-usb vs 傳統 usb backend**：較新的打印機（2023 前後起）多講 IPP-over-USB，由 `ipp-usb` 套件驅動接手（本參考機亦已裝）；而 LJ1020 這類老機走傳統 `usb://`＋PPD（foo2zjs）。新設備若見一台新機「識得到但打不出」，先查是否要走 `ipp-usb`（而非硬套老式 usb backend）。

### 8.4 四類反直覺的毛病（v1.2→v1.3 修掉的；新設備若自己写看門狗，別重犯）

完整證據與時間戳見 [`docs/v1.3.md`](docs/v1.3.md)，這裡只留判讀要點：

| 症狀 | 根因（一句） | 怎麼核對 |
|---|---|---|
| 重複打印 | 「任務從 `lpstat -o` 消失＝被取走」這個前提不成立：送紙期間與印完之後它都在；據此判卡死就會取消＋重投 | 印完一張再看 `lpstat -o`：仍在；真結局要看 `job-state`（`ipptool -tv ipp://localhost:631/jobs/<n>`） |
| 打印不完全（打幾頁就停） | ① 自身把電斷了（① 步去搶被任務佔用的設備 → 腳本說 not found → 斷電重連 → 正在印的那條被打斷，且 LJ1020 斷電必丟固件）；② 這類機連續送若干頁會**停止接收數據**（無 USB 掉線、非 autosuspend、非濾鏡慢） | `grep -i disconnect` 內核日誌：若每次掉線都對應自己的斷電，就不是設備自己掉；密集頁的數據量明顯更大；解法＝分段投＋段間冷卻 |
| 「找不到設備」但 lsusb 看得到 | 固件腳本只有一條「搶設備讀 FWVER」的路，搶不到就說 not found——**busy ≠ absent**，要分開（v2 腳本退出碼 2/3） | 同時跑 `lsusb -d <vid:pid>` 與固件腳本，比較輸出與退出碼 |
| 每次都要從頭檢查 | 沒有狀態記憶；且發行版自帶的 `85-hplj10xx.rules` 引用的 helper 不存在＝空轉，固件永遠不會自己回來 | `ls /usr/lib/udev/ \| grep hplj`（多半沒有）；裝 `system/` 兩件後，斷電重連不需人管 |

- **順帶一條**：結構壞掉的 PDF／PS 會讓濾鏡直接失敗（`universal filter failed`、`Sent 0 bytes`），任務「立刻停住」看起來像設備故障——先查 `printer_doctor` 的日誌段，再怪設備。
- **不要試圖降分辨率省數據**：foo2zjs 只接受 600/1200（`-r300` 回 `Illegal resolution 300x300`）。

---

## 9. 回滾／升級注意

- **回滾（不用了）**：刪 `~/.octop/plugins/printer-cups/` 整個目錄 → `octop plugin reload`＋`octop agent reload <ID>`（讓它從運行時消失）；可選清掉 `~/.octop/env` 的 `OCTOP_PRINTER_NAME=…` 那行。
  - **注意：這只卸「octop 插件」，不動 CUPS 本體**（`lp/lpstat/cancel` 還在、打印機註冊還在）——插件與系統打印子系統是**解耦**兩層。若要連 CUPS 一起收，另刪服務＋`lpadmin -x <n>` 移除打印機。
- **升級／修改插件**：覆蓋 `main.py`（清單一般不動；若版本或工具清單有變，`plugin.yaml` 一併覆蓋）→ 兩步重載 → 再跑一次 `printer-cups-verify-all.py` 確認仍全綠。代碼變更**不會自動熱更**。
- **v1.1.0 → v1.3.0（2026-12-09：以任務結局為準 ＋ 不再擅自動手的看門狗）**：判定改讀 IPP `job-state`（`ipptool`），不再用「任務是否還在 `lpstat -o`」猜完成與卡死；真卡住**預設不取消、不重投**（`watch=report`），要自動救援才 `watch=auto`；① 固件步帶**設備指紋狀態記憶**（`~/.octop/printer-cups/state.json`），同一指紋不重複探測，搶不到設備只報 `busy`（不攔單、不斷電）；新增 ⓪ `_step_device`（`lsusb` 判在不在，真不在才用插座斷電重連）與 `_step_dead_job`（隊裡有 `job-state=stopped/aborted` 的死任務就攔下新提交）；新增 3 個工具 `printer_power`／`printer_watch`／`printer_doctor`；新增 `chunk_pages`＋`cooldown`（長文檔分段）。新增配套 `system/`（固件腳本 v2 ＋ udev 自動灌固件 ＋ 一键安裝）。升級＝覆蓋 `plugin.yaml`＋`main.py` → **重啟 octop 服務**（`plugin reload` 只重掃磁碟，運行中的 server 仍用舊碼）→ 跑 `printer-cups-v13-test.py`（**9 項，不費紙**）＋ `printer-cups-sop-regression.py`（**6 項**）＋ `printer-cups-verify-all.py`（**10 項**）。行為變更提醒：`print_file` 的 `watch` 預設為 `report`（v1.2 的自動重投需要顯式 `watch=auto`）；`printer_power(action="cycle")` 在有任務送紙時預設拒絕。
- **v1.0.0 → v1.1.0（打印前 SOP）**：新增第 5 個工具 `printer_preflight`；`print_file` 多一個 `force` 參數；常量 `FIRMWARE_SCRIPT` 更名為 `DEFAULT_FIRMWARE_SCRIPT`（新增 per-tool `firmware_script`／env `OCTOP_PRINTER_FIRMWARE_SCRIPT` 兩層覆蓋）；固件失敗由「靜默略過」改為「攔單＋報根因」；新增 `_step_queue()` 自動 `cupsenable`（`cupsenable` 屬 `cups-client`，裝 CUPS 時一般已在）。升級＝覆蓋 `plugin.yaml`＋`main.py` → 兩步重載 → 跑 `printer-cups-verify-all.py`（**10 項**）＋ `printer-cups-sop-regression.py`（**6 項**）。舊調用完全相容：`print_file(path, printer=…)` 用法不變，只是多了一層保護。
- **CUPS／系統層升級**：`cups` 套件升版（`apt upgrade`）**不影響插件**（對外 `lp/lpstat/cancel` 介面穩定）；若動大版（或換 usb backend／驅動），建議重跑第 6 步腳本兜底。
- **換機器時**：**CUPS 側要重做**（安裝＋`lpadmin` 重新註冊那台）；**插件側**只需把 `~/.octop/plugins/printer-cups/` 拷過去＋校對 `~/.octop/env` 的 `OCTOP_PRINTER_NAME` 指向新機正確名字，再兩步重載即可。

---

## 附錄 A：檔案與路徑速查

| 項目 | 路徑／值 | 說明 |
|---|---|---|
| CUPS 客戶端命令 | `/usr/bin/lp`、`/usr/bin/lpstat`、`/usr/bin/cancel`、`/usr/sbin/cupsenable` | 前三條來自 `cups-bd`；`cupsenable` 來自 `cups-client`（v1.1 起用於隊列自動恢復，插件會按絕對路徑找） |
| CUPS 服務（daemon） | systemd unit：`cups` | `systemctl is-active cups` 應回 `active` |
| 打印機名（本參考機） | `hp1020` | Agent 調工具時用的名字（`lp -d hp1020`） |
| 設備 URI（參考機） | `usb://HP/LaserJet%201020?serial=S44PJCF` | `lpadmin -v` 註冊值；`lpstat -v` 可查 |
| PPD（參考機） | `/etc/cups/ppd/hp1020.ppd` | 註冊時由 CUPS 落盤（約 24 KB） |
| foo2zjs 固件檔（參考機） | `/var/lib/foo2zjs/firmware/sihp1020.dl`（128431 B） | LJ1020 要灌的固件；斷電即失 |
| 固件灌載腳本（參考機） | `/usr/local/sbin/hplj1020-firmware` | `main.py` 的 `DEFAULT_FIRMWARE_SCRIPT` 指向它（可被 `firmware_script`／env 覆蓋）；打印前經 `sudo -n`（需免密 sudo） |
| 插件目錄 | `~/.octop/plugins/printer-cups/` | octop 插件根 |
| 插件清單 | `~/.octop/plugins/printer-cups/plugin.yaml` | 7 行元資料 |
| 插件實現 | `~/.octop/plugins/printer-cups/main.py` | 1330 行、8 個打印工具＋打印前 SOP＋任務結局判定 |
| 全域預設機 env | `~/.octop/env` | 那一行 `OCTOP_PRINTER_NAME=hp1020`（回退值） |
| 內建允許打印目錄 | `~/Documents : ~/Downloads : /srv/octop/print : /tmp/octop-print` | `main.py` 的 `DEFAULT_ALLOWED_PATHS`；`allowed_paths` 參數可覆蓋 |
| 本指引 | 本倉庫 `README.md` | 你正在看的這份 |
| 驗證腳本 | 本倉庫 `scripts/printer-cups-verify-all.py`、`scripts/printer-cups-sop-regression.py`、`scripts/printer-cups-v13-test.py` | 前者＝第 6 步一條龍全綠（10 項，會真出一張紙）；中者＝打印前 SOP 規則回歸（6 項，不費紙）；後者＝v1.3 行為回歸（9 項，不費紙） |
| 系統側根治 | 本倉庫 `system/` | 固件腳本 v2（busy／absent 分開）＋ udev 自動灌固件 ＋ 一键安裝器——「找不到設備／每次重灌」就是靠這一段消掉 |

## 附錄 B：最小冒煙（一行命令快速確認 CUPS 活著）

不想一上來就跑全套？先這一條確認 CUPS（daemon＋客戶端＋預設機）本體在位：

```bash
lpstat -p -d && echo "CUPS OK"
```

打出打印機列表＋系統預設機，再接一行 `CUPS OK`＝鏈沒壞。要進一步確認整份 octop 插件（那 8 個工具、真實入隊打印）端到端，再跑第 6 步的 `printer-cups-verify-all.py`。

---

## 授權與致謝

- **CUPS** 本體為 **GPL-2.0-or-later**（見 OpenPrinting 官方倉庫）。本指引與插件程式碼僅為接入用途；HP LaserJet 1020 走 **foo2zjs** 驅動（GPL），隨包固件 `sihp1020.dl` 屬 HP。若要把這些隨你的產品分發給第三方，請自行評估 copyleft 條款。
- 本倉庫的插件程式碼（`plugin/`、`scripts/`）可自由取用於你的 Octop 實例。
