"""tools/rgh/make_launcher.py on a small made-up game and title update: no
Microsoft or game files are needed. With powerpc-linux-gnu-gcc-11 and qemu-ppc
the finished image is also run, to see the plugin load before the game starts."""
import hashlib
import os
import shutil
import struct
import subprocess
import sys
import tempfile

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'tools', 'rgh'))
import make_launcher as m  # noqa: E402

KEY = bytes(range(16))      # stands in for the retail key
BASE, SIZE, SEC, FMT, IMP, EXE = 0x82000000, 0x40000, 0x200, 0x100, 0x120, 0x1A0
GAME, STUB = 0x11000, 0x11100
passed = failed = 0


def check(what, ok):
    global passed, failed
    passed, failed = passed + bool(ok), failed + (not ok)
    if not ok:
        print('FAILED:', what)


def encrypt(key, data):
    e = Cipher(algorithms.AES(key), modes.CBC(bytes(16))).encryptor()
    return e.update(bytes(data)) + e.finalize()


def finish(x):
    """Fills in the hashes of a made-up .xex."""
    pages, image = x.hashes()
    x.head[SEC + 0x184:SEC + 0x184 + len(pages)] = pages
    x.head[SEC + 0x114:SEC + 0x128] = image
    x.head[SEC + 0x164:SEC + 0x178] = x.header_hash()


def game(session, version, text_size, extra=b''):
    image = bytearray(SIZE)
    struct.pack_into('<I', image, 0x3C, 0x80)
    struct.pack_into('<HH', image, 0x80 + 4, 0x1F2, 2)
    struct.pack_into('<H', image, 0x80 + 20, 0)
    for i, (name, at, size, flags) in enumerate(((b'.rdata', 0x400, 0x100, 0x40000040), (b'.text', 0x10000, text_size, 0x60000020))):
        struct.pack_into('<8sIIII12xI', image, 0x98 + 40 * i, name, size, at, size, at, flags)
    image[0x10000:0x10000 + text_size] = b'\x60\0\0\0' * (text_size // 4)
    struct.pack_into('>I', image, GAME, 0x4E800020)
    struct.pack_into('>4I', image, STUB, 0x01000199, 0x02000199, 0x7D6903A6, 0x4E800420)
    image[0x20000:0x20000 + len(extra)] = extra
    head = bytearray(0x400)
    opts = ((m.FILE_FORMAT, FMT), (m.ENTRY, BASE + GAME), (m.BASE, BASE), (m.IMPORTS, IMP), (m.EXECUTION, EXE))
    struct.pack_into('>4s5I', head, 0, b'XEX2', 1, len(head), 0, SEC, len(opts))
    for i, o in enumerate(opts):
        struct.pack_into('>II', head, 0x18 + 8 * i, *o)
    struct.pack_into('>IHHII', head, FMT, 16, 0, 1, 0x30000, SIZE - 0x30000)
    names = b'xboxkrnl.exe\0\0\0\0'
    struct.pack_into('>III', head, IMP, 12 + len(names) + 0x2C, len(names), 1)
    head[IMP + 12:IMP + 12 + len(names)] = names
    t = IMP + 12 + len(names)
    struct.pack_into('>I', head, t, 0x2C)
    struct.pack_into('>BBHI', head, t + 0x24, 0, 0, 1, BASE + STUB)
    struct.pack_into('>4I', head, EXE, 1, version, version, 0x12345678)
    struct.pack_into('>I', head, SEC + 4, SIZE)
    head[SEC + 8:SEC + 0x108] = hashlib.sha256(b'%d' % version).digest() * 8
    struct.pack_into('>II', head, SEC + 0x10C, 0, BASE)
    head[SEC + 0x150:SEC + 0x160] = encrypt(KEY, session)
    struct.pack_into('>I', head, SEC + 0x180, 4)
    for i, kind in enumerate((3, 1, 2, 2)):
        struct.pack_into('>I', head, SEC + 0x184 + 24 * i, 1 << 4 | kind)
    x = m.Xex.__new__(m.Xex)
    x.head, x.image, x.key = head, image, session
    finish(x)
    return x


def packed(x, session):
    f = bytearray(x.head)
    struct.pack_into('>H', f, FMT + 4, 1)
    y = m.Xex.__new__(m.Xex)
    y.head, y.image = f, x.image
    f[SEC + 0x164:SEC + 0x178] = y.header_hash()
    return bytes(f) + encrypt(session, x.image[:0x30000])


class Writer:
    """LZX bits, the way the reader expects them."""
    def __init__(self):
        self.bits = '0'                 # no call translation

    def put(self, value, n):
        self.bits += format(value, '0%db' % n) if n else ''

    def done(self):
        b = self.bits + '0' * (-len(self.bits) % 16)
        return b''.join(struct.pack('<H', int(b[i:i + 16], 2)) for i in range(0, len(b), 16))


def lzx_stored(data):
    w = Writer()
    w.put(3, 3)
    w.put(len(data), 24)
    return w.done() + struct.pack('<III', 1, 1, 1) + data


def lzx_match(new, size):
    """`new`, then the rest copied from the same place in the old data."""
    w = Writer()
    w.put(1, 3)
    w.put(size, 24)
    lengths = [9] * 256 + [0] * (8 * 30)
    offset = size                       # from the old copy, which lies right before
    slot = next(s for s in range(29, 3, -1) if start(s) <= offset + 2)
    lengths[256 + 8 * slot + 7] = 1     # a match of 9 or more
    tree(w, lengths[:256])
    tree(w, lengths[256:])
    tail = [0] * 249
    tail[0], tail[248] = 1, 1
    tree(w, tail)
    for c in new:                       # 9-bit codes come after the one 1-bit code
        w.put(256 + c, 9)
    left = size - len(new)              # in matches of 257 and 9
    long = next(i for i in range(9) if (left - 257 * i) % 9 == 0)
    for n in [257] * long + [9] * ((left - 257 * long) // 9):
        w.put(0, 1)
        w.put(0 if n == 9 else 1, 1)
        w.put(offset + 2 - start(slot), slot // 2 - 1)
    return w.done()


def start(slot):
    return sum(0 if s < 4 else 1 << (s // 2 - 1) for s in range(slot)) + min(slot, 4)


def tree(w, lengths):
    used = sorted({(17 - n) % 17 for n in lengths})
    bits = max(1, (len(used) - 1).bit_length())
    if len(used) == 1:
        used.append((used[0] + 1) % 17)
        used.sort()
    for i in range(20):
        w.put(bits if i in used else 0, 4)
    for n in lengths:
        w.put(used.index((17 - n) % 17), bits)


def delta(old, new, data):
    """One block turning old into new, stored the given way."""
    size, raw = data
    return struct.pack('>IIHH', old, new, size, len(raw) if not isinstance(raw, int) else raw) + (b'' if isinstance(raw, int) else raw)


def title_update(old, new, old_session, new_session):
    """A default.xexp that turns one made-up game into the other."""
    whole = delta(0, 0, (len(new.head), lzx_stored(bytes(new.head)))) + bytes(12)
    head = bytearray(0x1000)
    d, f = 0x300, 0x40
    opts = ((m.DELTA, d), (m.FILE_FORMAT, f))
    struct.pack_into('>4s5I', head, 0, b'XEX2', 0x18, len(head), 0, 0x100, len(opts))
    for i, o in enumerate(opts):
        struct.pack_into('>II', head, 0x18 + 8 * i, *o)
    patch_session = hashlib.md5(b'patch').digest()
    head[0x100 + 0x150:0x100 + 0x160] = encrypt(new_session, patch_session)
    struct.pack_into('>I', head, d, 76 + len(whole))
    head[d + 12:d + 32] = hashlib.sha1(old.head[SEC + 8:SEC + 0x108]).digest()
    head[d + 32:d + 48] = encrypt(new_session, old_session)
    struct.pack_into('>I', head, d + 48, len(new.head))
    head[d + 76:d + 76 + len(whole)] = whole
    # the image, in two parts: text, then data (moved, zeroed and copied)
    text = bytes(new.image[0x10000:0x18000])
    parts = [delta(0x10000, 0x10000, (0x8000, lzx_stored(text))) + delta(0, 0, (0x1000, lzx_match(bytes(new.image[:256]), 0x1000))),
             delta(0x20000, 0x28000, (0x100, 1)) + delta(0, 0x20000, (0x100, 0))]
    body, following = b'', (0, bytes(20))
    for p in reversed(parts):
        p += bytes(-(24 + len(p)) % 16 or 16)
        block = struct.pack('>I', following[0]) + following[1] + p
        following = (len(block), hashlib.sha1(block).digest())
        body = block + body
    struct.pack_into('>IHHI', head, f, 36, 1, 3, 0x8000)
    struct.pack_into('>I', head, f + 12, following[0])
    head[f + 16:f + 36] = following[1]
    return bytes(head) + encrypt(patch_session, body)


def package(data):
    """A one-file title update package (STFS, one hash table per level)."""
    blocks = [data[i:i + 0x1000].ljust(0x1000, b'\0') for i in range(0, len(data), 0x1000)]
    out = bytearray(0xB000)
    out[:4] = b'LIVE'
    struct.pack_into('>I', out, 0x340, 0xAD0E)
    out[0x37B] = 1
    struct.pack_into('<H', out, 0x37C, 1)
    out += bytes(0x1000)                # hash table
    name = b'default.xexp'
    entry = bytearray(0x1000)
    entry[:len(name)] = name
    entry[0x28] = len(name)
    entry[0x2F] = 1
    entry[0x32:0x34] = b'\xff\xff'
    struct.pack_into('>I', entry, 0x34, len(data))
    for i in range(len(blocks) + 1):
        struct.pack_into('>I', out, 0xB000 + 0x18 * i + 0x14, i + 1 if 0 < i < len(blocks) else 0xFFFFFF)
    return bytes(out + entry + b''.join(blocks))


RUN = r'''
#include <stdio.h>
#include <string.h>
#include <fcntl.h>
#include <sys/mman.h>
typedef unsigned u32;
static int loads, order, bad;
static u32 load(const char* path, u32 type, u32 version, u32* handle)
{
	volatile char used[512];
	memset((void*)used, 0xCC, sizeof(used));
	loads++;
	if (strcmp(path, "\\Device\\Harddisk0\\Partition1\\ToyPortal\\ToyPortal360.xex") || type != 9 || version || *handle || order++)
		bad++;
	return 0xC0000034; /* no such file: the game has to start all the same */
}
static u32 game(u32 a, u32 b, u32 c, u32 d)
{
	if (a != 0x11 || b != 0x22 || c != 0x33 || d != 0x44 || order++ != 1)
		bad++;
	return 0x77;
}
static void jump(u32 at, void* to)
{
	u32* w = (u32*)at, x = (u32)to;
	w[0] = 0x3D600000 | x >> 16; w[1] = 0x616B0000 | (x & 0xFFFF); w[2] = 0x7D6903A6; w[3] = 0x4E800420;
}
int main(int argc, char** argv)
{
	int f = open(argv[1], O_RDONLY);
	if (mmap((void*)BASE, SIZE, PROT_READ | PROT_WRITE | PROT_EXEC, MAP_PRIVATE | MAP_FIXED, f, 0) == MAP_FAILED)
		return 2;
	jump(STUB, load);
	jump(GAME, game);
	return !(((u32(*)(u32, u32, u32, u32))START)(0x11, 0x22, 0x33, 0x44) == 0x77 && loads == 1 && order == 2 && !bad);
}
'''


def run_it(folder, name, x):
    if not shutil.which('powerpc-linux-gnu-gcc-11') or not shutil.which('qemu-ppc'):
        return
    with open(folder + '/image', 'wb') as f:
        f.write(x.image)
    with open(folder + '/run.c', 'w') as f:
        f.write(RUN)
    values = dict(BASE=BASE, SIZE=SIZE, STUB=BASE + STUB, GAME=BASE + GAME, START=m.option(x.head, m.ENTRY, 'entry'))
    subprocess.check_call(['powerpc-linux-gnu-gcc-11', '-O1', '-static', '-w', folder + '/run.c', '-o', folder + '/run'] +
                          ['-D%s=0x%xu' % v for v in values.items()])
    check(name + ': plugin loaded, then the game, with its registers', subprocess.call(['qemu-ppc', folder + '/run', folder + '/image']) == 0)


def refused(what, *args):
    try:
        m.make(*args)
    except m.Problem as e:
        check(what, str(e))
        return
    check(what, False)


def main():
    old_session, new_session = hashlib.md5(b'old').digest(), hashlib.md5(b'new').digest()
    old = game(old_session, 0x100, 0x3000, b'level data' * 20)
    new = game(new_session, 0x300, 0x4000)
    new.image[0x28000:0x28100] = old.image[0x20000:0x20100]
    new.image[0x90:0x94] = b'v2!!'
    finish(new)
    stdout, sys.stdout = sys.stdout, open(os.devnull, 'w')
    with tempfile.TemporaryDirectory() as d:
        def put(name, data):
            with open(os.path.join(d, name), 'wb') as f:
                f.write(data)
            return os.path.join(d, name)
        original = packed(old, old_session)
        game_file, plain = put('default.xex', original), put('plain.xex', bytes(old.head) + bytes(old.image[:0x30000]))
        xexp = title_update(old, new, old_session, new_session)
        patch, tu, out = put('default.xexp', xexp), put('tu00000003_00000000', package(xexp)), os.path.join(d, 'out.xex')

        def result(*args):
            m.make(*args)
            with open(out, 'rb') as f:
                return m.Xex(f.read(), None)
        cases = (('encrypted', old, (game_file, None, out, KEY, m.DLL)), ('decrypted, no key', old, (plain, None, out, None, m.DLL)),
                 ('with default.xexp', new, (game_file, patch, out, KEY, m.DLL)), ('with the package', new, (game_file, tu, out, KEY, m.DLL)))
        for name, want, args in cases:
            x = result(*args)
            start_at = m.option(x.head, m.ENTRY, 'entry') - BASE
            code = m.loader(BASE + start_at, BASE + STUB, BASE + GAME, m.DLL)
            check(name + ': only the loader was added', x.image[start_at:start_at + len(code)] == code and
                  x.image[:start_at] == want.image[:start_at] and x.image[start_at + len(code):] == want.image[start_at + len(code):])
            check(name + ': right after the code', start_at == (0x13000 if want is old else 0x14000))
            check(name + ': hashes fit', all(x.hashes_ok()))
            check(name + ": the original's version", x.head[EXE + 4:EXE + 12] == old.head[EXE + 4:EXE + 12])
            run_it(d, name, x)
        with open(game_file, 'rb') as f:
            check('the game itself is left alone', f.read() == original)
        os.remove(out)
        refused('no key', game_file, None, out, None, m.DLL)
        refused('wrong key', game_file, None, out, bytes(16), m.DLL)
        refused('named default.xex', plain, None, os.path.join(d, 'sub', 'default.xex'), None, m.DLL)
        refused('over the game', plain, None, plain, None, m.DLL)
        refused('not an xex', tu, None, out, KEY, m.DLL)
        other = put('other.xex', packed(game(old_session, 0x200, 0x3000), old_session))
        refused("another version's update", other, patch, out, KEY, m.DLL)
        broken = bytearray(xexp)
        broken[-20] ^= 1
        refused('damaged update', game_file, put('broken.xexp', bytes(broken)), out, KEY, m.DLL)
        full = game(old_session, 0x100, 0x3000)
        full.image[0x13000:0x13100] = b'\1' * 0x100
        finish(full)
        refused('no room', put('full.xex', bytes(full.head) + bytes(full.image[:0x30000])), None, out, None, m.DLL)
        check('nothing saved after a refusal', not os.path.exists(out))
    sys.stdout = stdout
    print('rgh launcher: %d passed, %d failed' % (passed, failed))
    return failed != 0


if __name__ == '__main__':
    sys.exit(main())
