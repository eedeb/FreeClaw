// A see-through canvas laid over part of a page, measured in CSS pixels, with
// Talon in it as an "actor": you give him a spot on the screen and he flies
// there (springy, banking into turns, flapping harder the faster he goes),
// lands on it, and does whatever pose he's been given. He can say a line in
// a speech bubble too. The canvas never takes a click: pointer-events none.
import { WebGLRenderer, SRGBColorSpace, Scene, OrthographicCamera, Group, AmbientLight, HemisphereLight, DirectionalLight } from "three";
import { Talon, addLights } from "./bird.js";

export function makeStage(host, { fixed = false, z = 3, className = "talon-stage" } = {}) {
  const canvas = document.createElement("canvas");
  canvas.className = className;
  canvas.setAttribute("aria-hidden", "true");
  Object.assign(canvas.style, {
    position: fixed ? "fixed" : "absolute", left: "0", top: "0", width: "100%", height: "100%",
    pointerEvents: "none", zIndex: String(z),
  });
  host.appendChild(canvas);
  // The phone can take the GPU back (memory, a call's camera): tell the app,
  // which starts him again, rather than leave the last frame up, frozen.
  canvas.addEventListener("webglcontextlost", (e) => {
    e.preventDefault();
    try { window.webkit.messageHandlers.talon.postMessage("lost"); } catch (x) { /* not in the app */ }
  });
  let renderer;
  try {
    renderer = new WebGLRenderer({ canvas, alpha: true, antialias: true, powerPreference: "low-power" });
  } catch (e) {
    canvas.remove();
    return null;                       // no WebGL: the page stays as it was
  }
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 1.75));
  renderer.outputColorSpace = SRGBColorSpace;
  const scene = new Scene();
  addLights(scene, { AmbientLight, HemisphereLight, DirectionalLight });
  // One world unit is one CSS pixel; y goes down the screen as -y.
  // a depth range just deep enough for him, for the most depth precision
  const camera = new OrthographicCamera(0, 1, 0, -1, 0, 800);
  camera.position.z = 400;
  const size = { w: 1, h: 1 };
  const resize = () => {
    const r = canvas.getBoundingClientRect();
    size.w = Math.max(1, r.width); size.h = Math.max(1, r.height);
    size.left = r.left; size.top = r.top;
    renderer.setSize(size.w, size.h, false);
    camera.left = 0; camera.right = size.w; camera.top = 0; camera.bottom = -size.h;
    camera.updateProjectionMatrix();
  };
  resize();
  window.addEventListener("resize", resize);
  if (window.ResizeObserver) new ResizeObserver(resize).observe(canvas);
  return { canvas, renderer, scene, camera, size, resize, render: () => renderer.render(scene, camera) };
}

/** Talon on a stage, in screen pixels. */
export class Actor {
  constructor(stage, { height = 120 } = {}) {
    this.stage = stage;
    this.bird = new Talon();
    this.holder = new Group();         // screen position
    this.view = new Group();           // facing, banking and scale
    this.holder.add(this.view);
    this.view.add(this.bird.root);
    stage.scene.add(this.holder);
    this.height = height;                    // px from his feet to the top of his head
    this.pos = { x: -200, y: -200 };         // feet, in px from the canvas' top left
    this.vel = { x: 0, y: 0 };
    this.target = null;                      // {x, y} to fly to
    this.perched = false;
    this.facing = -0.35;                     // radians: <0 turns his front to screen-left
    this.wantFacing = -0.35;
    this.bank = 0;
    this.restPose = "stand";
    this.stiff = 34;                         // spring: higher gets there faster
    this.bubble = null;
  }

  place(x, y) { this.pos.x = x; this.pos.y = y; this.vel.x = this.vel.y = 0; }

  /** Where his head is on the screen, for a speech bubble. */
  headAt() {
    return { x: this.pos.x, y: this.pos.y - this.height * 0.95 };
  }

  /** The box he takes up on the screen (for clicks on him). */
  box() {
    const w = this.height * 0.62, h = this.height * 1.08;
    return { left: this.pos.x - w / 2, right: this.pos.x + w / 2, top: this.pos.y - h, bottom: this.pos.y + 4 };
  }

  update(dt, t) {
    // Real time, whatever the frame rate: a slow device takes the same flight
    // in fewer, bigger steps (split into small ones so the spring stays steady).
    dt = Math.min(dt, 0.25);
    const b = this.bird;
    let speed = 0;
    if (this.target) {
      const k = this.stiff, c = 2 * Math.sqrt(k) * 0.92;
      for (let left = dt; left > 1e-6; left -= 1 / 120) {
        const h = Math.min(left, 1 / 120);
        const ax = k * (this.target.x - this.pos.x) - c * this.vel.x;
        const ay = k * (this.target.y - this.pos.y) - c * this.vel.y;
        this.vel.x += ax * h; this.vel.y += ay * h;
        // a top speed, so a long scroll is a flight, not a teleport
        const max = 2600, sp = Math.hypot(this.vel.x, this.vel.y);
        if (sp > max) { this.vel.x *= max / sp; this.vel.y *= max / sp; }
        this.pos.x += this.vel.x * h; this.pos.y += this.vel.y * h;
      }
      speed = Math.hypot(this.vel.x, this.vel.y);
      const dist = Math.hypot(this.target.x - this.pos.x, this.target.y - this.pos.y);
      // in the air until he's nearly there and nearly still
      const landing = dist < this.height * 0.08 && speed < 90;
      if (landing && !this.perched) this.perched = true;
      else if (!landing && (dist > this.height * 0.35 || speed > 260)) this.perched = false;
    }
    const air = !this.perched;
    if (air) b.setPose(speed > 420 || this.vel.y < -160 ? "fly" : "glide");
    else b.setPose(this.restPose);
    // face where he's going while flying; face the page's way when he's down
    const wantFace = air && Math.abs(this.vel.x) > 140 ? Math.sign(this.vel.x) * 1.05 : this.wantFacing;
    this.facing += (wantFace - this.facing) * Math.min(1, dt * 6);
    const wantBank = air ? Math.max(-0.5, Math.min(0.5, -this.vel.x / 2600)) : 0;
    this.bank += (wantBank - this.bank) * Math.min(1, dt * 7);
    const pitch = air ? Math.max(-0.35, Math.min(0.35, this.vel.y / 3000)) : 0;
    const s = this.height / 1.8;
    this.holder.position.set(this.pos.x, -this.pos.y, 0);
    this.view.scale.setScalar(s);
    // a little from above (x), turned (y), leaning into the turn (z)
    this.view.rotation.set(0.2 + pitch, this.facing, this.bank, "YXZ");
    b.update(dt, t);
    if (this.bubble) this.bubble.follow(this);
  }
}

/** A speech bubble that follows him around and types its line out. */
export class Bubble {
  constructor(host, { fixed = false, className = "talon-say" } = {}) {
    const el = (this.el = document.createElement("div"));
    el.className = className;
    el.setAttribute("aria-live", "polite");
    Object.assign(el.style, { position: fixed ? "fixed" : "absolute", left: "0", top: "0" });
    host.appendChild(el);
    this.text = ""; this.shown = 0; this.until = 0; this.side = "left";
    this.offset = { x: 0, y: 0 };
  }
  say(text, seconds = 3.2, now = performance.now() / 1000) {
    if (text === this.text && now < this.until) { this.until = now + seconds; return; }
    this.text = text || ""; this.shown = 0; this.until = now + seconds + this.text.length / 38;
    this.el.textContent = "";
    this.el.classList.toggle("on", !!this.text);
  }
  hush() { this.until = 0; this.el.classList.remove("on"); }
  /** True while it's still typing (so his beak can move). */
  typing() { return this.el.classList.contains("on") && this.shown < this.text.length; }
  tick(dt, now) {
    if (!this.text) return;
    if (now > this.until) { this.el.classList.remove("on"); return; }
    if (this.shown < this.text.length) {
      this.shown = Math.min(this.text.length, this.shown + dt * 38);
      this.el.textContent = this.text.slice(0, Math.ceil(this.shown));
    }
  }
  follow(actor) {
    const h = actor.headAt();
    const w = this.el.offsetWidth || 160;
    const host = actor.stage.size;
    // to whichever side has room, nudged in from the edges
    let side = this.side;
    if (side === "above") {
      const x = Math.max(8, Math.min(host.w - w - 8, h.x + actor.height * 0.3 - w));
      const y = Math.max(8, h.y - actor.height * 0.45 - (this.el.offsetHeight || 34));
      this.el.dataset.side = "above";
      this.el.style.transform = `translate(${Math.round(x)}px, ${Math.round(y)}px)`;
      return;
    }
    if (side === "left" && h.x - w - actor.height * 0.42 < 8) side = "right";
    if (side === "right" && h.x + w + actor.height * 0.42 > host.w - 8) side = "left";
    let x = side === "left" ? h.x - w - actor.height * 0.36 : h.x + actor.height * 0.36;
    x = Math.max(8, Math.min(host.w - w - 8, x));
    const y = Math.max(8, h.y - (this.el.offsetHeight || 40) * 0.5);
    this.el.dataset.side = side;
    this.el.style.transform = `translate(${Math.round(x)}px, ${Math.round(y)}px)`;
  }
}

/** requestAnimationFrame, paused while the tab is hidden; dt and t in seconds. */
export function loop(fn) {
  let last = performance.now(), running = true, raf = 0;
  let told = false;
  const step = (now) => {
    const dt = Math.min((now - last) / 1000, 0.25); last = now;
    // One frame that throws must never stop him for good (a frozen eagle):
    // say so once, and carry on with the next frame.
    try { fn(dt, now / 1000); } catch (e) {
      if (!told) {
        told = true;
        console.error("talon:", e);
        try { window.webkit.messageHandlers.talon.postMessage("error:" + String(e && e.message || e).slice(0, 200)); } catch (x) { /* not in the app */ }
      }
    }
    if (running) raf = requestAnimationFrame(step);
  };
  raf = requestAnimationFrame(step);
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) { running = false; cancelAnimationFrame(raf); }
    else if (!running) { running = true; last = performance.now(); raf = requestAnimationFrame(step); }
  });
}
