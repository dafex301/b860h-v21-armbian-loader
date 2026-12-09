# ZTE B860H V2.1 (S905X / Secure Boot) — RAM-Only USB Armbian Loader

> **Disclaimer (Educational & Research Purpose Only):**
> This repository documents reverse-engineering, USB boot protocol analysis, and Linux bring-up experiments on personally owned hardware (**ZTE ZXV10 B860H Ver 2.1**, Amlogic S905X / GXL). Everything here is shared strictly for educational and research purposes. No proprietary vendor binaries (`usb_spl.bin`, `uboot_B860H.bin`, etc.) are distributed in this repository. Use at your own risk.

## Overview

This project boots **Armbian Linux 6.12 (Debian Trixie)** on a locked, **Secure Boot–enabled ZTE ZXV10 B860H Ver 2.1** (PT Panggung Electric Citrabuana) **without opening the casing, without shorting R87, without UART/USB-TTL, without flashing Pulpstone Android, and without modifying a single byte of internal eMMC** — even on an **AMD Ryzen Windows 11 PC** where official Amlogic USB Burning Tool and `pyamlboot` fail.

### Target Hardware & Environment
- **STB:** ZTE ZXV10 B860H Ver 2.1 (Amlogic S905X / GXL, 2 GB RAM, 8 GB eMMC, 100 Mbps LAN, PT Panggung)
- **Secure Boot:** Active (`0xc8100228 = 0xbdfd21bc`, bit `0x10` set — only signed/encrypted BL2 + FIP accepted)
- **Host PC:** Windows 11, AMD Ryzen 5700X on ASRock B450 Pro4 (AMD xHCI on both chipset and CPU ports)
- **USB Bridge:** External USB-C hub (VIA VL822, `VID_2109&PID_2822`) + USB A-to-A cable into STB Port 2
- **Driver:** `libusbK (v3.1.0.0)` installed via Zadig on `GX-CHIP` (`1B8E:C003`)
- **OS Image:** `Armbian_26.11.0_amlogic_s905x-b860h_trixie_6.12.120_server_2026.12.01.img.gz` (ophub) on a 64 GB microSD

---

## What Didn't Work (and Why)

1. **Official `USB_Burning_Tool.exe` v2.2.4 & `update.exe` on AMD Ryzen xHCI:**
   - Direct AMD xHCI ports (`DEV_43D5` and `DEV_149C`) fail **Bulk-IN (`REQ_RD_LARGE_MEM` `0x12`)** with STALL / timeout, causing `USB_Burning_Tool.exe` to fail at 3% (`ReadPara failed`, `0x10105002`) and `update.exe bulkcmd` to fail reading replies.
   - Worse, when U-Boot (`BL33`) attempted to re-enumerate directly on AMD xHCI, Windows Kernel-PnP logged `USB\SET_ADDRESS_FAILURE` (`Code 43`).
2. **Standard `pyamlboot` `usbbl2runpara_runfipimg.bin`:**
   - `pyamlboot`'s open-source 48-byte `runfip` struct (`w3=1, w5=0xc000, w8=0xa4000`) and `run(addr | 0x10)` differ from what official `USB_Burning_Tool.exe` v2.2.4 sends.
3. **Slicing `usb_spl.bin` / `uboot_B860H.bin` from offset `0`:**
   - Both files have a **512-byte header** before the 49,152-byte (`0xC000`) encrypted BL2. Slicing `[0:49152]` fails DDR init; slicing **`[512:512+49152]`** works cleanly.
4. **Using eMMC BL2 (`uboot_B860H.bin[512:]` or `uboot_HG680P.bin[512:]`) to reach U-Boot `0-7-0-16`:**
   - Both initialize 2 GB DDR (`0x00080000`) and pass BL30/BL31/BL32/BL33 signature verification (`w3=0`), but detach USB and reset back to BootROM `[2, 4, 0, 0, 0, 1, 0, 0]` after ~5.5 seconds instead of entering U-Boot USB burning mode (`0-7-0-16`).
5. **Direct `booti` or `autoscr s905_autoscript` from stock 2015 `uboot_B860H.bin`:**
   - `setenv` via `REQ_TPL_CMD` (`0x30`) resets `uboot_B860H.bin`, and stock 2015 U-Boot cannot directly `booti` mainline Linux 6.12 (`zImage` + `uInitrd` + `dtb`).
6. **Unpatched `u-boot-s905x-s912.bin` chainload via `go 0x1000000`:**
   - Its default `preboot` executes `usb start;` (which hangs when the USB A-to-A cable is still connected to a host PC), and jumping without `dcache off; icache off` risks stale cache lines.
7. **Accessing internal 8 GB eMMC when booted from 5V-USB-first WorldCup mode:**
   - Entering WorldCup mode without 12V first causes `VCCQ` (1.8V) to come up before `VCC` (3.3V). Even after plugging 12V later and pulsing `BOOT_9` (`RST_n`), the eMMC chip responds to `CMD1` with `0x40ff8080` (Bit 31 = `0`, `OCR_BUSY` forever), failing in both stock U-Boot (`mmc dev 1 -> failed`) and Linux (`mmc2: Card stuck being busy!`).

---

## What Worked (The Complete Working Chain)

1. **Exact `USB_Burning_Tool.exe` v2.2.4 + `AmlLibusb.dll` Protocol (reverse-engineered):**
   - `DDRINIT` (`0xc0df`): 24 bytes `<6I(0x3412cdab, 0x200, 0xc0df, 0, 0, 0)`
   - `DownRunPara` (`0xc0e1`): 36 bytes `<9I(0x3412cdab, 0x200, 0xc0e1, 0, 0, 0, 1, 0x0200c000, len(tpl))`
   - `REQ_RUN_IN_ADDR` (`0x05`): `wValue = addr >> 16`, `wIndex = addr & 0xFFFF`, 4-byte payload `pack("<I", 0x00000010)`
2. **USB-C Hub (VIA VL822) + `libusbK` + Pure `libusb1` (`libusb-package`):**
   - Eliminates `USB\SET_ADDRESS_FAILURE` and gives ~7–9 MB/s Bulk-OUT (`1.1 MB` in `0.16s`).
3. **Pulpstone `usb_spl.bin[512:49664]` + `uboot_B860H.bin[49664:49664+0x120000]`:**
   - Reaches **live U-Boot TPL (`identify = [0, 7, 0, 16, 0, 0, 0, 0]`)** in **~3.8 seconds** reliably every time!
   - Full U-Boot command execution works over control transfers (`REQ_TPL_CMD` `0x30`, `REQ_TPL_STAT` `0x31`, `wIndex=1`) without needing Bulk-IN.
4. **RAM-Patched Mainline U-Boot Chainload (`u-boot-s905x-s912.bin`):**
   - Pre-stage patched `u-boot-s905x-s912.bin` at `0x09000000` (avoiding `0x05000000..0x07400000` BL31/BL32 secure memory):
     - Replace `preboot=usb start;...` with `preboot=echo RAM_CHAINLOAD_OK`
     - Replace `bootcmd=run distro_bootcmd` with `bootcmd=source 0x08000000`
     - Set `bootdelay=1`
   - Pre-stage a valid 72-byte uImage boot script at `0x08000000` that scans `mmc 0/1/2` for `uEnv.txt`, imports it, sets `bootargs=${APPEND}`, loads `zImage` (`0x08080000`), `uInitrd` (`0x13000000`), and `FDT` (`0x08008000`), and executes `booti`.
   - From live U-Boot `0-7-0-16`: `cp.b 0x09000000 0x01000000 <len>` -> `dcache off` -> `icache off` -> `go 0x1000000`.
   - **Result:** Clean boot into **Armbian 26.11.0 (Debian Trixie, Linux 6.12.120-ophub)** with 2 GB RAM, 64 GB microSD, 100 Mbps LAN, HDMI console, SSH, and Tailscale!

---

## Required Binaries (Bring Your Own)

Place these 3 files next to `boot_armbian.py` (not included in this repo):

| File | Size | SHA256 (prefix) | Source |
|---|---|---|---|
| `usb_spl.bin` | 49,664 B | `[512:]` = `f743701ad72b...` | Pulpstone B860H tool package |
| `uboot_B860H.bin` | 1,229,408 B | `99078da4...` | Pulpstone `BootcardMaker/u-boot.bin` |
| `u-boot-s905x-s912.bin` | 646,455 B | — | `ophub/u-boot` (`u-boot/amlogic/overload/u-boot-s905x-s912.bin`) |

---

## Usage

```bash
pip install -r requirements.txt
```

1. Ensure the B860H V2.1 has **no microSD** and **no 12V adapter** connected.
2. Hold the **Power** button and plug the USB A-to-A cable from a **USB hub** into **STB Port 2** (release after 2–3s).
3. Verify `GX-CHIP` (`1B8E:C003`) uses the `libusbK` driver (via Zadig on Windows).
4. **Without unplugging USB**, insert the **Armbian microSD**, plug in the **12V adapter**, and connect **LAN**.
5. Run:
   ```bash
   python boot_armbian.py
   ```
6. Wait ~15 seconds, unplug the USB A-to-A cable, and SSH into Armbian!

---

## Further Improvements & Future Work

- **Permanent 12V Auto-Boot (Internal 8 GB eMMC):**
  - Because 5V-first WorldCup mode latches the eMMC (`CMD1 = 0x40ff8080`), waking up `/dev/mmcblk2` cleanly requires a **12V cold boot with a 1-second R87-to-GND short** (no soldering needed, just tweezers/paperclip).
  - Once eMMC is visible in Armbian, run `armbian-install` (model ID `106` / `B860H`, preserving the signed bootloader or flashing signed `uboot_HG680P.bin`) so the STB cold-boots Armbian automatically on 12V without a PC.
- **ZTE B860H V5 (Amlogic S905X2 / G12A) Notes:**
  - Different SoC generation (**G12A** vs **GXL**): USB port does not power the board (requires 12V adapter) and requires G12A-specific short-pin + G12A BootROM protocol (AMLC / password / signed G12A BL2) rather than GXL `0xc0df`/`0xc0e1`.
  - Newer OTA builds ("firmware bejat") enforce stricter secure boot locks; future experiments should start with read-only `identify` and register dumps over the same VIA USB hub + `libusbK` setup.
