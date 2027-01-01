#!/usr/bin/env python3
"""Replace files inside the initramfs of a prebuilt card image, without rebuilding OpenWrt.

  patch-image.py IN.bin OUT.bin root/octshm_card.ko=cardmod/octshm_card.ko etc/rc.local=openwrt/files/etc/rc.local

The image is an ELF kernel with an UNCOMPRESSED newc cpio linked in, so a file can be swapped in
place as long as the new one is not bigger than the old one (strip modules with --strip-debug).
The size field is left alone: the rest is padded (zeros after an ELF, newlines after a script).
"""
import re
import sys


def entries(b):
    for m in re.finditer(rb'070701(?=[0-9A-Fa-f]{104})', b):
        p, out = m.start(), {}
        while b[p:p + 6] == b'070701':
            f = [int(b[p + 6 + 8 * i:p + 14 + 8 * i], 16) for i in range(13)]
            name = b[p + 110:p + 110 + f[11] - 1].decode('latin1')
            data = p + ((110 + f[11] + 3) & ~3)
            out[name] = (data, f[6])
            if name == 'TRAILER!!!':
                break
            p = data + ((f[6] + 3) & ~3)
        if len(out) > 100:
            return out
    sys.exit('no uncompressed cpio found in the image')


def main():
    if len(sys.argv) < 4:
        sys.exit(__doc__)
    b = bytearray(open(sys.argv[1], 'rb').read())
    e = entries(b)
    for a in sys.argv[3:]:
        name, src = a.split('=', 1)
        new = open(src, 'rb').read()
        off, size = e[name]
        if len(new) > size:
            sys.exit(f'{name}: {len(new)} bytes do not fit in {size}')
        pad = b'\0' if new[:4] == b'\x7fELF' else b'\n'
        b[off:off + size] = new + pad * (size - len(new))
        print(f'{name}: {size} -> {len(new)} bytes + padding')
    open(sys.argv[2], 'wb').write(b)


main()
