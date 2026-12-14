// talon-embed.js: Talon on his own, filling a see-through page, for the iOS
// app (FreeClaw-ios TalonEagleView, a WKWebView). The app tells him what the
// agent is doing; he acts it out with the same poses and props as in the web
// chat (app.js LOOKS / activityFor), so a tool looks the same everywhere.
//
//   window.talon.set({ state, tool, outfit, face, frame, level })
//     state   idle | think | tool | talk | listen | ask | done | doze | wave
//     tool    the running tool's name, when state is "tool"
//     outfit  santa | pilgrim | pumpkin | "" (the account's theme)
//     face    which way he turns, -1 (screen left) .. 1 (right); default a
//             little left
//     frame   "call": a video call (deploy/video_call.py, the app's call
//             screen): bigger, standing above the captions and buttons
//     level   0..1, how loud his voice is right now: while he talks his beak
//             opens with it instead of chattering on its own
//
// A tap on him: he flinches, and the page posts "poke" to the app
// (webkit.messageHandlers.talon), if it listens.
import { makeStage, Actor, loop } from "./stage.js";
import { LOOKS, activityFor } from "./app.js";

const LISTEN = { pose: "stand", props: [], mood: "neutral", say: "" };
const WAVE = { pose: "wave", props: [], mood: "happy", say: "" };

function boot() {
  document.documentElement.style.background = "transparent";
  document.body.style.cssText = "margin:0;background:transparent;overflow:hidden;height:100vh;-webkit-user-select:none;user-select:none";
  const stage = makeStage(document.body, { fixed: true, z: 1 });
  if (!stage) return post("nowebgl");
  const actor = new Actor(stage, { height: 100 });
  actor.stiff = 30;
  const want = { state: "idle", tool: "", outfit: "", face: -0.3, frame: "", level: null };
  let levelAt = 0;
  let outfit = null, doneUntil = 0, idleSince = performance.now() / 1000;

  window.talon = {
    set(o) {
      o = o || {};
      const now = performance.now() / 1000;
      if (o.state && o.state !== want.state) {
        if (o.state === "done") doneUntil = now + 2.6;
        if (o.state !== "idle" && o.state !== "doze") idleSince = now;
        else if (want.state !== "idle") idleSince = now;
      }
      if (typeof o.level === "number") levelAt = now;
      Object.assign(want, o);
      if ((want.outfit || null) !== outfit) {
        outfit = want.outfit || null;
        actor.bird.setOutfit(outfit);
      }
    },
  };

  // where he stands: the middle, feet a little above the bottom, as tall as
  // fits (an outfit adds height above his head)
  function spot() {
    const W = stage.size.w, H = stage.size.h;
    if (want.frame === "call") {
      // A video call: the screen's middle, his feet above the captions and
      // the buttons (the bottom ~30%), as big as leaves room for his props.
      const floor = H * (W < 600 ? 0.70 : 0.74);
      const size = Math.max(40, Math.min(floor * 0.82, W * 0.86));
      return { x: W / 2, y: floor, size };
    }
    const size = Math.max(30, Math.min(H * 0.62, W * 0.72));   // room above and beside for raised wings and props
    return { x: W / 2, y: H - Math.max(2, H * 0.06), size };
  }

  addEventListener("click", (e) => {
    const b = actor.box();
    if (e.clientX < b.left || e.clientX > b.right || e.clientY < b.top || e.clientY > b.bottom) return;
    actor.bird.ouch();
    post("poke");
  });

  const s0 = spot();
  actor.place(s0.x, s0.y);
  actor.height = s0.size;
  actor.perched = true;
  loop((dt, t) => {
    const now = performance.now() / 1000;
    const s = spot();
    actor.height += (s.size - actor.height) * Math.min(1, dt * 6);
    actor.target = { x: s.x, y: s.y };
    actor.wantFacing = Math.max(-1, Math.min(1, want.face)) * 0.6;
    let act = want.state;
    // the cheer plays out even if "idle" follows straight after it
    if (act === "done" || act === "idle") act = now < doneUntil ? "done" : "idle";
    if (act === "idle" && now - idleSince > 90) act = "doze";
    const look = act === "tool" ? LOOKS[activityFor(want.tool || "")]
      : act === "listen" ? LISTEN : act === "wave" ? WAVE : LOOKS[act] || LOOKS.idle;
    actor.restPose = look.pose;
    const b = actor.bird;
    b.mood = look.mood;
    b.setProps(look.props);
    // His own voice's loudness, when the page sends it (a call): the beak
    // follows it. Without it for a moment, he chatters as before.
    const voiced = act === "talk" && typeof want.level === "number" && now - levelAt < 0.4;
    b.talking = act === "talk" && !voiced;
    if (voiced) b.talk = Math.max(0, Math.min(1, want.level));
    else if (act !== "talk") b.talk = 0;
    b.lookAt = act === "listen" ? [0.1, 0.25] : act === "talk" || act === "idle" ? [0, 0.15] : [0, 0];
    actor.update(dt, t);
    stage.render();
  });
  post("ready");
}

function post(what) {
  try { window.webkit.messageHandlers.talon.postMessage(what); } catch (e) { /* not in the app */ }
}

if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", boot);
else boot();
