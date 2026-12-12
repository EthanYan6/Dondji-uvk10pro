#!/usr/bin/env python3
"""Flash the UV-K10 Pro application image over USB CDC in DFU mode.

Radio state: power off, hold PTT, power on until the screen shows the
progress bar (K10 bootloader). Protocol documented in
docs/k10-capabilities.md §3.2:

  * every frame: AB CD <len16LE> <xor16(payload + crc16-8408LE)> DC BA
  * bootloader broadcasts beacons 0x02C0 (UID @4..20, BL version @20..36)
  * handshake: 0x02D8 + 4 ASCII chars of the BL version (sent 3x)
  * page write: 0x02C1 [u32 session][u16 page][u16 pages][u32 0][256 B data]
  * page ack:   0x02C2, page @8, status @10 (0 = ok)

Writes the raw application image to pages starting at 0x08002000 only; the
bootloader, calibration and external flash are not touched.
"""
import argparse
import struct
import sys
import time

PAGE_SIZE = 256
APP_BASE = 0x08002000
APP_END = 0x08020000
USB_ID = (0x36B7, 0x0001)

XOR_TBL = bytes.fromhex("166c14e62e910d402135d5401303e980")

ID_BEACON = 0x02C0
ID_PAGE = 0x02C1
ID_PAGE_ACK = 0x02C2
ID_HELLO = 0x02D8


def crc16_8408(data):
    c = 0xFFFF
    for b in data:
        c ^= b
        for _ in range(8):
            c = (c >> 1) ^ (0x8408 if c & 1 else 0)
    return c ^ 0xFFFF


def xor16(data):
    return bytes(b ^ XOR_TBL[i & 15] for i, b in enumerate(data))


def make_packet(payload):
    if len(payload) % 2:
        payload += b"\x00"
    crc = crc16_8408(payload)
    body = payload + struct.pack("<H", crc)
    wire = xor16(body)
    return b"\xab\xcd" + struct.pack("<H", len(payload)) + wire + b"\xdc\xba"


class BadFrame(Exception):
    pass


class Dfu:
    def __init__(self, port):
        import serial
        self.ser = serial.Serial(port=None, baudrate=38400, timeout=0.1,
                                 write_timeout=5, exclusive=True)
        self.ser.dtr = self.ser.rts = True
        self.ser.port = port
        self.buf = bytearray()

    def __enter__(self):
        self.ser.open()
        self.ser.reset_input_buffer()
        return self

    def __exit__(self, *exc):
        self.ser.close()

    def send(self, payload):
        self.ser.write(make_packet(payload))

    def pump(self):
        n = self.ser.in_waiting
        if n:
            self.buf.extend(self.ser.read(n))

    def next_packet(self, timeout):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.pump()
            while True:
                idx = self.buf.find(b"\xab\xcd")
                if idx < 0:
                    if len(self.buf) > 1:
                        del self.buf[:-1]
                    break
                if len(self.buf) < idx + 4:
                    break
                n = struct.unpack_from("<H", self.buf, idx + 2)[0]
                if n > 1024:
                    del self.buf[:idx + 2]
                    continue
                if len(self.buf) < idx + 8 + n:
                    break
                if self.buf[idx + 6 + n:idx + 8 + n] != b"\xdc\xba":
                    del self.buf[:idx + 2]
                    continue
                raw = self.buf[idx + 4:idx + 6 + n]
                del self.buf[:idx + 8 + n]
                dec = xor16(raw)
                yield dec[:n]
            time.sleep(0.005)
        return


def u16(b, o):
    return b[o] | (b[o + 1] << 8)


def cstr(b, off, maxlen):
    sub = b[off:off + maxlen].split(b"\x00", 1)[0]
    return sub.decode("latin1").strip()


def wait_beacons(io, seconds=25, need=5):
    deadline = time.monotonic() + seconds
    good, last = 0, None
    uid = ver = ""
    for pkt in io.next_packet(timeout=seconds):
        if time.monotonic() > deadline:
            break
        if len(pkt) < 36 or u16(pkt, 0) != ID_BEACON:
            continue
        now = time.monotonic()
        if last is None:
            good, last = 1, now
        else:
            dt = now - last
            if dt < 0.015:
                continue
            good = good + 1 if dt <= 1.5 else 1
            last = now
        uid = pkt[4:20].hex().upper()
        ver = cstr(pkt, 20, 16)
        if good >= need:
            return uid, ver
    raise RuntimeError(f"bootloader beacon not detected (BL={ver!r} uid={uid!r})")


def handshake(io, bl_version):
    payload = struct.pack("<HH", ID_HELLO, 4) + bl_version[:4].encode("ascii")
    sent = 0
    deadline = time.monotonic() + 8
    for pkt in io.next_packet(timeout=8):
        if time.monotonic() > deadline:
            break
        if len(pkt) >= 4 and u16(pkt, 0) == ID_BEACON:
            io.send(payload)
            sent += 1
            if sent >= 3:
                return
    if sent == 0:
        raise RuntimeError("handshake failed: no beacon seen while sending hello")


def flash(io, image, x4, start_page=0, log=print):
    pages = (len(image) + PAGE_SIZE - 1) // PAGE_SIZE
    if APP_BASE + pages * PAGE_SIZE > APP_END:
        raise RuntimeError(f"image too large: {pages} pages exceed the app window")
    t0 = time.monotonic()
    page = start_page
    while page < pages:
        chunk = image[page * PAGE_SIZE:(page + 1) * PAGE_SIZE]
        payload = (struct.pack("<HHIHHI", ID_PAGE, 268, x4, page, pages, 0)
                   + chunk + b"\x00" * (PAGE_SIZE - len(chunk)))
        ok = False
        for attempt in range(1, 6):
            io.send(payload)
            ack_deadline = time.monotonic() + 2
            for pkt in io.next_packet(timeout=2):
                if time.monotonic() > ack_deadline:
                    break
                if len(pkt) >= 12 and u16(pkt, 0) == ID_PAGE_ACK and u16(pkt, 8) == page:
                    ok = u16(pkt, 10) == 0
                    break
            if ok:
                break
            log(f"  page {page}: retry {attempt}/5")
        if not ok:
            raise RuntimeError(
                f"page {page} write failed; resume with --x4 {x4:08x} --start-page {page}")
        page += 1
        if page % 32 == 0 or page == pages:
            done = (page - start_page)
            rate = done * PAGE_SIZE / max(time.monotonic() - t0, 0.001) / 1024
            log(f"  {page}/{pages} pages ({rate:.1f} KiB/s)")
    return pages


def validate(image):
    if len(image) < 256:
        raise RuntimeError("file too small for an application image")
    sp, rv = struct.unpack_from("<II", image, 0)
    if (sp & 0xFFF00000) != 0x20000000:
        raise RuntimeError(f"invalid initial SP 0x{sp:08X} (not RAM)")
    if not (APP_BASE <= rv < APP_END):
        raise RuntimeError(f"reset vector 0x{rv:08X} outside the app window")
    pages = (len(image) + PAGE_SIZE - 1) // PAGE_SIZE
    if APP_BASE + pages * PAGE_SIZE > APP_END:
        raise RuntimeError("image exceeds the 120 KiB app window")
    return sp, rv, pages


def main():
    import serial.tools.list_ports
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--list", action="store_true", help="enumerate K10 USB CDC ports")
    ap.add_argument("--port", help="serial port (e.g. COM13)")
    ap.add_argument("--image", help="raw application image (f4hwn.k10.bin)")
    ap.add_argument("--x4", help="resume session x4 (hex)", default=None)
    ap.add_argument("--start-page", type=int, default=0, help="resume start page")
    ap.add_argument("--probe", action="store_true", help="detect the bootloader only")
    args = ap.parse_args()

    ports = [p.device for p in serial.tools.list_ports.comports() if (p.vid, p.pid) == USB_ID]
    if args.list:
        print("\n".join(ports) or "No K10 USB CDC device (36B7:0001) found.")
        return 0
    port = args.port or (ports[0] if len(ports) == 1 else None)
    if port is None:
        ap.error("supply --port (found: %s)" % ", ".join(ports) if ports else "no K10 device")

    with Dfu(port) as io:
        print("waiting for the K10 bootloader beacon (0x02C0)...")
        uid, ver = wait_beacons(io)
        print(f"  bootloader {ver!r}  UID {uid}")
        if args.probe:
            return 0

        if not args.image:
            ap.error("--image required for flashing")
        image = open(args.image, "rb").read()
        sp, rv, pages = validate(image)
        print(f"  image {len(image)} B, {pages} pages, SP=0x{sp:08X} RV=0x{rv:08X}")

        if args.x4:
            x4 = int(args.x4, 16)
        else:
            x4 = (int(time.time() * 100) & 0xFFFFFFFF)
        handshake(io, ver)
        print("handshake ok, writing internal flash...")
        t0 = time.monotonic()
        flash(io, image, x4, args.start_page, log=print)
        dt = time.monotonic() - t0
        print(f"DONE: {pages} pages in {dt:.1f}s. Power the radio off and on.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (RuntimeError, OSError) as e:
        sys.exit(f"error: {e}")
