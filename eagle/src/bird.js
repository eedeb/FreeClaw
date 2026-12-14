// Talon, the voxel bald eagle, in plain three.js: the same model as
// github.com/eedeb/Talon-eagle (src/talon/TalonBird.tsx), block for block and
// colour for colour, with what a live character needs on top of it:
//   - poses that blend into each other instead of cutting,
//   - eyes that blink and look somewhere,
//   - real things for the work he's doing, which he actually uses: an easel he
//     paints on, a document he goes over with a magnifier, a book whose pages
//     he turns, a letter he seals, a gear he turns with a wrench...,
//   - a thought bubble, a spinning gear and a burst of sparkles.
// Everything is driven by update(dt, t); nothing here touches the DOM.
import {
  Group, Mesh, MeshStandardMaterial, MeshBasicMaterial, CircleGeometry, Quaternion, Euler, Vector3, Matrix4,
  PointLight,
} from "three";
import { RoundedBoxGeometry } from "three/examples/jsm/geometries/RoundedBoxGeometry.js";

// The official colours (Talon-eagle README, "The look").
export const C = {
  BROWN: "#6b4325", BROWN_L: "#8a5a34", BROWN_D: "#4e2f18",
  WHITE: "#f5f2ea", WHITE_S: "#e6e0d2",
  GOLD: "#f4b740", GOLD_L: "#e3a42a", CLAW: "#2a2a30", INK: "#141416", BLUSH: "#f2b8a0",
};

const geoms = new Map();
const mats = new Map();
function geom(s) {
  const key = s.join(",");
  let g = geoms.get(key);
  if (!g) {
    const r = Math.min(0.04, Math.min(...s) * 0.28);
    g = new RoundedBoxGeometry(s[0], s[1], s[2], 2, r);
    geoms.set(key, g);
  }
  return g;
}
function mat(c, glow = 0, opacity = 1) {
  const key = c + "|" + glow + "|" + opacity;
  let m = mats.get(key);
  if (!m) {
    m = new MeshStandardMaterial({ color: c, roughness: 0.72, metalness: 0.02 });
    if (glow) { m.emissive.set(c); m.emissiveIntensity = glow; }
    if (opacity < 1) { m.transparent = true; m.opacity = opacity; m.depthWrite = false; }
    mats.set(key, m);
  }
  return m;
}
/** One voxel block: position, size, colour, optional rotation. */
function B(parent, p, s, c, r, glow, opacity) {
  // B(parent, p, s, c, glow, opacity) works too: no rotation, a glow
  if (typeof r === "number") { opacity = glow; glow = r; r = null; }
  const m = new Mesh(geom(s), mat(c, glow, opacity));
  m.position.set(p[0], p[1], p[2]);
  if (r) m.rotation.set(r[0], r[1], r[2]);
  parent.add(m);
  return m;
}
function G(parent, p, r) {
  const g = new Group();
  if (p) g.position.set(p[0], p[1], p[2]);
  if (r) g.rotation.set(r[0], r[1], r[2]);
  if (parent) parent.add(g);
  return g;
}

const lerp = (a, b, k) => a + (b - a) * k;
const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
const ease = (x) => (x < 0.5 ? 2 * x * x : 1 - Math.pow(-2 * x + 2, 2) / 2);
const pop = (x) => { // 0..1 with a small overshoot, for props appearing
  const c1 = 1.70158, c3 = c1 + 1;
  return 1 + c3 * Math.pow(x - 1, 3) + c1 * Math.pow(x - 1, 2);
};

// ── poses ──────────────────────────────────────────────────────────────
// Each returns the targets at time t: wing rotations about the shoulder
// ([x, y, z]; x swings forward when negative, z raises the screen-left wing
// when negative and the screen-right wing when positive), the head's
// rotation, the body's bob and lean. The first six are the repo's own.
const hang = (t, amp = 0.08, speed = 3) => Math.sin(t * speed) * amp;
export const POSES = {
  stand: (t) => ({ wl: [0, 0, 0.15 + hang(t)], wr: [0, 0, -0.15 - hang(t)] }),
  wave: (t) => ({ wl: [0, 0, -2.05 - Math.sin(t * 9) * 0.32], wr: [0, 0, -0.15 - hang(t)] }),
  present: () => ({ wl: [0, 0, -1.2], wr: [0, 0, 0.5] }),
  presentR: () => ({ wl: [0, 0, -0.5], wr: [0, 0, 1.2] }),
  type: (t) => ({ wl: [-1.5 + Math.sin(t * 22) * 0.08, 0, 0.2], wr: [-1.5 + Math.sin(t * 22 + 1.7) * 0.08, 0, -0.2], head: [0.14, 0, 0] }),
  dance: (t) => ({ wl: [0, 0, -1.65 - Math.sin(t * 7) * 0.7], wr: [0, 0, 1.65 + Math.sin(t * 7) * 0.7], bob: Math.abs(Math.sin(t * 7)) * 0.14 }),
  // Fast wing beats, out and up, for real flight.
  fly: (t) => { const f = Math.sin(t * 15); return { wl: [0.15, 0, -0.95 - f * 0.78], wr: [0.15, 0, 0.95 + f * 0.78], bob: f * 0.05 }; },
  // Wings spread, the odd lazy beat: riding the air.
  glide: (t) => { const f = Math.sin(t * 3.4) * 0.22; return { wl: [0.1, 0, -1.5 - f], wr: [0.1, 0, 1.5 + f], bob: Math.sin(t * 3.4 + 1) * 0.04 }; },
  // A wing at his chin, tapping now and then, head tipped, eyes wandering
  // from one side up to the other: thinking it over.
  think: (t) => {
    const side = Math.sin(t * 0.45), tap = Math.max(0, Math.sin(t * 5)) * (Math.sin(t * 0.9) > 0.3 ? 0.08 : 0);
    return { wl: [0, 0, 0.15 + hang(t, 0.05)], wr: [-1.5 - tap, 0, -0.62], head: [-0.16, side * 0.14, side * 0.1], look: [side * 0.6, 0.65] };
  },
  // Bent over a document with a magnifying glass (the "document" prop moves
  // his wings over it; this is where they start from).
  search: () => ({ wl: [-1.3, 0, -0.1], wr: [-0.25, 0, -0.32], head: [0.25, -0.2, 0], look: [-0.6, -0.6] }),
  // Pointing ahead, head sweeping across: browsing.
  scout: (t) => ({ wl: [-1.1, 0, -0.25 + Math.sin(t * 0.9) * 0.05], wr: [0, 0, -0.15 - hang(t)], head: [-0.04, Math.sin(t * 0.9) * 0.2, 0], look: [Math.sin(t * 0.9) * 0.6, 0.1] }),
  // A page held in both wings, reading down it.
  read: (t) => ({ wl: [-1.25, 0, 0.32], wr: [-1.25, 0, -0.32], head: [0.22 + Math.sin(t * 0.8) * 0.05, 0, 0], look: [0, -0.6 - Math.sin(t * 0.8) * 0.3] }),
  // Something held up beside him for you to see (an envelope, a calendar).
  // cradling something in front of his chest in both wings (the astra outfit's universe)
  cradle: (t) => ({ wl: [-1.05, 0, 0.5 + Math.sin(t * 1.3) * 0.04], wr: [-1.05, 0, -0.5 - Math.sin(t * 1.3) * 0.04],
                    head: [0.2, 0, 0], look: [0, -0.7], bob: Math.sin(t * 1.6) * 0.03 }),
  hold: (t) => ({ wl: [-1.45, 0, -0.62], wr: [0, 0, -0.15 - hang(t)], head: [0, -0.22, 0], look: [-0.7, 0] }),
  // At the easel, brush in his wing (the "easel" prop moves it).
  paint: (t) => ({ wl: [-1.6, 0, 0.1], wr: [-0.2, 0, -0.18 - hang(t, 0.03)], head: [0.05, -0.25, 0], look: [-0.8, -0.2] }),
  // A wrench on a gear (the "gear" prop turns it).
  fix: () => ({ wl: [-0.3, 0, 0.25], wr: [-1.4, 0, 0.3], head: [0.15, 0, 0], look: [0, -0.4] }),
  // Leaning in with a wing out: "is this OK?"
  ask: (t) => ({ wl: [0, 0, -1.05 + Math.sin(t * 2) * 0.08], wr: [0, 0, -0.15], head: [0, 0, -0.16], look: [0, 0] }),
  // Both wings up, done!
  cheer: (t) => ({ wl: [0, 0, -2.2 - Math.sin(t * 11) * 0.22], wr: [0, 0, 2.2 + Math.sin(t * 11) * 0.22], bob: Math.abs(Math.sin(t * 9)) * 0.1, head: [-0.16, 0, 0] }),
  // Head down, eyes shut: idle for a long while.
  doze: (t) => ({ wl: [0, 0, 0.1], wr: [0, 0, -0.1], head: [0.18, 0, Math.sin(t * 0.7) * 0.05], bob: Math.sin(t * 1.2) * 0.02 }),
  // The other way to be idle: sunk into a beanbag, phone up in one wing, the other resting,
  // head down, scrolling (the "beanbag" and "phone" props). Leaning back comes from the phone's work().
  // leaning on a balcony rail, forearms on it (the balcony prop aims his wings)
  // on his back on a weight bench (the bench prop lays him down and moves his wings)
  bench: (t) => ({ wl: [-1.5, 0, -0.3], wr: [-1.5, 0, 0.3], head: [-0.12, 0, 0], look: [0, 0.3] }),
  balcony: (t) => ({ wl: [-1.3, 0, -0.2], wr: [-1.3, 0, 0.2], head: [-0.05, 0, 0], look: [0, 0.15],
                     bob: Math.sin(t * 0.9) * 0.006 }),
  lounge: (t) => ({ wl: [-1.22, 0, 0.36], wr: [-1.22, 0, -0.36], head: [0.28, 0, 0.05],
                    look: [-0.1, -0.95], bob: 0.17 + Math.sin(t * 1.1) * 0.006 }),
};
const defaults = { wl: [0, 0, 0], wr: [0, 0, 0], head: [0, 0, 0], bob: null, look: null };
function evalPose(name, t) {
  const p = (POSES[name] || POSES.stand)(t);
  return {
    wl: p.wl, wr: p.wr, head: p.head || defaults.head,
    bob: p.bob != null ? p.bob : Math.sin(t * 2.6) * 0.04,
    look: p.look,
  };
}

// ── reaching ───────────────────────────────────────────────────────────
// A wing turns about its shoulder (PIV) and its tip, where he holds things,
// is REACH from it. aim() gives the wing angles that point the tip at a spot
// (closed form for rotation.x then .z, which is how three applies "XYZ").
// Work done on real things (a brush on a canvas, a magnifier over a page)
// aims the wing at the spot and then lets the tool slide a little in his
// grip, so its business end lands exactly where it should.
const UP = new Vector3(0, 1, 0);
const PIV = { [-1]: new Vector3(-0.45, 0.84, 0), [1]: new Vector3(0.45, 0.84, 0) };
const REACH = 0.755;
const _a = new Vector3(), _b = new Vector3(), _c = new Vector3(), _m4 = new Matrix4();
/** Wing angles that point a wing's tip at p (rig space). */
export function aim(side, p) {
  _a.subVectors(p, PIV[side]).normalize();
  return [Math.atan2(-_a.z, -_a.y), 0, Math.asin(clamp(_a.x, -1, 1))];
}
/** Where a wing's tip is now, in rig space. */
function tipOf(wing, side, out) { return out.set(0, -REACH, 0).applyQuaternion(wing.quaternion).add(PIV[side]); }
/** Where to hold a tool `len` long so its end meets p, coming in along `from`. */
function gripFor(side, p, from, len, out = new Vector3()) {
  return out.copy(p).addScaledVector(from, len).sub(PIV[side]).normalize().multiplyScalar(REACH).add(PIV[side]);
}
/** Point a held tool (its rod runs up +y from the hand) at p, sliding it in the
 * hand to meet it; faceN turns the tool's face (+z) that way too. */
function pointRod(rod, hand, p, len, faceN) {
  _a.subVectors(p, hand);
  const d = _a.length() || 1;
  _a.divideScalar(d);
  if (faceN) {
    _b.copy(faceN).addScaledVector(_a, -faceN.dot(_a)).normalize();
    _c.crossVectors(_a, _b);
    rod.quaternion.setFromRotationMatrix(_m4.makeBasis(_c, _a, _b));
  } else rod.quaternion.setFromUnitVectors(UP, _a);
  rod.position.copy(_a).multiplyScalar(clamp(d - len, -0.16, 0.16));
}
const smooth01 = (x) => { x = clamp(x, 0, 1); return x * x * (3 - 2 * x); };
const lerpV = (a, b, k, out = new Vector3()) => out.copy(a).lerp(b, k);
/** Head and eyes toward a spot (rig space): [pitch, yaw] and a look. */
function gazeAt(p, extraPitch = 0) {
  const dx = p.x, dz = p.z - 0.1, dy = p.y - 1.36;
  const yaw = Math.atan2(dx, Math.max(0.15, dz));
  const pitch = Math.atan2(-dy, Math.hypot(dx, dz));
  return { head: [clamp(pitch * 0.55, -0.2, 0.38) + extraPitch, yaw * 0.6, 0], look: [clamp(yaw * 1.6, -1, 1), clamp(-pitch * 1.4, -1, 0.6)] };
}

// ── props ──────────────────────────────────────────────────────────────
// Each is built once and shown when asked for. `on` is where it hangs: a
// wing tip (kept upright whatever the wing does), the body (the rig, which
// bobs and leans with him), the ground (root: furniture stays put), or the
// head. `work(bird, obj, rec, t, dt)` may move his wings and head to use it;
// `tick(obj, rec, t, dt, bird)` animates it after his wings have moved.
const WOOD = "#a0703f", WOOD_D = "#7a5230", PAPER = "#fbf8f1", INKL = "#b9b2a3";

function laptop() {
  const g = G(null, [0, -0.06, 0]);
  // a little desk, and a laptop as wide as his reach so his wing tips land
  // on the keys; the legs stand at the back, out of his way
  B(g, [0, 0.5, 0.62], [0.98, 0.06, 0.44], WOOD);
  for (const sx of [-1, 1]) B(g, [sx * 0.43, 0.28, 0.78], [0.05, 0.41, 0.05], "#8a5d33");
  B(g, [0, 0.55, 0.64], [0.8, 0.035, 0.32], "#2b2f3a");
  B(g, [0, 0.56, 0.62], [0.68, 0.01, 0.16], "#3a3f4d");
  const lid = G(g, [0, 0.565, 0.8], [0.32, 0, 0]);
  B(lid, [0, 0.2, 0], [0.8, 0.4, 0.03], "#2b2f3a");
  const screen = B(lid, [0, 0.2, -0.018], [0.72, 0.34, 0.01], "#7fb2ff", 0.9);
  for (let i = 0; i < 4; i++) B(lid, [-0.2 + (i % 2) * 0.06, 0.3 - i * 0.06, -0.025], [0.16 + ((i * 37) % 3) * 0.1, 0.02, 0.005], i % 2 ? "#f4b740" : "#ffffff", 0.8);
  B(lid, [0, 0.2, 0.018], [0.1, 0.1, 0.01], "#f4b740", 0.4);   // the back of the lid, which is what you see
  // a mug of coffee on the corner of the desk, steaming
  const mug = G(g, [0.43, 0.53, 0.74]);
  B(mug, [0, 0.06, 0], [0.1, 0.11, 0.1], "#d64535");
  B(mug, [0, 0.112, 0], [0.08, 0.01, 0.08], "#4e2f18");
  B(mug, [0.065, 0.06, 0], [0.03, 0.07, 0.025], "#d64535");
  const steam = [0, 1].map(() => B(mug, [0, 0.16, 0], [0.04, 0.04, 0.04], "#ffffff", 0.4, 0.75));
  g.userData.tick = (o, rec, t) => {
    screen.material.emissiveIntensity = 0.75 + Math.sin(t * 9) * 0.08;
    steam.forEach((m, i) => {
      const k = (t * 0.6 + i * 0.5) % 1;
      m.position.set(Math.sin(k * 6 + i * 2) * 0.025, 0.15 + k * 0.22, 0);
      m.scale.setScalar(Math.max(0.001, Math.sin(k * Math.PI)) * (1 + k));
    });
  };
  g.userData.on = "body";
  return g;
}

// Painting: an easel on the ground beside him, a stool of paint pots, and a
// brush. He dips it in a pot, paints a little landscape onto the canvas dab
// by dab, stands back to look at it with a wing at his chin, then starts a
// fresh one.
const PAINT = { sky: "#7db7ea", sun: "#f4b740", grass: "#5aa85e", bark: "#7a4a26" };
const PICTURE = (() => {
  const row = (v, a = -0.24, b = 0.24) => { const o = []; for (let u = a; u <= b + 1e-6; u += 0.08) o.push([u, v]); return o; };
  return [
    { c: "sky", pts: row(0.19) },
    { c: "sky", pts: row(0.11).reverse() },
    { c: "sky", pts: row(0.03) },
    { c: "sun", pts: [[0.17, 0.17], [0.2, 0.13], [0.14, 0.12]] },
    { c: "grass", pts: row(-0.2).reverse() },
    { c: "grass", pts: row(-0.12) },
    { c: "grass", pts: row(-0.04, -0.24, -0.08).reverse() },
    { c: "bark", pts: [[0.1, -0.07], [0.1, -0.01]] },
    { c: "grass", pts: [[0.06, 0.06], [0.1, 0.1], [0.14, 0.06], [0.1, 0.04]] },
  ];
})();
function easel() {
  const g = G(null, [-0.86, 0, 0.56], [0, 1.2, 0]);
  for (const sx of [-1, 1]) B(g, [sx * 0.23, 0.66, 0.02], [0.05, 1.34, 0.05], WOOD, [0, 0, sx * 0.15]);
  B(g, [0, 0.63, -0.2], [0.05, 1.28, 0.05], WOOD_D, [0.32, 0, 0]);
  B(g, [0, 1.33, 0.0], [0.06, 0.16, 0.06], WOOD);
  B(g, [0, 0.715, 0.07], [0.72, 0.05, 0.14], WOOD);                  // the ledge the canvas sits on
  B(g, [0, 0.995, 0.055], [0.6, 0.5, 0.03], PAPER);                  // the canvas, its face at z 0.07
  B(g, [0, 1.255, 0.062], [0.12, 0.06, 0.05], WOOD_D);              // the clamp on top
  const cv = G(g, [0, 0.995, 0.07]);
  // the picture, every dab built now and grown when the brush gets there
  const dabs = [], plan = [];
  let at = 0;
  const DIP = 0.62, DAB = 0.11;
  PICTURE.forEach((s) => {
    plan.push({ kind: "dip", c: s.c, start: at, dur: DIP }); at += DIP;
    const from = dabs.length;
    s.pts.forEach(([u, v], i) => {
      const m = B(cv, [u, v, 0.004 + dabs.length * 0.0007], [0.11, 0.1, 0.008], PAINT[s.c]);
      m.scale.setScalar(0.001);
      m.userData.at = at + i * DAB;
      dabs.push(m);
    });
    plan.push({ kind: "paint", c: s.c, pts: s.pts, from, start: at, dur: s.pts.length * DAB }); at += s.pts.length * DAB;
  });
  plan.push({ kind: "admire", start: at, dur: 2.6 }); at += 2.6;
  plan.push({ kind: "wipe", start: at, dur: 0.5 }); at += 0.5;
  const total = at;

  // the stool of paint pots, in front of him on the side he paints with
  const stool = G(null, [-0.42, 0, 0.66], [0, 0.3, 0]);
  B(stool, [0, 0.4, 0], [0.38, 0.04, 0.28], WOOD);
  for (const sx of [-1, 1]) for (const sz of [-1, 1]) B(stool, [sx * 0.15, 0.19, sz * 0.1], [0.04, 0.38, 0.04], WOOD_D);
  const pots = {};
  ["sky", "sun", "grass", "bark"].forEach((k, i) => {
    const x = (i % 2 ? 0.08 : -0.08), z = (i < 2 ? -0.06 : 0.06);
    B(stool, [x, 0.465, z], [0.09, 0.09, 0.09], "#e4e8ee", 0, 0.9);
    B(stool, [x, 0.5, z], [0.075, 0.015, 0.075], PAINT[k], 0.1);
    pots[k] = [x, 0.5, z];
  });
  stool.userData.on = "root";

  const brush = G(null);
  const rod = G(brush);
  B(rod, [0, 0.06, 0], [0.04, 0.3, 0.04], "#8a5d33");
  B(rod, [0, 0.23, 0], [0.05, 0.05, 0.05], "#c9ced8");
  const tipMat = new MeshStandardMaterial({ color: PAINT.sky, roughness: 0.6, emissive: PAINT.sky, emissiveIntensity: 0.15 });
  const bristles = new Mesh(geom([0.045, 0.08, 0.045]), tipMat);
  bristles.position.set(0, 0.29, 0);
  rod.add(bristles);
  brush.userData.on = "wingL";
  brush.userData.at = [-0.03, -0.835, 0];
  const LEN = 0.33;

  const P = new Vector3(), N = new Vector3(), Q = new Vector3(), T = new Vector3(), H = new Vector3();
  const canvasAt = (bird, u, v, out) => bird._toRig(cv, u, v, 0.012, out);
  const potAt = (bird, k, out) => bird._toRig(stool, pots[k][0], pots[k][1] - 0.01, pots[k][2], out);
  g.userData.on = "root";
  g.userData.work = (bird, o, rec, t) => {
    const b = rec.born % total;
    const i = plan.findIndex((s) => b < s.start + s.dur);
    const seg = plan[i < 0 ? plan.length - 1 : i];
    const ph = clamp((b - seg.start) / seg.dur, 0, 1);
    bird._toRig(cv, 0, 0, 1, N).sub(bird._toRig(cv, 0, 0, 0, Q)).normalize();
    // the dabs: grown as the brush passes, cleared for a fresh canvas
    for (const m of dabs) {
      const s = seg.kind === "wipe" ? 1 - smooth01(ph * 1.6) : smooth01((b - m.userData.at) / 0.09);
      m.scale.setScalar(Math.max(0.001, s));
      m.visible = s > 0.002;
    }
    let from = N;
    if (seg.kind === "admire" || seg.kind === "wipe") {
      // a step back, head on one side, a wing at his chin: not bad
      rec.brushAt = null;
      canvasAt(bird, 0, 0, P);
      const g2 = gazeAt(P);
      return {
        wl: [-0.35, 0, 0.12], wr: [-1.5, 0, -0.62],
        head: [g2.head[0] - 0.05, g2.head[1], 0.16 + Math.sin(t * 1.4) * 0.03], look: g2.look,
        lean: -0.06, mood: seg.kind === "admire" && ph > 0.25 ? "happy" : "neutral",
      };
    }
    if (seg.kind === "dip") {
      // from where the last stroke ended, down into the pot, a stir, up to the next stroke
      const prev = plan[i - 1];
      const end = prev && prev.kind === "paint" ? prev.pts[prev.pts.length - 1] : null;
      const next = plan[i + 1].pts[0];
      potAt(bird, seg.c, Q);
      if (ph < 0.35) {
        if (end) canvasAt(bird, end[0], end[1], P); else P.copy(Q).add(_b.set(0, 0.25, 0.1));
        const k = smooth01(ph / 0.35);
        lerpV(P, Q, k, P);
        P.y += Math.sin(k * Math.PI) * 0.12;
        from = _c.copy(N).lerp(UP, k).normalize();
      } else if (ph < 0.7) {
        P.copy(Q);
        const k = (ph - 0.35) / 0.35;
        P.x += Math.sin(k * Math.PI * 4) * 0.015;
        P.y -= Math.sin(k * Math.PI) * 0.035;
        from = UP;
        if (k > 0.3) { tipMat.color.set(PAINT[seg.c]); tipMat.emissive.set(PAINT[seg.c]); }
      } else {
        canvasAt(bird, next[0], next[1], P);
        const k = smooth01((ph - 0.7) / 0.3);
        lerpV(Q, P, k, P);
        P.y += Math.sin(k * Math.PI) * 0.12;
        from = _c.copy(UP).lerp(N, k).normalize();
      }
    } else {
      // along the stroke, one dab to the next, with a little wobble
      const n = seg.pts.length, f = ph * n;
      const j = Math.min(n - 1, Math.floor(f)), k = f - j;
      const a = seg.pts[j], c2 = seg.pts[Math.min(n - 1, j + 1)];
      const u = lerp(a[0], c2[0], smooth01(k)), v = lerp(a[1], c2[1], smooth01(k)) + Math.sin(f * Math.PI) * 0.012;
      canvasAt(bird, u, v, P);
      P.addScaledVector(N, Math.sin(k * Math.PI) * 0.012);
    }
    rec.brushAt = rec.brushAt || new Vector3();
    rec.brushAt.copy(P);
    rec.brushFrom = (rec.brushFrom || new Vector3()).copy(from);
    gripFor(-1, P, from, LEN, T);
    // eyes on the brush (they lead it a little), body turned in toward the work
    const g2 = gazeAt(H.copy(P).lerp(canvasAt(bird, 0, 0, Q), 0.3));
    return { wl: aim(-1, T), wr: [-0.2, 0, -0.18 - Math.sin(t * 2) * 0.03], head: g2.head, look: g2.look, lean: 0.03 };
  };
  brush.userData.tick = (o, rec, t, dt, bird) => {
    const hand = tipOf(bird.wingL, -1, H);
    if (rec.brushAt) pointRod(rod, hand, rec.brushAt, LEN);
    else pointRod(rod, hand, P.copy(hand).add(_b.set(-0.08, 0.3, 0.12)), LEN);
  };
  return [g, stool, brush];
}

// Searching: a document on a slanted desk, a magnifying glass going over it
// line by line, his head down close; on one line he stops, and it lights up.
function documentDesk() {
  const g = G(null, [-0.36, 0, 0.8], [0, 0.45, 0]);
  const top = G(g, [0, 0.6, 0], [0.62, 0, 0]);
  B(top, [0, 0, 0], [0.74, 0.04, 0.52], WOOD);
  B(top, [0, 0.018, 0.27], [0.74, 0.05, 0.03], WOOD_D);             // a lip so the page can't slide off
  for (const sx of [-1, 1]) {
    B(g, [sx * 0.31, 0.22, 0.19], [0.05, 0.44, 0.05], WOOD_D);
    B(g, [sx * 0.31, 0.37, -0.18], [0.05, 0.74, 0.05], WOOD_D);
  }
  B(top, [0, 0.027, 0], [0.42, 0.012, 0.47], PAPER);
  B(top, [-0.06, 0.035, -0.19], [0.22, 0.006, 0.035], "#6b4325");    // the heading
  const ROWS = [-0.115, -0.06, -0.005, 0.05, 0.105, 0.16];
  ROWS.forEach((z, i) => B(top, [-0.02 + ((i * 13) % 3) * 0.01, 0.035, z], [0.32 - ((i * 7) % 3) * 0.04, 0.006, 0.022], INKL));
  B(top, [0.13, 0.036, -0.17], [0.09, 0.008, 0.09], "#7fb2ff");       // a little picture by the heading
  const found = B(top, [0, 0.04, ROWS[3]], [0.34, 0.004, 0.036], "#f4b740", 0.6, 0.85);
  found.scale.set(0.001, 1, 1);
  // the scan: along each line in turn, back to the start of the next;
  // on the fourth, a pause, and that line lights up
  const SCAN = [1, 2, 3, 4].map((r) => ROWS[r]);
  const SWEEP = 1.45, BACK = 0.35, PAUSE = 1.0, HOLD = 0.9;
  const total = SCAN.length * (SWEEP + BACK) + PAUSE + HOLD;

  const glass = G(null);
  const rod = G(glass);
  B(rod, [0, 0.02, 0], [0.055, 0.22, 0.055], "#3b2a1c");
  const ring = G(rod, [0, 0.28, 0]);
  for (let i = 0; i < 12; i++) {
    const a = (i / 12) * Math.PI * 2;
    B(ring, [Math.cos(a) * 0.15, Math.sin(a) * 0.15, 0], [0.07, 0.045, 0.045], "#d9a441", [0, 0, a + Math.PI / 2]);
  }
  B(ring, [0, 0, 0], [0.24, 0.24, 0.008], "#cfeaff", 0.3, 0.35);
  B(ring, [-0.05, 0.06, 0.008], [0.05, 0.03, 0.006], "#ffffff", 0.9, 0.9);
  // what you see through it: the line under it, big
  B(ring, [0, -0.02, -0.01], [0.2, 0.035, 0.006], "#6f685c");
  B(ring, [-0.03, 0.05, -0.01], [0.14, 0.035, 0.006], "#6f685c");
  glass.userData.on = "wingL";
  glass.userData.at = [-0.03, -0.835, 0];

  const P = new Vector3(), N = new Vector3(), Q = new Vector3(), T = new Vector3(), H = new Vector3(), F = new Vector3();
  const pageAt = (bird, u, z, h, out) => bird._toRig(top, u, 0.035 + h, z, out);
  g.userData.on = "root";
  g.userData.work = (bird, o, rec, t) => {
    const b = rec.born % total;
    bird._toRig(top, 0, 1, 0, N).sub(bird._toRig(top, 0, 0, 0, Q)).normalize();
    let u = -0.13, z = SCAN[0], h = 0.07, aha = 0, lit = 0;
    const per = SWEEP + BACK;
    const tFound = 3 * per + SWEEP * 0.5;      // halfway along the fourth line
    if (b < tFound) {
      const r = Math.floor(b / per), k = b - r * per;
      if (k < SWEEP) { u = lerp(-0.13, 0.13, k / SWEEP); z = SCAN[r]; h = 0.07 + Math.sin(k * 9) * 0.006; }
      else { const q = smooth01((k - SWEEP) / BACK); u = lerp(0.13, -0.13, q); z = lerp(SCAN[r], SCAN[Math.min(3, r + 1)], q); h = 0.07 + Math.sin(q * Math.PI) * 0.06; }
    } else if (b < tFound + PAUSE) {
      // there it is: the glass dips in close, his brows go up, the line lights
      const k = (b - tFound) / PAUSE;
      u = 0; z = SCAN[3]; h = 0.07 - Math.sin(Math.min(1, k * 2) * Math.PI * 0.5) * 0.03;
      aha = smooth01(k * 3); lit = smooth01((k - 0.2) * 2.5);
    } else if (b < tFound + PAUSE + HOLD) {
      const k = (b - tFound - PAUSE) / HOLD;
      u = lerp(0, 0.13, smooth01(k)); z = SCAN[3]; h = 0.05 + smooth01(k) * 0.02;
      aha = 1 - smooth01(k * 1.5); lit = 1;
    } else {
      // rest of the line, then a fresh look from the top
      const k = (b - tFound - PAUSE - HOLD) / (SWEEP * 0.5);
      u = lerp(0.13, -0.13, smooth01(k)); z = lerp(SCAN[3], SCAN[0], smooth01(k)); h = 0.07 + Math.sin(k * Math.PI) * 0.1;
      lit = 1 - smooth01(k * 2);
    }
    found.scale.set(Math.max(0.001, lit), 1, 1);
    found.position.x = -0.17 * (1 - lit);
    pageAt(bird, u, z, h, P);
    rec.lens = (rec.lens || new Vector3()).copy(P);
    rec.lensN = (rec.lensN || new Vector3()).copy(N);
    F.subVectors(PIV[-1], P);
    F.addScaledVector(N, -N.dot(F)).normalize();
    gripFor(-1, P, F, 0.28, T);
    const g2 = gazeAt(H.copy(P).lerp(pageAt(bird, u, z, 0, F), 0.5), -0.06);
    return {
      // the other wing on his hip
      wl: aim(-1, T), wr: [-0.25, 0, -0.32],
      head: [g2.head[0] - aha * 0.12, g2.head[1], 0], look: [g2.look[0], g2.look[1] + aha * 0.3],
      lean: 0.07 - aha * 0.04, brow: aha * 0.035,
    };
  };
  glass.userData.tick = (o, rec, t, dt, bird) => {
    const hand = tipOf(bird.wingL, -1, H);
    if (rec.lens) pointRod(rod, hand, rec.lens, 0.28, rec.lensN);
  };
  return [g, glass];
}

function envelope() {
  // He slides a letter in, folds the flap down, and a stamp goes on.
  const g = G(null);
  const letter = G(g, [0, 0.12, -0.022]);
  B(letter, [0, 0, 0], [0.34, 0.24, 0.01], PAPER);
  for (let i = 0; i < 3; i++) B(letter, [-0.02, 0.07 - i * 0.05, 0.007], [0.22 - i * 0.04, 0.02, 0.004], INKL);
  B(g, [0, 0.12, 0], [0.42, 0.28, 0.03], PAPER);
  B(g, [-0.1, 0.09, 0.018], [0.24, 0.022, 0.01], "#d8d1c2", [0, 0, 0.5]);
  B(g, [0.1, 0.09, 0.018], [0.24, 0.022, 0.01], "#d8d1c2", [0, 0, -0.5]);
  const flap = G(g, [0, 0.26, -0.02]);
  [[0.4, 0.035], [0.28, 0.095], [0.15, 0.15]].forEach(([w, y]) => B(flap, [0, y, 0], [w, 0.065, 0.012], "#efe9dc"));
  const seal = B(g, [0, 0.21, 0.04], [0.07, 0.07, 0.02], "#c8401c");
  const stamp = G(g, [0.15, 0.2, 0.02]);
  B(stamp, [0, 0, 0], [0.08, 0.09, 0.01], "#3a7bd5");
  B(stamp, [0, 0, 0.006], [0.05, 0.06, 0.006], "#f4b740");
  g.userData.on = "wingL";
  g.userData.at = [-0.06, -0.805, 0.1];
  g.userData.tick = (o, rec) => {
    const b = rec.born % 4.2;
    const into = smooth01((b - 0.35) / 0.8), shut = smooth01((b - 1.25) / 0.45), out = smooth01((b - 3.7) / 0.4);
    letter.position.y = 0.12 + 0.2 * (1 - into) + 0.2 * out;
    letter.visible = into < 0.98 || out > 0;
    const close = shut * (1 - out);
    flap.rotation.x = -close * Math.PI;                 // folds down over the front
    flap.position.z = lerp(-0.02, 0.02, close);
    seal.scale.setScalar(Math.max(0.001, pop(smooth01((b - 1.7) / 0.25)) * (1 - out)));
    stamp.scale.setScalar(Math.max(0.001, pop(smooth01((b - 2.0) / 0.25)) * (1 - out)));
  };
  return g;
}
function calendar() {
  // Days get ticked off one at a time; after a few, the page turns.
  const g = G(null);
  B(g, [0, 0.14, 0], [0.36, 0.36, 0.04], PAPER);
  B(g, [0, 0.29, 0.005], [0.36, 0.08, 0.045], "#d64535");
  for (const sx of [-1, 1]) B(g, [sx * 0.1, 0.34, 0.01], [0.03, 0.07, 0.03], "#555a66");
  const cells = [];
  for (let r = 0; r < 3; r++) for (let c = 0; c < 4; c++)
    cells.push(B(g, [-0.12 + c * 0.08, 0.17 - r * 0.07, 0.025], [0.045, 0.04, 0.01], "#c8c1b2"));
  const mark = G(g, [0, 0, 0.034]);
  B(mark, [-0.012, -0.004, 0], [0.03, 0.014, 0.008], "#f4b740", [0, 0, -0.8], 0.5);
  B(mark, [0.012, 0.006, 0], [0.05, 0.014, 0.008], "#f4b740", [0, 0, 0.9], 0.5);
  const sheet = G(g, [0, 0.27, 0.03]);                      // the page that turns over the rings
  B(sheet, [0, -0.12, 0], [0.35, 0.22, 0.008], PAPER);
  const ORDER = [5, 6, 2, 9];
  g.userData.on = "wingL";
  g.userData.at = [-0.06, -0.845, 0.1];
  g.userData.tick = (o, rec) => {
    const b = rec.born % 5.6, step = Math.min(3, Math.floor(b / 1.1)), k = b - step * 1.1;
    const cell = cells[ORDER[step]];
    mark.position.set(cell.position.x, cell.position.y, 0.034);
    mark.scale.setScalar(b < 4.4 ? Math.max(0.001, pop(smooth01(k / 0.3))) : 0.001);
    cells.forEach((m, i) => { m.scale.setScalar(i === ORDER[step] && b < 4.4 ? 1.25 : 1); });
    const turn = smooth01((b - 4.5) / 0.6);
    sheet.visible = turn > 0 && turn < 1;
    sheet.rotation.x = -turn * Math.PI * 0.95;
  };
  return g;
}
function book() {
  // An open book held in both wings, its pages toward him (you see the cover, tipped so you can
  // peek over its top edge); his eyes go down his left page, then his right, and he turns the page.
  const g = G(null, [0, 0.86, 0.72], [0.42, 0, 0]);
  g.userData.size = 1.15;
  const inner = G(g, null, [0, Math.PI, 0]);     // built facing out, turned round to face him
  B(inner, [0, 0, -0.03], [0.62, 0.42, 0.03], "#3a6ea5");
  B(inner, [-0.15, 0.05, -0.047], [0.18, 0.05, 0.004], "#f4b740", 0.4);   // the title on the cover
  B(inner, [-0.15, -0.03, -0.047], [0.12, 0.025, 0.004], "#f4b740", 0.4);
  const pageOf = (side, z = 0) => {
    const p = G(inner, [0, 0, z], [0, -side * 0.16, 0]);   // fanned open toward him
    B(p, [side * 0.145, 0, 0], [0.27, 0.37, 0.016], PAPER);
    for (let i = 0; i < 5; i++) {
      B(p, [side * 0.145, 0.12 - i * 0.06, 0.01], [0.19 - ((i * 7) % 3) * 0.03, 0.018, 0.004], INKL);
      B(p, [side * 0.145, 0.12 - i * 0.06, -0.01], [0.19 - ((i * 5) % 3) * 0.03, 0.018, 0.004], INKL);
    }
    return p;
  };
  pageOf(-1); pageOf(1);
  const turning = pageOf(1, 0.012);
  B(inner, [0, 0, -0.005], [0.02, 0.38, 0.03], "#2c5582");
  g.userData.on = "body";
  const L = new Vector3(), R = new Vector3();
  const PAGE = 1.6, FLIP = 0.6, total = PAGE * 2 + FLIP;
  g.userData.work = (bird, o, rec, t) => {
    const b = rec.born % total;
    let look, flip = 0;
    if (b < PAGE * 2) {
      const side = b < PAGE ? -1 : 1, k = (b % PAGE) / PAGE;
      const line = Math.floor(k * 5), f = k * 5 - line;
      look = [-side * 0.45 - (f - 0.5) * 0.35, -0.35 - line * 0.12];
    } else { flip = smooth01((b - PAGE * 2) / FLIP); look = [-0.4 + flip * 0.8, -0.3]; }
    turning.rotation.y = lerp(-0.16, -(Math.PI - 0.16), flip);
    bird._toRig(g, -0.31, -0.08, 0, L);
    bird._toRig(g, 0.31, -0.08, 0, R);
    const lift = flip > 0 && flip < 1 ? Math.sin(flip * Math.PI) * 0.05 : 0;   // the right wing helps the page over
    R.y += lift;
    return { wl: aim(-1, L), wr: aim(1, R), head: [0.2 + Math.sin(t * 0.8) * 0.03, look[0] * 0.15, 0], look };
  };
  return g;
}
// Working on it: a gear in front of him and a wrench in his wing, turned a
// notch at a time.
function gear() {
  const g = G(null, [0.1, 0.62, 0.68]);
  const spin = G(g);
  B(spin, [0, 0, 0], [0.2, 0.2, 0.08], "#f4b740", 0.15);
  for (let i = 0; i < 8; i++) {
    const a = (i / 8) * Math.PI * 2;
    B(spin, [Math.cos(a) * 0.15, Math.sin(a) * 0.15, 0], [0.08, 0.08, 0.08], "#f4b740", 0.15).rotation.z = a;
  }
  const hub = B(spin, [0, 0, 0.045], [0.07, 0.07, 0.02], "#6b4325");
  g.userData.on = "body";
  const wrench = G(null);
  const rod = G(wrench);
  B(rod, [0, 0.1, 0], [0.065, 0.36, 0.035], "#a7aebb");
  B(rod, [0, 0.31, 0], [0.16, 0.07, 0.04], "#a7aebb");
  for (const sx of [-1, 1]) B(rod, [sx * 0.06, 0.37, 0], [0.045, 0.08, 0.04], "#a7aebb");
  wrench.userData.on = "wingR";
  wrench.userData.at = [0.03, -0.835, 0];
  const P = new Vector3(), D = new Vector3(), T = new Vector3(), H = new Vector3();
  g.userData.work = (bird, o, rec, t) => {
    // pull down through 60 degrees (the gear turns with it), lift back up free
    const k = (rec.born % 1.3) / 1.3;
    const pull = k < 0.6 ? smooth01(k / 0.6) : 1 - smooth01((k - 0.6) / 0.4);
    const turns = Math.floor(rec.born / 1.3) + (k < 0.6 ? pull : 1);
    spin.rotation.z = -turns * (Math.PI / 3);
    const a = 0.55 - pull * 1.05;
    bird._toRig(g, 0, 0, 0.06, P);
    D.set(Math.cos(a), Math.sin(a), 0.45).normalize();
    rec.at = (rec.at || new Vector3()).copy(P);
    gripFor(1, P, D, 0.36, T);
    const g2 = gazeAt(P);
    return { wr: aim(1, T), wl: [-0.3, 0, 0.25], head: g2.head, look: g2.look, lean: 0.04 };
  };
  wrench.userData.tick = (o, rec, t, dt, bird) => {
    if (rec.at) pointRod(rod, tipOf(bird.wingR, 1, H), rec.at, 0.36, _b.set(0, 0, 1));
  };
  return [g, wrench];
}
function thought() {
  const g = G(null);
  const puffs = [[0.42, 1.72, 0.25, 0.09], [0.6, 1.88, 0.25, 0.14], [0.92, 2.12, 0.25, 0.36]];
  g.userData.puffs = puffs.map(([x, y, z, s]) => B(g, [x, y, z], [s, s, s], "#ffffff", 0.35));
  const dots = G(g, [0.92, 2.12, 0.44]);
  g.userData.dots = [-1, 0, 1].map((i) => B(dots, [i * 0.09, 0, 0], [0.055, 0.055, 0.01], "#6b4325"));
  g.userData.on = "rig";
  return g;
}
function sparkles() {
  const g = G(null);
  g.userData.bits = [];
  for (let i = 0; i < 9; i++) {
    const a = (i / 9) * Math.PI * 2 + 0.3;
    const m = B(g, [0, 1.3, 0.2], [0.07, 0.07, 0.07], i % 3 ? "#f4b740" : "#ffffff", 0.9);
    m.userData.dir = [Math.cos(a), Math.sin(a) * 0.9 + 0.35];
    g.userData.bits.push(m);
  }
  g.userData.on = "rig";
  return g;
}
function question() {
  const g = G(null);
  const bits = [[-0.06, 0.2], [0, 0.24], [0.06, 0.2], [0.07, 0.13], [0.02, 0.07], [0, 0.0], [0, -0.1]];
  bits.forEach(([x, y]) => B(g, [x, y, 0], [0.06, 0.06, 0.06], "#f4b740", 0.6));
  g.position.set(0.62, 1.9, 0.15);
  g.userData.on = "rig";
  return g;
}
function zzz() {
  const g = G(null);
  g.userData.zs = [0, 1, 2].map((i) => {
    const z = G(g, [0.45 + i * 0.16, 1.9 + i * 0.18, 0.2]);
    const s = 0.08 + i * 0.025;
    B(z, [0, s, 0], [s * 2, s * 0.35, 0.03], "#c8d4ff", 0.6);
    B(z, [0, 0, 0], [s * 2.3, s * 0.32, 0.03], "#c8d4ff", 0.6, 1).rotation.z = 0.85;
    B(z, [0, -s, 0], [s * 2, s * 0.35, 0.03], "#c8d4ff", 0.6);
    return z;
  });
  g.userData.on = "rig";
  return g;
}

// Lounging (the idle "lounge" look): a big squashy beanbag he sinks into, and a phone he
// scrolls on, the feed sliding up the screen in flicks.
function beanbag() {
  // A big squashy beanbag he sprawls back into: a low seat his feet rest on (no front lip, so his
  // legs show), a tall back reclined to meet him, and puffy arms either side.
  const g = G(null);
  const C1 = "#6b52d6", C2 = "#5842ba", C3 = "#7d66e3";
  B(g, [0, 0.09, -0.12], [1.24, 0.18, 1.14], C1);                       // the seat
  B(g, [0, 0.55, -0.74], [1.2, 0.9, 0.42], C2, [-0.34, 0, 0]);          // the back, reclined to his lean
  B(g, [0, 1.02, -0.92], [1.0, 0.22, 0.34], C3, [-0.34, 0, 0]);         // its rolled top
  for (const sx of [-1, 1]) B(g, [sx * 0.66, 0.3, -0.36], [0.26, 0.34, 0.96], C3, [0.12, 0, sx * 0.18]);  // the arms
  g.userData.on = "root";
  return g;
}
function phone() {
  // Held in both wings in front of his chest, tipped up so its screen faces his face (and,
  // from above, you): the feed sliding by in flicks, and its blue light on his face (a real light,
  // and a soft glow over the screen).
  const g = G(null);
  const body = G(g, [0, 0.9, 0.5], [0.95, 0, 0]);     // screen on the back face (-z), tipped up toward him
  B(body, [0, 0, 0], [0.28, 0.46, 0.035], "#1c1e25");
  B(body, [0, 0.12, 0.02], [0.06, 0.06, 0.006], "#f4b740", 0.5);      // the back: a gold logo
  const screen = G(body, [0, 0, -0.02], [0, Math.PI, 0]);
  B(screen, [0, 0, 0], [0.24, 0.42, 0.004], "#13203d", 1.0);
  const COL = ["#ff6b8a", "#7fb2ff", "#f4b740", "#5fd3a0", "#c58cff", "#ffffff"];
  const posts = [];
  for (let k = 0; k < 6; k++) posts.push(B(screen, [0, 0, 0.004], [0.18, 0.06, 0.003], COL[k], 1.5));
  for (const [x, y, w, h] of [[-0.145, 0, 0.012, 0.47], [0.145, 0, 0.012, 0.47], [0, 0.235, 0.3, 0.012], [0, -0.235, 0.3, 0.012]])
    B(body, [x, y, -0.004], [w, h, 0.04], "#9fc4ff", 1.6, 0.85);      // the screen's light spilling round its edges
  const shine = B(screen, [0, 0, 0.012], [0.3, 0.5, 0.003], "#9fc4ff", 1.5, 0.16);   // its glow
  // its light on his face: no fall-off, since the stage scales him to pixels (a distance would
  // then be a pixel or two); it only reaches what faces it, so it's his face, beak and wings
  const lamp = new PointLight(0x4f8dff, 5.5, 0, 0);
  lamp.position.set(0, 0.1, 0.3);
  screen.add(lamp);
  let scroll = 0, speed = 0, next = 0;
  g.userData.on = "body";
  g.userData.tick = (o, rec, t, dt) => {
    // a lazy flick of his wing tip, the feed coasting to a stop, a pause, another flick
    if (t > next) { speed = 0.8 + Math.random() * 1.3; next = t + 1.1 + Math.random() * 2.2; }
    speed *= Math.exp(-(dt || 0.016) * 3.2);
    scroll += speed * (dt || 0.016) * 0.22;
    posts.forEach((m, k) => {
      const y = ((k * 0.08 + scroll) % 0.48) - 0.24;
      m.position.y = y;
      m.visible = Math.abs(y) < 0.16;
      m.scale.y = k % 3 === 0 ? 1.6 : 1;
    });
    lamp.intensity = 5 + Math.min(speed, 1.5) * 1.2 + Math.sin(t * 7) * 0.15;
    shine.material.opacity = 0.12 + Math.min(speed, 1.2) * 0.06;
  };
  // Leaning back in the beanbag, bored, the phone in both wings; one tip flicks now and then.
  g.userData.work = (bird, o, rec, t) => {
    const flick = Math.max(0, Math.sin(t * 2.4)) * (Math.sin(t * 0.55) > 0.2 ? 0.07 : 0);
    return { lean: -0.32, mood: "bored", wl: [-1.22, 0, 0.36], wr: [-1.22 - flick, 0, -0.36],
             head: [0.28, 0, 0.05], look: [0, -1] };
  };
  return g;
}

// On the balcony (an idle look): leaning his forearms on a railing, looking out, a cigarette in
// his right wing. Now and then he lifts it to his beak for a drag (the tip glows brighter), lowers
// it, and blows the smoke out; a thin wisp curls up from the tip the rest of the time.
function balcony() {
  const WOOD = "#8a5a32", WOOD_D = "#6f4626";
  const rail = G(null);
  rail.userData.on = "root";
  // low, so most of him shows above it
  B(rail, [0, 0.64, 0.62], [1.4, 0.09, 0.22], WOOD);                    // the top rail he leans on
  B(rail, [0, 0.12, 0.62], [1.34, 0.06, 0.1], WOOD_D);                   // the bottom rail
  for (const x of [-0.64, 0.64]) B(rail, [x, 0.34, 0.62], [0.1, 0.68, 0.1], WOOD);      // the posts
  for (let i = 0; i < 5; i++) B(rail, [-0.4 + i * 0.2, 0.38, 0.62], [0.045, 0.48, 0.045], WOOD_D);  // spindles

  // the cigarette, held between his wing tips' feathers, pointing forward and a little out
  const cig = G(null);
  cig.userData.on = "wingR";
  cig.userData.at = [0.02, -0.8, 0.06];
  const stick = G(cig, null, [Math.PI / 2 - 0.25, 0, -0.35]);
  stick.scale.setScalar(2);                      // big enough to read at chat size
  // at rest: held by the filter, pointing forward and out from his wing tip. On a drag his hand
  // comes straight up in front of his chest (low enough that the wing passes under his head) and
  // the cigarette points from his beak out through his hand: filter in his beak, his wing on the
  // middle, the lit end out past his feathers.
  const restQ = new Quaternion().setFromEuler(new Euler(Math.PI / 2 - 0.25, 0, -0.35));
  const dragQ = new Quaternion(), H = new Vector3(), M = new Vector3(), D = new Vector3(), at = new Vector3();
  B(stick, [0, 0.03, 0], [0.035, 0.1, 0.035], "#dcb57e");                 // the filter (pale tan)
  // long enough that on a drag (filter in his beak) his wing holds the middle and the lit end
  // sticks out past his feathers, never in them
  B(stick, [0, 0.175, 0], [0.034, 0.2, 0.034], "#f4f1ea");                 // the paper
  const tip = B(stick, [0, 0.282, 0], [0.04, 0.025, 0.04], "#ff3a12", 1.2);   // the ember
  B(stick, [0, 0.302, 0], [0.036, 0.018, 0.036], "#8e8e8e");                  // a little grey ash
  tip.material = tip.material.clone();
  const tipEnd = G(stick, [0, 0.31, 0]);

  // the smoke, in his rig's space (so it rises straight up whatever his wing is doing)
  const smoke = G(null);
  smoke.userData.on = "rig";
  const puffs = [];
  for (let i = 0; i < 14; i++) {
    const m = B(smoke, [0, 0, 0], [0.1, 0.1, 0.1], "#f4f6fa", 1.3, 0.7);    // lit from within: pale on dark pages too
    m.material = m.material.clone();
    m.visible = false;
    puffs.push({ m, age: 9, life: 1, v: new Vector3() });
  }
  let nextPuff = 0, wisp = 0;
  const P = new Vector3();
  const spawn = (at, vx, vy, vz, size, life) => {
    const q = puffs.find((x) => x.age >= x.life) || puffs[0];
    q.age = 0; q.life = life; q.size = size;
    q.m.position.copy(at); q.v.set(vx, vy, vz); q.m.visible = true;
  };

  const CYCLE = 8.5;          // seconds: resting, a drag, the exhale
  const phase = (rec) => (rec.born + 2) % CYCLE;
  // the drag: 0..1 while the cigarette is up at his beak (5.0 to 6.4 s into the cycle)
  const up = (ph) => smooth01((ph - 4.6) / 0.5) * (1 - smooth01((ph - 6.4) / 0.5));
  const L = new Vector3(), R = new Vector3(), DRAG = new Vector3(0.12, 1.06, 0.76);
  cig.userData.work = (bird, o, rec, t) => {
    const ph = phase(rec), u = up(ph);
    bird._toRig(rail, -0.14, 0.74, 0.74, L);                 // his left forearm along the rail's top
    bird._toRig(rail, 0.18, 0.74, 0.74, R);                  // his right, the cigarette hand
    R.lerp(DRAG, u);                                         // straight up in front of his chest
    const gaze = Math.sin(t * 0.23) * 0.5;                   // looking out over the view, slowly
    return { lean: 0.16, mood: u > 0.6 ? "sleepy" : "bored", wl: aim(-1, L), wr: aim(1, R),
             head: [-0.05 + u * 0.1, gaze * 0.35 * (1 - u), 0], look: [gaze * (1 - u), 0.15 - u * 0.5] };
  };
  cig.userData.tick = (o, rec, t, dt, bird) => {
    dt = dt || 0.016;
    const ph = phase(rec), u = up(ph);
    tip.material.emissiveIntensity = 0.9 + u * 1.6 + Math.sin(t * 9) * 0.12;
    // (the prop stays upright, so its axes are the rig's: rig-space directions work in it)
    bird._toRig(o, 0, 0, 0, H);
    bird._toRig(bird.beakLow, 0, 0.02, 0.1, M);
    D.subVectors(H, M).normalize();                          // from his beak out through his hand
    dragQ.setFromUnitVectors(UP, D);
    stick.quaternion.slerpQuaternions(restQ, dragQ, u);
    at.subVectors(M, H).addScaledVector(D, -0.03 * 2);       // the filter's end at his beak
    stick.position.copy(at).multiplyScalar(u);
    bird._toRig(tipEnd, 0, 0, 0, P);
    // a thin wisp off the tip, except while it's in his beak
    wisp += dt;
    if (u < 0.2 && wisp > 0.3) { wisp = 0; spawn(P, (Math.random() - 0.5) * 0.04, 0.24, 0.02, 0.7, 2.4); }
    // the exhale: a stream of puffs out of his beak, forward and up, just after he lowers it
    if (ph > 6.9 && ph < 8.0 && t > nextPuff) {
      nextPuff = t + 0.09;
      bird._toRig(bird.beakLow, 0, 0, 0.1, P);
      spawn(P, (Math.random() - 0.5) * 0.08, 0.18, 0.45, 1.6, 2.2);
    }
    for (const q of puffs) {
      if (q.age >= q.life) { q.m.visible = false; continue; }
      q.age += dt;
      const k = q.age / q.life;
      q.v.multiplyScalar(Math.exp(-dt * 1.1));
      q.v.y += dt * 0.05;
      q.m.position.addScaledVector(q.v, dt);
      q.m.position.x += Math.sin(t * 2.3 + q.m.id) * dt * 0.03;            // a little curl
      q.m.scale.setScalar(Math.max(0.001, q.size * (0.5 + k * 2.2)));
      q.m.material.opacity = 0.78 * Math.sin(Math.min(1, k * 1.4) * Math.PI) * (1 - k * 0.5);
    }
  };
  return [rail, cig, smoke];
}

// At the gym (an idle look): lying on his back on a weight bench, pressing a barbell. A set of
// reps (down slow to his chest, a strained push up, a breath at the top), then a short rest with
// the bar held up, then another set. The prop lays his whole body down on the bench (rig turned
// and lifted in its tick; Talon.update puts the rig back each frame, so he stands up again when
// it goes).
function bench() {
  // Seen straight from the side: flat on his back along the bench, head to the right, face up,
  // the barbell straight up from his chest (seen end-on: its near plate a disc over his chest),
  // pressed straight up and down.
  const METAL = "#9aa1ad", DARK = "#2a2c33", PAD = "#c8323a";
  const S = 0.85;                                // the whole setup a bit smaller: lying down he's long
  const b = G(null);
  b.userData.on = "root";
  b.userData.size = S;
  B(b, [0, 0.46, 0], [2.1, 0.1, 0.46], PAD);                            // the pad he lies on
  B(b, [0, 0.39, 0], [2.0, 0.05, 0.32], DARK);                          // its frame
  for (const x of [-0.85, 0.85]) {
    B(b, [x, 0.2, 0], [0.08, 0.38, 0.08], METAL);                       // a leg
    B(b, [x, 0.02, 0], [0.12, 0.04, 0.52], DARK);                       // its foot
  }

  // the barbell, in his rig's space (x across him, z up from his chest), held in his wing tips
  const bar = G(null);
  bar.userData.on = "rig";
  B(bar, [0, 0, 0], [2.6, 0.045, 0.045], METAL);
  for (const x of [-1, 1]) {
    B(bar, [x * 1.14, 0, 0], [0.07, 0.34, 0.34], DARK);                 // a big plate
    B(bar, [x * 1.22, 0, 0], [0.06, 0.25, 0.25], "#3b3e47");            // a smaller one
    B(bar, [x * 1.08, 0, 0], [0.04, 0.1, 0.1], METAL);                  // the collar
    B(bar, [x * 1.145, 0, 0], [0.075, 0.11, 0.11], "#e3e6ec", 0.3);     // the plate's shiny hub
  }

  // lying: his body (y) along +x, his front (z) up, his left-right (x) toward you and away
  const LIE = new Quaternion().setFromRotationMatrix(new Matrix4().makeBasis(
    new Vector3(0, 0, 1), new Vector3(1, 0, 0), new Vector3(0, 1, 0)));
  const STAND = new Quaternion(), Q = new Quaternion(), Y = new Quaternion(), UPY = new Vector3(0, 1, 0);
  const P = new Vector3();
  // The stage turns and tips him (its view: a yaw, then a look from a little above); the bench
  // scene undoes all of that and keeps only the look from above, for a straight, level side view.
  const FROM_ABOVE = new Quaternion().setFromAxisAngle(new Vector3(1, 0, 0), 0.12), VQ = new Quaternion();
  const viewFix = (bird, out) => {
    const v = bird.root.parent;
    if (!v) return out.identity();
    return out.copy(v.quaternion).invert().multiply(FROM_ABOVE);
  };
  const BQ = new Quaternion();
  b.userData.tick = (o, rec, t, dt, bird) => { o.quaternion.copy(viewFix(bird, BQ)); };

  const REP = 2.3, REPS = 5, REST = 3.2, SET = REP * REPS + REST;
  // 0 = bar down on his chest, 1 = arms locked out
  const height = (born) => {
    const s = born % SET;
    if (s >= REP * REPS) return 1;                                      // resting, holding it up
    const r = s % REP;
    if (r < 1.05) return 1 - smooth01(r / 1.05);                        // lowering, slow
    if (r < 1.25) return 0;                                             // touch
    if (r < 1.95) return smooth01((r - 1.25) / 0.7);                    // the push
    return 1;                                                           // a breath at the top
  };
  // where each wing tip goes: over his chest (y 0.95), at the bar's height, as wide as it takes
  const CHEST = 0.95, LOW = 0.34, HIGH = 0.74;
  const tipAt = (side, z, out) => {
    const dy = (CHEST - 0.84) / REACH, dz = z / REACH;
    const dx = Math.sqrt(Math.max(0, 1 - dy * dy - dz * dz));
    return out.set(PIV[side].x + side * dx * REACH, CHEST, z);
  };
  const TL = new Vector3(), TR = new Vector3();
  bar.userData.work = (bird, o, rec, t) => {
    const z = LOW + (HIGH - LOW) * height(rec.born), s = rec.born % SET, r = s % REP;
    const pushing = s < REP * REPS && r > 1.2 && r < 1.95;
    return { mood: pushing ? "sleepy" : "neutral", brow: pushing ? -0.03 : 0,
             wl: aim(-1, tipAt(-1, z, TL)), wr: aim(1, tipAt(1, z, TR)), head: [0, 0, 0], look: [0, 0.4] };
  };
  bar.userData.tick = (o, rec, t, dt, bird) => {
    const k = smooth01(rec.show);
    Q.copy(STAND).slerp(LIE, k);
    Y.identity().slerp(viewFix(bird, VQ), k);
    bird.rig.quaternion.copy(Y).multiply(Q);
    bird.rig.scale.setScalar(1 - (1 - S) * k);
    // his back on the pad (top at 0.51), his middle over the bench's middle
    P.set(-0.85 * S * k, (0.51 + 0.31) * S * k, 0).applyQuaternion(Y);
    bird.rig.position.set(P.x, bird.rig.position.y * (1 - k) + P.y, P.z);
    // the bar where his wing tips are, straight above his chest
    tipOf(bird.wingL, -1, TL);
    tipOf(bird.wingR, 1, TR);
    o.position.set(0, CHEST, (TL.z + TR.z) / 2);
  };
  return [b, bar];
}

// What each prop name shows.
const PROPS = { bench, balcony, beanbag, phone, laptop, easel, document: documentDesk, envelope, calendar, book, gear, thought, sparkles, question, zzz };

// ── outfits ────────────────────────────────────────────────────────────
// What he wears for a season (the account's theme, deploy/themes.py):
// built on his head, so it turns, tilts and nods with it in every pose.
// The head is 0.74 wide, 0.68 tall and deep, its crown's top at y 0.36.
// No piece shares a face with another (flush faces flicker).
const RED = "#c8262b", RED_D = "#a51d22", FUR = "#fbf7ef";
function santa() {
  // The fur brim, then the cap curving up and over to one side, its tip
  // flopping down beside his head with the pompom at the end.
  const g = new Group();
  B(g, [0, 0.39, -0.01], [0.86, 0.17, 0.8], FUR);
  const lean = G(g, [0, 0.47, -0.03], [-0.12, 0, 0]);
  [  // [x, y, w, h, d, tilt]
    [0.01, 0.07, 0.7, 0.2, 0.64, 0],
    [0.07, 0.24, 0.55, 0.18, 0.5, -0.12],
    [0.16, 0.38, 0.41, 0.16, 0.38, -0.3],
    [0.29, 0.46, 0.3, 0.14, 0.28, -0.62],
    [0.41, 0.42, 0.22, 0.13, 0.22, -1.05],
  ].forEach(([x, y, w, h, d, tilt], i) => B(lean, [x, y, -0.012 * i], [w, h, d], i < 3 ? RED : RED_D, [0, 0, tilt]));
  B(lean, [0.48, 0.3, -0.06], [0.22, 0.22, 0.22], FUR);                  // the pompom, hanging
  return g;
}
function pilgrim() {
  const g = G(null, [0, 0, 0], [-0.06, 0, 0.05]);
  const BLACK = "#1e1d22", BLACK_L = "#2b2a31", BAND = "#6b4a2b";
  B(g, [0, 0.385, -0.01], [1.06, 0.06, 0.94], BLACK);                   // the wide brim
  B(g, [0, 0.62, -0.02], [0.6, 0.42, 0.55], BLACK_L);                    // the tall crown
  B(g, [0, 0.86, -0.02], [0.56, 0.07, 0.51], BLACK);                     // its flat top
  B(g, [0, 0.47, -0.02], [0.64, 0.12, 0.59], BAND);                      // the band
  B(g, [0, 0.47, 0.285], [0.2, 0.15, 0.03], "#e8b84a");                  // the buckle
  B(g, [0, 0.47, 0.302], [0.1, 0.07, 0.01], BAND);
  return g;
}
function pumpkin() {
  // A jack-o'-lantern where his head was, lit from inside.
  const g = new Group();
  const O = "#e8761c", O_D = "#c95d12", LIT = "#ffc23a";
  B(g, [0, 0, 0], [0.84, 0.7, 0.76], O);
  for (const x of [-0.33, 0.33]) B(g, [x, 0, 0], [0.16, 0.62, 0.8], O_D);   // the ribs, at the sides
  for (const z of [-0.26, 0.26]) B(g, [0, 0, z], [0.9, 0.62, 0.14], O_D);   // and round the back
  B(g, [0, 0.36, 0], [0.62, 0.06, 0.58], O_D);
  const stem = G(g, [0.03, 0.45, -0.02], [0.15, 0, 0.25]);
  B(stem, [0, 0, 0], [0.1, 0.18, 0.1], "#4f6b22");
  B(stem, [0.03, 0.1, 0], [0.08, 0.06, 0.08], "#3d531a");
  // the carved face, glowing: slanted eyes, a nose, a jagged grin
  for (const side of [-1, 1]) {
    B(g, [side * 0.17, 0.11, 0.405], [0.2, 0.11, 0.02], LIT, [0, 0, side * -0.38], 0.9);
    B(g, [side * 0.15, 0.06, 0.405], [0.11, 0.06, 0.02], LIT, 0.9);
  }
  B(g, [0, -0.02, 0.405], [0.07, 0.07, 0.02], LIT, [0, 0, Math.PI / 4], 0.9);
  B(g, [0, -0.17, 0.405], [0.5, 0.07, 0.02], LIT, 0.9);
  for (const x of [-0.18, -0.06, 0.06, 0.18]) B(g, [x, -0.12, 0.405], [0.07, 0.06, 0.02], LIT, [0, 0, Math.PI / 4], 0.9);
  for (const x of [-0.12, 0, 0.12]) B(g, [x, -0.22, 0.405], [0.07, 0.06, 0.02], LIT, [0, 0, Math.PI / 4], 0.9);
  g.userData.replacesHead = true;
  return g;
}
function astra() {
  // Supercharged (the Astra easter egg, deploy/astra_mode.py): eyes blazing white-hot, lightning
  // crackling out of them, a halo of energy spinning over his head and sparks orbiting him.
  const g = new Group();
  const CORE = "#effeff", BOLT = "#8ef3ff", VIOLET = "#c58cff";
  const eyes = [-1, 1].map((side) => {
    B(g, [side * 0.17, 0.04, 0.358], [0.15, 0.16, 0.02], CORE, 1.8);
    B(g, [side * 0.17, 0.04, 0.372], [0.24, 0.24, 0.01], BOLT, 1.2, 0.4);     // the glow round it
    const bolt = G(g, [side * 0.17, 0.04, 0.38]);
    const segs = [], fork = [];
    for (let k = 0; k < 6; k++) segs.push(B(bolt, [0, 0, 0], [0.06, 0.06, 1], k % 2 ? BOLT : CORE, 2.4));
    for (let k = 0; k < 3; k++) fork.push(B(bolt, [0, 0, 0], [0.035, 0.035, 1], k % 2 ? VIOLET : BOLT, 2.2));
    return { segs, fork, side };
  });
  // a crown: a gold band, five points, a glowing gem on each
  const GOLD = "#ffd54a", GOLD_D = "#d9a521";
  B(g, [0, 0.42, -0.01], [0.66, 0.1, 0.6], GOLD);
  const gems = [];
  [[-0.25, 0.27], [-0.125, 0.29], [0, 0.3], [0.125, 0.29], [0.25, 0.27]].forEach(([x, z], i) => {
    const h = i === 2 ? 0.2 : i % 2 ? 0.13 : 0.16;
    B(g, [x, 0.47 + h / 2, z], [0.08, h, 0.06], i % 2 ? GOLD_D : GOLD);
    B(g, [x, 0.47 + h / 2, -z], [0.08, h * 0.8, 0.06], GOLD_D);
    gems.push(B(g, [x, 0.42, z + 0.012], [0.06, 0.05, 0.02], i % 2 ? VIOLET : BOLT, 1.6));
  });
  gems.push(B(g, [0, 0.5 + 0.2, 0.3], [0.07, 0.07, 0.07], CORE, 2.2));
  const halo = G(g, [0, 0.86, -0.02]);
  const ring = [];
  for (let k = 0; k < 14; k++) {
    const a = (k / 14) * Math.PI * 2;
    ring.push(B(halo, [Math.cos(a) * 0.46, 0, Math.sin(a) * 0.46], [0.07, 0.07, 0.07], k % 2 ? VIOLET : BOLT, 1.6));
  }
  const sparks = [];
  for (let k = 0; k < 10; k++) sparks.push(B(g, [0, 0, 0], [0.045, 0.045, 0.045], k % 3 ? BOLT : VIOLET, 2));
  // On his body (Talon.setOutfit adds it to the rig): a cape of night sky, and the universe he holds.
  const body = new Group();
  const cape = G(body, [0, 1.02, -0.36]);
  const capeRows = [];
  for (let k = 0; k < 5; k++) {
    const row = G(k ? capeRows[k - 1] : cape, [0, k ? -0.19 : 0, 0]);
    B(row, [0, -0.1, 0], [0.86 + k * 0.07, 0.2, 0.05], k % 2 ? "#2a145e" : "#341a72");
    for (let j = 0; j < 4; j++) B(row, [(Math.random() - 0.5) * (0.7 + k * 0.07), -0.1 + (Math.random() - 0.5) * 0.12, -0.03],
                                  [0.03, 0.03, 0.01], j % 2 ? BOLT : CORE, 2);
    capeRows.push(row);
  }
  B(cape, [0, 0.02, 0.06], [0.84, 0.08, 0.1], GOLD);                       // the clasp collar
  // the universe: a spiral galaxy, three arms of stars round a white-hot core, turning fast
  const uni = G(body, [0, 0.9, 0.78], [0.5, 0, 0.25]);
  const spin = G(uni);
  B(spin, [0, 0, 0], [0.11, 0.11, 0.11], CORE, 3);
  B(spin, [0, 0, 0], [0.2, 0.2, 0.2], BOLT, 1.4, 0.35);
  const PAL = [CORE, BOLT, VIOLET, "#ff6bd6", BOLT];
  for (let arm = 0; arm < 3; arm++) for (let k = 0; k < 16; k++) {
    const a = arm * (Math.PI * 2 / 3) + k * 0.36, r = 0.05 + k * 0.022;
    const sz = 0.035 - k * 0.0012;
    B(spin, [Math.cos(a) * r, (Math.random() - 0.5) * 0.03, Math.sin(a) * r], [sz, sz, sz], PAL[(k + arm) % PAL.length], 2.2);
  }
  const ringU = G(uni, null, [0.9, 0, 0]);
  for (let k = 0; k < 18; k++) {
    const a = (k / 18) * Math.PI * 2;
    B(ringU, [Math.cos(a) * 0.44, 0, Math.sin(a) * 0.44], [0.025, 0.025, 0.025], k % 2 ? VIOLET : BOLT, 2);
  }
  g.userData.body = body;
  const step = new Vector3(), Z = new Vector3(0, 0, 1);
  let next = 0, uniShow = 0;
  g.userData.tick = (o, t, dt, bird) => {
    // the cape billows, the universe turns (and shows when his wings hold it)
    capeRows.forEach((row, k) => { row.rotation.x = -0.08 - k * 0.03 - Math.sin(t * 2.4 - k * 0.7) * (0.05 + k * 0.025); });
    cape.rotation.x = -0.12;
    spin.rotation.y = -t * 2.6;
    ringU.rotation.z = t * 1.4;
    uniShow += ((bird && bird.pose === "cradle" ? 1 : 0) - uniShow) * Math.min(1, (dt || 0.016) * 5);
    uni.scale.setScalar(Math.max(0.001, uniShow * 1.55 * (1 + Math.sin(t * 3) * 0.06)));
    uni.visible = uniShow > 0.02;
    gems.forEach((m, i) => m.scale.setScalar(0.85 + 0.3 * Math.abs(Math.sin(t * 4 + i))));
    halo.rotation.y = t * 2.2;
    halo.position.y = 0.86 + Math.sin(t * 3) * 0.03;
    ring.forEach((m, i) => m.scale.setScalar(0.7 + 0.5 * Math.abs(Math.sin(t * 6 + i))));
    sparks.forEach((m, i) => {
      const a = t * (1.3 + i * 0.17) + i, r = 0.55 + 0.12 * Math.sin(t * 2 + i);
      m.position.set(Math.cos(a) * r, -0.2 + Math.sin(t * 1.7 + i * 1.3) * 0.5, Math.sin(a) * r);
      m.visible = Math.random() > 0.08;
    });
    if (t < next) return;
    next = t + 0.05 + Math.random() * 0.07;          // the bolts jump to a new shape, crackling
    const lay = (m, p, q, show) => {
      const d = q.clone().sub(p);
      m.position.copy(p).addScaledVector(d, 0.5);
      m.scale.set(1, 1, Math.max(0.001, d.length()));
      m.quaternion.setFromUnitVectors(Z, d.normalize());
      m.visible = show;
    };
    eyes.forEach(({ segs, fork, side }) => {
      let p = new Vector3(), branchAt = null;
      const on = Math.random() > 0.08;
      segs.forEach((m, k) => {
        const q = p.clone().add(step.set(side * (0.1 + Math.random() * 0.12), (Math.random() - 0.5) * 0.18 - 0.015,
                                         0.08 + Math.random() * 0.1));
        lay(m, p, q, on && (k < 4 || Math.random() > 0.25));
        if (k === 2) branchAt = q.clone();
        p = q;
      });
      // a fork off the bolt, crackling downward
      let f = branchAt;
      const forkOn = on && Math.random() > 0.35;
      fork.forEach((m) => {
        const q = f.clone().add(step.set(side * (0.05 + Math.random() * 0.1), -0.08 - Math.random() * 0.12, 0.03 + Math.random() * 0.06));
        lay(m, f, q, forkOn);
        f = q;
      });
    });
  };
  return g;
}
export const OUTFITS = { santa, pilgrim, pumpkin, astra };

// ── the bird ───────────────────────────────────────────────────────────
export class Talon {
  constructor() {
    const root = (this.root = new Group());
    const rig = (this.rig = G(root));
    // feet: three toes forward, one back, dark claws
    for (const x of [-0.16, 0.16]) {
      const f = G(rig, [x, 0.035, 0.03]);
      for (const a of [-0.42, 0, 0.42]) {
        const toe = G(f, null, [0, a, 0]);
        B(toe, [0, 0, 0.1], [0.065, 0.065, 0.2], C.GOLD);
        B(toe, [0, -0.004, 0.215], [0.05, 0.05, 0.06], C.CLAW, [0.35, 0, 0]);
      }
      B(f, [0, 0, -0.07], [0.055, 0.055, 0.1], C.GOLD);
      B(f, [0, -0.004, -0.13], [0.045, 0.045, 0.05], C.CLAW, [-0.35, 0, 0]);
      B(rig, [x, 0.13, 0.02], [0.08, 0.14, 0.08], C.GOLD);
      B(rig, [x * 1.06, 0.25, 0.02], [0.24, 0.14, 0.26], C.BROWN);
    }
    // body, lighter chest
    B(rig, [0, 0.62, 0], [0.78, 0.8, 0.62], C.BROWN);
    B(rig, [0, 0.58, 0.315], [0.5, 0.6, 0.02], C.BROWN_L);
    // the white tail fan: five feathers spread from the base of his back,
    // the middle one longest, angled gently down
    const tail = G(rig, [0, 0.32, -0.3], [-0.5, 0, 0]);
    B(tail, [0, 0, -0.03], [0.36, 0.14, 0.14], C.WHITE);   // thicker than any feather sits, so no shared face
    // neighbouring feathers at slightly different heights, so where they
    // overlap near the base they don't share a surface (that flickers)
    const lifts = [0, 0.012, 0.024, 0.018, 0.006];   // every one different by at least 0.006
    [-0.5, -0.25, 0, 0.25, 0.5].forEach((a, i) => {
      const len = 0.3 - Math.abs(a) * 0.12, lift = lifts[i];
      B(tail, [Math.sin(a) * (len / 2 + 0.05), lift, -Math.cos(a) * (len / 2 + 0.05)], [0.11, 0.08, len], Math.abs(a) > 0.3 ? C.WHITE_S : C.WHITE, [0, -a, 0]);
    });
    this.tail = tail;
    // wings
    const wing = (side) => {
      // The wing turns about a point a little below and outside where it
      // meets the body (the blocks are moved to match, so a hanging wing
      // looks just as in TalonBird.tsx): raised, it clears his head.
      const P = { x: 0.03, y: -0.08 };
      const w = G(rig, [side * (0.42 + P.x), 0.92 + P.y, 0]);
      const at = (x, y, z) => [x - side * P.x, y - P.y, z];
      B(w, at(side * 0.06, -0.3, 0), [0.12, 0.66, 0.5], C.BROWN);
      B(w, at(side * 0.07, -0.07, 0), [0.13, 0.18, 0.53], C.BROWN_L);   // a hair deeper than the wing on both sides: no shared face
      for (let k = 0; k < 3; k++) B(w, at(side * 0.06, -0.66 - k * 0.035, 0.15 - k * 0.15), [0.1, 0.16 + k * 0.05, 0.13], C.BROWN_D);
      return w;
    };
    this.wingL = wing(-1);
    this.wingR = wing(1);
    // head
    const head = (this.head = G(rig, [0, 1.36, 0.04]));
    B(head, [0, 0, 0], [0.74, 0.68, 0.68], C.WHITE);
    // the ragged white ruff: a zigzag of white feather points under the
    // head, all the way round, tucked inside the head's outline so nothing
    // pokes out at the shoulders. On the head, not the body: it turns and
    // nods with him (on the body, a nod left its points sticking out in
    // front of his face as loose blocks). Placed as before he moves
    // (rig y 1.0, z +0.3 / -0.3; the head sits at y 1.36, z 0.04).
    // (each piece stands clear of the body's faces: flush faces flicker)
    for (const rx of [-0.27, -0.09, 0.09, 0.27]) B(head, [rx, -0.36, 0.26], [0.15, 0.15, 0.08], C.WHITE, [0, 0, Math.PI / 4]);
    for (const sd of [-1, 1]) for (const z of [0.08, -0.16]) B(head, [sd * 0.33, -0.36, z], [0.07, 0.13, 0.13], C.WHITE, [Math.PI / 4, 0, 0]);
    for (const rx of [-0.2, 0, 0.2]) B(head, [rx, -0.36, -0.34], [0.14, 0.14, 0.07], C.WHITE, [0, 0, Math.PI / 4]);
    B(head, [0, 0.33, -0.05], [0.6, 0.06, 0.5], C.WHITE);
    // swept-back feather tufts: three flat tabs off the back of the crown,
    // lying back and a little down along the head, the middle one longest
    B(head, [0, 0.27, -0.37], [0.2, 0.07, 0.2], C.WHITE_S, [-0.22, 0, 0]);
    B(head, [-0.17, 0.25, -0.35], [0.15, 0.06, 0.15], C.WHITE_S, [-0.22, 0.25, 0]);
    B(head, [0.17, 0.25, -0.35], [0.15, 0.06, 0.15], C.WHITE_S, [-0.22, -0.25, 0]);
    this.browL = B(head, [-0.17, 0.115, 0.37], [0.26, 0.075, 0.09], C.WHITE_S, [0, 0, -0.18]);
    this.browR = B(head, [0.17, 0.115, 0.37], [0.26, 0.075, 0.09], C.WHITE_S, [0, 0, 0.18]);
    // eyes: every variant built, one shown
    this.eyes = [-1, 1].map((side) => {
      const at = G(head, [side * 0.17, 0.04, 0.345]);
      const open = G(at);
      const pupil = G(open);
      B(pupil, [0, 0, 0], [0.1, 0.13, 0.02], C.INK);
      B(pupil, [side * -0.02, 0.03, 0.012], [0.035, 0.035, 0.01], "#ffffff");
      const happy = G(at);
      B(happy, [-0.04, 0, 0], [0.1, 0.03, 0.02], C.INK, [0, 0, 0.7]);
      B(happy, [0.04, 0, 0], [0.1, 0.03, 0.02], C.INK, [0, 0, -0.7]);
      const shut = G(at);
      B(shut, [0, -0.01, 0], [0.13, 0.03, 0.02], C.INK);
      return { open, pupil, happy, shut };
    });
    // beak (the original): upper block and hook; lower drops open to talk
    B(head, [0, -0.1, 0.43], [0.24, 0.14, 0.22], C.GOLD);
    B(head, [0, -0.17, 0.53], [0.12, 0.1, 0.06], C.GOLD);
    this.beakLow = B(head, [0, -0.22, 0.4], [0.2, 0.06, 0.16], C.GOLD_L);
    B(head, [-0.27, -0.1, 0.345], [0.09, 0.05, 0.01], C.BLUSH);
    B(head, [0.27, -0.1, 0.345], [0.09, 0.05, 0.01], C.BLUSH);

    // everything on the head so far is his own face: an outfit that
    // replaces the head (the pumpkin) hides these
    this.face = [...head.children];
    this.outfit = null;

    // state
    this.pose = "stand";
    this.mood = "happy";       // happy | neutral | wink | proud | sleepy
    this.talk = 0;             // 0..1, or set talking = true to chatter
    this.talking = false;
    this.lookAt = [0, 0];      // where the eyes and head lean: -1..1 each way
    this._from = null;         // pose snapshot being blended from
    this._blend = 1;
    this._cur = evalPose("stand", 0);
    this._blinkAt = 2 + Math.random() * 3;
    this._blink = 0;
    this._props = {};          // name -> {objs, show: 0..1, want: bool, born}
    this._quat = new Quaternion();
    this._euler = new Euler();
    this.headExtra = [0, 0, 0];
  }

  /** Wear an outfit (OUTFITS: santa, pilgrim, pumpkin), or none. */
  setOutfit(name) {
    if (this._outfit) {
      this.head.remove(this._outfit);
      if (this._outfit.userData.body) this.rig.remove(this._outfit.userData.body);
      this._outfit = null;
    }
    this.face.forEach((o) => { o.visible = true; });
    this.outfit = OUTFITS[name] ? name : null;
    if (!this.outfit) return;
    this._outfit = OUTFITS[name]();
    this.head.add(this._outfit);
    if (this._outfit.userData.body) this.rig.add(this._outfit.userData.body);   // a cape, what he holds
    if (this._outfit.userData.replacesHead) this.face.forEach((o) => { o.visible = false; });
  }

  /** Poked: he winces, eyes squeezed shut, head jerking back, a little hop. */
  ouch() { this._ouch = 0.7; }

  setPose(name) {
    if (!POSES[name] || name === this.pose) return;
    this._from = this._snapshot();
    this._blend = 0;
    this.pose = name;
  }

  /** Show exactly these props (by name); the rest fold away. */
  setProps(names) {
    const want = new Set(names || []);
    for (const n of want) if (!this._props[n] && PROPS[n]) {
      const made = PROPS[n]();
      const objs = Array.isArray(made) ? made : [made];
      for (const o of objs) {
        const on = o.userData.on;
        const parent = on === "wingL" ? this.wingL : on === "wingR" ? this.wingR : on === "head" ? this.head : on === "root" ? this.root : this.rig;
        if (o.userData.at) {
          const [x, y, z] = o.userData.at, side = on === "wingL" ? -1 : 1;
          // wing blocks sit 0.03 in and 0.08 up from the pivot (see wing())
          if (on === "wingL" || on === "wingR") o.position.set(x - side * 0.03, y + 0.08, z);
          else o.position.set(x, y, z);
        }
        o.userData.basePos = o.position.clone();
        o.scale.setScalar(0.001);
        parent.add(o);
      }
      this._props[n] = { objs, show: 0, want: true, born: 0 };
    }
    for (const n in this._props) this._props[n].want = want.has(n);
  }

  /** A point in obj's space, in the rig's (where the wings' shoulders are). */
  _toRig(obj, x, y, z, out = new Vector3()) {
    obj.updateWorldMatrix(true, false);
    this.rig.updateWorldMatrix(true, false);
    out.set(x, y, z).applyMatrix4(obj.matrixWorld);
    return this.rig.worldToLocal(out);
  }

  _snapshot() {
    const c = this._cur;
    return { wl: [...c.wl], wr: [...c.wr], head: [...c.head], bob: c.bob, look: c.look ? [...c.look] : null };
  }

  update(dt, t) {
    dt = Math.min(dt, 0.1);
    // pose: blend from the snapshot into the new pose over ~0.35s
    const target = evalPose(this.pose, t);
    if (this._blend < 1) {
      // A change into or out of a pose that reaches forward goes by way of
      // wings-at-his-sides: straight from one to the other would swing a wing
      // up through his head on the way.
      const reach = (w) => Math.abs(w[0]) > 0.5;
      const f = this._from;
      const via = reach(f.wl) || reach(f.wr) || reach(target.wl) || reach(target.wr);
      this._blend = Math.min(1, this._blend + dt / (via ? 0.5 : 0.35));
      const k = ease(this._blend);
      const mix = (a, b, q) => a.map((v, i) => lerp(v, b[i], q));
      let wl, wr, head = mix(f.head, target.head, k);
      if (via) {
        const mid = POSES.stand(t);
        head = k < 0.5 ? mix(f.head, [0, 0, 0], k * 2) : mix([0, 0, 0], target.head, k * 2 - 1);
        wl = k < 0.5 ? mix(f.wl, mid.wl, k * 2) : mix(mid.wl, target.wl, k * 2 - 1);
        wr = k < 0.5 ? mix(f.wr, mid.wr, k * 2) : mix(mid.wr, target.wr, k * 2 - 1);
      } else { wl = mix(f.wl, target.wl, k); wr = mix(f.wr, target.wr, k); }
      this._cur = { wl, wr, head, bob: lerp(f.bob, target.bob, k), look: target.look ? mix(f.look || [0, 0], target.look, k) : null };
    } else this._cur = target;
    const c = this._cur;
    // the body: its bob, a lean the work asks for, and a slow shift of weight
    this._lean = lerp(this._lean || 0, this._wantLean || 0, Math.min(1, dt * 5));
    this.rig.position.set(0, c.bob, 0);
    this.rig.scale.setScalar(1);
    this.rig.rotation.set(this._lean, 0, Math.sin(t * 0.8) * 0.014);
    // props in use move his wings and head (smoothed, so he eases from one
    // spot to the next instead of snapping), blended in as they appear
    this._wantLean = 0;
    let workMood = null, brow = 0;
    for (const n in this._props) {
      const p = this._props[n];
      if (p.show <= 0) continue;
      for (const o of p.objs) {
        if (!o.userData.work) continue;
        const r = o.userData.work(this, o, p, t, dt);
        if (!r) continue;
        const k = p.want ? ease(p.show) : p.show, f = 1 - Math.exp(-dt * 13);
        const sm = (p.sm = p.sm || {});
        for (const key of ["wl", "wr", "head", "look"]) {
          if (!r[key]) continue;
          sm[key] = sm[key] ? sm[key].map((v, i) => lerp(v, r[key][i], f)) : [...r[key]];
          const base = c[key] || (key === "look" ? this.lookAt : [0, 0, 0]);
          c[key] = base.map((v, i) => lerp(v, sm[key][i], k));
        }
        this._wantLean += (r.lean || 0) * k;
        brow += (r.brow || 0) * k;
        if (r.mood && k > 0.5) workMood = r.mood;
      }
    }
    this.browL.position.y = this.browR.position.y = 0.115 + brow;
    // flat, low brows when he's bored (workMood isn't known yet here, so look at the props' wish)
    this.wingL.rotation.set(c.wl[0], c.wl[1], c.wl[2]);
    this.wingR.rotation.set(c.wr[0], c.wr[1], c.wr[2]);
    // head: the pose's own tilt, the mood (proud lifts the chin), a gentle
    // sway, and a lean toward whatever he's looking at
    const look = c.look || this.lookAt;
    const proud = this.mood === "proud" ? -0.16 : 0;
    this.head.rotation.set(
      c.head[0] + proud - look[1] * 0.12 + this.headExtra[0],
      // never turned so far that a back corner of his head swings into a shoulder
      clamp(c.head[1] + look[0] * 0.28 + this.headExtra[1], -0.3, 0.3),
      c.head[2] + Math.sin(t * 1.7) * 0.04 + this.headExtra[2]);
    // eyes
    this._blinkAt -= dt;
    if (this._blinkAt <= 0) { this._blink = 0.14; this._blinkAt = 2.5 + Math.random() * 4; }
    this._blink = Math.max(0, this._blink - dt);
    // a poke: a quick hop and a wince that fades over 0.7s
    this._ouch = Math.max(0, (this._ouch || 0) - dt);
    const o = this._ouch / 0.7;
    if (o > 0) {
      this.rig.position.y += Math.sin(o * Math.PI) * 0.16;
      this.head.rotation.x -= o * 0.08;
    }
    const mood = o > 0.15 ? "sleepy" : this.pose === "doze" ? "sleepy" : workMood || this.mood;
    const bored = mood === "bored";
    this.browL.rotation.z = bored ? -0.05 : -0.18;   // bored: nearly flat (tipped up in the middle reads as sad)
    this.browR.rotation.z = bored ? 0.05 : 0.18;
    if (bored) this.browL.position.y = this.browR.position.y = 0.082;   // and low, resting on the heavy lids
    this.eyes.forEach((e, i) => {
      const side = i ? 1 : -1;
      let show = "happy";
      if (mood === "neutral") show = "open";
      else if (mood === "wink") show = side === -1 ? "open" : "shut";
      else if (mood === "sleepy") show = "shut";
      else if (mood === "bored") show = "open";
      e.open.visible = show === "open";
      e.happy.visible = show === "happy";
      e.shut.visible = show === "shut";
      e.open.scale.y = this._blink > 0 ? 0.15 : mood === "bored" ? 0.38 : 1;   // bored: heavy lids
      e.pupil.position.set(clamp(look[0], -1, 1) * 0.025, clamp(look[1], -1, 1) * 0.022, 0);
    });
    // an outfit that moves (astra's lightning)
    if (this._outfit && this._outfit.userData.tick) this._outfit.userData.tick(this._outfit, t, dt, this);
    // beak
    const want = this.talking ? 0.35 + 0.65 * Math.abs(Math.sin(t * 17)) : this.talk;
    this.beakLow.position.y = -0.22 - lerp(this.beakLow.userData.k || 0, want, 1) * 0.12;
    this.beakLow.userData.k = want;
    // tail flicks with the wings when flying
    this.tail.rotation.x = -0.5 + (this.pose === "fly" ? Math.sin(t * 15 + 1) * 0.12 : 0);
    // props
    for (const n in this._props) {
      const p = this._props[n];
      p.show = clamp(p.show + (p.want ? dt / 0.28 : -dt / 0.2), 0, 1);
      if (p.want && p.show < 1) p.born = 0;
      p.born += dt;
      const s = p.want ? Math.max(0.001, pop(p.show)) : Math.max(0.001, p.show);
      for (const o of p.objs) {
        o.visible = p.show > 0.001;
        o.scale.setScalar(s * (o.userData.size || 1));
        const on = o.userData.on;
        if (on === "wingL" || on === "wingR") {
          // keep the prop upright and facing out, whatever the wing does
          const w = on === "wingL" ? this.wingL : this.wingR;
          o.quaternion.copy(w.quaternion).invert();
        }
        if (o.userData.spin) o.userData.spin.rotation.z = -t * 2.4;
        if (o.userData.puffs) {
          o.userData.puffs.forEach((m, i) => { m.position.y = m.userData.y0 ?? (m.userData.y0 = m.position.y); m.position.y = m.userData.y0 + Math.sin(t * 2 + i) * 0.03; });
          o.userData.dots.forEach((m, i) => { m.scale.setScalar(0.6 + 0.6 * Math.max(0, Math.sin(t * 5 - i * 0.9))); });
        }
        if (o.userData.bits) {
          const k = Math.min(1, p.born / 0.9);
          o.userData.bits.forEach((m) => {
            m.position.set(m.userData.dir[0] * k * 0.95, 1.3 + m.userData.dir[1] * k * 0.95, 0.25);
            m.scale.setScalar(Math.max(0.001, 1 - k));
            m.rotation.z = k * 4;
          });
        }
        if (o.userData.zs) o.userData.zs.forEach((z, i) => {
          const k = ((t * 0.45 + i / 3) % 1);
          z.position.set(0.45 + k * 0.5, 1.85 + k * 0.6, 0.2);
          z.scale.setScalar(Math.max(0.001, Math.sin(k * Math.PI)));
        });
        if (o.userData.tick && o.visible) o.userData.tick(o, p, t, dt, this);
      }
    }
  }
}

/** The house lighting from Talon-eagle's Stage: warm key, cool rim. */
export function addLights(scene, THREE) {
  scene.add(new THREE.AmbientLight(0xffffff, 0.75));
  scene.add(new THREE.HemisphereLight(0xc8d4ff, 0x1a1a2e, 0.6));
  const key = new THREE.DirectionalLight(0xfff6ea, 2.2);
  key.position.set(2.5, 6, 5);
  scene.add(key);
  const rim = new THREE.DirectionalLight(0x6f8cff, 1.2);
  rim.position.set(-3, 3.5, -5);
  scene.add(rim);
}

/** A soft round shadow on the ground under him (seen from slightly above). */
export function blobShadow() {
  const m = new Mesh(new CircleGeometry(0.62, 32), new MeshBasicMaterial({ color: 0x000000, transparent: true, opacity: 0.22, depthWrite: false }));
  m.rotation.x = -Math.PI / 2;
  m.position.y = 0.005;
  return m;
}
