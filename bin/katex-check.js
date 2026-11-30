#!/usr/bin/env node
// Validate math spans with the same KaTeX version pi-web bundles (rehype-katex shows errors in red).
// usage: node katex-check.js <in.json> <out.json>   -- in: [span,...] with $...$ or $$...$$; out: [failing span,...]
const fs = require("fs");
const os = require("os");
const path = require("path");
let katex;
try {
  katex = require(process.env.KATEX_DIR || path.join(os.homedir(), ".cache/ai-mode-to-pi/node_modules/katex"));
} catch (e) {
  process.exit(2); // caller treats as "KaTeX unavailable"
}
const spans = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));
const failing = [];
for (const span of spans) {
  const display = span.startsWith("$$");
  const inner = display ? span.slice(2, -2) : span.slice(1, -1);
  try {
    katex.renderToString(inner, { throwOnError: true, displayMode: display, strict: "ignore", trust: false });
  } catch (e) {
    failing.push(span);
  }
}
fs.writeFileSync(process.argv[3], JSON.stringify(failing));
console.error(`katex ${katex.version}: ${spans.length} spans checked, ${failing.length} failing`);
