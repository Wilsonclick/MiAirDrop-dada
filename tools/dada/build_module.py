#!/usr/bin/env python3
"""Build and package the Xiaomi 15 (dada, kernel 6.6) MiAirDrop KernelSU module.

Examples:
  python3 tools/dada/build_module.py \\
      --version 2026.12.13.1-6.6 \\
      --kmods out/kmods-dada-12.13.1 \\
      --blobs blobs \\
      --hotswap-tar

Required proprietary blob under --blobs (verified by SHA-256, never committed to git):
  peach/amss20.bin (or amss20.bin) — Samsung Galaxy S26 Ultra WLAN.GNG.2.0 firmware
"""
from pathlib import Path
import argparse
import hashlib
import os
import platform
import subprocess
import sys
import tarfile
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[2]
XOS = ROOT / "xos_bridge"
ENGINE = ROOT / "xos_engine"
MODULE = ROOT / "module"
API = "android35"

AMSS20_SHA256 = "71fc5c2eb2df048b6c4b494564cfbef730db879a3d8b4426c31ad23b5d448860"
FW_TOKEN = AMSS20_SHA256[:16]

XOS_SOURCES = ["session.cpp", "backend_android.cpp", "wonder_netlink.cpp", "wonder_codec.cpp", "binder_service.cpp"]

CHECK_VERSION_AWK = """$1 == "Packages:" { installed=1; next }
$1 == "Hidden" && $2 == "system" && $3 == "packages:" { exit }
installed && $1 ~ /^versionCode=/ {
    sub(/^versionCode=/, "", $1)
    supported=($1 ~ /^[0-9]+$/ && $1 + 0 >= minimum)
    exit
}
END { exit !supported }
"""

SEPOLICY_RULE = """allow platform_app_36 default_android_service service_manager find
allow kernel adb_data_file dir search
"""

CONFIG_SH = f"""MODID=miairdrop
FIRMWARE_PATH=/data/adb/modules/miairdrop/firmware/{FW_TOKEN}
FW_SHA256={AMSS20_SHA256}
FW_STATE=/metadata/miairdrop
STOCK_WLAN_KO=/vendor_dlkm/lib/modules/qca_cld3_peach_v2.ko
PACKAGE=com.miui.mishare.connectivity
MISHARE_MIN_VERSION_CODE=50404
INSTANCE=com.domestic.xoscomm.IDomesticXOsComm/default
STATE=$MODDIR/state
LOGDIR=$MODDIR/logs

disable_module() {{
    /data/adb/ksu/bin/ksud module disable "$MODID" 2>/dev/null || touch "$MODDIR/disable"
    sync
}}

set_temp_desc() {{
    if description=$(sed -n 's/^description=//p' "$MODDIR/module.prop" 2>/dev/null); then
        timeout 5 /data/adb/ksu/bin/ksud module config set --temp override.description "$description | $*" 2>/dev/null || true
    fi
}}

check_platform() {{
    [ "$(getprop ro.hardware)" = qcom ] || {{
        printf '%s\\n' 'Only Qualcomm platforms (ro.hardware=qcom) are supported.' >&2
        return 1
    }}
    uname -r | grep -Eq '^6[.]6[.][0-9]+([-+].*)?$' || {{
        printf '%s\\n' 'Only Linux 6.6.x kernels are supported.' >&2
        return 1
    }}
}}

fw_version_confirmed() {{
    if [ -r /data/adb/ksu/log/dmesg.log ] && grep -q 'Firmware build version *: *200c002e' /data/adb/ksu/log/dmesg.log 2>/dev/null; then
        return 0
    fi
    if dmesg 2>/dev/null | grep -q 'Firmware build version *: *200c002e'; then
        return 0
    fi
    if timeout 10 /system/bin/dumpsys wifi 2>/dev/null | grep -Eq 'WLAN[.]GNG[.]2[.]0|FW:2[.]0[.]0[.]1[.]46[.]17'; then
        return 0
    fi
    return 1
}}
"""

CUSTOMIZE_SH = """#!/system/bin/sh
[ "$KSU" = true ] || abort 'KernelSU is required.'
MODDIR=$MODPATH
. "$MODPATH/config.sh"
check_platform || abort 'Unsupported platform or kernel.'
/system/bin/dumpsys package "$PACKAGE" 2>/dev/null | awk -v minimum="$MISHARE_MIN_VERSION_CODE" -f "$MODPATH/check-version.awk" || abort 'Please install Xiaomi Share 5.4.4 or newer.'
set_perm_recursive "$MODPATH" 0 0 0755 0644
for script in post-fs-data.sh boot-completed.sh service.sh controller.sh action.sh; do
    set_perm "$MODPATH/$script" 0 0 0755
done
set_perm "$MODPATH/bin/xos_bridge" 0 0 0755
set_perm "$MODPATH/preinit/bin/fw_select" 0 0 0755
mkdir -p "$STATE"
set_perm_recursive "$MODPATH/state" 0 0 0700 0600
set_perm_recursive "$MODPATH/firmware" 0 0 0755 0644 u:object_r:firmware_file:s0
rm -f "$FW_STATE/pending" "$FW_STATE/skipped"
/system/bin/pm grant "$PACKAGE" android.permission.NETWORK_FACTORY || abort 'Failed to grant NETWORK_FACTORY to Xiaomi Share.'
ui_print 'MiAirDrop for Xiaomi 15 (dada, 6.6) installed. Reboot to activate.'
"""

POST_FS_DATA_SH = """#!/system/bin/sh
set -u
umask 077
MODDIR=${0%/*}
cd "$MODDIR" || exit 1
. ./config.sh

mkdir -p "$STATE"
if [ -f "$LOGDIR/controller.log" ]; then
    cp -f "$LOGDIR/controller.log" "$STATE/controller.prev.log" 2>/dev/null || true
fi
rm -rf "$LOGDIR"
mkdir -p "$LOGDIR" "$STATE"
chmod 700 "$LOGDIR" "$STATE"
rm -f "$STATE/attempted" "$STATE/source_ready" "$STATE/committed" "$STATE/status"
exec >"$LOGDIR/post-fs-data.log" 2>&1

boot=$(cat /proc/sys/kernel/random/boot_id 2>/dev/null || echo unknown)
if ! check_platform; then
    printf 'POST_FS_HARD_FAIL: unsupported platform/kernel\\n'
    disable_module
    exit 1
fi

for directory in /data /data/adb /data/adb/modules "$MODDIR" "$MODDIR/firmware" "$FIRMWARE_PATH" "$FIRMWARE_PATH/peach"; do
    if [ ! -d "$directory" ] || [ -L "$directory" ]; then
        printf 'POST_FS_HARD_FAIL: invalid dir %s\\n' "$directory"
        disable_module
        exit 1
    fi
done

image=$FIRMWARE_PATH/peach/amss20.bin
if [ ! -f "$image" ] || [ -L "$image" ]; then
    printf 'POST_FS_HARD_FAIL: missing firmware %s\\n' "$image"
    disable_module
    exit 1
fi
actual_sha=$(sha256sum "$image" 2>/dev/null | cut -d ' ' -f 1)
if [ "$actual_sha" != "$FW_SHA256" ]; then
    printf 'POST_FS_HARD_FAIL: firmware sha mismatch (%s)\\n' "$actual_sha"
    disable_module
    exit 1
fi

/system/bin/chcon -R u:object_r:firmware_file:s0 "$FIRMWARE_PATH" 2>/dev/null || chcon -R u:object_r:firmware_file:s0 "$FIRMWARE_PATH" || true

cur_fw_path=$(cat /sys/module/firmware_class/parameters/path 2>/dev/null || echo "")
if [ "$cur_fw_path" != "$FIRMWARE_PATH" ]; then
    printf 'POST_FS_SKIP: firmware_class.path=%s expected=%s\\n' "$cur_fw_path" "$FIRMWARE_PATH"
    exit 0
fi

printf '%s\\n' "$boot" >"$STATE/source_ready.new" && mv -f "$STATE/source_ready.new" "$STATE/source_ready"
printf '<6>MIAIRDROP_SOURCE_READY boot=%s\\n' "$boot" >/dev/kmsg 2>/dev/null || true
printf 'POST_FS_EXIT=0\\n'
sync
"""

BOOT_COMPLETED_SH = """#!/system/bin/sh
set -u
MODDIR=${0%/*}
. "$MODDIR/config.sh"
mkdir -p "$LOGDIR" "$STATE"
exec >>"$LOGDIR/boot-completed.log" 2>&1

boot=$(cat /proc/sys/kernel/random/boot_id 2>/dev/null || echo unknown)
if [ "$(getprop sys.boot_completed 2>/dev/null)" != 1 ]; then
    printf 'BOOT_COMPLETED_SKIP: sys.boot_completed != 1\\n'
    exit 0
fi

if [ -d /sys/module/wonder ]; then
    printf 'BOOT_COMPLETED_OK: wonder already live (soft reboot)\\n'
    printf '%s\\n' "$boot" >"$STATE/committed.new" && mv -f "$STATE/committed.new" "$STATE/committed"
    exit 0
fi

cur_fw_path=$(cat /sys/module/firmware_class/parameters/path 2>/dev/null || echo "")
if [ "$cur_fw_path" != "$FIRMWARE_PATH" ]; then
    printf 'BOOT_COMPLETED_SKIP: firmware_class.path=%s\\n' "$cur_fw_path"
    exit 0
fi

count=0
confirmed=0
while [ "$count" -lt 30 ]; do
    if fw_version_confirmed; then
        confirmed=1
        break
    fi
    count=$((count + 1))
    sleep 2
done

if reply=$(timeout 10 /system/bin/cmd wifi status 2>&1); then rc=0; else rc=$?; fi
printf '%s\\nWIFI_STATUS_EXIT=%s\\n' "$reply" "$rc"

if [ "$confirmed" != 1 ]; then
    printf 'BOOT_COMPLETED_UNCONFIRMED: target firmware not observed within 60s (module kept enabled)\\n'
    exit 0
fi

printf '%s\\n' "$boot" >"$STATE/committed.new" && mv -f "$STATE/committed.new" "$STATE/committed"
sync
printf 'BOOT_COMPLETED_EXIT=0\\n'
"""

SERVICE_SH = """#!/system/bin/sh
set -u
MODDIR=${0%/*}
umask 077
. "$MODDIR/config.sh"
mkdir -p "$LOGDIR" "$STATE"
/data/adb/ksu/bin/busybox nohup /data/adb/ksu/bin/busybox sh \\
    "$MODDIR/controller.sh" </dev/null >>"$LOGDIR/controller.log" 2>&1 &
"""

ACTION_SH = """#!/system/bin/sh
MODDIR=${0%/*}
. "$MODDIR/config.sh"

echo "=== MiAirDrop Xiaomi 15 (dada, 6.6) ==="
if [ -r "$STATE/status" ]; then
    echo "Status: $(cat "$STATE/status")"
else
    echo "Status: no record yet (reboot after installation)"
fi
echo "firmware_class.path: $(cat /sys/module/firmware_class/parameters/path 2>/dev/null || echo '<unreadable>')"
ini="$FIRMWARE_PATH/wlan/qca_cld/peach_v2/WCNSS_qcom_cfg.ini"
if [ -r "$ini" ] && grep -q '^dp_rx_buffer_size=4096$' "$ini" 2>/dev/null; then
    echo "RX buffer INI: dp_rx_buffer_size=4096 (active)"
else
    echo "RX buffer INI: stock default"
fi
if [ -d /sys/module/wonder ]; then
    echo "Wonder driver: loaded (wonder_enable=$(cat /proc/sys/net/wonder/wonder_enable 2>/dev/null || echo '?'))"
else
    echo "Wonder driver: not loaded"
fi
if [ -d /sys/module/qca_cld3_peach_v2 ]; then
    echo "WLAN driver: $(cat /sys/module/qca_cld3_peach_v2/initstate 2>/dev/null || echo '?'), MCC=$(cat /sys/module/qca_cld3_peach_v2/parameters/wonder_allow_mcc 2>/dev/null || echo 'stock'), AST=$(cat /sys/module/qca_cld3_peach_v2/parameters/wonder_ast_override 2>/dev/null || echo 'none') (count=$(cat /sys/module/qca_cld3_peach_v2/parameters/wonder_ast_overrides 2>/dev/null || echo '0')), RA=$(cat /sys/module/qca_cld3_peach_v2/parameters/wonder_rate_adaptation 2>/dev/null || echo 'none')"
else
    echo "WLAN driver: not loaded"
fi
echo "Binder service: $(/system/bin/service check "$INSTANCE" 2>&1)"
if [ -r "$LOGDIR/controller.log" ]; then
    echo "--- controller.log (last 10 lines) ---"
    tail -n 10 "$LOGDIR/controller.log"
fi
"""

CONTROLLER_SH = r"""#!/system/bin/sh
# Late-boot activation for Xiaomi 15 (dada, kernel 6.6) with 2026.12.13.1 AST-override kmods.
set -u
umask 077
MODDIR=${0%/*}
cd "$MODDIR" || exit 1
. ./config.sh

mkdir -p "$STATE" "$LOGDIR"
exec 9>"$STATE/lock"
flock -n 9 || exit 0

BOOT=$(cat /proc/sys/kernel/random/boot_id 2>/dev/null || echo unknown)
phase=PRECHECK
settings_saved=false
quiesced=false
activation_complete=false
original_retired=false
child=

status() {
    printf '%s phase=%s %s\n' "$(cat /proc/uptime)" "$phase" "$*"
    printf '%s\n' "$*" >"$STATE/status"
    set_temp_desc "$*"
}

android_limited() {
    android_limit=$1
    shift
    if reply=$(timeout "$android_limit" "$@" 2>&1 </dev/null); then rc=0; else rc=$?; fi
    [ -z "$reply" ] || printf '%s\n' "$reply"
    return "$rc"
}
android() { android_limited 25 "$@"; }

check_xos_service() {
    if service_reply=$(android_limited 5 /system/bin/service check "$INSTANCE"); then
        case "$service_reply" in
            *"Service $INSTANCE: found"*) return 0 ;;
            *"Service $INSTANCE: not found"*) return 1 ;;
        esac
    fi
    return 2
}

wait_for_dependency() {
    dependency_limit=$1
    dependency_message=$2
    dependency_timeout_message=$3
    shift 3
    status "$dependency_message"
    dependency_count=0
    while :; do
        if "$@"; then return 0; fi
        dependency_count=$((dependency_count + 1))
        if [ "$dependency_count" = 1 ]; then
            printf 'dependency_not_ready phase=%s limit=%s interval_seconds=2\n' "$phase" "$dependency_limit"
        fi
        if [ "$dependency_count" -ge "$dependency_limit" ]; then
            status "$dependency_timeout_message"
            return 1
        fi
        sleep 2
    done
}

preferences_available() {
    saved_wifi=$(timeout 5 /system/bin/settings get global wifi_on 2>/dev/null </dev/null) || return 1
    saved_scan=$(timeout 5 /system/bin/settings get global wifi_scan_always_enabled 2>/dev/null </dev/null) || return 1
    case "$saved_wifi" in 0|3|null) saved_wifi=0 ;; 1|2) saved_wifi=1 ;; *) return 1 ;; esac
    case "$saved_scan" in 0|null) saved_scan=0 ;; 1) : ;; *) return 1 ;; esac
    case "$(getprop init.svc.vendor.wifi_hal_legacy)" in
        running|restarting) saved_hal=running ;; *) saved_hal=stopped ;;
    esac
    case "$(getprop init.svc.wpa_supplicant)" in
        running|restarting) saved_wpa=running ;; *) saved_wpa=stopped ;;
    esac
}

boot_ready() { [ "$(getprop sys.boot_completed 2>/dev/null)" = 1 ]; }
stock_ready() { [ "$(cat /sys/module/qca_cld3_peach_v2/initstate 2>/dev/null)" = live ]; }
wlan_idle_for_unload() {
    [ "$(cat /sys/module/qca_cld3_peach_v2/initstate 2>/dev/null)" = live ] &&
    [ "$(cat /sys/module/qca_cld3_peach_v2/refcnt 2>/dev/null)" = 0 ] &&
    [ -z "$(ls /sys/module/qca_cld3_peach_v2/holders 2>/dev/null)" ]
}
firmware_commit_ready() {
    if [ -r "$STATE/committed" ] && [ "$(cat "$STATE/committed" 2>/dev/null)" = "$BOOT" ]; then
        return 0
    fi
    fw_version_confirmed
}
service_manager_ready() {
    if check_xos_service; then
        existing_xos=true
        return 0
    else
        rc=$?
        if [ "$rc" = 1 ]; then
            existing_xos=false
            return 0
        fi
        return 1
    fi
}
package_available() {
    package_dump=$(timeout 10 /system/bin/dumpsys package "$PACKAGE" 2>/dev/null </dev/null) || return 1
    [ -n "$package_dump" ]
}
wait_service() {
    count=0
    while [ "$(getprop "init.svc.$1")" != "$2" ]; do
        count=$((count + 1))
        [ "$count" -lt 25 ] || return 1
        sleep 1
    done
}

restore_preferences() {
    [ "$quiesced" = true ] || return 0
    if [ -r "$STATE/preferences" ]; then
        . "$STATE/preferences"
        if [ "$saved_hal" = running ]; then /system/bin/start vendor.wifi_hal_legacy; fi
        if [ "$saved_wpa" = running ]; then /system/bin/start wpa_supplicant; fi
        if [ "$saved_scan" = 1 ]; then scan_word=enabled; else scan_word=disabled; fi
        if [ "$saved_wifi" = 1 ]; then wifi_word=enabled; else wifi_word=disabled; fi
        android /system/bin/cmd wifi set-scan-always-available "$scan_word" || true
        android /system/bin/cmd wifi set-wifi-enabled "$wifi_word" || true
    fi
    quiesced=false
}

cleanup_before_exit() {
    rm -f "$FW_STATE/pending"
    if [ "$quiesced" = true ] && [ "$settings_saved" = true ]; then
        if [ "$original_retired" = true ] && [ ! -d /sys/module/qca_cld3_peach_v2 ] && [ -r "$STOCK_WLAN_KO" ]; then
            /system/bin/insmod "$STOCK_WLAN_KO" 2>/dev/null || true
            original_retired=false
        fi
        if [ -d /sys/module/qca_cld3_peach_v2 ] &&
           [ "$(cat /sys/module/qca_cld3_peach_v2/initstate 2>/dev/null)" = live ]; then
            restore_preferences || true
        fi
    fi
    rm -f "$STATE/preferences" "$STATE/preferences.new"
}

die_soft() {
    status "Not activated this boot: $* (module kept enabled; reboot to retry)"
    cleanup_before_exit
    exit 1
}

die_hard() {
    cleanup_before_exit
    disable_module
    status "Module disabled: $*"
    exit 1
}

on_signal() {
    if [ "$activation_complete" = true ]; then
        exit 0
    fi
    cleanup_before_exit
    exit 0
}
trap on_signal HUP INT TERM

INI_REL=wlan/qca_cld/peach_v2/WCNSS_qcom_cfg.ini
make_ini() {
    src=/vendor/firmware/$INI_REL
    dst=$FIRMWARE_PATH/$INI_REL
    rm -f "$dst" "$dst.tmp"
    [ -r "$src" ] || return 1
    mkdir -p "${dst%/*}" || return 1
    added=0
    while IFS= read -r line || [ -n "$line" ]; do
        case "$line" in
            dp_rx_buffer_size=*) continue ;;
            END)
                if [ "$added" = 0 ]; then
                    printf 'dp_rx_buffer_size=4096\n'
                    added=1
                fi
                ;;
        esac
        printf '%s\n' "$line"
    done <"$src" >"$dst.tmp" || return 1
    if [ "$added" = 0 ]; then
        printf 'dp_rx_buffer_size=4096\n' >>"$dst.tmp"
    fi
    chmod 0755 "$FIRMWARE_PATH/wlan" "$FIRMWARE_PATH/wlan/qca_cld" "${dst%/*}"
    chmod 0644 "$dst.tmp"
    /system/bin/chcon -R u:object_r:firmware_file:s0 "$FIRMWARE_PATH/wlan" && mv -f "$dst.tmp" "$dst"
}

[ "$(id -u)" = 0 ] || exit 1

phase=WAIT_BOOT
wait_for_dependency 150 'Waiting for boot_completed…' 'Timed out waiting for boot_completed.' boot_ready || die_soft 'boot_completed timeout'

phase=CHECK_PLATFORM
check_platform || die_hard 'Platform or kernel is no longer Qualcomm 6.6.x; rebuild required.'

phase=WAIT_SERVICE_MANAGER
wait_for_dependency 45 'Waiting for ServiceManager…' 'ServiceManager check timed out.' service_manager_ready || die_soft 'ServiceManager timeout'

phase=CHECK_EXISTING_BINDER
if [ "$existing_xos" = true ]; then
    rm -f "$FW_STATE/pending" "$FW_STATE/skipped"
    if [ -d /sys/module/wonder ]; then
        status 'Ready: MiAirDrop 6.6 AST driver + engine (existing session kept).'
    else
        status 'Another XOS service is already running; skipped.'
    fi
    exit 0
fi

if [ -r "$STATE/attempted" ] && [ "$(cat "$STATE/attempted" 2>/dev/null)" = "$BOOT" ]; then
    printf 'already attempted in this boot (%s), skipping\n' "$BOOT"
    exit 0
fi

if [ -d /sys/module/wonder ]; then
    die_soft 'wonder module already loaded without active XOS service; full reboot needed'
fi

phase=VERIFY_FIRMWARE
cur_fw_path=$(cat /sys/module/firmware_class/parameters/path 2>/dev/null || echo "")
if [ "$cur_fw_path" != "$FIRMWARE_PATH" ]; then
    if [ -e "$FW_STATE/skipped" ]; then
        rm -f "$FW_STATE/skipped"
        die_hard 'Previous boot did not finish loading; stock firmware in use. Re-enable and reboot to retry.'
    fi
    die_soft "preinit firmware path not active (got: $cur_fw_path)"
fi
rm -f "$FW_STATE/skipped"
[ -s "$FIRMWARE_PATH/peach/amss20.bin" ] || die_hard 'Missing amss20.bin; reinstall module.'

phase=WAIT_STOCK_WLAN
wait_for_dependency 60 'Waiting for stock WLAN driver…' 'Stock WLAN driver did not initialize.' stock_ready || die_soft 'stock WLAN not ready'

phase=WAIT_FIRMWARE_COMMIT
wait_for_dependency 90 'Confirming target WLAN firmware…' 'Target WLAN firmware not observed (Wi-Fi off at boot?).' firmware_commit_ready || die_soft 'target firmware unconfirmed'

phase=WAIT_MISHARE_PACKAGE
wait_for_dependency 60 'Reading Xiaomi Share package info…' 'Timed out reading Xiaomi Share package.' package_available || die_soft 'MiShare package timeout'

phase=CHECK_MISHARE_VERSION
if ! printf '%s\n' "$package_dump" | awk -v minimum="$MISHARE_MIN_VERSION_CODE" -f "$MODDIR/check-version.awk"; then
    die_soft 'Xiaomi Share is older than 5.4.4'
fi

phase=NETWORK_FACTORY
permission=android.permission.NETWORK_FACTORY
if ! printf '%s\n' "$package_dump" | grep -Fq "$permission: granted=true"; then
    android /system/bin/pm grant "$PACKAGE" "$permission" || true
    package_dump=$(timeout 10 /system/bin/dumpsys package "$PACKAGE" 2>/dev/null </dev/null || true)
    if ! printf '%s\n' "$package_dump" | grep -Fq "$permission: granted=true"; then
        die_soft 'Xiaomi Share lacks NETWORK_FACTORY permission'
    fi
fi

phase=WAIT_ANDROID_SETTINGS
wait_for_dependency 60 'Reading Wi-Fi preferences…' 'Timed out reading Wi-Fi preferences.' preferences_available || die_soft 'Wi-Fi settings timeout'

phase=SNAPSHOT_PREFERENCES
printf 'saved_wifi=%s\nsaved_scan=%s\nsaved_hal=%s\nsaved_wpa=%s\n' \
    "$saved_wifi" "$saved_scan" "$saved_hal" "$saved_wpa" >"$STATE/preferences.new"
mv -f "$STATE/preferences.new" "$STATE/preferences"
settings_saved=true
printf '%s\n' "$BOOT" >"$STATE/attempted"
sync

phase=PREPARE_INI
if make_ini; then
    printf 'INI: %s written with dp_rx_buffer_size=4096\n' "$INI_REL"
else
    rm -f "$FIRMWARE_PATH/$INI_REL" "$FIRMWARE_PATH/$INI_REL.tmp"
    printf 'INI: stock %s not readable, using stock default\n' "$INI_REL"
fi

phase=QUIET_WLAN
status 'Switching to Wonder 6.6 AST WLAN driver…'
quiesced=true
android /system/bin/am force-stop "$PACKAGE" || true
android /system/bin/cmd wifi set-scan-always-available disabled || true
android /system/bin/cmd wifi set-wifi-enabled disabled || true
/system/bin/stop wpa_supplicant
/system/bin/stop vendor.wifi_hal_legacy
wait_service wpa_supplicant stopped || die_soft 'wpa_supplicant stop timeout'
wait_service vendor.wifi_hal_legacy stopped || die_soft 'Wi-Fi HAL stop timeout'

ref_wait=0
while ! wlan_idle_for_unload; do
    ref_wait=$((ref_wait + 1))
    if [ "$ref_wait" -ge 20 ]; then
        printf 'refcnt=%s holders=%s\n' \
            "$(cat /sys/module/qca_cld3_peach_v2/refcnt 2>/dev/null || echo '?')" \
            "$(ls /sys/module/qca_cld3_peach_v2/holders 2>/dev/null || echo '')"
        die_soft 'stock WLAN driver busy'
    fi
    sleep 1
done

phase=UNLOAD_STOCK
rm_try=0
while [ -d /sys/module/qca_cld3_peach_v2 ]; do
    if /system/bin/rmmod qca_cld3_peach_v2; then
        break
    fi
    rm_try=$((rm_try + 1))
    [ "$rm_try" -lt 3 ] || die_soft 'failed to unload stock WLAN driver'
    sleep 1
done
original_retired=true
wait_rm=0
while [ -d /sys/module/qca_cld3_peach_v2 ]; do
    wait_rm=$((wait_rm + 1))
    [ "$wait_rm" -lt 10 ] || die_soft 'timed out waiting for stock WLAN unload'
    sleep 1
done

phase=LOAD_PROVIDER
if ! /system/bin/insmod "$MODDIR/kmod/qca_cld3_peach_v2.ko" \
        prealloc_disabled=1 qdf_log_dump_at_kernel_enable=1 \
        wonder_allow_mcc=1 wonder_ast_override=1; then
    /system/bin/insmod "$STOCK_WLAN_KO" || true
    original_retired=false
    die_hard 'Candidate WLAN driver does not match this system (OTA update?); stock driver restored.'
fi
[ "$(cat /sys/module/qca_cld3_peach_v2/parameters/wonder_allow_mcc 2>/dev/null)" = Y ] || die_soft 'wonder_allow_mcc not active'
[ "$(cat /sys/module/qca_cld3_peach_v2/parameters/wonder_ast_override 2>/dev/null)" = Y ] || die_soft 'wonder_ast_override not active'
[ "$(cat /sys/module/qca_cld3_peach_v2/initstate 2>/dev/null)" = live ] || die_soft 'candidate WLAN not live'

count=0
while [ ! -d /sys/class/net/wlan0 ]; do
    count=$((count + 1))
    [ "$count" -lt 30 ] || die_soft 'wlan0 not created'
    sleep 1
done

phase=WAIT_ORDINARY_WLAN
/system/bin/start vendor.wifi_hal_legacy
/system/bin/start wpa_supplicant
android /system/bin/cmd wifi set-wifi-enabled enabled || true
count=0
while :; do
    flags=$(cat /sys/class/net/wlan0/flags 2>/dev/null || echo 0)
    if [ "$((flags & 1))" = 1 ]; then break; fi
    count=$((count + 1))
    [ "$count" -lt 60 ] || die_soft 'wlan0 IFF_UP timeout'
    sleep 1
done

phase=LOAD_CONSUMER
if ! /system/bin/insmod "$MODDIR/kmod/wonder.ko" physical_name=wondertap0; then
    die_soft 'failed to load wonder.ko'
fi
count=0
while [ ! -w /proc/sys/net/wonder/wonder_enable ]; do
    count=$((count + 1))
    [ "$count" -lt 15 ] || die_soft 'wonder_enable sysctl not created'
    sleep 1
done
printf '1\n' >/proc/sys/net/wonder/wonder_enable || die_soft 'failed to write wonder_enable=1'
[ "$(cat /proc/sys/net/wonder/wonder_enable 2>/dev/null)" = 1 ] || die_soft 'wonder_enable not 1'

phase=PROBE_ENGINE
"$MODDIR/bin/xos_bridge" --probe builtin || die_soft 'xos_bridge probe failed'

phase=RESTORE_PREFERENCES
restore_preferences

phase=PUBLISH_BINDER
"$MODDIR/bin/xos_bridge" --serve builtin &
child=$!
count=0
while :; do
    kill -0 "$child" 2>/dev/null || die_soft 'xos_bridge exited immediately'
    if check_xos_service; then break; fi
    count=$((count + 1))
    [ "$count" -lt 25 ] || {
        kill "$child" 2>/dev/null || true
        die_soft 'XOS Binder registration timeout'
    }
    sleep 1
done

rm -f "$STATE/preferences" "$FW_STATE/pending"
sync
phase=READY
activation_complete=true
status 'Ready: MiAirDrop 6.6 AST driver + engine (5 GHz coexistence enabled).'

if wait "$child"; then child_rc=0; else child_rc=$?; fi
if [ -n "$(getprop sys.powerctl 2>/dev/null)" ]; then
    exit 0
fi
phase=BACKEND_EXITED
printf 'backend_exit=%s\n' "$child_rc"
status "XOS service exited (code=$child_rc); kept enabled for next reboot."
exit 0
"""

EXEC_FILES = {
    "post-fs-data.sh",
    "boot-completed.sh",
    "service.sh",
    "controller.sh",
    "action.sh",
    "bin/xos_bridge",
    "preinit/bin/fw_select",
}


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def find_ndk(explicit: str | None) -> Path:
    candidates = [explicit, os.environ.get("ANDROID_NDK_HOME")]
    sdk_roots = [
        os.environ.get("ANDROID_HOME"),
        os.environ.get("ANDROID_SDK_ROOT"),
        Path.home() / "AppData/Local/Android/Sdk",
        Path.home() / "Library/Android/sdk",
        Path.home() / "Android/Sdk",
    ]
    for sdk in sdk_roots:
        if sdk and (Path(sdk) / "ndk").is_dir():
            versions = sorted(
                (Path(sdk) / "ndk").iterdir(),
                key=lambda p: [int(x) for x in p.name.split(".") if x.isdigit()],
            )
            candidates += versions[-1:]
    for c in candidates:
        if c and (Path(c) / "build/cmake/android.toolchain.cmake").is_file():
            return Path(c)
    sys.exit("Android NDK not found; pass --ndk or set ANDROID_NDK_HOME")


def toolchain_bin(ndk: Path) -> Path:
    host = {"Windows": "windows-x86_64", "Darwin": "darwin-x86_64", "Linux": "linux-x86_64"}[platform.system()]
    return ndk / "toolchains/llvm/prebuilt" / host / "bin"


def exe(bin_dir: Path, name: str) -> Path:
    return bin_dir / (f"{name}.exe" if platform.system() == "Windows" else name)


def build_xos_bridge(bin_dir: Path, work: Path, out: Path) -> None:
    obj_dir = work / "xos_engine"
    obj_dir.mkdir(parents=True, exist_ok=True)
    sources = (
        sorted((ENGINE / "owl").glob("*.c"))
        + [ENGINE / "radiotap/radiotap.c", ENGINE / "libev/ev.c"]
        + sorted((ENGINE / "android").glob("*.c"))
    )
    flags = [
        "-O2", "-Wall", "-fstack-protector-strong", f"-ffile-prefix-map={ENGINE}/=",
        "-D_GNU_SOURCE", "-D_BSD_SOURCE", "-include", "net/ethernet.h",
        f"-I{ENGINE}/owl", f"-I{ENGINE}/radiotap", f"-I{ENGINE}/libev", f"-I{ENGINE}/android",
        f"-I{ROOT}/kernel/wonder",
        "-DEV_STANDALONE=1", "-DEV_USE_EPOLL=1", "-DEV_USE_POLL=1", "-DEV_USE_SELECT=0",
        "-DEV_USE_INOTIFY=0", "-DEV_USE_SIGNALFD=0", "-DEV_USE_EVENTFD=1", "-DEV_USE_MONOTONIC=1",
        "-DEV_USE_CLOCK_SYSCALL=0", "-DEV_USE_NANOSLEEP=1", "-DEV_USE_LINUXAIO=0",
        "-DEV_USE_IOURING=0", "-DEV_USE_TIMERFD=0", "-DHAVE_CLOCK_GETTIME=1",
        "-Wno-comment", "-Wno-extern-initializer", "-Wno-unused-value", "-Wno-address-of-packed-member",
    ]
    objs = []
    for src in sources:
        obj = obj_dir / f"{src.parent.name}_{src.stem}.o"
        subprocess.run([str(exe(bin_dir, "clang")), f"--target=aarch64-linux-{API}", *flags, "-c", str(src), "-o", str(obj)], check=True)
        objs.append(str(obj))
    subprocess.run(
        [
            str(exe(bin_dir, "clang++")), f"--target=aarch64-linux-{API}", "-std=c++17", "-O2",
            "-Wall", "-Wextra", "-Werror", "-fstack-protector-strong", "-static-libstdc++",
            "-Wl,-z,relro,-z,now", f"-I{XOS}/include", f"-I{ENGINE}/android",
            *[str(XOS / s) for s in XOS_SOURCES], *objs,
            "-lbinder_ndk", "-llog", "-ldl", "-o", str(out),
        ],
        check=True,
    )
    subprocess.run([str(exe(bin_dir, "llvm-strip")), "--strip-all", str(out)], check=True)


def build_fw_select(bin_dir: Path, out: Path) -> None:
    subprocess.run(
        [
            str(exe(bin_dir, "clang")), f"--target=aarch64-linux-{API}", "-static", "-O2",
            "-Wall", "-Wextra", "-Werror", str(MODULE / "preinit/fw_select.c"), "-o", str(out),
        ],
        check=True,
    )
    subprocess.run([str(exe(bin_dir, "llvm-strip")), "--strip-all", str(out)], check=True)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--version", default="2026.12.13.1-6.6")
    ap.add_argument("--version-code", default="2026121301")
    ap.add_argument("--kmods", type=Path, default=ROOT / "out/kmods-dada")
    ap.add_argument("--blobs", type=Path, default=ROOT / "blobs", help="Directory containing peach/amss20.bin or amss20.bin")
    ap.add_argument("--ndk", default=None)
    ap.add_argument("--xos-bridge", type=Path, default=None, help="Optional prebuilt xos_bridge binary")
    ap.add_argument("--fw-select", type=Path, default=None, help="Optional prebuilt preinit fw_select binary")
    ap.add_argument("--fw-select-token-arg", action="store_true", help="Pass FW_TOKEN as first arg to custom fw_select")
    ap.add_argument("--out", type=Path, default=None)
    ap.add_argument("--hotswap-tar", action="store_true", help="Also emit standalone .ko hot-swap tar.gz")
    args = ap.parse_args()

    qca_ko = args.kmods / "qca_cld3_peach_v2.ko"
    wonder_ko = args.kmods / "wonder.ko"
    for p in (qca_ko, wonder_ko):
        if not p.is_file():
            sys.exit(f"Missing kernel module: {p}")

    amss_candidates = [args.blobs / "peach/amss20.bin", args.blobs / "amss20.bin"]
    amss_path = next((p for p in amss_candidates if p.is_file()), None)
    if not amss_path:
        sys.exit(f"Missing S26 Ultra amss20.bin under {args.blobs} (see blobs/README.md)")
    amss_bytes = amss_path.read_bytes()
    if sha256(amss_bytes) != AMSS20_SHA256:
        sys.exit(f"SHA-256 mismatch for {amss_path}: got {sha256(amss_bytes)}, expected {AMSS20_SHA256}")

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        bin_dir = None
        if not args.xos_bridge or not args.fw_select:
            bin_dir = toolchain_bin(find_ndk(args.ndk))

        if args.xos_bridge:
            xos_bytes = args.xos_bridge.read_bytes()
        else:
            xos_out = tmp / "xos_bridge"
            build_xos_bridge(bin_dir, tmp, xos_out)
            xos_bytes = xos_out.read_bytes()

        if args.fw_select:
            fw_sel_bytes = args.fw_select.read_bytes()
        else:
            fw_sel_out = tmp / "fw_select"
            build_fw_select(bin_dir, fw_sel_out)
            fw_sel_bytes = fw_sel_out.read_bytes()

    fw_dir = f"/data/adb/modules/miairdrop/firmware/{FW_TOKEN}"
    preinit_conf = (
        f"exec -t 4000 bin/fw_select {FW_TOKEN} {fw_dir}\n"
        if args.fw_select_token_arg
        else f"exec -t 4000 bin/fw_select {fw_dir}\n"
    )
    module_prop = (
        "id=miairdrop\n"
        f"name=MiAirDrop 6.6 ({args.version})\n"
        f"version={args.version}\n"
        f"versionCode={args.version_code}\n"
        "author=MiAirDrop-dada (fork of wxxsfxyzm/MiAirDrop)\n"
        "description=Native AirDrop (Share with Apple devices) for Xiaomi 15 (dada, kernel 6.6) with AST override & open-source xos_engine\n"
    )

    payload: dict[str, bytes] = {
        f"firmware/{FW_TOKEN}/peach/amss20.bin": amss_bytes,
        "kmod/qca_cld3_peach_v2.ko": qca_ko.read_bytes(),
        "kmod/wonder.ko": wonder_ko.read_bytes(),
        "bin/xos_bridge": xos_bytes,
        "preinit/bin/fw_select": fw_sel_bytes,
    }
    for rel, text in {
        "module.prop": module_prop,
        "config.sh": CONFIG_SH,
        "customize.sh": CUSTOMIZE_SH,
        "post-fs-data.sh": POST_FS_DATA_SH,
        "boot-completed.sh": BOOT_COMPLETED_SH,
        "service.sh": SERVICE_SH,
        "action.sh": ACTION_SH,
        "controller.sh": CONTROLLER_SH,
        "check-version.awk": CHECK_VERSION_AWK,
        "sepolicy.rule": SEPOLICY_RULE,
        "preinit/preinit.conf": preinit_conf,
    }.items():
        payload[rel] = text.replace("\r\n", "\n").encode("utf-8")

    out_zip = args.out or (ROOT / "out" / f"MiAirDrop-dada-{args.version}.zip")
    out_zip.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED) as out:
        for rel in sorted(payload):
            info = zipfile.ZipInfo(rel, date_time=(2026, 12, 13, 0, 0, 0))
            mode = 0o755 if rel in EXEC_FILES else 0o644
            info.external_attr = (0o100000 | mode) << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            out.writestr(info, payload[rel])
    print(f"PACKAGED: {out_zip} ({out_zip.stat().st_size:,} B, sha256={sha256(out_zip.read_bytes())})")

    if args.hotswap_tar:
        tar_path = out_zip.parent / f"dada_{args.version}_hotswap_kmods.tar.gz"
        with tarfile.open(tar_path, "w:gz") as tf:
            tf.add(qca_ko, arcname="qca_cld3_peach_v2.ko")
            tf.add(wonder_ko, arcname="wonder.ko")
        print(f"HOTSWAP:  {tar_path} ({tar_path.stat().st_size:,} B, sha256={sha256(tar_path.read_bytes())})")


if __name__ == "__main__":
    main()
