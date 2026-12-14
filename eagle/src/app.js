// Talon in the agent's chat. He stands in for the eagle picture on the empty
// screen, and once a conversation starts he flies down and perches on the
// message box, where he acts out what the agent is doing: thinking, searching,
// browsing, writing code, reading files, sending mail, scheduling, making
// images, waiting for your OK (no captions; the pose says it). When the turn ends he cheers, and if nothing
// happens for a long while he dozes off.
//
// FreeClaw itself doesn't know he's here. He reads the page the way you do:
// the thinking dots (.message.agent.thinking), the live tool pill
// (.tool-live, "running tool: <name>"), the reasoning block
// (.reasoning-live), the approval card (.tool-group.approval), the reply
// streaming in, and body.busy / body.thread, which the chat sets itself.
import { makeStage, Actor, Bubble, loop } from "./stage.js";

// What a tool's name says he's doing. First match wins.
export const ACTIVITIES = [
  { re: /captcha|sign_?in/i, act: "ask" },
  { re: /web_search|^search$|search_(web|news|images)|tavily|serp|exa_/i, act: "search" },
  { re: /^(browser|navigate|click|scroll|hover|drag|key|type|back|screenshot|find|read_text|outline|overview|fast_step|open_url|preview)$|browser_|playwright/i, act: "browse" },
  { re: /mail|gmail|outlook|send_|message|discord|slack|sms|telegram|whatsapp/i, act: "mail" },
  { re: /ping|schedul|calendar|remind|cron|routine|get_time/i, act: "schedule" },
  { re: /image|video|audio|photo|draw|design|canva|higgsfield|generate|render|godot|caption/i, act: "create" },
  { re: /^run|bash|command|job|git_|code|python|developer|^edit|write_file|create_file|^write$|deploy|build/i, act: "code" },
  { re: /read_file|list_files|^ls$|^read$|file|doc|sheet|drive|notion|pdf|create_page/i, act: "read" },
  { re: /memory|context|history|plan|note/i, act: "think" },
  { re: /subagent|advisor|agent/i, act: "team" },
];

export const LOOKS = {
  think: { pose: "think", props: ["thought"], mood: "neutral", say: "Thinking…" },
  search: { pose: "search", props: ["document"], mood: "neutral", say: "Searching the web…" },
  // in the browser he is at his computer, the same as writing code
  browse: { pose: "type", props: ["laptop"], mood: "neutral", say: "Looking around the site…" },
  mail: { pose: "hold", props: ["envelope"], mood: "happy", say: "Working on a message…" },
  schedule: { pose: "hold", props: ["calendar"], mood: "happy", say: "Checking the schedule…" },
  create: { pose: "paint", props: ["easel"], mood: "happy", say: "Making something…" },
  code: { pose: "type", props: ["laptop"], mood: "neutral", say: "Writing code…" },
  read: { pose: "read", props: ["book"], mood: "neutral", say: "Reading…" },
  team: { pose: "wave", props: [], mood: "happy", say: "Getting a second pair of eyes…" },
  tool: { pose: "fix", props: ["gear"], mood: "neutral", say: "On it…" },
  ask: { pose: "ask", props: ["question"], mood: "neutral", say: "Need your OK on this one." },
  talk: { pose: "stand", props: [], mood: "neutral", say: "" },
  done: { pose: "cheer", props: ["sparkles"], mood: "proud", say: "Done!" },
  idle: { pose: "stand", props: [], mood: "happy", say: "" },
  doze: { pose: "doze", props: ["zzz"], mood: "happy", say: "" },
  // idle a long while (picked each time he dozes off): asleep, in a beanbag scrolling his phone, or
  // on the bench press, evenly; for adults only, 1 in 20 out on the balcony instead
  lounge: { pose: "lounge", props: ["beanbag", "phone"], mood: "neutral", say: "" },
  // or on the balcony, leaning on the rail with a cigarette
  balcony: { pose: "balcony", props: ["balcony"], mood: "neutral", say: "" },
  // or at the gym, repping out on the bench press
  bench: { pose: "bench", props: ["bench"], mood: "neutral", say: "" },
};

export function activityFor(tool) {
  for (const a of ACTIVITIES) if (a.re.test(tool)) return a.act;
  return "tool";
}

export function startApp() {
  const messages = document.getElementById("messages");
  const input = document.getElementById("input-area");
  if (!messages || !input) return;                  // not the chat page
  if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  const host = input.closest("main") || document.body;
  if (getComputedStyle(host).position === "static") host.style.position = "relative";
  const stage = makeStage(host, { z: 7, className: "talon-stage" });
  if (!stage) return;
  document.body.classList.add("talon-live");
  const actor = new Actor(stage, { height: 84 });
  // the account's theme dresses him (deploy/themes.py: santa, pilgrim, pumpkin)
  const outfit = document.querySelector('meta[name="talon-outfit"]');
  if (outfit) actor.bird.setOutfit(outfit.content);
  actor.stiff = 26;
  const bubble = (actor.bubble = new Bubble(host, { className: "talon-say app" }));
  const wallEagle = document.querySelector("#wallpaper .eagle-wrap");

  // ── what the agent is doing, read off the page ──
  let lastStream = 0, lastBusy = false, doneUntil = 0, lastActivity = performance.now() / 1000;
  const streamWatch = new MutationObserver((list) => {
    for (const m of list) {
      const el = m.target.nodeType === 1 ? m.target : m.target.parentElement;
      if (el && el.closest && el.closest(".message.agent:not(.thinking) .bubble")) { lastStream = performance.now() / 1000; break; }
    }
  });
  streamWatch.observe(messages, { childList: true, subtree: true, characterData: true });

  function current(now) {
    const busy = document.body.classList.contains("busy");
    if (busy) lastActivity = now;
    if (lastBusy && !busy) doneUntil = now + 2.6;
    lastBusy = busy;
    const last = messages.lastElementChild;
    if (last && last.matches(".tool-group.approval:not(.past)") && last.querySelector(".approval-btn:not([disabled])")) return "ask";
    if (!busy) {
      if (now < doneUntil) return "done";
      return now - lastActivity > 90 ? "doze" : "idle";
    }
    if (messages.querySelector(".message.agent.thinking") || messages.querySelector(".reasoning-live")) return "think";
    const live = [...messages.querySelectorAll(".tool-live:not(.done)")].pop();
    if (live) {
      const label = live.querySelector(".tool-live-label");
      const name = ((label && label.textContent) || "").replace(/^running tool:\s*/i, "").trim();
      return activityFor(name);
    }
    if (now - lastStream < 0.6) return "talk";
    return "think";
  }

  // ── where he stands ──
  function spot() {
    const H = stage.size.h, W = stage.size.w;
    const box = stage.canvas.getBoundingClientRect();
    const wall = !document.body.classList.contains("thread") && wallEagle && wallEagle.offsetParent;
    if (wall) {
      const r = wallEagle.getBoundingClientRect();
      return { x: r.left - box.left + r.width / 2, y: r.bottom - box.top - 4, size: Math.min(130, Math.max(96, W * 0.12)), face: 0, home: true };
    }
    const r = input.getBoundingClientRect();
    const small = W < 720;
    const size = small ? 58 : 82;
    // Beside the message box when there's room (he covers nothing there),
    // otherwise on its top right corner.
    const room = box.right - r.right;
    if (room > size * 0.85)
      return { x: r.right - box.left + Math.min(room * 0.5, size * 0.62), y: r.bottom - box.top, size, face: -0.5, home: false, above: true };
    return { x: r.right - box.left - size * 0.55, y: r.top - box.top + 3, size, face: -0.4, home: false };
  }

  addEventListener("click", (e) => {
    const b = actor.box(), box = stage.canvas.getBoundingClientRect();
    const x = e.clientX - box.left, y = e.clientY - box.top;
    if (x < b.left || x > b.right || y < b.top || y > b.bottom) return;
    lastActivity = performance.now() / 1000;
    actor.bird.ouch();
    bubble.say("Ouch!", 1.2);
  });

  const s0 = spot();
  actor.place(s0.x, s0.y);
  actor.height = s0.size;
  let dozeAs = null;
  // the balcony (a cigarette) only for accounts that said 18+, and rarely: 5% of dozes
  const adult = !!document.querySelector('meta[name="talon-adult"][content="1"]');
  loop((dt, t) => {
    const now = performance.now() / 1000;
    const s = spot();
    actor.height += (s.size - actor.height) * Math.min(1, dt * 5);
    actor.target = { x: s.x, y: s.y };
    actor.wantFacing = s.face;
    bubble.side = s.above ? "above" : "left";
    let act = current(now);
    // Dozing off: each time, a coin toss between sleeping and lounging with his phone.
    if (act === "doze") {
      if (dozeAs === null) {
        const r = Math.random();
        // adults: 1 in 20 the balcony; everyone: the rest split evenly between the others
        const rest = ["doze", "lounge", "bench"];
        dozeAs = adult && r < 0.05 ? "balcony"
          : rest[Math.min(rest.length - 1, Math.floor(((adult ? (r - 0.05) / 0.95 : r)) * rest.length))];
      }
      act = dozeAs;
    } else dozeAs = null;
    // on the empty screen he greets you instead of standing about
    if (s.home && (act === "idle" || act === "doze" || act === "lounge" || act === "balcony" || act === "bench")) act = now % 14 < 3 ? "wave" : "idle";
    let look = act === "wave" ? { pose: "wave", props: [], mood: "happy", say: "" } : LOOKS[act];
    // Supercharged (the astra outfit): at rest he holds a spinning universe in his wings.
    if (actor.bird.outfit === "astra" && (act === "idle" || act === "doze" || act === "lounge" || act === "balcony" || act === "bench" || act === "wave" || act === "talk"))
      look = { pose: "cradle", props: [], mood: "proud", say: "" };
    actor.restPose = look.pose;
    const b = actor.bird;
    b.mood = look.mood;
    b.setProps(actor.perched ? look.props : []);
    // No captions in the chat: his pose says what he's doing. The only
    // thing he ever says here is "Ouch!" when poked.
    b.talking = act === "talk" || bubble.typing();
    b.lookAt = act === "talk" || act === "idle" ? [-0.4, 0.15] : [0, 0];
    bubble.tick(dt, now);
    actor.update(dt, t);
    stage.render();
  });
}
