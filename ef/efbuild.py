"""Build psi5_ef.crt: Psi-5 Trading Company (+4D 101%) as an EasyFlash cartridge.

usage: python efbuild.py [--bridge] [out.crt]
Inputs: ../tools/snap_ram.bin + snap_io.txt (snapshot at the trainer prompt, tools/snap.py),
        or with --bridge the snapb_* files (tools/snap_bridge.py: a test cartridge that starts on
        the bridge with a crew already chosen),
        ../PSI-5 +4D 101% ATA.d64 (the files, stored as they end up in memory after loading).
"""
import os, re, sys
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, r'C:\dev\c64\mousegui\tools')
sys.path.insert(0, os.path.join(ROOT, 'tools'))
from asm6502 import assemble
from krillpack import decode
from d64read import prg_entries, read_file

BRIDGE = '--bridge' in sys.argv
NEWUI = '--newui' in sys.argv       # the New UI: same cartridge, New UI branches of the mouse code
ARGS = [a for a in sys.argv[1:] if a not in ('--bridge', '--newui')]
SNAP = 'snapb_' if BRIDGE else 'snap_'
OUT = ARGS[0] if ARGS else os.path.join(ROOT, 'psi5_ef' + ('_newui' if NEWUI else '') + ('_bridge' if BRIDGE else '') + '.crt')
D64 = os.path.join(ROOT, 'PSI-5 +4D 101% ATA.d64')
_m = re.search(r'\.;([0-9a-f]{4}) (\w\w) (\w\w) (\w\w) (\w\w) (\w\w) (\w\w) ([01]{8})',
               open(os.path.join(ROOT, 'tools', SNAP + 'cpu.txt')).read())
CPU = dict(pc=int(_m.group(1), 16), a=int(_m.group(2), 16), x=int(_m.group(3), 16), y=int(_m.group(4), 16),
           sp=int(_m.group(5), 16), r01=int(_m.group(7), 16), p=int(_m.group(8), 2))
print('snapshot CPU', {k: hex(v) for k, v in CPU.items()})


def variant(src):
    # ';#if NEWUI' / ';#else' / ';#endif' select the lines of the build (no nesting)
    out, keep = [], True
    for line in src.split(chr(10)):
        tag = line.strip()
        if tag == ';#if NEWUI':
            keep = NEWUI
        elif tag == ';#else':
            keep = not keep
        elif tag == ';#endif':
            keep = True
        elif keep:
            out.append(line)
    return chr(10).join(out)


def asm_file(fn, prefix='', suffix=''):
    out, sym, _ = assemble(prefix + variant(open(os.path.join(HERE, fn), encoding='utf8').read()) + suffix)
    return out, sym


def file_image(prg, raw=False):
    load = int.from_bytes(prg[:2], 'little')
    packed = prg[2:]
    if raw:
        return load, bytes(packed)
    _, dest, unpacked, _ = decode(prg)
    start = min(load, dest)
    end = max(load + len(packed), dest + len(unpacked))
    mem = bytearray(end - start)
    mem[load - start:load - start + len(packed)] = packed
    mem[dest - start:dest - start + len(unpacked)] = unpacked
    return start, bytes(mem)


# ---- resident code ($DF00) ----
res_out, res_sym = asm_file('ef_res.asm')
res = bytearray(res_out.get(a, 0) for a in range(0xDF00, 0xE000))
assert res_sym['RESEND'] <= 0xDFFA    # $DFFA-$DFFF: mouse_rom.asm's variables

# ---- snapshot image ----
img = bytearray(open(os.path.join(ROOT, 'tools', SNAP + 'ram.bin'), 'rb').read()[2:])
assert len(img) == 65536
if not BRIDGE:      # skip the trainer prompt: resume at its exit (no trainers, $03F6 = 0)
    assert CPU['pc'] == 0x0CAD and img[0x03F6] == 0
    assert img[0x0DA6:0x0DAE] == bytes([0xA9, 0x00, 0x8D, 0x11, 0xD0, 0x4C, 0x87, 0x09])
    CPU['pc'] = 0x0DA6
    img[0x0400:0x07E8] = b' ' * 1000    # nothing of the trainer screen left to show
img[0x0200:0x0203] = bytes([0x4C, res_sym['RAWLD'] & 255, res_sym['RAWLD'] >> 8])
img[0x020B:0x020E] = bytes([0x4C, res_sym['CDLD'] & 255, res_sym['CDLD'] >> 8])
sp = CPU['sp']
img[0x0100 + sp - 2:0x0100 + sp + 1] = bytes([CPU['p'], CPU['pc'] & 255, CPU['pc'] >> 8])
for lab, v in (('GO01', CPU['r01']), ('GOA', CPU['a']), ('GOX', CPU['x']), ('GOY', CPU['y'])):
    res[res_sym[lab] + 1 - 0xDF00] = v
res[res_sym['GO'] + 6 - 0xDF00] = sp - 3   # LDX #sp-3 / TXS before the RTI
if os.environ.get('HOLD'):      # debugging: spin at $03C4 with IRQs off; "r pc=03c7" in the monitor resumes
    img[0x03C4:0x03C8] = bytes([0x4C, 0xC4, 0x03, 0x40])
    img[0x0100 + sp - 5:0x0100 + sp - 2] = bytes([0x24, 0xC4, 0x03])
    res[res_sym['GO'] + 6 - 0xDF00] = sp - 6

io = open(os.path.join(ROOT, 'tools', SNAP + 'io.txt')).read()
vic = bytearray()
for line in io.splitlines():
    m = re.match(r'>C:(d0[0-2][0-9a-f])\s+((?:[0-9a-f]{2}\s+)+)', line)
    if m:
        vic += bytes(int(h, 16) for h in m.group(2).split())
vic = vic[:47]
assert len(vic) == 47
vic[0x11] &= 0x7F       # the read value's bit 7 is the current raster line, not the compare
if not BRIDGE:
    vic[0x11] &= 0xEF   # display off: don't flash the trainer screen ($0DA6 blanks it anyway)
# raster compare: the line the IRQ handler in $0314 expects (the trainer prompt: $99)
RASTER = {0x8F33: 0x2D, 0x8ECE: 0x9A, 0x8F02: 0xAA}.get(img[0x0314] | img[0x0315] << 8, 0x99)

# ---- mouse support: RAM part at $0210 in the image, ROM part in bank 1 ----
disk = open(D64, 'rb').read()
front_entry = next(entry for entry in prg_entries(disk) if entry[0] == 'accolade inc')
front_start, front_data = file_image(read_file(disk, *front_entry[1:]))
front_art = front_data[0x7FC0 - front_start:0x7FFF - front_start]
assert len(front_art) == 63
assert open(os.path.join(ROOT, 'tools', 'snap_ram.bin'), 'rb').read()[0x402:0x442] == b' ' * 64
MOUSE = True
PTRCOL = 1      # pointer colour (outline: black)
mouse_bank = None
if MOUSE:
    ram_out, ram_sym = asm_file('mouse_ram.asm', 'MBANK = 1' + chr(10) + f'PTRCOL = {PTRCOL}' + chr(10))   # mouse ROM part: bank 1 (ROML)
    assert ram_sym['RAMEND'] <= 0x0300, 'mouse RAM part past $02FF'
    for a, v in ram_out.items():
        if not os.environ.get('KEEPRAM'):
            img[a] = v
    # the arrow's block: frame art from a bridge snapshot, shape from mouse_rom.asm
    ARTAD = 0x6080
    art = open(os.path.join(ROOT, 'tools', 'snapb_ram.bin'), 'rb').read()[2:][ARTAD:ARTAD + 63]
    src = open(os.path.join(HERE, 'mouse_rom.asm'), encoding='utf8').read()
    shape = bytes(int(h, 16) for h in re.findall(r'\$([0-9A-F]{2})', src[src.index('SHAPE:'):]))
    shape = shape.ljust(63, bytes(1))
    # (each cell's first line first: the VIC starts reading this row of the bitmap at line 51)
    def unrolled(lab, data):
        return lab + ':' + chr(10) + ''.join(f'        LDA #${v:02X}{chr(10)}        .byte $8D{chr(10)}        .word ${ARTAD + i:04X}{chr(10)}'
                                             for i, v in sorted(enumerate(data), key=lambda p: (p[0] % 8, p[0]))) + '        RTS' + chr(10)
    SIG = next(i for i, v in enumerate(art) if v not in (0, 255))
    if NEWUI:
        # $2F60-$30A0 is unused game RAM (RE-NOTES / split investigation).
        # Never bank ROM in front of the equality wait. Only the verified
        # scroll-3 bitmap path at raster <=150 has the required time budget.
        early, early_sym, _ = assemble(''.join(f'{k} = ${v:04X}\n' for k, v in ram_sym.items()) + """
        *= $2F60
NEARLY: CLD
        LDA $D012
        CMP #151
        BCS NEDONE
        LDA $D011
        CMP #$3B
        BNE NEDONE
        LDA $D018
        AND #$FE        ; VIC-II reads the unused bit 0 as one
        CMP #$58
        BNE NEDONE
        BIT INTXT
        BVC NEDONE
        LDA INTXT
        ORA #$80
        STA INTXT
        LDA #$82
        STA $57FF
        STA $53FF
        LDA SPX
        STA $D00E
        LDA YP
        CLC
        ADC #50
        STA $D00F
        LDA $D010
        AND #$7F
        ORA SPM
        STA $D010
        LDA #1
        STA $D02E
        LDA #0
        STA $D025
        LDA $D01C
        ORA #$80
        STA $D01C
        LDA $D015
        ORA #$80
        STA $D015
NEDONE: LDA $D011
        RTS
; Suppress the native echo for the type-0 Status leaf too. Argument
; prompts (other node types) still need their native command echo.
NEECHO: LDY $37
        BEQ NEROOT
        CPY #1
        BNE NENATIVE
        LDA $02
        BNE NENATIVE
NEROOT: JSR $882E
        BNE NENATIVE
        LDA #0
        JMP $87C5
NENATIVE: LDX $37
        JMP $8799
""")
        assert max(early) <= 0x30A0 and 0 < len(early) < 256
        for a, v in early.items():
            img[a] = v
    rom_extra = chr(10) + unrolled('SHPUT', shape) + unrolled('SHRST', art)
    if NEWUI:
        rom_extra += '\nNECOUNT = %d\nNEDATA: .byte ' % len(early) + ','.join(str(early[a]) for a in sorted(early)) + '\n'

    rom_extra += chr(10) + open(os.path.join(HERE, 'mouse_front.asm'), encoding='utf8').read()
    rom_extra += chr(10) + 'FARTDATA: .byte ' + ','.join(f'${b:02X}' for b in front_art) + chr(10)
    rom_out, rom_sym = asm_file('mouse_rom.asm', f'SHSIGA = ${ARTAD + SIG:04X}{chr(10)}SHSIG = ${art[SIG]:02X}{chr(10)}SHBLOCK = ${(ARTAD - 0x4000) // 64:02X}{chr(10)}' + ''.join(f'{k} = ${v:04X}' + chr(10) for k, v in ram_sym.items()
                                                    if k.isupper() and not k.startswith('TK')
                                                    and k not in ('MPRE', 'MJOY', 'MKEY', 'MSPR', 'MTOP', 'MXOR', 'MREST')), rom_extra)
    assert max(rom_out) < 0xA000, 'mouse ROM part exceeds its 8K bank'
    if os.environ.get('SYMS'):      # debugging: both parts' symbols
        open(os.environ['SYMS'], 'w').write(''.join(f'{k} {v:04X}' + chr(10) for d in (ram_sym, rom_sym) for k, v in sorted(d.items())))
    mouse_rom = bytes(rom_out.get(a, 0) for a in range(0x8000, 0xA000))
    STA15 = bytes([0x8D, 0x15, 0xD0])
    HOOKS = {0x8F2D: (bytes([0x20, 0xA5, 0x8F]), ram_sym['TPRE']), 0x8FB1: (bytes([0xAD, 0x00, 0xDC]), ram_sym['TJOY']),
             0x9005: (bytes([0x20, 0x72, 0x3E]), ram_sym['TPOST']), 0x8609: (bytes([0x20, 0xE9, 0x3E]), ram_sym['TKEY']),
             0x8E9D: (bytes([0x8D, 0x15, 0x03]), ram_sym['TXOR']), 0x8EFF: (bytes([0x4C, 0x95, 0x8F]), ram_sym['TSPR']), 0x8F40: (bytes([0x8D, 0x18, 0xD0]), ram_sym['TTOP']),
             0xE8C8: (bytes([0x99, 0x00, 0xD0]), ram_sym['WRX']), 0xE8F1: (bytes([0x99, 0x00, 0xD0]), ram_sym['WRX']),
             0xE8D3: (bytes([0x99, 0x01, 0xD0]), ram_sym['WRY']), 0xE8FC: (bytes([0x99, 0x01, 0xD0]), ram_sym['WRY']),
             0xE88A: (bytes([0x9D, 0x2B, 0xD0]), ram_sym['WRC']), 0xE90B: (STA15, ram_sym['WRE']),
             0x92ED: (STA15, ram_sym['WRE']), 0x9387: (STA15, ram_sym['WRE']), 0x9437: (STA15, ram_sym['WRE']),
             0xB920: (STA15, ram_sym['WRE']),
             0x9B85: (bytes([0x99, 0x31, 0xDA]), ram_sym['WPMENU']),
             0x86AD: (bytes([0x99, 0x31, 0xDA]), ram_sym['WPMENU'])}
    if NEWUI:
        # The type-4 builder now jumps away at $8370; other types enter $838F.
        # The bridge's start in `mx` ($8258 JSR $C900), once the file is loaded. (Not `c`'s $CC59: that
        # runs before `mx` is there.)
        HOOKS[0x8258] = (bytes([0x20, 0x00, 0xC9]), 0x8373)
    hooked = dict.fromkeys(HOOKS, 0)
    replay_old = b'Same_crew_&_course New_crew_&_course ' + bytes([255, 3, 0xD3, 0xCE, 0x14, 0x2E, 0xBE, 0x40, 0xBE, 0xA7, 0xBB])
    replay_short = (b'Same New ' + replay_old[-11:]).ljust(len(replay_old), b'\0')
    menu_patched = {'replay': 0}


    def norank(mem, i):
        # node: words ... $FF, count, keys, description pointers, next-node pointers (none for the
        # last item, the back arrow); rewrite it in place without the R item, padding the end
        t = i
        while mem[t] != 0xFF:
            t += 1
        words = bytes(mem[i:t]).decode('latin-1').split(' ')[:-1]
        n = mem[t + 1]
        keys = list(mem[t + 2:t + 2 + n])
        if 'Rank' not in words or ord('R') not in [k & 0x7F for k in keys]:
            return
        desc = [mem[t + 2 + n + 2 * k:t + 4 + n + 2 * k] for k in range(n)]
        nxt = [mem[t + 2 + 3 * n + 2 * k:t + 4 + 3 * n + 2 * k] for k in range(n - 1)]
        end = t + 2 + 3 * n + 2 * (n - 1)
        r = [k & 0x7F for k in keys].index(ord('R'))
        assert words.index('Rank') == r
        del words[r], keys[r], desc[r], nxt[r]
        out = (' '.join(words) + ' ').encode('latin-1') + bytes([0xFF, n - 1] + keys)
        out += b''.join(bytes(d) for d in desc) + b''.join(bytes(x) for x in nxt)
        mem[i:end] = out.ljust(end - i, bytes(1))

    def hook(mem, start):
        # Keep the native S/N/back keys and destination pointers, moving them
        # after the shorter display string. Other node addresses stay fixed.
        i = 0xBF54 - start
        if 0 <= i and bytes(mem[i:i + len(replay_old)]) == replay_old:
            mem[i:i + len(replay_old)] = replay_short
            menu_patched['replay'] += 1
        # hooks every place that holds the original bytes (RAM image and every file that has them)
        for a, (old, tgt) in HOOKS.items():
            i = a - start
            if 0 <= i and i + 3 <= len(mem) and bytes(mem[i:i + 3]) == old:
                mem[i:i + 3] = bytes([old[0] if old[0] == 0x4C else 0x20, tgt & 255, tgt >> 8])
                hooked[a] += 1
        if NEWUI:
            i = 0x8ECE - start
            if 0 <= i and bytes(mem[i:i + 4]) == bytes([0xD8, 0xAD, 0x11, 0xD0]):
                mem[i:i + 4] = bytes([0x20, 0x60, 0x2F, 0xEA])
        if NEWUI:   # the department menus without Rank (ranking is by dragging)
            for node in (0xC106, 0xC24B, 0xC293, 0xC1F0, 0xBFF3):
                i = node - start
                if 0 <= i and i + 80 <= len(mem):
                    norank(mem, i)
        if NEWUI:   # the menu highlight's background text: yellow instead of cyan
            i = 0x94AE - start
            if 0 <= i and i + 2 <= len(mem) and bytes(mem[i:i + 2]) == bytes([0xA9, 0x03]):
                mem[i + 1] = 0x07
            i = 0x882B - start  # skip highlight cleanup and Processing: reclaim $882E-$8866
            if 0 <= i and i + 3 <= len(mem) and bytes(mem[i:i + 3]) == bytes([0x20, 0xAC, 0x94]):
                mem[i:i + 3] = bytes([0x4C, 0x67, 0x88])
                # Bridge-only echo gates in the removed Processing delay. The
                # native interpreter keeps command offsets, with depth 0 empty.
                code, labels, _ = assemble(f"""
                        *= $882E
NUROOT:                 LDA $0403
                        CMP #$E8
NUR9:                   RTS
NUEGATE:                JMP ${early_sym['NEECHO']:04X}
NUBACK:                 LDY $37
                        JSR NUROOT
                        BNE NUBNATIVE
                        CPY #2
                        BCC NUB9
NUBNATIVE:              LDX $0417,Y
                        JMP $9B96
NUB9:                   RTS
NUINIT:                 LDA $0C         ; the new root, before its stack entry is updated
                        CMP #$89        ; end-of-mission root ($BE89) retains its cursor
                        BNE NUIBRIDGE
                        LDA #$7E
                        .byte $2C       ; BIT abs skips the bridge LDA immediate
NUIBRIDGE:              LDA #$20
                        STA $5209,X
                        RTS
""")
                assert max(code) <= 0x8866
                for address, value in code.items():
                    mem[address - start] = value
                # The bridge and end-of-mission roots are $BEE8/$BE89.
                # Suppress the root cursor too, retaining native colour setup.
                mem[0x831C - start:0x8321 - start] = bytes([
                    0x20, labels['NUINIT'] & 255, labels['NUINIT'] >> 8, 0xEA, 0xEA])
                # Replace the type-4 priority builder itself; other node types
                # branch to $838F and never enter these now-unused instructions.
                assert bytes(mem[0x8368 - start:0x836B - start]) == bytes([0x20, 0xD4, 0x94])
                mem[0x8368 - start:0x8373 - start] = bytes([
                    0x20, 0xD4, 0x94, 0xA2, 0x15,
                    0x20, ram_sym['ROMCALL'] & 255, ram_sym['ROMCALL'] >> 8,
                    0x4C, 0x14, 0x88])
                # The bridge's start (HOOKS, $8258): NEARLY goes to $2F60 before its first interrupt.
                init, _, _ = assemble(f"""*= $8373
                        LDX #$18
                        JSR ${ram_sym['ROMCALL']:04X}
                        JMP $C900
""")
                assert max(init) < 0x838F
                for address, value in init.items():
                    mem[address - start] = value
                for address, target, old in (
                        (0x8795, labels['NUEGATE'], bytes([0xA2, 0, 0xA4])),
                        (0x9B91, labels['NUBACK'], bytes([0xA4, 0x37, 0xBE]))):
                    offset = address - start
                    assert bytes(mem[offset:offset + 3]) == old
                    mem[offset:offset + 3] = bytes([0x4C, target & 255, target >> 8])



    if BRIDGE:      # hooks of the cartridge the snapshot came from point to the old RAM part
        for a, (old, tgt) in HOOKS.items():
            if img[a] in (0x20, 0x4C) and img[a + 2] in (2, 3):  # (older snapshots: $03xx too)
                img[a:a + 3] = old
    hook(img, 0)

# ---- data stream in banks 1.. ----
stream = bytearray()


def add(blob):
    pos = len(stream)
    stream.extend(blob)
    return pos


FIRST = 2 if True else 1        # bank 1 holds the mouse ROM part


def where(pos):
    bank = FIRST + pos // 16384
    return bank, 0x8000 + pos % 16384


def rec(pos, dst, length):
    bank, src = where(pos)
    return bytes([bank, src & 255, src >> 8, dst & 255, dst >> 8, length & 255, length >> 8])


p1 = add(img[0x0200:0xD000])
p2 = add(img[0xE000:0x10000])
p3 = add(img[0xD000:0xE000])
colram = bytearray(open(os.path.join(ROOT, 'tools', SNAP + 'col.bin'), 'rb').read()[2:])
colram[0x3E9] = 0       # mouse Navigation-colour ownership flag, outside the visible screen
if BRIDGE:      # the snapshot's list rows are one colour; a cell that isn't was the pointer of the time
    colram = bytearray(colram)
    for row in range(17, 25):
        cells = [c & 15 for c in colram[row * 40:row * 40 + 40]]
        colram[row * 40:row * 40 + 40] = bytes([max(set(cells), key=cells.count)]) * 40
    colram = bytes(colram)
p4 = add(colram)
segtab = rec(p1, 0x0200, 0xD000 - 0x0200) + rec(p2, 0xE000, 0x2000) + rec(p3, 0x1000, 0x1000) + b'\0'
fixseg = rec(p1 + 0x1000 - 0x0200, 0x1000, 0x1000)
colseg = rec(p4, 0xD800, 0x0400)

# files: the bytes each load leaves in memory (raw load at L, then unpacked at P)
directory = bytearray()
for nm, track, sector in prg_entries(disk):
    if 'docs' in nm or nm.startswith('psi-5 '):
        continue
    prg = read_file(disk, track, sector)
    start, data = file_image(prg, raw=nm == 'dp')
    if MOUSE and nm == 'accolade inc':
        mem = bytearray(data)
        offset = 0x1EAD - start
        assert mem[offset:offset + 3] == bytes([0xAD, 0, 0xDC]), 'front-end joystick read changed'
        mem[offset:offset + 3] = bytes([0x20, ram_sym['TJOY'] & 255, ram_sym['TJOY'] >> 8])
        prompt = b'Use mouse/joy to select a course.'.ljust(40)
        assert mem[0x0E58 - start:0x0E80 - start] == b' ' * 40
        mem[0x0E58 - start:0x0E80 - start] = prompt
        lines = ['Use mouse/joy to select candidate.', 'Click or fire to see personnel file.']
        for row, line in enumerate(lines, 23):
            assert len(line) <= 40
            for column, char in enumerate(line.ljust(40)):
                glyph = 0x1000 - start + (ord(char) - 32) * 8
                dest = 0x2000 - start + row * 320 + column * 8
                mem[dest:dest + 8] = front_data[glyph:glyph + 8]
        data = bytes(mem)
    if MOUSE:
        mem = bytearray(data)
        hook(mem, start)
        data = bytes(mem)
    assert start + len(data) <= 0xD000 or start >= 0xE000, f'{nm} reaches into $D000-$DFFF'
    pos = add(data)
    directory += nm.upper().encode('ascii') + b'\0' + rec(pos, start, len(data))
    print(f'{nm:16} ${start:04X}-${start + len(data) - 1:04X} ({len(data)} bytes) bank {where(pos)[0]}')
directory += b'\0'
assert len(directory) <= 256, len(directory)
for address in (0x9B85, 0x86AD):
    assert hooked[address], f'native menu paint hook missing at ${address:04X}'
assert menu_patched['replay'], 'native Replay menu record not found'

# ---- boot code (bank 0) ----
prefix = ''.join(f'{k} = ${res_sym[k]:04X}\n' for k in ('COPY', 'CBANK', 'CSRC', 'CDST', 'CLEN', 'GO'))
boot_out, boot_sym = asm_file('ef_boot.asm', prefix)
assert boot_sym['RESIDENT'] + 256 <= 0x9C00, 'boot code too long'
roml0 = bytearray(0x2000)
romh0 = bytearray(0x2000)
for a, v in boot_out.items():
    if 0x8000 <= a < 0xA000:
        roml0[a - 0x8000] = v
    elif 0xA000 <= a < 0xC000:
        romh0[a - 0xA000] = v


def poke(addr, data):
    roml0[addr - 0x8000:addr - 0x8000 + len(data)] = data


poke(boot_sym['RESIDENT'], res)
poke(boot_sym['VICREGS'], vic)
poke(boot_sym['RASTER'] + 1, bytes([RASTER]))
poke(boot_sym['VBANK'] + 1, bytes([int(re.search(r'>C:dd00\s+(\w\w)', io).group(1), 16)]))
poke(boot_sym['FIXSEG'], fixseg)
poke(boot_sym['COLSEG'], colseg)
poke(boot_sym['SEGTAB'], segtab)
poke(0x9C00, img[0x0000:0x0200])
poke(0x9E00, directory)

# ---- CRT ----
stream = bytearray(mouse_rom + bytes(8192)) + stream     # bank 1 = mouse, data from bank 2
nbanks = 1 + (len(stream) + 16383) // 16384
stream += bytes(nbanks * 16384 - 16384 - len(stream))
crt = bytearray(b'C64 CARTRIDGE   ' + (0x40).to_bytes(4, 'big') + b'\x01\x00' + (32).to_bytes(2, 'big')
                + b'\x01\x00' + bytes(6) + b'PSI-5 TRADING COMPANY'.ljust(32, b'\0'))


def chip(bank, addr, data):
    return b'CHIP' + (0x2010).to_bytes(4, 'big') + (2).to_bytes(2, 'big') + bank.to_bytes(2, 'big') \
        + addr.to_bytes(2, 'big') + (0x2000).to_bytes(2, 'big') + bytes(data)


crt += chip(0, 0x8000, roml0) + chip(0, 0xA000, romh0)
for b in range(1, nbanks):
    chunk = stream[(b - 1) * 16384:b * 16384]
    crt += chip(b, 0x8000, chunk[:8192]) + chip(b, 0xA000, chunk[8192:])
open(OUT, 'wb').write(crt)
print(f'{OUT}: {nbanks} banks, {len(crt)} bytes; directory {len(directory)} bytes')
