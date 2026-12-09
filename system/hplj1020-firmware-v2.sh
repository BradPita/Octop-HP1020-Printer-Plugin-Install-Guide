#!/bin/sh
# hplj1020-firmware v2 —— HP LaserJet 1020 固件探测/加载
#
# 为什么要 v2（2026-12-09 实测）：
#   v1 只有一条路：lpinfo 找 URI + 直接占用设备读 FWVER。任务正在打印时必然抢不到设备，
#   于是 v1 回一句 "printer not found on USB"——插件把它当成「设备不响应」，断电重连，
#   而 LJ1020 一断电必丢固件：正在印的那条任务就是这么被废掉的（hp1020-130，11 页×2 份）。
#   v2 把「在不在」和「忙不忙」分开讲，并用退出码告诉调用方：
#     0 = 固件在（或这次成功灌上了）
#     2 = busy：设备在总线上，但现在抢不到（有任务在跑）——不是故障，别断电、别重灌
#     3 = absent：USB 总线上没有这台设备（供电/线的问题）
#     1 = 其他失败（缺固件文件、无权限、写入失败）
#   --udev 模式：设备刚出现时由 udev 调用（见 99-hplj1020.rules），自己重试几轮再放弃，
#   这样断电/重插/开机之后固件会自己回来，不用再靠人或插件去补。
set -u

VIDPID="03f0:2b17"
LOGTAG="hplj1020-firmware"
MODE=""
[ "${1:-}" = "--udev" ] && MODE="udev"

say() {
    echo "$1"
    logger -t "$LOGTAG" -- "$1" 2>/dev/null || true
}

find_fw() {
    for f in /var/lib/foo2zjs/firmware/sihp1020.dl \
             /usr/share/foo2zjs/firmware/sihp1020.dl \
             /lib/firmware/hp/sihp1020.dl; do
        [ -s "$f" ] && { echo "$f"; return 0; }
    done
    return 1
}

present() {
    # 0＝在总线上；1＝肯定不在（供电/线的问题）；2＝判断不了
    if command -v lsusb >/dev/null 2>&1; then
        lsusb -d "$VIDPID" >/dev/null 2>&1 && return 0 || return 1
    fi
    [ -e /dev/usb/lp0 ] && return 0
    return 2
}

# 只读探测：有没有 FWVER。两条路，能不动设备就不动设备。
probe_fwver() {
    if [ -e /dev/usb/lp0 ] && command -v usb_printerid >/dev/null 2>&1; then
        usb_printerid /dev/usb/lp0 2>/dev/null | grep -q 'FWVER:' && return 0
    fi
    /usr/lib/cups/backend/usb 2>&1 | grep -q 'FWVER:'
}

# 找 URI（v1 的办法，仍作为灌固件的一条路）
find_uri() {
    lpinfo -v 2>/dev/null | grep -oP 'usb://HP/LaserJet%201020\?serial=\w+' | head -1
}

load_fw() {
    fw="$1"
    # 1) 刚插上时 usblp 会短暂绑定，节点存在——这条路最不干扰别人
    if [ -e /dev/usb/lp0 ]; then
        cat "$fw" > /dev/usb/lp0 2>/dev/null && return 0
    fi
    # 2) CUPS 的 usb backend，带上 DEVICE_URI 就是给它下任务
    uri="$(find_uri)"
    if [ -n "$uri" ]; then
        DEVICE_URI="$uri" /usr/lib/cups/backend/usb 1 1 1 1 '' "$fw" >/dev/null 2>&1 && return 0
    fi
    return 1
}

FW="$(find_fw || true)"
if [ -z "$FW" ]; then
    say "missing firmware（找不到 sihp1020.dl，装 printer-driver-foo2zjs）"
    exit 1
fi

tries=1
[ "$MODE" = "udev" ] && tries=4   # 设备刚出现时给它一点时间（udev 事件别拖太久）

i=1
while [ "$i" -le "$tries" ]; do
    if probe_fwver; then
        say "firmware already loaded"
        exit 0
    fi
    p=0
    present || p=$?
    if [ "$p" = "2" ]; then
        say "printer not found on USB（lsusb 也看不到：供电/USB 的问题）"
        exit 3
    fi
    if load_fw "$FW"; then
        sleep 1
        if probe_fwver; then
            say "firmware load done（已回读确认）"
            exit 0
        fi
        say "firmware load done（写入成功，但没能回读到 FWVER——设备可能正忙）"
        exit 0
    fi
    if [ "$i" -lt "$tries" ]; then
        sleep 2
    fi
    i=$((i + 1))
done

# 到这里：设备在总线上，但谁都抢不到它
if present; then
    say "busy：设备在总线上但抢不到（有任务在送纸，或 usblp/CUPS 正占着）——不是缺固件，别断电"
    exit 2
fi
say "printer not found on USB"
exit 3
