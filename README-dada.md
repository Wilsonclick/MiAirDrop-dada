# MiAirDrop for Xiaomi 15 (`dada`, Linux 6.6 / HyperOS 4)

> Fork of [`wxxsfxyzm/MiAirDrop`](https://github.com/wxxsfxyzm/MiAirDrop) ported to **Xiaomi 15 (`dada`, SM8750 / Qualcomm Peach v2)** running **HyperOS 4 (`OS4.0.5.0.XOCCNXM`, Android 17, GKI `6.6.118-android15-8`)** with KernelSU module `preinit` support.
>
> Synced with upstream **`2026.12.13.1`** (`878154ce`): includes `wonder_ast_override=Y`, `wonder_rate_adaptation`, `dp_rx_buffer_size=4096` dynamic INI injection, TX A-MSDU, 5 GHz channel hopping, and the open-source `xos_engine`.

## Verified Hardware Results (Xiaomi 15 `dada`)

- **Device / ROM**: Xiaomi 15 (`24129PN74C`, `dada`), HyperOS `OS4.0.5.0.XOCCNXM`, kernel `6.6.118-android15-8` (`CONFIG_CFI_CLANG=y`, `CONFIG_SHADOW_CALL_STACK=y`, `CONFIG_MODVERSIONS=y`, `CONFIG_DEBUG_INFO_BTF_MODULES=y`).
- **WLAN Firmware**: S26 Ultra `WLAN.GNG.2.0.c1-00044` (`FW:2.0.0.1.46.17`, `Firmware build version : 200c002e`) loaded via KernelSU `preinit` (`firmware_class.path`).
- **WLAN Provider (`qca_cld3_peach_v2.ko`)**: Built from `MiCode/vendor_qcom_opensource_wlan` (`dada-v-oss`, `5.2.1.107U`) + [`kernel/patches/wlan-dada-6.6.patch`](kernel/patches/wlan-dada-6.6.patch).
  - Live parameters: `wonder_allow_mcc=Y`, `wonder_ast_override=Y`, `wonder_rate_adaptation=N`.
  - Dynamic boot-time INI: `wlan/qca_cld/peach_v2/WCNSS_qcom_cfg.ini` with `dp_rx_buffer_size=4096`.
- **Wonder Consumer (`wonder.ko`)**: Built from [`kernel/wonder-dada/`](kernel/wonder-dada/) (`wonder_enable=1`).
- **Live Capabilities (`xos_bridge --probe builtin`)**:
  - `provider_query_errno: 0`
  - `cap_attribute_1: 2147483647`
  - `cap_bytes: [0, 0, 0, 1, 1, 0, 2, 1]` (`HW_AMPDU=1`, `CH_HOPPING=1`, `NSS=2`, `HW_RA=1`)
  - Binder instance `com.domestic.xoscomm.IDomesticXOsComm/default: found`.

## Key 6.6 Porting Notes

1. **No `qcom,wonder` DT node or `cnss_set_vendor_wonder_priv_data` export on `dada`**:
   `qca_cld3_peach_v2.ko` publishes a self-owned `platform_device` (`miairdrop-wonder-provider`) via Linux `component_add`, and `kernel/wonder-dada/` binds to it as component master.
2. **Exact `struct module` ABI (`CONFIG_DEBUG_INFO_BTF_MODULES=y`)**:
   Xiaomi 15's GKI `6.6.118` kernel enables `CONFIG_DEBUG_INFO_BTF_MODULES=y`, adding 16 bytes (`btf_data_size` + `btf_data`) inside `struct module` so `cleanup_module` (`mod->exit`) sits at offset **`0x5b8`** (not `0x5a8`). Disabling `CONFIG_DEBUG_INFO_BTF` causes an immediate kernel panic in `mod_sysfs_setup()`.
3. **Exact wireless struct ABI (`cfg80211.ko` / `mac80211.ko`)**:
   Verified from stock `.BTF`: `CONFIG_CFG80211_WEXT=n`, `CONFIG_NL80211_TESTMODE=y`, `CONFIG_MAC80211_MESH=y`, `CONFIG_CFG80211_DEBUGFS=n`, `CONFIG_MAC80211_DEBUGFS=n`, `CONFIG_MAC80211_LEDS=n` (`sizeof(cfg80211_ops) == 1032`, `sizeof(ieee80211_ops) == 984`).
4. **INI & control interface path (`CHIP_NAME=peach_v2`, `WLAN_CTRL_NAME=wlan`)**:
   Must pass `CHIP_NAME=peach_v2 WLAN_CTRL_NAME=wlan` alongside `MODNAME=qca_cld3_peach_v2` so the driver loads `wlan/qca_cld/peach_v2/WCNSS_qcom_cfg.ini` instead of `wlan/qca_cld/qca_cld3_peach_v2/WCNSS_qcom_cfg.ini`.
5. **Linux 6.6 Wonder consumer adaptations (`kernel/wonder-dada/`)**:
   - Non-`const` `proc_handler`, `.remove_new`, 6.6 `wonder_stop(hw)`, `register_net_sysctl` without empty sentinel.
   - `rmmod` workqueue deadlock fix uses `wonder->pdev_down_task == current` (avoids unexported `current_work()` in Android 15 6.6 GKI).
   - Includes `WONDERTAP_RA_MAX_MCS = 9` and truncated A-MSDU pass-through.
6. **Hardened KernelSU boot scripts (`tools/dada/build_module.py`)**:
   - Never disables the module on transient slow-boot timeouts, soft reboots, or `dmesg` ring-buffer rollover (falls back to `dumpsys wifi` for firmware confirmation).
   - Polls `refcnt=0` / empty `holders` before `rmmod` and automatically reloads stock `qca_cld3_peach_v2.ko` if `insmod` fails after an OTA.

## Added Files in This Fork

| Path | Purpose |
| --- | --- |
| `kernel/patches/wlan-dada-6.6.patch` | Unified patch against `MiCode/vendor_qcom_opensource_wlan` (`dada-v-oss`, `0e5909a`) |
| `kernel/wonder-dada/` | Linux 6.6 + Xiaomi 15 (`dada`) Wonder consumer (`wonder.ko`) |
| `tools/dada/setup_wsl.sh` | Downloads AOSP `clang-r510928`, `build-tools`, MiCode kernel/WLAN trees, CLO `dataipa`, and applies `wlan-dada-6.6.patch` |
| `tools/dada/build_symvers.py` | Merges `abi_gki_aarch64.stg` with stock device `.ko` symbol CRCs into `dada-abi/Module.symvers` |
| `tools/dada/build_kmods.sh` | Builds ABI-aligned `wonder.ko` and `qca_cld3_peach_v2.ko` with 14 strict `.config` assertions |
| `tools/dada/verify_kmods.py` | Offline verification of `this_module` (`0x188 / 0x5b8`), symbol CRCs, struct sizes, INI path, and params |
| `tools/dada/build_module.py` | Builds `xos_bridge` + `fw_select` via Android NDK and packages the KernelSU module ZIP |

## Building from Source (Linux / WSL2 + Android NDK)

1. **Pull stock ABI files from your Xiaomi 15** into `dada-abi/`:
   - `/proc/config.gz` → `dada-abi/config.gz`
   - Stock vendor `.ko` modules (`/vendor_dlkm/lib/modules/{qca_cld3_peach_v2,cnss2,cnss_utils,cnss_nl,cnss_prealloc,ipam,qmi_helpers}.ko`, `/system_dlkm/lib/modules/{cfg80211,mac80211}.ko`) → `dada-abi/modules/`
2. **Fetch toolchain & sources, build `Module.symvers`, compile & verify `.ko`s**:
   ```sh
   bash tools/dada/setup_wsl.sh
   python3 tools/dada/build_symvers.py --ko-dir dada-abi/modules --out dada-abi/Module.symvers
   bash tools/dada/build_kmods.sh
   python3 tools/dada/verify_kmods.py --kmods out/kmods-dada --symvers dada-abi/Module.symvers
   ```
3. **Place S26 Ultra `amss20.bin`** (see [`blobs/README.md`](blobs/README.md)) at `blobs/peach/amss20.bin`, then package the KernelSU module:
   ```sh
   python3 tools/dada/build_module.py --version 2026.12.13.1-6.6 --kmods out/kmods-dada --blobs blobs
   ```

## Credits & License

- All core MiAirDrop architecture, `xos_bridge`, `xos_engine`, `lsposed`, and Wonder provider/consumer work is by **[wxxsfxyzm/MiAirDrop](https://github.com/wxxsfxyzm/MiAirDrop)**.
- Same licenses as upstream: userspace GPL-3.0, kernel parts GPL-2.0 / ISC. No proprietary firmware blobs are committed to this repository.
