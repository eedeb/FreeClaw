// talon-eagle.js: Talon, live, on whichever page loads this.
//   - the home page (askmytalon.com/): <html data-talon-eagle="site">
//   - the agent's chat (injected by the Talon skin, control/provisioner.py):
//     any page with #messages and #input-area
//   - askmytalon.com/animation-demo (every pose at once): <html data-talon-eagle="demo">
import { startSite } from "./site.js";
import { startApp } from "./app.js";
import { startDemo } from "./demo.js";

const CSS = `
.talon-say{z-index:41;max-width:min(240px,62vw);padding:9px 13px;border-radius:14px;
  background:#fffdf8;color:#1a1714;font:600 14px/1.35 Geist,ui-sans-serif,system-ui,sans-serif;
  letter-spacing:-.005em;box-shadow:0 1px 0 rgba(0,0,0,.04),0 10px 30px -8px rgba(20,14,4,.35),0 0 0 1px rgba(40,30,10,.08);
  pointer-events:none;opacity:0;transition:opacity .22s ease;white-space:normal;will-change:transform}
.talon-say.on{opacity:1}
.talon-say::after{content:"";position:absolute;top:50%;width:10px;height:10px;background:inherit;
  transform:translateY(-50%) rotate(45deg);box-shadow:inherit;clip-path:polygon(0 0,100% 0,100% 100%)}
.talon-say[data-side=left]::after{right:-5px}
.talon-say[data-side=right]::after{left:-5px;clip-path:polygon(0 0,0 100%,100% 100%)}
.talon-say[data-side=above]::after{top:auto;bottom:-5px;right:18px;transform:rotate(45deg);clip-path:polygon(100% 0,100% 100%,0 100%)}
.talon-say:empty{opacity:0}
.talon-say.app{z-index:8;font-size:13px;padding:7px 11px;border-radius:12px}
html.talon-live .finale-icon{visibility:hidden}
body.talon-live #wallpaper .eagle-wrap{width:120px;height:132px;box-shadow:none;background:none;border-radius:0;overflow:visible}
body.talon-live #wallpaper .eagle-wrap img{visibility:hidden}
@media (max-width:719px){body.talon-live #wallpaper .eagle-wrap{width:96px;height:104px}}
`;

function boot() {
  const style = document.createElement("style");
  style.textContent = CSS;
  document.head.appendChild(style);
  try {
    const mode = document.documentElement.dataset.talonEagle;
    if (mode === "site") startSite();
    else if (mode === "demo") startDemo();
    else startApp();
  } catch (e) {
    // A mascot is never worth breaking the page over.
    if (window.console) console.warn("talon-eagle:", e);
  }
}

if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", boot);
else boot();
