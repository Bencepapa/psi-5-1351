#!/usr/bin/env python3
"""Run YAML scenarios in VICE through the binary monitor.

    python tools/vicetest.py scenario.yaml [...]          run on the scenario's port target
    python tools/vicetest.py --diff scenario.yaml [...]   run on original and port, compare

Scenario file:
    name: text
    targets:
      port:     {image: path.crt|path.prg, emulator: x64sc, args: [], symbols: {}}
      original: {...}
    cursor: {sprite: 0} | {mem: [lo, hi]}       (per target under targets.X.cursor too)
    intentional:                                differences that are expected, with a reason
      - {kind: screen|colour|sprite|cursor, rows: [13, 14], regs: [0xD015], reason: text}
    steps:
      - wait: 50                                frames
      - until: {pc: 0x3EE9, max: 600}           or {addr: A, eq: V, mask: M, max: N}
      - joy: {press: [up, fire], frames: 4}     or {hold: [...]} / {release: [...]}
      - point: [row, col]                     1351 closed loop on symbols POINTERROW/COL
      - click_text: {row: R, text: T}         point at T in row R and click
      - mouse: {move: [dx, dy], frames: 10}     1351; dy > 0 is up. {button: left, frames: 6}
      - key: {name: e, frames: 4}               or {hold: x} / {release: x}
      - poke: {addr: A, bytes: [..]}
      - screenshot: name
      - dump: {range: [A, B], bank: cpu|ram|io, name: x}
      - assert: {reg: pc|a|x|y|raster, eq: V}   also min / max / mask
      - assert: {addr: A, eq: V}                or bytes: [..]; min / max / mask / bank
      - assert: {row: R, contains: text}        screen codes of A-Z, 0-9, space, punctuation
      - save: {name: x, addr: A}                then assert: {addr: A, gt|lt|ne_saved: x}
      - compare: label                          differential snapshot point, or
        {name: label, only: [screen, colour, sprite, cursor], mem: [[symbol, length]]}
Addresses may be names from the target's symbols.

Targets with a `js` key can run on the repo's JS emulator instead (--js, or emulator: js);
`before:` in a target lists steps only that target runs first.

Input in VICE is injected at the CPU: load checkpoints on $D419/$D41A (1351 pots), $DC00
(joystick port 2) and $DC01 (keyboard rows) patch the register that received the value,
so no host mouse or keyboard is involved.
"""
import argparse, json, os, socket, struct, subprocess, sys, time, zlib
import yaml

VICE_DIRS = [os.environ.get('VICE_DIR', ''), r'C:\dev\c64\GTK3VICE-3.9-win64\bin',
             r'C:\dev\c64\vice\win\bin']
JOY = {'up': 1, 'down': 2, 'left': 4, 'right': 8, 'fire': 16}
# keyboard matrix: name -> (column written to $DC00, row read from $DC01)
_ROWS = [['del', 'return', 'crsr_right', 'f7', 'f1', 'f3', 'f5', 'crsr_down'],
         ['3', 'w', 'a', '4', 'z', 's', 'e', 'lshift'],
         ['5', 'r', 'd', '6', 'c', 'f', 't', 'x'],
         ['7', 'y', 'g', '8', 'b', 'h', 'u', 'v'],
         ['9', 'i', 'j', '0', 'm', 'k', 'o', 'n'],
         ['+', 'p', 'l', '-', '.', ':', '@', ','],
         ['pound', '*', ';', 'home', 'rshift', '=', 'uparrow', '/'],
         ['1', 'leftarrow', 'ctrl', '2', 'space', 'cbm', 'q', 'runstop']]
KEYS = {k: (c, r) for c, col in enumerate(_ROWS) for r, k in enumerate(col)}
REGNAMES = {'a': 'A', 'x': 'X', 'y': 'Y', 'pc': 'PC', 'sp': 'SP', 'raster': 'LIN'}


class Failure(Exception):
    pass


def num(v):
    return int(v, 0) if isinstance(v, str) else v


class Monitor:
    """The VICE binary monitor protocol, API version 2."""

    def __init__(self, port, timeout=60):
        end = time.time() + 30
        while True:
            try:
                self.s = socket.create_connection(('127.0.0.1', port), timeout=2)
                break
            except OSError:
                if time.time() > end:
                    raise Failure('VICE binary monitor did not open')
                time.sleep(0.3)
        self.s.settimeout(timeout)
        self.buf = b''
        self.rid = 0
        self.hits = []          # checkpoint numbers reported since the last resume
        self.stopped = False

    def _read(self, n):
        while len(self.buf) < n:
            part = self.s.recv(65536)
            if not part:
                raise Failure('VICE closed the monitor connection')
            self.buf += part
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def packet(self):
        head = self._read(12)
        if head[0] != 2:
            raise Failure('bad monitor packet')
        n, kind, err, rid = struct.unpack('<IBBI', head[2:])
        body = self._read(n)
        if kind == 0x11 and body[4]:        # checkpoint hit
            self.hits.append(struct.unpack('<I', body[:4])[0])
        if kind == 0x62:
            self.stopped = True
        return kind, err, rid, body

    def cmd(self, code, body=b''):
        self.rid += 1
        self.s.sendall(struct.pack('<BBIIB', 2, 2, len(body), self.rid, code) + body)
        while True:
            kind, err, rid, data = self.packet()
            if rid == self.rid:
                if err:
                    raise Failure('monitor command $%02X failed: error $%02X' % (code, err))
                return data

    def resume_until_stop(self):
        self.hits, self.stopped = [], False
        self.cmd(0xAA)
        while not self.stopped:
            self.packet()
        return self.hits

    def setup(self):
        d, p, self.banks = self.cmd(0x82), 2, {}
        for _ in range(struct.unpack('<H', d[:2])[0]):
            size, bank, n = struct.unpack('<BHB', d[p:p + 4])
            self.banks[d[p + 4:p + 4 + n].decode()] = bank
            p += size + 1
        d, p, self.regid = self.cmd(0x83, b'\0'), 2, {}
        for _ in range(struct.unpack('<H', d[:2])[0]):
            size, rid, _bits, n = struct.unpack('<BBBB', d[p:p + 4])
            self.regid[d[p + 4:p + 4 + n].decode()] = rid
            p += size + 1

    def registers(self):
        d, p, out = self.cmd(0x31, b'\0'), 2, {}
        names = {v: k for k, v in self.regid.items()}
        for _ in range(struct.unpack('<H', d[:2])[0]):
            size, rid, val = struct.unpack('<BBH', d[p:p + 4])
            out[names.get(rid, rid)] = val
            p += size + 1
        return out

    def set_register(self, name, value):
        self.cmd(0x32, struct.pack('<BHBBH', 0, 1, 3, self.regid[name], value))

    def read(self, start, end, bank='cpu'):
        d = self.cmd(0x01, struct.pack('<BHHBH', 0, start, end, 0, self.banks[bank]))
        return d[2:]

    def write(self, start, data, bank='cpu'):
        self.cmd(0x02, struct.pack('<BHHBH', 0, start, start + len(data) - 1, 0, self.banks[bank]) + bytes(data))

    def checkpoint(self, start, end, op, condition=None):
        d = self.cmd(0x12, struct.pack('<HHBBBBB', start, end, 1, 1, op, 0, 0))
        n = struct.unpack('<I', d[:4])[0]
        if condition:
            self.cmd(0x22, struct.pack('<IB', n, len(condition)) + condition.encode())
        return n

    def delete(self, n):
        self.cmd(0x13, struct.pack('<I', n))

    def toggle(self, n, on):
        self.cmd(0x15, struct.pack('<IB', n, int(on)))


class Machine:
    screen_bank = 'ram'

    def __init__(self, target, base, port, outdir, show=False):
        self.target = target
        self.symbols = {k: num(v) for k, v in (target.get('symbols') or {}).items()}
        self.outdir = outdir
        image = os.path.normpath(os.path.join(base, target['image']))
        if not os.path.exists(image):
            raise Failure('image not found: ' + image)
        name = target.get('emulator', 'x64sc')
        exe = next((os.path.join(d, name + '.exe') for d in VICE_DIRS
                    if d and os.path.exists(os.path.join(d, name + '.exe'))), name)
        args = [exe, '-default', '-binarymonitor', '-binarymonitoraddress', 'ip4://127.0.0.1:%d' % port,
                '-warp', '+sound', '-minimized', '-controlport2device', '1',
                '+easyflashcrtwrite']       # (VICE would write the cartridge back when it ends)
        args += [str(a) for a in target.get('args', [])]
        args += ['-cartcrt', image] if image.lower().endswith('.crt') else ['-autostart', image]
        self.proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            self.mon = Monitor(port)
            self.mon.setup()
        except BaseException:
            self.proc.kill()
            raise
        self.last_load = (None, 0)
        self.joy = set()
        self.keys = set()
        self.pot = [0, 0]
        self.buttons = set()
        self.saved = {}
        self.snapshots = {}
        self.input_cp = {}
        for addr, end in ((0xD419, 0xD41A), (0xDC00, 0xDC00), (0xDC01, 0xDC01)):
            n = self.mon.checkpoint(addr, end, 1)
            self.mon.toggle(n, False)
            self.input_cp[n] = addr
        self.enabled = set()
        self.mouse_on = target.get("mouse", False)
        # one stop on each side of raster line 256 = one stop pair per frame
        self.low = self.mon.checkpoint(0, 0xFFFF, 4, 'RL < $80')
        self.high = self.mon.checkpoint(0, 0xFFFF, 4, 'RL >= $100')
        self.mon.toggle(self.low, False)
        self.extra = None

    def close(self):
        try:
            self.mon.cmd(0xBB)
        except Exception:
            pass
        try:
            self.proc.wait(5)
        except subprocess.TimeoutExpired:
            self.proc.kill()

    def addr(self, v):
        if isinstance(v, str):
            base, _, off = v.partition('+')
            if base in self.symbols:
                return self.symbols[base] + (num(off) if off else 0)
        return num(v)

    # ---- input --------------------------------------------------------------
    def sync_inputs(self):
        want = {0xD419: self.mouse_on, 0xDC00: bool(self.joy or self.buttons), 0xDC01: bool(self.keys)}
        for n, a in self.input_cp.items():
            if want[a] != (n in self.enabled):
                self.mon.toggle(n, want[a])
                self.enabled ^= {n}

    LOADS = {0xAD: 'A', 0xBD: 'A', 0xB9: 'A', 0xAE: 'X', 0xBE: 'X', 0xAC: 'Y', 0xBC: 'Y'}
    COMPARES = {0xCD: 'A', 0xDD: 'A', 0xD9: 'A', 0xEC: 'X', 0xCC: 'Y'}

    def input_value(self, at, value):
        """What the program should have read at address `at`, given what VICE returned."""
        if at in (0xD419, 0xD41A):
            return (self.pot[at - 0xD419] & 63) << 1 if self.mouse_on else value
        if at == 0xDC00:
            bits = 0
            for j in self.joy:
                bits |= JOY[j]
            bits |= (16 if 'left' in self.buttons else 0) | (1 if 'right' in self.buttons else 0)
            return value & ~bits & 255
        if at == 0xDC01:
            columns = self.mon.read(0xDC00, 0xDC00, 'io')[0]
            for k in self.keys:
                c, row = KEYS[k]
                if not columns & 1 << c:
                    value &= ~(1 << row) & 255
        return value

    def inject(self, which):
        r = self.mon.registers()
        pc = r['PC']
        code = self.mon.read(pc - 3, pc - 1)
        op, operand = code[0], code[1] | code[2] << 8
        index = {0xBD: r['X'], 0xBC: r['X'], 0xDD: r['X'], 0x3D: r['X'],
                 0xB9: r['Y'], 0xBE: r['Y'], 0xD9: r['Y']}.get(op, 0)
        at = (operand + index) & 0xFFFF
        if not which <= at <= which + (which == 0xD419):
            return                      # another instruction (an interrupt came in between)
        flags = r['FL']
        if op in self.LOADS:
            reg = self.LOADS[op]
            value = self.input_value(at, r[reg])
        elif op in self.COMPARES:       # debounce loops: LDA $DC01 / CMP $DC01
            other = r[self.COMPARES[op]]
            value = self.input_value(at, self.mon.read(at, at, 'io')[0])
            diff = (other - value) & 255
            self.mon.set_register('FL', (flags & ~0x83) | (diff & 0x80) | (2 if diff == 0 else 0) | (other >= value))
            return
        elif op in (0x2D, 0x3D) and self.last_load[0] == pc - 3:    # LDA input / AND input
            reg = 'A'
            value = self.last_load[1] & self.input_value(at, self.mon.read(at, at, 'io')[0])
        else:
            raise Failure('input read by an unhandled instruction $%02X at $%04X' % (op, pc - 3))
        self.mon.set_register(reg, value)
        self.last_load = (pc, value)
        # N and Z follow the loaded value
        self.mon.set_register('FL', (flags & ~0x82) | (value & 0x80) | (2 if value == 0 else 0))

    # ---- time ---------------------------------------------------------------
    def run_to(self, cp):
        while True:
            hits = self.mon.resume_until_stop()
            for n in hits:
                if n in self.input_cp:
                    self.inject(self.input_cp[n])
            if cp in hits:
                return None
            if self.extra in hits and self.extra is not None:
                return self.extra

    def frame(self):
        """Run to the next frame boundary (raster line 256). True if the extra checkpoint hit."""
        self.sync_inputs()
        for now, then in ((self.low, self.high), (self.high, None)):
            self.mon.toggle(self.low, now == self.low)
            self.mon.toggle(self.high, now == self.high)
            if self.run_to(now) is not None:
                return True
        return False

    def frames(self, n, move=(0, 0)):
        for i in range(n):
            if move != (0, 0):
                # spread the whole movement over the frames, at most 31 pot steps each
                for axis in (0, 1):
                    step = move[axis] * (i + 1) // n - move[axis] * i // n
                    self.pot[axis] = (self.pot[axis] + max(-31, min(31, step))) & 63
            self.frame()

    def point(self, row, col):
        """Move the 1351 until the target's POINTERROW / POINTERCOL cell is (row, col)."""
        self.mouse_on = True
        for axis, want, symbol, sign in ((1, row, 'POINTERROW', 1), (0, col, 'POINTERCOL', -1)):
            for _ in range(120):
                have = self.peek(symbol)[0]
                if have == want:
                    break
                move = [0, 0]
                move[axis] = (sign if have > want else -sign) * (2 if axis else 4)
                self.frames(2, tuple(move))
            else:
                raise Failure('pointer %s is %d, wanted %d' % (symbol, have, want))
        self.frames(3)

    # ---- observation --------------------------------------------------------
    def peek(self, a, n=1, bank='cpu'):
        a = self.addr(a)
        return self.mon.read(a, a + n - 1, bank)

    def screen_base(self):
        bank = 3 - (self.peek(0xDD00, 1, 'io')[0] & 3)
        return bank * 0x4000 + (self.peek(0xD018, 1, 'io')[0] >> 4) * 0x400

    def state(self, cursor):
        base = self.screen_base()
        vic = bytearray(self.peek(0xD000, 0x2F, 'io'))
        s = {'screen': bytes(self.peek(base, 1000, self.screen_bank)),
             'colour': bytes(b & 15 for b in self.peek(0xD800, 1000, 'io')),
             'sprite': {}}
        enable = vic[0x15]
        s['sprite'][0xD015] = enable
        for i in range(8):
            if not enable & 1 << i:
                continue
            s['sprite'][0xD000 + 2 * i] = vic[2 * i]
            s['sprite'][0xD001 + 2 * i] = vic[2 * i + 1]
            s['sprite'][0xD027 + i] = vic[0x27 + i] & 15
            for r in (0x10, 0x17, 0x1B, 0x1C, 0x1D):
                s['sprite'][0xD000 + r] = s['sprite'].get(0xD000 + r, 0) | (vic[r] & 1 << i)
            s['sprite'][base + 0x3F8 + i] = self.peek(base + 0x3F8 + i, 1, self.screen_bank)[0]
        cursor = self.target.get('cursor', cursor)
        if cursor and 'sprite' in cursor:
            i = cursor['sprite']
            s['cursor'] = (vic[2 * i] + (256 if vic[0x10] & 1 << i else 0), vic[2 * i + 1])
        elif cursor:
            s['cursor'] = tuple(self.peek(a)[0] for a in cursor['mem'])
        else:
            s['cursor'] = None
        return s

    def screenshot(self, path):
        d = self.mon.cmd(0x84, bytes([1, 0]))
        head = struct.unpack('<I', d[:4])[0]
        w, h, x0, y0, iw, ih = struct.unpack('<HHHHHH', d[4:16])
        start = 4 + head
        n = struct.unpack('<I', d[start:start + 4])[0]
        px = d[start + 4:start + 4 + n]
        p = self.mon.cmd(0x91, b'\1')
        pal, off = [], 2
        for _ in range(struct.unpack('<H', p[:2])[0]):
            pal.append(p[off + 1:off + 4])
            off += p[off] + 1
        x0, y0 = max(0, x0 - 32), max(0, y0 - 35)       # with the visible border (sprites show there)
        iw, ih = min(384, w - x0), min(272, h - y0)
        rows = b''.join(b'\0' + b''.join(pal[px[(y0 + y) * w + x0 + x]] for x in range(iw)) for y in range(ih))

        def chunk(t, data):
            return struct.pack('>I', len(data)) + t + data + struct.pack('>I', zlib.crc32(t + data))
        with open(path, 'wb') as f:
            f.write(b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', iw, ih, 8, 2, 0, 0, 0))
                    + chunk(b'IDAT', zlib.compress(rows)) + chunk(b'IEND', b''))

    def row_text(self, row):
        """A text row as a string. targets.X.charset: ascii (codes are ASCII) or screen (default)."""
        ascii_set = self.target.get('charset') == 'ascii'
        out = ''
        for c in self.peek(self.screen_base() + row * 40, 40, self.screen_bank):
            if not ascii_set:
                c &= 127
                c = c + 64 if 1 <= c <= 26 else c if 32 <= c < 64 or 65 <= c <= 90 else 0
            out += chr(c) if 32 <= c < 127 else '?'
        return out

    # ---- steps --------------------------------------------------------------
    def check(self, what, value, spec):
        if 'mask' in spec:
            value &= num(spec['mask'])
        tests = {'eq': lambda w: value == w, 'ne': lambda w: value != w,
                 'min': lambda w: value >= w, 'max': lambda w: value <= w}
        for k, ok in tests.items():
            if k in spec and not ok(num(spec[k])):
                raise Failure('%s is $%X, expected %s $%X' % (what, value, k, num(spec[k])))
        for k, ok in (('gt_saved', lambda w: value > w), ('lt_saved', lambda w: value < w),
                      ('ne_saved', lambda w: value != w), ('eq_saved', lambda w: value == w)):
            if k in spec and not ok(self.saved[spec[k]]):
                raise Failure('%s is $%X, expected %s $%X' % (what, value, k, self.saved[spec[k]]))

    def step(self, kind, arg, cursor):
        if kind == 'wait':
            self.frames(arg)
        elif kind == 'until':
            limit = arg.get('max', 600)
            if 'pc' in arg:
                a = self.addr(arg['pc'])
                self.extra = self.mon.checkpoint(a, a, 4)
                try:
                    if not any(self.frame() for _ in range(limit)):
                        raise Failure('PC $%04X not reached in %d frames' % (a, limit))
                finally:
                    self.mon.delete(self.extra)
                    self.extra = None
            else:
                for _ in range(limit + 1):
                    try:
                        if 'row' in arg:
                            if arg['contains'] not in self.row_text(arg['row']):
                                raise Failure('row %d is "%s"' % (arg['row'], self.row_text(arg['row'])))
                        else:
                            self.check(str(arg['addr']), self.peek(arg['addr'], 1, arg.get('bank', 'cpu'))[0], arg)
                        return
                    except Failure as e:
                        last = e
                    self.frame()
                raise Failure('condition not met in %d frames: %s' % (limit, last))
        elif kind in ('joy', 'key'):
            held = self.joy if kind == 'joy' else self.keys
            if 'press' in arg or 'name' in arg:
                what = arg.get('press', arg.get('name'))
                what = set(what if isinstance(what, list) else [str(what)])
                held |= what
                self.frames(arg.get('frames', 4))
                held -= what
                self.frames(arg.get('gap', 4))
            else:
                for verb, op in (('hold', held.update), ('release', held.difference_update)):
                    if verb in arg:
                        v = arg[verb]
                        op(v if isinstance(v, list) else [str(v)])
                self.frames(arg.get('frames', 0))
        elif kind == 'mouse':
            self.mouse_on = True
            if 'button' in arg:
                self.buttons.add(arg['button'])
                self.frames(arg.get('frames', 6))
                self.buttons.discard(arg['button'])
                self.frames(arg.get('gap', 6))
            else:
                move = tuple(arg.get('move', (0, 0)))
                n = arg.get('frames', max(1, max(map(abs, move)) // 8))
                self.frames(n, move)
                self.frames(arg.get('gap', 2))
        elif kind == 'point':
            self.point(*arg)
        elif kind == 'click_text':
            col = self.row_text(arg['row']).find(arg['text'])
            if col < 0:
                raise Failure('"%s" not in row %d: "%s"' % (arg['text'], arg['row'], self.row_text(arg['row'])))
            self.point(arg['row'], col + 1)
            self.step('mouse', {'button': arg.get('button', 'left'), 'frames': 8}, cursor)
        elif kind == 'poke':
            self.mon.write(self.addr(arg['addr']), arg['bytes'], arg.get('bank', 'cpu'))
        elif kind == 'screenshot':
            self.screenshot(os.path.join(self.outdir, arg + '.png'))
        elif kind == 'dump':
            a, b = (self.addr(v) for v in arg['range'])
            with open(os.path.join(self.outdir, arg['name'] + '.bin'), 'wb') as f:
                f.write(self.peek(a, b - a + 1, arg.get('bank', 'cpu')))
        elif kind == 'save':
            self.saved[arg['name']] = self.peek(arg['addr'], 1, arg.get('bank', 'cpu'))[0]
        elif kind == 'assert':
            if 'reg' in arg:
                self.check(arg['reg'], self.mon.registers()[REGNAMES[arg['reg']]], arg)
            elif 'row' in arg:
                text = self.row_text(arg['row'])
                if 'contains' in arg and arg['contains'] not in text:
                    raise Failure('row %d is "%s", expected "%s"' % (arg['row'], text, arg['contains']))
                if 'lacks' in arg and arg['lacks'] in text:
                    raise Failure('row %d is "%s", should not contain "%s"' % (arg['row'], text, arg['lacks']))
            elif 'bytes' in arg:
                got = list(self.peek(arg['addr'], len(arg['bytes']), arg.get('bank', 'cpu')))
                if got != arg['bytes']:
                    raise Failure('%s is %s, expected %s' % (arg['addr'], got, arg['bytes']))
            else:
                self.check(str(arg['addr']), self.peek(arg['addr'], 1, arg.get('bank', 'cpu'))[0], arg)
        elif kind == 'compare':
            spec = arg if isinstance(arg, dict) else {'name': arg}
            snap = self.state(cursor)
            if 'only' in spec:      # drop what cannot correspond (e.g. a C64 / C128 pair)
                for k in ('screen', 'colour', 'sprite', 'cursor'):
                    if k not in spec['only']:
                        snap[k] = {} if k == 'sprite' else None if k == 'cursor' else b''
            snap['mem'] = {n: bytes(self.peek(n, size)) for n, size in spec.get('mem', [])}
            self.snapshots[spec['name']] = snap
            self.screenshot(os.path.join(self.outdir, spec['name'] + '.png'))
        else:
            raise Failure('unknown step ' + kind)


class JsMachine(Machine):
    """The same steps on the repo's JS emulator (tools/jsbridge.js).

    Target keys: js (the repo's js folder) and either program (a name in its programs.js,
    whose symbols are then known) or image (a .crt); dma: false for page timing."""

    def __init__(self, target, base, port, outdir, show=False):
        self.target, self.outdir = target, outdir
        self.proc = subprocess.Popen(['node', os.path.join(os.path.dirname(os.path.abspath(__file__)), 'jsbridge.js')],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        o = {'js': os.path.normpath(os.path.join(base, target['js'])), 'dma': target.get('dma', True)}
        if 'program' in target:
            o['program'] = target['program']
        else:
            o['image'] = os.path.normpath(os.path.join(base, target['image']))
        self.symbols = self.call('load', **o)['symbols']
        self.symbols.update({k: num(v) for k, v in (target.get('symbols') or {}).items()})
        self.joy, self.keys, self.buttons, self.pot = set(), set(), set(), [0, 0]
        self.saved, self.snapshots = {}, {}
        self.mouse_on, self.extra = target.get("mouse", False), None
        self.mon = self

    def call(self, op, **args):
        self.proc.stdin.write(json.dumps(dict(args, op=op)) + '\n')
        self.proc.stdin.flush()
        while True:
            line = self.proc.stdout.readline()
            if not line:
                raise Failure('the JS emulator exited')
            if line.startswith('\x01'):
                out = json.loads(line[1:])
                if 'error' in out:
                    raise Failure('JS emulator: ' + out['error'])
                return out

    def close(self):
        self.proc.stdin.close()
        self.proc.wait(10)

    def frame(self):
        joy = 0
        for j in self.joy:
            joy |= JOY[j]
        return self.call('frame', joy=joy, mouse=self.mouse_on, pot=[(v & 63) for v in self.pot],
                         left='left' in self.buttons, right='right' in self.buttons,
                         keys=[KEYS[k] for k in self.keys], pc=self.extra)['hit']

    def checkpoint(self, start, end, op):
        return start

    def delete(self, n):
        pass

    def read(self, start, end, bank='cpu'):
        return bytes(self.call('peek', a=start, n=end - start + 1, space=bank)['data'])

    def write(self, start, data, bank='cpu'):
        self.call('poke', a=start, data=list(data))

    def registers(self):
        return self.call('regs')

    def screenshot(self, path):
        self.call('png', file=os.path.abspath(path))

    screen_bank = 'vic'


def run(scenario, path, which, port, outroot, verbose, js=False):
    """Run one target. Returns (machine snapshots, error or None)."""
    outdir = os.path.join(outroot, os.path.splitext(os.path.basename(path))[0], which)
    os.makedirs(outdir, exist_ok=True)
    m = None
    try:
        target = scenario['targets'][which]
        use_js = target.get('emulator') == 'js' or js and 'js' in target
        m = (JsMachine if use_js else Machine)(target, os.path.dirname(os.path.abspath(path)), port, outdir)
        for i, step in enumerate(target.get('before', []) + scenario.get('steps', []) , 1):
            (kind, arg), = step.items()
            if verbose:
                print('  [%s] %d %s %s' % (which, i, kind, arg), flush=True)
            try:
                m.step(kind, arg, scenario.get('cursor'))
            except Failure as e:
                try:
                    m.screenshot(os.path.join(outdir, 'failure.png'))
                except Exception:
                    pass
                return m.snapshots, 'step %d (%s): %s' % (i, kind, e)
        return m.snapshots, None
    except (Failure, OSError) as e:
        return {}, str(e) or type(e).__name__
    finally:
        if m:
            m.close()


def divergences(a, b):
    """All differences between two snapshots: (kind, row or register, text)."""
    out = []
    for kind in ('screen', 'colour'):
        rows = {}
        for i, (x, y) in enumerate(zip(a[kind], b[kind])):
            if x != y:
                rows.setdefault(i // 40, []).append('col %d: $%02X/$%02X' % (i % 40, x, y))
        out += [(kind, r, 'row %d, %d cells: %s' % (r, len(v), ', '.join(v))) for r, v in sorted(rows.items())]
    for reg in sorted(set(a['sprite']) | set(b['sprite'])):
        x, y = a['sprite'].get(reg), b['sprite'].get(reg)
        if x != y:
            out.append(('sprite', reg, '$%04X: %s/%s' % (reg, x, y)))
    for name in a['mem']:
        if a['mem'][name] != b['mem'][name]:
            out.append(('mem', name, '%s: %s/%s' % (name, a['mem'][name].hex(' '), b['mem'][name].hex(' '))))
    if a['cursor'] != b['cursor']:
        out.append(('cursor', None, '%s/%s' % (a['cursor'], b['cursor'])))
    return out


def reason_for(rules, label, kind, where):
    for r in rules:
        if r['kind'] != kind or r.get('at', label) != label:
            continue
        if 'rows' in r and where not in r['rows']:
            continue
        if 'regs' in r and where not in r['regs']:
            continue
        return r['reason']
    return None


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('scenarios', nargs='+')
    ap.add_argument('--diff', action='store_true', help='compare the original and port targets')
    ap.add_argument('--target', default='port')
    ap.add_argument('--out', default=os.path.join('tools', 'vicetest-out'))
    ap.add_argument('--port', type=int, default=6602)
    ap.add_argument('--js', action='store_true', help='run targets that name a js folder on its JS emulator')
    ap.add_argument('-v', '--verbose', action='store_true')
    args = ap.parse_args()
    failed = 0
    for path in args.scenarios:
        with open(path, encoding='utf8') as f:
            sc = yaml.safe_load(f)
        diff = args.diff and 'original' in sc['targets']
        snaps, errors = {}, []
        for which in (('original', 'port') if diff else (args.target,)):
            snaps[which], err = run(sc, path, which, args.port, args.out, args.verbose, args.js)
            if err:
                errors.append('%s: %s' % (which, err))
        lines, unexplained = [], 0
        if diff:
            for label, a in snaps['original'].items():
                if label not in snaps['port']:
                    continue
                for kind, where, text in divergences(a, snaps['port'][label]):
                    why = reason_for(sc.get('intentional', []), label, kind, where)
                    unexplained += why is None
                    lines.append('  %s %-6s %s (original/port)%s' % (label, kind, text, '  [intentional: %s]' % why if why else ''))
            report = os.path.join(args.out, os.path.splitext(os.path.basename(path))[0], 'divergences.txt')
            os.makedirs(os.path.dirname(report), exist_ok=True)
            with open(report, 'w', encoding='utf8') as f:
                f.write('\n'.join(lines) + '\n')
        bad = bool(errors or unexplained)
        failed += bad
        print('%s %s%s' % ('FAIL' if bad else 'ok  ', path, ' (differential: %d divergences, %d unexplained)'
                           % (len(lines), unexplained) if diff else ''))
        for e in errors:
            print('  ' + e)
        for line in lines:
            print(line)
    print('%d of %d scenarios failed' % (failed, len(args.scenarios)))
    sys.exit(1 if failed else 0)


if __name__ == '__main__':
    main()
