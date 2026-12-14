// askmytalon.com/animation-demo: every pose Talon has, side by side, for looking them over
// (<html data-talon-eagle="demo">). One see-through canvas over the whole window, one Talon per
// card on the page (.td-card[data-act]), each kept standing on his card as the page scrolls.
// The controls (#td-outfit, #td-face, #td-slow) change all of them at once; a click on a card
// pokes that one ("Ouch!" flinch).
import { makeStage, Actor, loop } from "./stage.js";
import { LOOKS } from "./app.js";

// Poses no chat look uses on its own, and the in-between moments.
const EXTRA = {
  wave: { pose: "wave", props: [], mood: "happy" },
  dance: { pose: "dance", props: [], mood: "happy" },
  scout: { pose: "scout", props: [], mood: "neutral" },
  fly: { pose: "fly", props: [], mood: "neutral" },
  glide: { pose: "glide", props: [], mood: "happy" },
  cradle: { pose: "cradle", props: [], mood: "proud" },
  wink: { pose: "stand", props: [], mood: "wink" },
};

export function startDemo() {
  const stage = makeStage(document.body, { fixed: true, z: 5 });
  if (!stage) {
    const n = document.getElementById("td-nogl");
    if (n) n.hidden = false;
    return;
  }
  const outfitSel = document.getElementById("td-outfit");
  const faceIn = document.getElementById("td-face");
  const slowIn = document.getElementById("td-slow");
  const cast = [...document.querySelectorAll(".td-card[data-act]")].map((card) => {
    const act = card.dataset.act;
    const look = LOOKS[act] || EXTRA[act];
    const actor = new Actor(stage, { height: 120 });
    actor.perched = true;
    actor.restPose = look.pose;
    actor.bird.mood = look.mood;
    actor.bird.setProps(look.props);
    actor.bird.talking = act === "talk";
    card.addEventListener("click", () => actor.bird.ouch());
    return { card, act, actor, outfit: card.dataset.outfit || null };
  });
  let outfit = "", face = -0.35;
  function wear() {
    for (const c of cast) c.actor.bird.setOutfit(c.outfit || outfit || null);
  }
  if (outfitSel) outfitSel.addEventListener("change", () => { outfit = outfitSel.value; wear(); });
  if (faceIn) faceIn.addEventListener("input", () => { face = Number(faceIn.value); });
  wear();
  let clock = 0;
  loop((dt) => {
    const k = slowIn && slowIn.checked ? 0.25 : 1;
    dt *= k;
    clock += dt;
    const H = stage.size.h;
    for (const c of cast) {
      const r = c.card.getBoundingClientRect();
      const on = r.bottom > -80 && r.top < H + 80;
      c.actor.holder.visible = on;
      if (!on) continue;
      const size = Math.min(r.width * 0.5, 130);
      c.actor.height = size;
      c.actor.place(r.left + r.width / 2, r.top + r.height - 44);
      c.actor.wantFacing = face;
      // small steps, so a slow frame (two dozen of him on a weak device) can't throw his springs
      for (let left = dt, at = clock - dt; left > 1e-6; left -= 1 / 40) {
        const h = Math.min(left, 1 / 40);
        at += h;
        c.actor.update(h, at);
      }
    }
    stage.render();
  });
}
