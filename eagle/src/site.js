// Talon on the home page: he flies down the page with you. Each section has
// a spot he lands on (a corner of its film, card or table) and something he
// does there, with a line he says once he's down. He looks at your pointer,
// and poking him gets an "Ouch!". With reduced motion asked for, or no WebGL,
// none of this runs and the page is exactly as it was.
//
// He lives in the page, not over it: his canvas (a small square around him)
// and his speech bubble are placed in page coordinates. Once he has landed,
// nothing moves them, so the browser scrolls him with the page exactly like
// an image in it: no lag, no floating, and he goes off the screen with his
// spot. He only takes off when another section is clearly the one you're on.
import { makeStage, Actor, loop } from "./stage.js";

// Where he lands, top of the page to the bottom. `at` is the corner of the
// element he stands on. Each one is an element that only moves when the page
// does (#heroStage, not the film inside it, which tilts as you scroll).
const STOPS = [
  { sel: ".hero .ask", at: "top-right", pose: "wave", mood: "happy", say: "Hey, I'm Talon! Tell me what you need." },
  { sel: "#heroStage", at: "top-right", pose: "present", mood: "wink", say: "That's me, really doing it. No actors." },
  // (no line while he's thinking: the thought bubble says it)
  { sel: "#lit", at: "top-left", pose: "think", props: ["thought"], mood: "neutral" },
  { sel: "#can .cap-grid", at: "top-right", pose: "type", props: ["laptop"], mood: "happy", say: "Code, video, 3D, email, shopping. Pick one." },
  { sel: "#uses .tabs", at: "top-right", pose: "present", mood: "happy", say: "Twenty-eight real jobs. Tap one and I'll start." },
  { sel: "#how .steps3", at: "top-right", pose: "type", props: ["laptop"], mood: "neutral", say: "Say it once, in plain words. I'll get typing." },
  { sel: "#safety .shot.wide .win", at: "top-right", pose: "hold", props: ["envelope"], mood: "neutral", say: "I write it, then I wait for your OK." },
  { sel: "#schedules .shot .win", at: "top-left", pose: "hold", props: ["calendar"], mood: "happy", say: "Every Sunday at 6? I'll be there." },
  { sel: "#features .bento", at: "top-right", pose: "search", props: ["document"], mood: "neutral", say: "I remember how you like things." },
  { sel: ".compare .table-wrap", at: "top-right", pose: "stand", mood: "proud", say: "Agent work, at a chatbot's price." },
  { sel: "#pricing .plan.main", at: "top-right", pose: "present", mood: "wink", say: "$1 for your first week. Then $9 a month." },
  { sel: "#qs", at: "top-right", pose: "think", props: ["thought"], mood: "neutral" },
  { sel: ".finale-icon", at: "center", pose: "cheer", props: ["sparkles"], mood: "happy", say: "So, what should we do first?" },
];

// The square his canvas covers, in multiples of his height, and where his
// feet are in it: room for spread wings, the thought bubble and the desk.
const BOX = 3.4, FEET = 0.72;

export function startSite() {
  if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  // A layer as big as the page that clips him at its edges (so he never
  // makes the page scroll sideways), holding his canvas and his bubble.
  const track = document.createElement("div");
  track.className = "talon-track";
  track.setAttribute("aria-hidden", "true");
  Object.assign(track.style, { position: "absolute", left: "0", top: "0", width: "100%", height: "0", overflow: "hidden", pointerEvents: "none", zIndex: "40" });
  document.body.appendChild(track);
  const box = document.createElement("div");
  Object.assign(box.style, { position: "absolute", left: "0", top: "0", willChange: "transform" });
  track.appendChild(box);
  const stage = makeStage(box, { z: 1, className: "talon-stage" });
  if (!stage) { track.remove(); return; }
  document.documentElement.classList.add("talon-live");
  const actor = new Actor(stage, { height: 110 });
  const say = document.createElement("div");
  say.className = "talon-say";
  say.setAttribute("aria-live", "polite");
  Object.assign(say.style, { position: "absolute", left: "0", top: "0" });
  track.appendChild(say);

  // `said`: when he last said this stop's line (never yet). Not 0: the clock starts
  // at 0 when the page loads, so "said at 0" would block every line for 12s.
  const stops = STOPS.map((s) => ({ ...s, el: document.querySelector(s.sel), said: -Infinity }));
  let current = -1, landedAt = -1, settled = 0, stuck = false;
  const pointer = { x: -1, y: -1 };
  addEventListener("pointermove", (e) => { pointer.x = e.pageX; pointer.y = e.pageY; }, { passive: true });

  // the page's height, for the layer (measured with the layer out of the way)
  function fitTrack() {
    track.style.height = "0";
    track.style.height = document.documentElement.scrollHeight + "px";
  }
  fitTrack();
  addEventListener("resize", fitTrack);
  addEventListener("load", fitTrack);
  setInterval(fitTrack, 2000);

  // ── what he says ──
  let text = "", shown = 0, until = 0, sayAt = "";
  function speak(line, seconds, now) { text = line; shown = 0; until = now + seconds + line.length / 38; say.textContent = ""; say.classList.add("on"); }
  function hush() { until = 0; say.classList.remove("on"); }
  const typing = () => say.classList.contains("on") && shown < text.length;
  function placeSay(now, dt, side) {
    if (!text) return;
    if (now > until) { say.classList.remove("on"); return; }
    if (shown < text.length) { shown = Math.min(text.length, shown + dt * 38); say.textContent = text.slice(0, Math.ceil(shown)); }
    const W = track.clientWidth, w = say.offsetWidth || 160, h = say.offsetHeight || 40;
    const headX = actor.pos.x, headY = actor.pos.y - actor.height * 0.95;
    if (side === "left" && headX - w - actor.height * 0.42 < 8) side = "right";
    if (side === "right" && headX + w + actor.height * 0.42 > W - 8) side = "left";
    let x = side === "left" ? headX - w - actor.height * 0.36 : headX + actor.height * 0.36;
    x = Math.max(8, Math.min(W - w - 8, x));
    const y = Math.max(8, headY - h * 0.5);
    const at = `translate(${Math.round(x)}px, ${Math.round(y)}px)`;
    if (at !== sayAt) { say.style.transform = at; sayAt = at; }   // unchanged while he's down
    say.dataset.side = side;
  }

  // Pokes (the canvas itself never takes the click).
  addEventListener("click", (e) => {
    const b = actor.box();
    if (e.pageX < b.left || e.pageX > b.right || e.pageY < b.top || e.pageY > b.bottom) return;
    actor.bird.ouch();
    speak("Ouch!", 1.2, performance.now() / 1000);
  });

  const sizeFor = (w) => (w < 560 ? 70 : w < 900 ? 88 : 112);

  /** A stop's spot, in page coordinates. */
  function perchOf(s, h) {
    const r = s.el.getBoundingClientRect();
    if (!r.width && !r.height) return null;
    const inset = h * 0.5;
    let x = s.at === "center" ? r.left + r.width / 2 : s.at === "top-left" ? r.left + inset : r.right - inset;
    const y = s.at === "center" ? r.bottom - 6 : r.top + 2;
    x = Math.max(h * 0.4, Math.min(innerWidth - h * 0.4, x));
    return { x: Math.round(x + scrollX), y: Math.round(y + scrollY) };
  }

  // He starts above the top of the screen and drops in to the first stop.
  actor.place(innerWidth * 0.7, scrollY - 160);
  let boxAt = "", boxSize = 0;

  loop((dt, t) => {
    const H = innerHeight;
    actor.height = sizeFor(innerWidth);
    // the canvas square, sized to him
    const S = Math.round(actor.height * BOX);
    if (S !== boxSize) { boxSize = S; box.style.width = box.style.height = S + "px"; stage.resize(); }

    // Which section is in front of you: the stop nearest a line 45% down.
    const focus = H * 0.45, dist = [];
    let best = -1, bestD = Infinity;
    stops.forEach((s, i) => {
      dist[i] = Infinity;
      if (!s.el) return;
      const r = s.el.getBoundingClientRect();
      if (r.bottom < -H * 0.3 || r.top > H * 1.3) return;
      const d = r.top > focus ? r.top - focus : r.bottom < focus ? focus - r.bottom : 0;
      dist[i] = d;
      if (d < bestD - 1) { bestD = d; best = i; }
    });
    // Stay with the current section unless another is clearly nearer, so a
    // small scroll back and forth never sends him off.
    if (current >= 0 && best !== current && best >= 0 && bestD + H * 0.15 > dist[current]) best = current;
    if (best < 0) best = current < 0 ? 0 : current;
    const s = stops[best];
    if (best !== current) { current = best; landedAt = -1; stuck = false; actor.perched = false; }

    const p = s && s.el ? perchOf(s, actor.height) : null;
    if (p) {
      // Down on his spot, he stays exactly on it (in page coordinates, so a
      // scroll moves nothing); in the air, he flies to it.
      if (stuck) { actor.place(p.x, p.y); actor.perched = true; }
      // A long way off (a jump down the page): swoop in from just above
      // the screen rather than fly the whole page to get there.
      else if (Math.abs(p.y - actor.pos.y) > H * 1.2) { actor.place(p.x + (p.x > innerWidth / 2 ? -1 : 1) * actor.height, scrollY - actor.height * 1.6); actor.vel.y = 900; }
      actor.target = p;
      actor.wantFacing = s.at === "top-left" ? 0.45 : s.at === "center" ? 0 : -0.45;
    }
    if (actor.perched) stuck = true;

    const now = performance.now() / 1000;
    const b = actor.bird;
    actor.restPose = s.pose;
    b.mood = s.mood || "happy";
    b.setProps(actor.perched ? s.props || [] : []);
    settled = actor.perched ? settled + dt : 0;
    if (settled > 0.35 && landedAt !== current) {
      landedAt = current;
      if (s.say && now - s.said > 12) { s.said = now; speak(s.say, 3.6, now); }
    }
    if (!actor.perched && !typing()) hush();
    // look at the pointer when he's down; otherwise wherever the pose looks
    if (pointer.x >= 0 && actor.perched) {
      const dx = (pointer.x - actor.pos.x) / 420;
      const dy = (actor.pos.y - actor.height * 0.95 - pointer.y) / 420;   // up is positive
      b.lookAt = [Math.max(-1, Math.min(1, dx)), Math.max(-1, Math.min(1, dy))];
    } else b.lookAt = [0, 0];
    b.talking = typing();

    actor.update(dt, t);
    // Draw him in the middle of his square, and put the square on the page
    // where he is. While he's down the square doesn't move: the page carries it.
    actor.holder.position.set(S / 2, -S * FEET, 0);
    const at = `translate3d(${Math.round(actor.pos.x - S / 2)}px, ${Math.round(actor.pos.y - S * FEET)}px, 0)`;
    if (at !== boxAt) { box.style.transform = at; boxAt = at; }
    placeSay(now, dt, s.at === "top-left" ? "right" : "left");
    stage.render();
  });
}
