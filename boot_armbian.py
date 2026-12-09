"""
RAM-Only USB Armbian Loader for ZTE ZXV10 B860H Ver 2.1 (Amlogic S905X / GXL, Secure Boot ON).
Educational & Research Purpose Only.

Boots Armbian from microSD without modifying internal eMMC:
  BootROM (2-4-0-0)
    -> usb_spl.bin[512:] (2GB DDR init)
    -> uboot_B860H.bin TPL (live U-Boot 0-7-0-16)
    -> RAM-patched mainline u-boot-s905x-s912.bin (go 0x1000000)
    -> uImage boot script @ 0x08000000 -> Armbian Linux 6.12!
"""
import os
import struct
import sys
import time
import zlib
import libusb_package
import usb.util

HERE = os.path.dirname(os.path.abspath(__file__))
USB_SPL = os.path.join(HERE, "usb_spl.bin")
B860H_IMG = os.path.join(HERE, "uboot_B860H.bin")
UBOOT_EXT = os.path.join(HERE, "u-boot-s905x-s912.bin")

DDR_LOAD = 0xD9000000
BL2_PARAMS = 0xD900C000
UBOOT_LOAD = 0x0200C000
STAGE_UBOOT_ADDR = 0x09000000  # Avoids 0x05000000..0x07400000 BL31/BL32 secure memory
SCRIPT_ADDR = 0x08000000
CHAINLOAD_ADDR = 0x01000000


def make_uimage_script(script_text: str) -> bytes:
    """Wrap a U-Boot script in a valid 64-byte legacy uImage + 8-byte script header."""
    body = script_text.encode("ascii")
    payload = struct.pack(">II", len(body), 0) + body
    dcrc = zlib.crc32(payload) & 0xFFFFFFFF
    hdr = struct.pack(
        ">IIIIIIIbbbb32s",
        0x27051956, 0, int(time.time()), len(payload), 0, 0, dcrc,
        5, 22, 6, 0, b"ram_armbian_boot".ljust(32, b"\x00"),
    )
    hcrc = zlib.crc32(hdr) & 0xFFFFFFFF
    return hdr[:4] + struct.pack(">I", hcrc) + hdr[8:] + payload


def patch_mainline_uboot(raw: bytes) -> bytes:
    """Patch default env in mainline u-boot-s905x-s912.bin in-place (preserving exact size)."""
    buf = bytearray(raw)

    def replace_env(old_prefix: bytes, new_entry: bytes):
        pos = buf.find(old_prefix)
        if pos == -1:
            raise ValueError(f"Env entry not found: {old_prefix!r}")
        end = buf.index(b"\x00", pos)
        old_len = end - pos
        if len(new_entry) > old_len:
            raise ValueError(f"Replacement too long for {old_prefix!r}")
        buf[pos:end] = new_entry + b" " * (old_len - len(new_entry))

    replace_env(b"bootcmd=run distro_bootcmd", b"bootcmd=source 0x08000000")
    replace_env(b"bootdelay=5", b"bootdelay=1")
    replace_env(b"preboot=usb start;", b"preboot=echo RAM_CHAINLOAD_OK")
    return bytes(buf)


def open_dev():
    dev = libusb_package.find(idVendor=0x1B8E)
    if dev is None:
        return None
    try:
        dev.set_configuration()
    except Exception:
        pass
    return dev


def close_dev(dev):
    if dev is not None:
        try:
            usb.util.dispose_resources(dev)
        except Exception:
            pass


def ident(dev):
    return list(dev.ctrl_transfer(0xC0, 0x20, 0, 0, 8, timeout=2000))


def read_mem(dev, addr, n):
    return bytes(dev.ctrl_transfer(0xC0, 0x02, (addr >> 16) & 0xFFFF, addr & 0xFFFF, n, timeout=2000))


def write_mem(dev, addr, data):
    dev.ctrl_transfer(0x40, 0x01, (addr >> 16) & 0xFFFF, addr & 0xFFFF, data, timeout=2000)


def run_ubt(dev, addr, flags=0x00000010):
    dev.ctrl_transfer(0x40, 0x05, (addr >> 16) & 0xFFFF, addr & 0xFFFF, struct.pack("<I", flags), timeout=2000)


def write_ctrl_verified(dev, addr, data):
    n = len(data)
    for off in range(0, n, 64):
        write_mem(dev, addr + off, data[off : off + 64])
    for off in range(0, n, 64):
        c = data[off : off + 64]
        if read_mem(dev, addr + off, len(c)) != c:
            write_mem(dev, addr + off, c[:32])
            if len(c) > 32:
                write_mem(dev, addr + off + 32, c[32:])


def bulk_write(dev, addr, data, block_len=4096):
    n = len(data)
    padded = data + b"\x00" * ((block_len - (n % block_len)) % block_len)
    ep_out = usb.util.find_descriptor(
        dev.get_active_configuration()[(0, 0)],
        custom_match=lambda e: usb.util.endpoint_direction(e.bEndpointAddress) == usb.util.ENDPOINT_OUT,
    )
    for off in range(0, len(padded), 65536):
        chunk = padded[off : off + 65536]
        ctrl = struct.pack("<IIII", addr + off, len(chunk), 0, 0)
        dev.ctrl_transfer(0x40, 0x11, block_len, len(chunk) // block_len, ctrl, timeout=2000)
        for boff in range(0, len(chunk), block_len):
            ep_out.write(chunk[boff : boff + block_len], timeout=3000)
    assert read_mem(dev, addr, 16) == data[:16], f"Head verify failed at {hex(addr)}"
    assert read_mem(dev, addr + n - 16, 16) == data[n - 16 : n], f"Tail verify failed at {hex(addr)}"


def tplcmd(dev, cmd, wait=0.3):
    dev.ctrl_transfer(0x40, 0x30, 0, 1, cmd.encode("ascii").ljust(64, b"\x00"), timeout=5000)
    time.sleep(wait)
    for _ in range(25):
        try:
            resp = bytes(dev.ctrl_transfer(0xC0, 0x31, 0, 1, 64, timeout=3000))
        except Exception:
            return "detached"
        txt = resp.split(b"\x00")[0].decode("ascii", "ignore")
        if txt == "" or txt.startswith("busy"):
            time.sleep(0.25)
            continue
        return txt
    return "timeout"


def main():
    for path in (USB_SPL, B860H_IMG, UBOOT_EXT):
        if not os.path.isfile(path):
            sys.exit(f"Missing required binary: {path}\nSee README.md for required files.")

    ub_patched = patch_mainline_uboot(open(UBOOT_EXT, "rb").read())
    boot_script = make_uimage_script(
        "echo === RAM ARMBIAN BOOT ===\n"
        "for devnum in 0 1 2; do\n"
        "  if test -e mmc ${devnum}:1 uEnv.txt; then\n"
        "    load mmc ${devnum}:1 0x01080000 uEnv.txt\n"
        "    env import -t 0x01080000 ${filesize}\n"
        "    setenv bootargs ${APPEND}\n"
        "    load mmc ${devnum}:1 0x08080000 ${LINUX}\n"
        "    load mmc ${devnum}:1 0x13000000 ${INITRD}\n"
        "    load mmc ${devnum}:1 0x08008000 ${FDT}\n"
        "    fdt addr 0x08008000\n"
        "    booti 0x08080000 0x13000000 0x08008000\n"
        "  fi\n"
        "done\n"
    )

    dev = open_dev()
    if not dev:
        sys.exit("Device 1B8E:C003 not found. Enter WorldCup mode first (no SD, no 12V, hold Power + plug USB).")
    print("Detected BootROM:", ident(dev), flush=True)

    spl = open(USB_SPL, "rb").read()[512 : 512 + 49152]
    tpl = open(B860H_IMG, "rb").read()[512 + 49152 : 512 + 49152 + 0x120000]

    print("[1/3] Initializing 2GB DDR via usb_spl.bin[512:]...", flush=True)
    ddrinit = struct.pack("<6I", 0x3412CDAB, 0x200, 0xC0DF, 0, 0, 0).ljust(64, b"\x00")
    write_ctrl_verified(dev, DDR_LOAD, spl)
    write_ctrl_verified(dev, BL2_PARAMS, ddrinit)
    run_ubt(dev, DDR_LOAD, 0x10)
    time.sleep(0.8)
    assert read_mem(dev, BL2_PARAMS, 4) == bytes.fromhex("abef5678"), "DDR init failed!"

    print("[2/3] Staging patched mainline U-Boot & boot script, launching B860H TPL...", flush=True)
    bulk_write(dev, STAGE_UBOOT_ADDR, ub_patched, 4096)
    bulk_write(dev, SCRIPT_ADDR, boot_script, 64)
    bulk_write(dev, UBOOT_LOAD, tpl, 4096)
    write_ctrl_verified(dev, DDR_LOAD, spl)
    runfip = struct.pack("<9I", 0x3412CDAB, 0x200, 0xC0E1, 0, 0, 0, 1, UBOOT_LOAD, len(tpl)).ljust(64, b"\x00")
    write_ctrl_verified(dev, BL2_PARAMS, runfip)
    t0 = time.time()
    run_ubt(dev, DDR_LOAD, 0x10)
    close_dev(dev)
    time.sleep(1.0)

    d2 = None
    while time.time() - t0 < 12.0:
        cand = open_dev()
        if cand:
            try:
                if ident(cand)[0] == 0:
                    d2 = cand
                    break
            except Exception:
                pass
            close_dev(cand)
        time.sleep(0.25)
    assert d2 is not None, "Timed out waiting for U-Boot 0-7-0-16!"
    time.sleep(0.6)

    print("[3/3] Chainloading mainline U-Boot -> Armbian...", flush=True)
    tplcmd(d2, "mmc dev 0", 0.2)
    assert tplcmd(d2, f"cp.b {hex(STAGE_UBOOT_ADDR)} {hex(CHAINLOAD_ADDR)} {hex(len(ub_patched))}", 0.4) == "success"
    tplcmd(d2, "dcache off", 0.2)
    tplcmd(d2, "icache off", 0.2)
    tplcmd(d2, "go 0x1000000", 1.5)
    close_dev(d2)
    print("\nDone! Armbian is booting from microSD (wait ~15s, then SSH in).", flush=True)


if __name__ == "__main__":
    main()
