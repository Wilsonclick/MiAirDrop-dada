#!/usr/bin/env bash
# Fetch toolchain and open-source kernel/WLAN trees for Xiaomi 15 (dada, kernel 6.6)
# and apply kernel/patches/wlan-dada-6.6.patch.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
BASE="${BUILD_BASE:-${HOME}/miairdrop-dada-build}"
mkdir -p "${BASE}/toolchain/clang-r510928" "${BASE}/toolchain/build-tools" "${BASE}/src"

echo "=== [1/5] Downloading AOSP clang-r510928 ==="
if [ ! -x "${BASE}/toolchain/clang-r510928/bin/clang" ]; then
    curl -fSL "https://android.googlesource.com/platform/prebuilts/clang/host/linux-x86/+archive/refs/tags/android-15.0.0_r1/clang-r510928.tar.gz" \
        | tar -xz -C "${BASE}/toolchain/clang-r510928"
fi
"${BASE}/toolchain/clang-r510928/bin/clang" --version | head -n 2

echo "=== [2/5] Downloading AOSP kernel build-tools (includes pahole, libelf) ==="
if [ ! -x "${BASE}/toolchain/build-tools/bin/make" ]; then
    curl -fSL "https://android.googlesource.com/kernel/prebuilts/build-tools/+archive/refs/heads/main-kernel-build-2024/linux-x86.tar.gz" \
        | tar -xz -C "${BASE}/toolchain/build-tools"
fi

echo "=== [3/5] Cloning MiCode Xiaomi_Kernel_OpenSource (dada-v-oss) ==="
if [ ! -d "${BASE}/src/msm-kernel/.git" ]; then
    git clone --depth 1 --branch dada-v-oss https://github.com/MiCode/Xiaomi_Kernel_OpenSource.git "${BASE}/src/msm-kernel"
fi

echo "=== [4/5] Cloning MiCode vendor_qcom_opensource_wlan (dada-v-oss) & applying patch ==="
if [ ! -d "${BASE}/src/wlan/.git" ]; then
    git clone --depth 1 --branch dada-v-oss https://github.com/MiCode/vendor_qcom_opensource_wlan.git "${BASE}/src/wlan"
    git -C "${BASE}/src/wlan" apply "${REPO_ROOT}/kernel/patches/wlan-dada-6.6.patch"
    echo "Applied kernel/patches/wlan-dada-6.6.patch cleanly."
fi

echo "=== [5/5] Cloning CLO dataipa headers ==="
if [ ! -d "${BASE}/src/dataipa/.git" ]; then
    git init -q "${BASE}/src/dataipa"
    git -C "${BASE}/src/dataipa" remote add origin https://git.codelinaro.org/clo/la/platform/vendor/opensource/dataipa.git
    git -C "${BASE}/src/dataipa" fetch --depth 1 origin b874ee0a995a0856447d67bd97846df351d63cc6
    git -C "${BASE}/src/dataipa" -c advice.detachedHead=false checkout -q FETCH_HEAD
fi

echo "=== SETUP COMPLETE (${BASE}) ==="
