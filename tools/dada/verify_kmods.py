#!/usr/bin/env python3
"""Verify ABI alignment, struct module offsets, symbol CRCs, and INI paths for Xiaomi 15 (dada) 6.6 kmods."""
import argparse
import pathlib
import struct
import sys


def load_symvers(path: pathlib.Path) -> dict[str, int]:
    res = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            parts = line.split("\t")
            res[parts[1]] = int(parts[0], 16)
    return res


def parse_ko(path: pathlib.Path):
    data = path.read_bytes()
    e_shoff = struct.unpack_from("<Q", data, 40)[0]
    e_shentsize, e_shnum, e_shstrndx = struct.unpack_from("<HHH", data, 58)
    shstr_off, shstr_sz = struct.unpack_from("<QQ", data, e_shoff + e_shstrndx * e_shentsize + 24)
    shstr = data[shstr_off : shstr_off + shstr_sz]
    secs = {}
    for i in range(e_shnum):
        off = e_shoff + i * e_shentsize
        sh_name, _, _, _, sh_offset, sh_size = struct.unpack_from("<IIQQQQ", data, off)
        secs[shstr[sh_name : shstr.index(b"\x00", sh_name)].decode("ascii", "ignore")] = (sh_offset, sh_size)

    so, ss = secs[".symtab"]
    stro, strsz = secs[".strtab"]
    st = data[stro : stro + strsz]
    syms, sym_sizes = [], {}
    for i in range(ss // 24):
        st_name, _, _, _, _, st_size = struct.unpack_from("<IBBHQQ", data, so + i * 24)
        nm = st[st_name : st.index(b"\x00", st_name)].decode("ascii", "ignore")
        syms.append(nm)
        sym_sizes[nm] = st_size

    ro, rsz = secs[".rela.gnu.linkonce.this_module"]
    relas = [
        (hex(struct.unpack_from("<Q", data, pos)[0]), syms[struct.unpack_from("<Q", data, pos + 8)[0] >> 32])
        for pos in range(ro, ro + rsz, 24)
    ]

    modinfo = {}
    mo, msz = secs[".modinfo"]
    for entry in data[mo : mo + msz].split(b"\x00"):
        if b"=" in entry:
            k, v = entry.decode("utf-8", "ignore").split("=", 1)
            modinfo.setdefault(k, []).append(v)

    imports = {}
    vo, vsz = secs["__versions"]
    for i in range(0, vsz, 64):
        crc = struct.unpack_from("<Q", data, vo + i)[0] & 0xFFFFFFFF
        nm = data[vo + i + 8 : vo + i + 64].split(b"\x00", 1)[0].decode("ascii", "ignore")
        imports[nm] = crc

    return data, secs[".gnu.linkonce.this_module"][1], relas, sym_sizes, modinfo, imports


def main() -> int:
    repo_root = pathlib.Path(__file__).resolve().parents[2]
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--kmods", type=pathlib.Path, default=repo_root / "out/kmods-dada")
    ap.add_argument("--symvers", type=pathlib.Path, default=repo_root / "dada-abi/Module.symvers")
    args = ap.parse_args()

    symvers = load_symvers(args.symvers)
    ok = True
    for ko_name in ("wonder.ko", "qca_cld3_peach_v2.ko"):
        p = args.kmods / ko_name
        if not p.is_file():
            print(f"[FAIL] Missing {p}")
            return 1
        data, tm_sz, relas, sym_sizes, modinfo, imports = parse_ko(p)
        print(f"=== {ko_name} ({len(data):,} bytes) ===")
        print(f"  vermagic: {modinfo.get('vermagic')}")
        print(f"  this_module: size={tm_sz}, relas={relas}")
        if tm_sz != 1536 or relas != [("0x188", "init_module"), ("0x5b8", "cleanup_module")]:
            print("  [FAIL] struct module ABI mismatch! Expected size=1536, init@0x188, exit@0x5b8")
            ok = False

        zero = [s for s, c in imports.items() if c == 0]
        miss = [s for s in imports if s not in symvers]
        bad = [(s, hex(c), hex(symvers[s])) for s, c in imports.items() if s in symvers and symvers[s] != c]
        print(f"  imports={len(imports)} zero={len(zero)} missing={len(miss)} mismatch={len(bad)}")
        if zero or miss or bad:
            print("  [FAIL]", zero[:10], miss[:10], bad[:10])
            ok = False

        if b"miairdrop-wonder-provider" not in data:
            print("  [FAIL] missing miairdrop-wonder-provider binding")
            ok = False

        if ko_name == "wonder.ko":
            if sym_sizes.get("wonder_mac80211_ops") != 984:
                print(f"  [FAIL] sizeof(wonder_mac80211_ops)={sym_sizes.get('wonder_mac80211_ops')} != 984")
                ok = False
        else:
            if sym_sizes.get("wlan_hdd_cfg80211_ops") != 1032:
                print(f"  [FAIL] sizeof(wlan_hdd_cfg80211_ops)={sym_sizes.get('wlan_hdd_cfg80211_ops')} != 1032")
                ok = False
            for req in (b"wlan/qca_cld/peach_v2/WCNSS_qcom_cfg.ini", b"Wonder TX via peer"):
                if req not in data:
                    print(f"  [FAIL] missing expected string: {req!r}")
                    ok = False
            if b"wlan/qca_cld/qca_cld3_peach_v2/WCNSS_qcom_cfg.ini" in data:
                print("  [FAIL] wrong INI path (CHIP_NAME=peach_v2 missing!)")
                ok = False
            parms = " ".join(modinfo.get("parm", []))
            for flag in ("wonder_allow_mcc", "wonder_ast_override", "wonder_rate_adaptation"):
                if flag not in parms:
                    print(f"  [FAIL] missing module_param {flag}")
                    ok = False

    print("OVERALL:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
