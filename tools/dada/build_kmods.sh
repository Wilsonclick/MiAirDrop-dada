#!/usr/bin/env bash
# Build Xiaomi 15 (dada, kernel 6.6.118) ABI-aligned wonder.ko and qca_cld3_peach_v2.ko.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
BASE="${BUILD_BASE:-${HOME}/miairdrop-dada-build}"
ABI_DIR="${ABI_DIR:-${REPO_ROOT}/dada-abi}"
OUT_KO="${OUT_KO:-${REPO_ROOT}/out/kmods-dada}"

CLANG_DIR="${BASE}/toolchain/clang-r510928"
KBT_DIR="${BASE}/toolchain/build-tools"
PBT_DIR="${BASE}/toolchain/platform-build-tools"
SYSROOT="${BASE}/toolchain/sysroot"
KSRC="${BASE}/src/msm-kernel"
KOUT="${BASE}/out-kernel-dada"
WLAN="${BASE}/src/wlan"
DATAIPA="${BASE}/src/dataipa"
WONDER="${BASE}/src/wonder-dada"

STOCK_CFG="${STOCK_CONFIG_GZ:-${ABI_DIR}/dada_abi/config.gz}"
[ -f "${STOCK_CFG}" ] || STOCK_CFG="${ABI_DIR}/config.gz"
SYMVERS="${MODULE_SYMVERS:-${ABI_DIR}/Module.symvers}"

for req in "${CLANG_DIR}/bin/clang" "${KBT_DIR}/bin/pahole" "${STOCK_CFG}" "${SYMVERS}"; do
    if [ ! -e "${req}" ]; then
        echo "Missing required input: ${req}" >&2
        exit 1
    fi
done

mkdir -p "${KOUT}" "${OUT_KO}"

export PATH="${CLANG_DIR}/bin:${KBT_DIR}/bin:/usr/bin:/bin"
export LD_LIBRARY_PATH="${CLANG_DIR}/lib:${KBT_DIR}/lib64:${LD_LIBRARY_PATH:-}"
if [ -d "${PBT_DIR}/bin" ]; then
    export PATH="${PBT_DIR}/bin:${PATH}"
    export LD_LIBRARY_PATH="${PBT_DIR}/lib64:${LD_LIBRARY_PATH}"
fi
[ -d "${BASE}/toolchain/bison-data" ] && export BISON_PKGDATADIR="${BASE}/toolchain/bison-data"
[ -x "${PBT_DIR}/bin/m4" ] && export M4="${PBT_DIR}/bin/m4"

MAKE_COMMON=(
    -C "${KSRC}"
    O="${KOUT}"
    ARCH=arm64
    LLVM=1
    LLVM_IAS=1
    CC=clang
    LD=ld.lld
    AR=llvm-ar
    NM=llvm-nm
    OBJCOPY=llvm-objcopy
    OBJDUMP=llvm-objdump
    READELF=llvm-readelf
    STRIP=llvm-strip
    "PAHOLE=${KBT_DIR}/bin/pahole"
    "LOCALVERSION="
)

# Optional AOSP prebuilt glibc2.17 host sysroot (for minimal containers without host gcc/libelf-dev)
if [ -d "${SYSROOT}/usr/include" ]; then
    HOSTCFLAGS_EXTRA="--sysroot=${SYSROOT} -isystem ${SYSROOT}/usr/include -I${KBT_DIR}/include -B${SYSROOT}/usr/lib -L${SYSROOT}/usr/lib -L${KBT_DIR}/lib64 -Wno-unused-command-line-argument"
    HOSTLDFLAGS_EXTRA="--sysroot=${SYSROOT} -B${SYSROOT}/usr/lib -L${SYSROOT}/usr/lib -L${KBT_DIR}/lib64 -Wl,-rpath,${KBT_DIR}/lib64 -fuse-ld=lld --rtlib=compiler-rt --unwindlib=none -Wl,--dynamic-linker=/lib64/ld-linux-x86-64.so.2"
    MAKE_COMMON+=(
        HOSTCC=clang
        HOSTCXX=clang++
        HOSTLD=ld.lld
        "HOSTCFLAGS=${HOSTCFLAGS_EXTRA}"
        "HOSTLDFLAGS=${HOSTLDFLAGS_EXTRA}"
    )
    [ -x "${PBT_DIR}/bin/bison" ] && MAKE_COMMON+=("YACC=${PBT_DIR}/bin/bison")
    [ -x "${PBT_DIR}/bin/flex" ] && MAKE_COMMON+=("LEX=${PBT_DIR}/bin/flex")
    [ -x "${PBT_DIR}/bin/m4" ] && MAKE_COMMON+=("M4=${PBT_DIR}/bin/m4")
else
    MAKE_COMMON+=(
        "HOSTCFLAGS=-I${KBT_DIR}/include"
        "HOSTLDFLAGS=-L${KBT_DIR}/lib64 -Wl,-rpath,${KBT_DIR}/lib64"
    )
fi

echo "=== Preparing ABI-aligned .config from ${STOCK_CFG} ==="
zcat "${STOCK_CFG}" > "${KOUT}/.config"
python3 - <<PYEOF
from pathlib import Path
cfg_p = Path("${KOUT}/.config")
lines = cfg_p.read_text().splitlines()
# Critical ABI alignments verified against Xiaomi 15 running kernel & stock cfg80211/mac80211 .BTF:
# - CONFIG_DEBUG_INFO_BTF_MODULES=y keeps 16-byte btf_data_size+btf_data in struct module (exit @ 0x5b8)
# - CONFIG_CFG80211_WEXT=n, CONFIG_NL80211_TESTMODE=y, CONFIG_MAC80211_MESH=y
overrides = {
    "CONFIG_LOCALVERSION": '"-android15-8-4k"',
    "CONFIG_LOCALVERSION_AUTO": "n",
    "CONFIG_CFG80211": "m",
    "CONFIG_CFG80211_WEXT": "n",
    "CONFIG_CFG80211_DEBUGFS": "n",
    "CONFIG_NL80211_TESTMODE": "y",
    "CONFIG_MAC80211": "m",
    "CONFIG_MAC80211_MESH": "y",
    "CONFIG_MAC80211_DEBUGFS": "n",
    "CONFIG_MAC80211_LEDS": "n",
    "CONFIG_MODULE_SIG": "n",
    "CONFIG_MODULE_SIG_ALL": "n",
    "CONFIG_SYSTEM_TRUSTED_KEYRING": "n",
    "CONFIG_SYSTEM_REVOCATION_LIST": "n",
    "CONFIG_DEBUG_INFO_BTF": "y",
    "CONFIG_DEBUG_INFO_BTF_MODULES": "y",
    "CONFIG_MODULE_ALLOW_BTF_MISMATCH": "y",
}
out, seen = [], set()
for l in lines:
    key = None
    if l.startswith("# CONFIG_") and l.endswith(" is not set"):
        key = l[2:-11]
    elif l.startswith("CONFIG_") and "=" in l:
        key = l.split("=", 1)[0]
    if key in overrides:
        seen.add(key)
        v = overrides[key]
        out.append(f"# {key} is not set" if v == "n" else f"{key}={v}")
    else:
        out.append(l)
for k, v in overrides.items():
    if k not in seen:
        out.append(f"# {k} is not set" if v == "n" else f"{k}={v}")
cfg_p.write_text("\n".join(out) + "\n")
PYEOF

sed -i 's/^SUBLEVEL = .*/SUBLEVEL = 57/' "${KSRC}/Makefile"
touch "${KSRC}/.scmversion" "${KOUT}/.scmversion"

make "${MAKE_COMMON[@]}" olddefconfig

for expect in \
    '^CONFIG_DEBUG_INFO_BTF=y$' \
    '^CONFIG_DEBUG_INFO_BTF_MODULES=y$' \
    '^CONFIG_MODULE_ALLOW_BTF_MISMATCH=y$' \
    '^CONFIG_CFI_CLANG=y$' \
    '^CONFIG_SHADOW_CALL_STACK=y$' \
    '^CONFIG_MODVERSIONS=y$' \
    '^CONFIG_LTO_NONE=y$' \
    '^CONFIG_CFG80211=m$' \
    '^# CONFIG_CFG80211_WEXT is not set$' \
    '^CONFIG_NL80211_TESTMODE=y$' \
    '^CONFIG_MAC80211=m$' \
    '^CONFIG_MAC80211_MESH=y$' \
    '^# CONFIG_MAC80211_DEBUGFS is not set$' \
    '^# CONFIG_MAC80211_LEDS is not set$'; do
    grep -q "${expect}" "${KOUT}/.config" || {
        echo "FATAL CONFIG ASSERTION FAILED: missing ${expect}" >&2
        exit 1
    }
done
echo "ALL 14 CONFIG ABI ASSERTIONS PASSED"

make "${MAKE_COMMON[@]}" -j"$(nproc)" modules_prepare
cp -f "${SYMVERS}" "${KOUT}/Module.symvers"

echo "=== [1/2] Building wonder.ko ==="
rm -rf "${WONDER}" && mkdir -p "${WONDER}"
for f in "${REPO_ROOT}"/kernel/wonder-dada/*; do
    [ -f "$f" ] || continue
    tr -d '\r' < "$f" > "${WONDER}/$(basename "$f")"
done
make "${MAKE_COMMON[@]}" M="${WONDER}" -j"$(nproc)" modules
cp -f "${WONDER}/wonder.ko" "${OUT_KO}/wonder.ko"
llvm-strip --strip-debug "${OUT_KO}/wonder.ko"

echo "=== [2/2] Building qca_cld3_peach_v2.ko ==="
find "${WLAN}/qcacld-3.0" "${WLAN}/qca-wifi-host-cmn" \
    \( -name '*.o' -o -name '*.ko' -o -name '*.mod*' -o -name '.*.cmd' \) -delete

make "${MAKE_COMMON[@]}" M="${WLAN}/qcacld-3.0" -j"$(nproc)" \
    MODNAME=qca_cld3_peach_v2 \
    CHIP_NAME=peach_v2 \
    WLAN_CTRL_NAME=wlan \
    WLAN_ROOT="${WLAN}/qcacld-3.0" \
    WLAN_COMMON_ROOT="../qca-wifi-host-cmn" \
    WLAN_COMMON_INC="${WLAN}/qca-wifi-host-cmn" \
    WLAN_FW_API="${WLAN}/fw-api" \
    WLAN_PLATFORM_INC="${WLAN}/platform/inc" \
    DATA_IPA_INC="${DATAIPA}/drivers/platform/msm/include" \
    CONFIG_IPA_OUT_OF_TREE=y \
    CONFIG_WLAN_TX_MON_2_0=y \
    QCA_WIFI_FTM_NL80211=y \
    WLAN_PROFILE=sun_gki_peach-v2 \
    CONFIG_QCA_CLD_WLAN_PROFILE=sun_gki_peach-v2 \
    CONFIG_QCA_CLD_WLAN=m \
    KCFLAGS="-DCONFIG_IPA3=1 -DCONFIG_ARM_SMMU=1 -DCONFIG_QCOM_IOMMU_UTIL=1 -D__ANDROID_COMMON_KERNEL__=1 -Wno-error=format -Wno-error=missing-prototypes" \
    modules

cp -f "${WLAN}/qcacld-3.0/qca_cld3_peach_v2.ko" "${OUT_KO}/qca_cld3_peach_v2.ko"
llvm-strip --strip-debug "${OUT_KO}/qca_cld3_peach_v2.ko"

sha256sum "${OUT_KO}/qca_cld3_peach_v2.ko" "${OUT_KO}/wonder.ko"
