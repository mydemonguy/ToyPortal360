#!/usr/bin/env python3
"""Makes default_toyportal.xex: a copy of a game's default.xex that loads
ToyPortal360 before the game's own code starts. For RGH/JTAG consoles.

    python3 make_launcher.py default.xex --key HEX
    python3 make_launcher.py default.xex --update tu0000000e_00000000 --key HEX

default.xex   the game's own file, from your copy of the game
--update      the game's title update: the package from
              Content/0000000000000000/<title id>/000B0000/, or the
              default.xexp from inside it
--key         the retail XEX key, 32 hex digits (or set XEX_KEY). Not included.
              Not needed for a decrypted .xex without an update.

Needs Python 3.8+ and `pip install cryptography`. Your files are only read.

Why the update has to go in: the console patches default.xex in memory with
the update's default.xexp because of its name. A copy under another name is
not patched, but still gets the update's data files, and the two don't match
(Disney Infinity 3.0 crashes while setting up its shaders). So the patch is
applied here, the way the console does it, checking every checksum on the way.
The version in the header stays the original's, so the update's data files are
still found.

Then a loader of about 150 bytes goes into the unused space after the game's
code, and becomes the entry point. It calls XexLoadImage for the plugin and
jumps to the game's real entry point, whether or not that worked. The page,
image and header hashes are redone; the signature is not, which is why this
needs a console that doesn't check it.
"""
import argparse
import hashlib
import os
import struct
import sys

DLL = r'\Device\Harddisk0\Partition1\ToyPortal\ToyPortal360.xex'

# XEX optional header keys
FILE_FORMAT, DELTA, ENTRY, BASE, IMPORTS, EXECUTION = 0x3FF, 0x5FF, 0x10100, 0x10201, 0x103FF, 0x40006


class Problem(Exception):
    pass


def u32(b, o):
    return struct.unpack_from('>I', b, o)[0]


def u16(b, o):
    return struct.unpack_from('>H', b, o)[0]


def options(b):
    """key -> (offset of the entry, its value)"""
    return {u32(b, 0x18 + 8 * i): (0x18 + 8 * i, u32(b, 0x1C + 8 * i)) for i in range(u32(b, 0x14))}


def option(b, key, what):
    found = options(b).get(key)
    if not found:
        raise Problem('this file has no ' + what)
    return found[1]


# ---- decryption ---------------------------------------------------------------

def decrypt(key, data):
    try:
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    except ImportError:
        raise Problem('the cryptography package is missing: pip install cryptography')
    data = bytes(data[:len(data) & ~15])
    d = Cipher(algorithms.AES(key), modes.CBC(bytes(16))).decryptor()
    return d.update(data) + d.finalize()


# ---- LZX, as in the title updates' delta blocks -----------------------------------

class Bits:
    """LZX's bit stream: 16-bit little-endian words, highest bit first."""

    def __init__(self, data):
        self.data, self.pos, self.buf, self.n = data, 0, 0, 0

    def need(self, n):
        while self.n < n:
            d, p = self.data, self.pos
            w = (d[p] if p < len(d) else 0) | (d[p + 1] if p + 1 < len(d) else 0) << 8
            self.pos += 2
            self.buf = (self.buf << 16 | w) & 0xFFFFFFFFFFFF
            self.n += 16

    def read(self, n):
        if not n:
            return 0
        self.need(n)
        self.n -= n
        return (self.buf >> self.n) & ((1 << n) - 1)

    def symbol(self, table):
        bits, entries = table
        self.need(bits)
        entry = entries[(self.buf >> (self.n - bits)) & ((1 << bits) - 1)]
        if entry is None:
            raise Problem('damaged update: bad code')
        self.n -= entry[1]
        return entry[0]


def code_table(lengths):
    bits = max(lengths, default=0)
    if not bits:
        return 1, [None, None]
    entries = []
    for n in range(1, bits + 1):
        for symbol, length in enumerate(lengths):
            if length == n:
                entries += [(symbol, n)] * (1 << (bits - n))
    if len(entries) > 1 << bits:
        raise Problem('damaged update: bad code lengths')
    return bits, entries + [None] * ((1 << bits) - len(entries))


def read_lengths(b, lengths, first, last):
    pre = code_table([b.read(4) for _ in range(20)])
    i = first
    while i < last:
        z = b.symbol(pre)
        if z == 17 or z == 18:
            run = b.read(4) + 4 if z == 17 else b.read(5) + 20
            value = 0
        elif z == 19:
            run = b.read(1) + 4
            value = (lengths[i] - b.symbol(pre)) % 17
        else:
            run, value = 1, (lengths[i] - z) % 17
        for _ in range(min(run, last - i)):
            lengths[i] = value
            i += 1


def lzx(data, size, window, reference):
    """Unpacks one block. Matches may reach back into `reference`."""
    slots = {15: 30, 16: 32, 17: 34, 18: 36, 19: 38, 20: 42, 21: 50}.get(window.bit_length() - 1)
    if not slots:
        raise Problem('unknown window size in the update')
    footer = [0 if s < 4 else min(s // 2 - 1, 17) for s in range(slots)]
    start = [0]
    for f in footer:
        start.append(start[-1] + (1 << f))
    out = bytearray(window - len(reference)) + reference if len(reference) < window else bytearray(reference)
    begin = len(out)
    end = begin + size
    b = Bits(data)
    if b.read(1):
        raise Problem('x86 call translation in an Xbox 360 update')
    main, length = [0] * (256 + 8 * slots), [0] * 249
    r0 = r1 = r2 = 1
    left = kind = 0
    frame = begin + 0x8000
    while len(out) < end:
        if not left:
            kind = b.read(3)
            left = b.read(16) << 8 | b.read(8)
            if kind == 2:
                aligned = code_table([b.read(3) for _ in range(8)])
            if kind in (1, 2):
                read_lengths(b, main, 0, 256)
                read_lengths(b, main, 256, len(main))
                main_t = code_table(main)
                read_lengths(b, length, 0, 249)
                length_t = code_table(length)
            elif kind == 3:
                if b.n == 0:
                    b.pos += 2      # already aligned: a whole word is skipped
                b.pos -= 2 * (b.n // 16)
                b.n = 0
                r0, r1, r2 = struct.unpack_from('<III', b.data, b.pos)
                b.pos += 12
            else:
                raise Problem('damaged update: bad block type')
        stop = min(end, frame, len(out) + left)
        before = len(out)
        if kind == 3:
            n = stop - before
            out += b.data[b.pos:b.pos + n]
            b.pos += n
            if len(out) != stop:
                raise Problem('damaged update: it ends too early')
            if left == n and b.pos & 1:
                b.pos += 1
        else:
            while len(out) < stop:
                s = b.symbol(main_t)
                if s < 256:
                    out.append(s)
                    continue
                s -= 256
                n = s & 7
                if n == 7:
                    n += b.symbol(length_t)
                n += 2
                slot = s >> 3
                if slot == 0:
                    offset = r0
                elif slot == 1:
                    offset, r0, r1 = r1, r1, r0
                elif slot == 2:
                    offset, r0, r2 = r2, r2, r0
                else:
                    extra = footer[slot]
                    if kind == 2 and extra >= 3:
                        offset = start[slot] - 2 + (b.read(extra - 3) << 3)
                        offset += b.symbol(aligned)
                    else:
                        offset = start[slot] - 2 + b.read(extra)
                    r0, r1, r2 = offset, r0, r1
                at = len(out) - offset
                if at < 0 or offset < 1:
                    raise Problem('damaged update: bad match')
                if offset >= n:
                    out += out[at:at + n]
                else:
                    out += (out[at:] * (n // offset + 1))[:n]
        left -= len(out) - before
        if left < 0 or len(out) > end:
            raise Problem('damaged update: a block is too long')
        if len(out) >= frame:       # each 32 KB ends on a whole word
            frame += 0x8000
            if kind != 3 or not left:
                b.n -= b.n % 16
    return bytes(out[begin:end])


def apply_delta(blocks, to, window):
    p = 0
    while p + 12 <= len(blocks):
        old, new = u32(blocks, p), u32(blocks, p + 4)
        size, packed = u16(blocks, p + 8), u16(blocks, p + 10)
        if not (old or new or size or packed):
            break
        p += 12
        if packed == 0:
            to[new:new + size] = bytes(size)
        elif packed == 1:
            to[new:new + size] = to[old:old + size]
        else:
            to[new:new + size] = lzx(bytes(blocks[p:p + packed]), size, window,
                                     bytes(to[old:old + size]).ljust(size, b'\0'))
            p += packed


# ---- the title update package (LIVE/PIRS/CON) -----------------------------------------

def file_from_package(path, wanted):
    """Reads one file out of an STFS package."""
    with open(path, 'rb') as f:
        head = f.read(0x400)
        base = (u32(head, 0x340) + 0xFFF) & ~0xFFF
        shift = 0 if head[0x37B] & 1 else 1     # one or two copies of the hash tables
        count = struct.unpack_from('<H', head, 0x37C)[0]
        table = head[0x37E] | head[0x37F] << 8 | head[0x380] << 16

        def block(n):
            at = n + ((n // 0xAA + 1) << shift)
            if n >= 0xAA:
                at += (n // 0x70E4 + 1) << shift
            if n >= 0x70E4:
                at += 1 << shift
            f.seek(base + at * 0x1000)
            return f.read(0x1000)

        def following(n):
            group = n // 0xAA
            at = group * (0xAA + (1 << shift))
            if group:
                at += (group // 0xAA + 1) << shift
                if group // 0xAA:
                    at += 1 << shift
            f.seek(base + at * 0x1000 + (n % 0xAA) * 0x18 + 0x14)
            return u32(f.read(4), 0) & 0xFFFFFF

        for _ in range(count):
            names = block(table)
            for i in range(0, 0x1000, 64):
                e = names[i:i + 64]
                if e[:e[0x28] & 0x3F].decode('latin-1').lower() != wanted or e[0x28] & 0x80:
                    continue
                size, n, out = u32(e, 0x34), e[0x2F] | e[0x30] << 8 | e[0x31] << 16, bytearray()
                while len(out) < size:
                    got = block(n)
                    if not got:
                        raise Problem('the title update package is cut short')
                    out += got
                    n = n + 1 if e[0x28] & 0x40 else following(n)
                return bytes(out[:size])
            table = following(table)
    raise Problem('there is no %s in this title update' % wanted)


# ---- the .xex ---------------------------------------------------------------------

class Xex:
    """Header and unpacked image, both changeable."""

    def __init__(self, data, key):
        if data[:4] != b'XEX2':
            raise Problem('not an Xbox 360 .xex file')
        self.head = bytearray(data[:u32(data, 8)])
        f = option(data, FILE_FORMAT, 'file format header')
        encrypted, packed = u16(data, f + 4), u16(data, f + 6)
        if packed != 1:
            raise Problem('this .xex is packed in a way this script does not read (type %d); '
                          'save it uncompressed with an XEX tool first' % packed)
        body = data[u32(data, 8):]
        self.key = decrypt(need_key(key), data[self.sec + 0x150:self.sec + 0x160]) if key else None
        if encrypted:
            need_key(key)
            body = decrypt(self.key, body)
        self.image, p = bytearray(), 0
        for stored, zeros in self.blocks():
            self.image += body[p:p + stored] + bytes(zeros)
            p += stored
        self.image = self.image.ljust(u32(self.head, self.sec + 4), b'\0')
        if not all(self.hashes_ok()):
            raise Problem('the checksums do not match: a wrong key, or a damaged or changed .xex')

    @property
    def sec(self):
        return u32(self.head, 16)

    def blocks(self):
        f = option(self.head, FILE_FORMAT, 'file format header')
        return [(u32(self.head, f + 8 + 8 * i), u32(self.head, f + 12 + 8 * i))
                for i in range((u32(self.head, f) - 8) // 8)]

    def page_size(self):
        return 0x1000 if u32(self.head, self.sec + 0x10C) & 0x10000000 else 0x10000

    def page_kinds(self):
        kinds = []
        for i in range(u32(self.head, self.sec + 0x180)):
            v = u32(self.head, self.sec + 0x184 + 24 * i)
            kinds += [v & 15] * (v >> 4)
        return kinds

    def hashes(self):
        """The page descriptors, image hash and header hash that fit the contents."""
        at, count, size = self.sec + 0x184, u32(self.head, self.sec + 0x180), self.page_size()
        each = [bytes(self.head[at + 24 * i:at + 24 * i + 24]) for i in range(count)]
        ends, o = [], 0
        for d in each:
            ends.append((o, (u32(d, 0) >> 4) * size))
            o += ends[-1][1]
        following = None
        for i in reversed(range(count)):
            if following:
                each[i] = each[i][:4] + following
            o, n = ends[i]
            following = hashlib.sha1(bytes(self.image[o:o + n]).ljust(n, b'\0') + each[i]).digest()
        return b''.join(each), following

    def header_hash(self):
        return hashlib.sha1(bytes(self.head[self.sec + 0x17C:]) + bytes(self.head[:self.sec + 8])).digest()

    def hashes_ok(self):
        pages, image = self.hashes()
        s = self.sec
        return (pages == self.head[s + 0x184:s + 0x184 + len(pages)], image == self.head[s + 0x114:s + 0x128],
                self.header_hash() == self.head[s + 0x164:s + 0x178])

    def update(self, patch, key):
        """What the console does with default.xexp when it loads default.xex."""
        head, sec = self.head, self.sec
        d = option(patch, DELTA, 'patch header: it is not a default.xexp')
        f = option(patch, FILE_FORMAT, 'file format header')
        window = u32(patch, f + 8)
        if hashlib.sha1(head[sec + 8:sec + 0x108]).digest() != patch[d + 12:d + 32]:
            raise Problem('this update is for another version of the game')
        # the header first
        size, old, moved, new = (u32(patch, d + o) for o in (48, 52, 56, 60))
        size = size or new + moved
        if old:
            head[new:new + moved] = head[old:old + moved]
        head.extend(bytes(max(0, size - len(head))))
        apply_delta(patch[d + 76:d + u32(patch, d)], head, window)
        del head[size:]
        sec = self.sec
        game_key = decrypt(need_key(key), head[sec + 0x150:sec + 0x160])
        if decrypt(game_key, patch[d + 32:d + 48]) != self.key:
            raise Problem('the update does not fit this .xex')
        # then the image
        s = u32(patch, 16)
        body = decrypt(decrypt(game_key, patch[s + 0x150:s + 0x160]), patch[u32(patch, 8):])
        image, size = self.image, u32(head, sec + 4)
        image.extend(bytes(max(0, size - len(image))))
        old, moved, new = (u32(patch, d + o) for o in (64, 68, 72))
        if old:
            image[new:new + moved] = image[old:old + moved]
        n, expected, p = u32(patch, f + 12), patch[f + 16:f + 36], 0
        while n:
            part = body[p:p + n]
            if hashlib.sha1(part).digest() != expected:
                raise Problem('damaged update: a checksum does not match')
            apply_delta(part[24:], image, window)
            p += n
            n, expected = u32(part, 0), part[4:24]
        del image[size:]
        if not all(self.hashes_ok()):
            raise Problem('the updated game does not have the checksums it should')

    def imports(self):
        """(module, ordinal) -> address of the call stub"""
        head, base = self.head, option(self.head, BASE, 'load address')
        t = option(head, IMPORTS, 'imports')
        size, count = u32(head, t + 4), u32(head, t + 8)
        names = [n.decode('latin-1').lower() for n in bytes(head[t + 12:t + 12 + size]).split(b'\0') if n]
        t += 12 + size
        found = {}
        for _ in range(count):
            for i in range(u16(head, t + 0x26)):
                address = u32(head, t + 0x28 + 4 * i)
                v = u32(self.image, address - base)
                if v >> 24 == 1:
                    found.setdefault((names[head[t + 0x25]], v & 0xFFFF), address)
            t += u32(head, t)
        return found

    def save(self, path):
        body, p = bytearray(), 0
        for stored, zeros in self.blocks():
            if any(self.image[p + stored:p + stored + zeros]):
                raise Problem('the update puts data where the file cannot hold any')
            body += self.image[p:p + stored]
            p += stored + zeros
        with open(path, 'wb') as f:
            f.write(self.head + body)


def need_key(key):
    if not key:
        raise Problem('this needs the retail XEX key: --key, or the XEX_KEY environment variable')
    return key


# ---- the loader -------------------------------------------------------------------

def loader(at, load_image, game, dll):
    """PowerPC code for address `at`; r3-r6 and the stack are the game's again after it."""
    code = [
        0x7D8802A6, 0x9181FFF8, 0x9421FF80,                 # mflr r12; stw r12,-8(r1); stwu r1,-128(r1)
        0x90610060, 0x90810064, 0x90A10068, 0x90C1006C,     # save r3-r6
        0x38000000, 0x90010050,                             # handle = 0
        0, 0,                                               # r3 = the path
        0x38800009, 0x38A00000, 0x38C10050,                 # r4 = 9 (a title's DLL), r5 = 0, r6 = &handle
        0,                                                  # bl XexLoadImage
        0x80610060, 0x80810064, 0x80A10068, 0x80C1006C,     # restore r3-r6
        0x38210080, 0x8181FFF8, 0x7D8803A6,                 # addi r1,r1,128; lwz r12,-8(r1); mtlr r12
        0,                                                  # b game
    ]
    path = at + 4 * len(code)

    def branch(i, to, link):
        d = to - (at + 4 * i)
        if not -0x2000000 <= d < 0x2000000:
            raise Problem('the game is too large for the loader')
        return 0x48000000 | (d & 0x3FFFFFC) | link

    code[9] = 0x3C600000 | path >> 16
    code[10] = 0x60630000 | (path & 0xFFFF)
    code[14] = branch(14, load_image, 1)
    code[22] = branch(22, game, 0)
    out = struct.pack('>%dI' % len(code), *code) + dll.encode('ascii') + b'\0'
    return out + bytes(-len(out) % 4)


def add_loader(x, dll):
    base = option(x.head, BASE, 'load address')
    entry_at, game = options(x.head)[ENTRY]
    load_image = x.imports().get(('xboxkrnl.exe', 0x199))
    if not load_image:
        raise Problem('this game does not import XexLoadImage, so the loader cannot call it')
    image, kinds, size = x.image, x.page_kinds(), x.page_size()
    pe = struct.unpack_from('<I', image, 0x3C)[0]
    sections = pe + 24 + struct.unpack_from('<H', image, pe + 20)[0]
    for i in range(struct.unpack_from('<H', image, pe + 6)[0]):
        s = sections + 40 * i
        length, at = struct.unpack_from('<II', image, s + 8)
        if not struct.unpack_from('<I', image, s + 36)[0] & 0x20000000:
            continue                            # not code
        o = (at + length + 15) & ~15
        code = loader(base + o, load_image, game, dll)
        end, p = o + len(code), 0
        for stored, zeros in x.blocks():        # it has to be in the file, not in left-out zeros
            if p <= o and end <= p + stored:
                break
            p += stored + zeros
        else:
            continue
        if any(image[o:end]) or o // size != (end - 1) // size or kinds[o // size] != 1:
            continue                            # taken, or not all in a page of code
        image[o:end] = code
        struct.pack_into('>I', x.head, entry_at + 4, base + o)
        return base + o
    raise Problem("there is no room for the loader after this game's code")


def make(game, update, out, key, dll):
    for p in (game, update):
        if p and os.path.exists(out) and os.path.samefile(p, out):
            raise Problem('the output would overwrite ' + p)
    if os.path.basename(out).lower() == 'default.xex':
        raise Problem('give the output another name: the console would patch a default.xex a second time')
    with open(game, 'rb') as f:
        x = Xex(f.read(), key)
    info = option(x.head, EXECUTION, 'execution info')
    versions = bytes(x.head[info + 4:info + 12])
    print('Game: title %08X' % u32(x.head, info + 12))
    if update:
        with open(update, 'rb') as f:
            magic = f.read(4)
        if magic == b'XEX2':
            with open(update, 'rb') as f:
                patch = f.read()
        elif magic in (b'LIVE', b'PIRS', b'CON '):
            patch = file_from_package(update, 'default.xexp')
        else:
            raise Problem('%s is neither a title update nor a default.xexp' % update)
        print('Applying the title update (a few seconds)...')
        x.update(patch, need_key(key))
    else:
        print('No title update given. If the console has one for this game, make it again with --update.')
    at = add_loader(x, dll)
    # Saved decrypted, with the original's version numbers and hashes that fit.
    struct.pack_into('>H', x.head, option(x.head, FILE_FORMAT, 'file format header') + 4, 0)
    info = option(x.head, EXECUTION, 'execution info')
    x.head[info + 4:info + 12] = versions
    pages, image = x.hashes()
    s = x.sec
    x.head[s + 0x184:s + 0x184 + len(pages)] = pages
    x.head[s + 0x114:s + 0x128] = image
    x.head[s + 0x164:s + 0x178] = x.header_hash()
    x.save(out)
    # Read it back as a stranger would: this checks the hashes again.
    with open(out, 'rb') as f:
        if Xex(f.read(), None).image != x.image:
            raise Problem('the saved file does not read back the same')
    print('Loader at %08X, loads %s' % (at, dll))
    print('Saved %s (%d bytes)' % (out, os.path.getsize(out)))


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('game', help="the game's default.xex")
    p.add_argument('--update', help="the game's title update package, or its default.xexp")
    p.add_argument('--key', default=os.environ.get('XEX_KEY'), help='the retail XEX key, 32 hex digits')
    p.add_argument('--out', help='default: default_toyportal.xex next to the game')
    p.add_argument('--dll', default=DLL, help='where the plugin is on the console (default: %(default)s)')
    a = p.parse_args()
    try:
        try:
            key = bytes.fromhex(a.key) if a.key else None
        except ValueError:
            key = b''
        if key is not None and len(key) != 16:
            raise Problem('the key has to be 32 hex digits')
        out = a.out or os.path.join(os.path.dirname(a.game), 'default_toyportal.xex')
        make(a.game, a.update, out, key, a.dll)
    except (Problem, OSError) as e:
        sys.exit('make_launcher: %s' % e)


if __name__ == '__main__':
    main()
