#!/usr/bin/env bash
# 一次性装上「系统侧」那三件根治措施（需要 root：sudo bash 本文件）
#
#   ① 固件脚本 v2 → /usr/local/sbin/hplj1020-firmware（同路径覆盖，sudoers 里的免密规则照旧有效）
#      —— 它不再把「设备被任务占着」谎报成「找不到设备」；退出码 0/2/3 分别表示
#         在/busy/不在，插件按这个分别处理，绝不会再因为一句 not found 就把正在打印的机器断电。
#   ② udev 规则 → /etc/udev/rules.d/99-hplj1020-firmware.rules
#      —— 设备一出现就自动灌固件。断电、重插 USB、开机之后固件自己回来，
#         「找不到设备 / 每次都要重灌」到此为止。
#   ③ （可选）CUPS 队列出错后不再整条卡住：--with-cups-retry
#
# 用法：
#   sudo bash generated/install-printer-system-fixes.sh
#   sudo bash generated/install-printer-system-fixes.sh --with-cups-retry
#
# 它只装文件、重载 udev、跑一次自检；不改打印机名、不动队列配置（除非加 --with-cups-retry）。
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SRC_FW="$HERE/hplj1020-firmware-v2.sh"
SRC_RULE="$HERE/99-hplj1020-firmware.rules"
DST_FW="/usr/local/sbin/hplj1020-firmware"
DST_RULE="/etc/udev/rules.d/99-hplj1020-firmware.rules"
PRINTER="${OCTOP_PRINTER_NAME:-hp1020}"

[ "$(id -u)" = "0" ] || { echo "请用 root 跑：sudo bash $0"; exit 1; }
for f in "$SRC_FW" "$SRC_RULE"; do
    [ -r "$f" ] || { echo "缺文件：$f（这个脚本要和 hplj1020-firmware-v2.sh、99-hplj1020-firmware.rules 放在同一个目录）"; exit 1; }
done

echo "① 固件脚本 → $DST_FW"
if [ -e "$DST_FW" ]; then
    cp -a "$DST_FW" "$DST_FW.v1.bak.$(date +%Y%m%d%H%M)"
    echo "   旧版已备份为 $DST_FW.v1.bak.*"
fi
install -m 0755 "$SRC_FW" "$DST_FW"

echo "② udev 规则 → $DST_RULE"
if [ -e "$DST_RULE" ]; then
    cp -a "$DST_RULE" "$DST_RULE.bak.$(date +%Y%m%d%H%M)"
    echo "   旧版已备份"
fi
install -m 0644 "$SRC_RULE" "$DST_RULE"
udevadm control --reload
echo "   udev 已重载"

echo
echo "自检 A：直接跑一次脚本（现在设备空闲，应回 firmware already loaded / 退出码 0）"
set +e
"$DST_FW"; rc=$?
set -e
echo "   退出码=$rc（0=固件在 2=busy 设备在但抢不到 3=不在 1=其他失败）"

echo
echo "自检 B：确认 sudoers 免密还指向这个路径（插件要用 sudo -n 调它）"
if sudo -n -l -U "$(stat -c %U "${HOME}")" "$DST_FW" >/dev/null 2>&1; then
    echo "   ✅ 免密可用"
else
    U="$(logname 2>/dev/null || true)"
    echo "   ⚠️ 如果插件调它时要密码，请加这一行（把 <用户> 换成跑 octop 的账号）："
    echo "      echo '<user> ALL=(root) NOPASSWD: $DST_FW' | sudo tee /etc/sudoers.d/printer-cups"
fi

if [ "${1:-}" = "--with-cups-retry" ]; then
    echo
    echo "③ 队列出错后的策略 → retry（CUPS 默认 stop-job：出错就把这条停住，后面全排在后面）"
    lpadmin -p "$PRINTER" -o error-policy=retry -o retry-interval=20 -o retry-time-limit=300 \
        && echo "   ✅ 已设置（$PRINTER）" || echo "   ❌ 设置失败（打印机名对不对？lpstat -p）"
    echo "   回滚：lpadmin -p $PRINTER -R"
fi

echo
echo "全部装好后，做一次真验证（不用插拔线）："
echo "  1) 用插座断电 10 秒再上电（或 sudo udevadm trigger --action=add --subsystem-match=usb）"
echo "  2) 等 15 秒，跑：$DST_FW"
echo "     应该回 'firmware already loaded'——说明 udev 已经自己灌过了，人不用再管。"
echo "  3) 打印一份，看插件的 printer_watch 是否如实报 job-state=completed。"
