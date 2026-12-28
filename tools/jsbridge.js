// The JS-emulator backend of tools/vicetest.py: one machine, driven by JSON lines on stdin.
// Uses the repo's own js/src (psi5_3 or sentinel): the machine, hooks and symbols of its page.
'use strict';
const fs = require('fs'), path = require('path'), zlib = require('zlib'), vm = require('vm');
let m, Video, bank;

function load(o) {
  const src = n => require(path.join(o.js, 'src', n));
  global.CPU6502 = src('cpu6502.js'); global.SentinelFont = src('font.js');
  global.SentinelVideo = Video = src('video.js'); global.SentinelDisasm = src('disasm.js');
  const Machine = src('machine.js');
  let symbols = {};
  if (o.program) {
    const ctx = {};
    vm.runInNewContext(fs.readFileSync(path.join(o.js, 'programs.js'), 'utf8'), ctx);
    const all = ctx.SENTINEL_PROGRAMS || ctx.PSI5_PROGRAMS;
    const p = all[o.program];
    symbols = p.symbols;
    m = new Machine(p.model || 'c64');
    m.loadPrg(new Uint8Array(Buffer.from(p.prg, 'base64')));
    const hooks = new (src('hooks.js'))(m, symbols);
    src('native.js').install(hooks, 'trace');
    m.start(p.entry);
  } else {
    m = new Machine('c64');
    m.standInKernal = true;
    m.loadCrt(new Uint8Array(fs.readFileSync(o.image)));
    m.startCart();
  }
  m.dma = o.dma !== false;
  m.mouse.present = false;
  return { symbols };
}

function frame(pc) {
  if (pc === null) { if (!m.runFrame()) throw new Error('the machine stopped at $' + m.cpu.pc.toString(16)); return false; }
  m.setBreak(pc, true);
  let hit = false;
  for (;;) {
    const r = m.run();
    if (r === 'frame') break;
    if (r === 'break' && m.breakInfo.pc === pc) { hit = true; break; }
    if (r !== 'break') throw new Error('the machine stopped: ' + r);
  }
  m.setBreak(pc, false);
  return hit;
}

function peek(a, space) {
  if (space === 'io') {
    if (a >= 0xD000 && a < 0xD400) return m.vic[a & 0x3F];
    if (a >= 0xD800 && a < 0xDC00) return m.colorRam[a - 0xD800];
    if (a >= 0xDD00 && a < 0xDE00) return m.cia2.pra;
  }
  if (space === 'vic') return (m.vicRam ? m.vicRam() : m.ram)[a];
  if (space === 'cpu' && a >= 0xD800 && a < 0xDC00) return m.colorRam[a - 0xD800];
  return m.ram[a];
}

function png(file) {
  const w = Video.VIC_W, h = Video.VIC_H, px = new Uint32Array(w * h);
  px.set(m.video.px);
  const raw = Buffer.alloc((w * 3 + 1) * h);
  for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) {
    const c = px[y * w + x], o = y * (w * 3 + 1) + 1 + x * 3;
    raw[o] = c & 255; raw[o + 1] = (c >> 8) & 255; raw[o + 2] = (c >> 16) & 255;
  }
  const crc = b => { let c = ~0; for (const x of b) { c ^= x; for (let k = 0; k < 8; k++) c = c & 1 ? 0xEDB88320 ^ (c >>> 1) : c >>> 1; } return ~c >>> 0; };
  const chunk = (t, d) => { const l = Buffer.alloc(4); l.writeUInt32BE(d.length); const td = Buffer.concat([Buffer.from(t), d]); const c = Buffer.alloc(4); c.writeUInt32BE(crc(td)); return Buffer.concat([l, td, c]); };
  const ihdr = Buffer.alloc(13); ihdr.writeUInt32BE(w, 0); ihdr.writeUInt32BE(h, 4); ihdr[8] = 8; ihdr[9] = 2;
  fs.writeFileSync(file, Buffer.concat([Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]), chunk('IHDR', ihdr), chunk('IDAT', zlib.deflateSync(raw)), chunk('IEND', Buffer.alloc(0))]));
}

const keys = new Map();
const ops = {
  load,
  frame: o => {
    m.joy2 = o.joy;
    if (o.mouse) { m.mouse.present = true; m.mouse.x = o.pot[0]; m.mouse.y = o.pot[1]; m.mouse.left = o.left; m.mouse.right = o.right; }
    for (const [k, [c, r]] of keys) if (!o.keys.some(n => n.join() === k)) { m.setKey(c, r, false); keys.delete(k); }
    for (const [c, r] of o.keys) { m.setKey(c, r, true); keys.set([c, r].join(), [c, r]); }
    return { hit: frame(o.pc) };
  },
  peek: o => ({ data: Array.from({ length: o.n }, (_, i) => peek(o.a + i, o.space)) }),
  poke: o => { o.data.forEach((v, i) => { const a = o.a + i; if (a >= 0xD800 && a < 0xDC00) m.colorRam[a - 0xD800] = v; else m.ram[a] = v; }); return {}; },
  regs: () => ({ PC: m.cpu.pc, A: m.cpu.a, X: m.cpu.x, Y: m.cpu.y, SP: m.cpu.sp, LIN: Math.floor(m.cycleInFrame() / 63) }),
  png: o => { png(o.file); return {}; },
};

require('readline').createInterface({ input: process.stdin }).on('line', line => {
  let out;
  try { const o = JSON.parse(line); out = ops[o.op](o); } catch (e) { out = { error: e.message }; }
  process.stdout.write('\x01' + JSON.stringify(out) + '\n');
});
