#!/usr/bin/env python3
"""Merge exact GKI vmlinux CRCs from abi_gki_aarch64.stg with Xiaomi 15 stock vendor .ko CRCs."""
import argparse
import pathlib
import re
import struct


def parse_stg(path: pathlib.Path) -> dict[str, int]:
    text = path.read_text(errors="replace")
    gki: dict[str, int] = {}
    for m in re.finditer(r"elf_symbol\s*\{([^}]+)\}", text):
        blk = m.group(1)
        nm = re.search(r'name:\s*"([^"]+)"', blk)
        cr = re.search(r"crc:\s*(0x[0-9a-fA-F]+)", blk)
        if nm and cr:
            gki[nm.group(1)] = int(cr.group(1), 16)
    return gki


def parse_ko_versions(ko_path: pathlib.Path) -> dict[str, int]:
    data = ko_path.read_bytes()
    e_shoff = struct.unpack_from("<Q", data, 40)[0]
    e_shentsize, e_shnum, e_shstrndx = struct.unpack_from("<HHH", data, 58)
    str_off, str_sz = struct.unpack_from("<QQ", data, e_shoff + e_shstrndx * e_shentsize + 24)
    shstr = data[str_off : str_off + str_sz]
    out: dict[str, int] = {}
    for i in range(e_shnum):
        off = e_shoff + i * e_shentsize
        sh_name, _, _, _, sh_offset, sh_size = struct.unpack_from("<IIQQQQ", data, off)
        name = shstr[sh_name : shstr.index(b"\x00", sh_name)].decode("ascii", "ignore")
        if name == "__versions":
            for j in range(0, sh_size, 64):
                crc = struct.unpack_from("<Q", data, sh_offset + j)[0] & 0xFFFFFFFF
                sym = data[sh_offset + j + 8 : sh_offset + j + 64].split(b"\x00", 1)[0].decode("ascii", "ignore")
                if sym and crc:
                    out[sym] = crc
    return out


def main() -> None:
    repo_root = pathlib.Path(__file__).resolve().parents[2]
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "--stg",
        type=pathlib.Path,
        default=pathlib.Path.home() / "miairdrop-dada-build/src/msm-kernel/android/abi_gki_aarch64.stg",
    )
    ap.add_argument(
        "--stock-symvers",
        type=pathlib.Path,
        default=repo_root / "dada-abi/stock_dada.symvers",
        help="Optional pre-extracted stock Module.symvers",
    )
    ap.add_argument(
        "--ko-dir",
        type=pathlib.Path,
        default=None,
        help="Optional directory of stock Xiaomi 15 .ko modules to extract __versions CRCs directly",
    )
    ap.add_argument("--out", type=pathlib.Path, default=repo_root / "dada-abi/Module.symvers")
    args = ap.parse_args()

    gki = parse_stg(args.stg)
    print(f"Parsed {len(gki)} GKI symbols from {args.stg}")

    merged: dict[str, tuple[int, str, str]] = {
        sym: (crc, "vmlinux", "EXPORT_SYMBOL") for sym, crc in gki.items()
    }

    if args.stock_symvers and args.stock_symvers.is_file():
        for line in args.stock_symvers.read_text().splitlines():
            if not line.strip():
                continue
            parts = line.split("\t")
            merged[parts[1]] = (int(parts[0], 16), parts[2], parts[3])
        print(f"Merged stock symvers from {args.stock_symvers}")

    if args.ko_dir and args.ko_dir.is_dir():
        added = 0
        for ko in sorted(args.ko_dir.rglob("*.ko")):
            for sym, crc in parse_ko_versions(ko).items():
                if sym not in merged:
                    merged[sym] = (crc, "vmlinux", "EXPORT_SYMBOL")
                    added += 1
        print(f"Supplemented {added} symbols from {args.ko_dir}")

    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("w", encoding="utf-8", newline="\n") as f:
        for sym in sorted(merged):
            crc, mod, kind = merged[sym]
            f.write(f"0x{crc:08x}\t{sym}\t{mod}\t{kind}\t\n")
    print(f"Wrote {len(merged)} total symbols to {args.out}")


if __name__ == "__main__":
    main()
