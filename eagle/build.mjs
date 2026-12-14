// Bundles src/ into talon-eagle.js (three.js included, tree-shaken, minified),
// which is committed so a deploy needs no Node. Rebuild after editing src/:
//
//   cd /var/tmp/eagle-build && node <repo>/deploy/talon/eagle/build.mjs   (see README.md)
import { createRequire } from "node:module";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const require = createRequire(path.join(process.cwd(), "package.json"));
const esbuild = require("esbuild");

// The chat's bundle (index.js -> talon-eagle.js).
for (const [entry, out] of [["index.js", "talon-eagle.js"], ["embed.js", "talon-embed.js"]])
await esbuild.build({
  entryPoints: [path.join(here, "src", entry)],
  bundle: true,
  minify: true,
  format: "iife",
  target: ["es2019", "safari14"],
  outfile: path.join(here, out),
  nodePaths: [path.join(process.cwd(), "node_modules")],
  legalComments: "eof",
  banner: { js: "/* Talon the eagle (github.com/eedeb/Talon-eagle) for FreeClaw. Built from deploy/talon/eagle/src by build.mjs. three.js: MIT, (c) 2010-2025 three.js authors. */" },
  logLevel: "info",
});
