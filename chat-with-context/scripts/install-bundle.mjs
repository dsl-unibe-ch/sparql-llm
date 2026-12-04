// Install the demo build into the app: copy the new bundle into
// src/sparql_llm/agent/webapp/assets/ and point webapp/index.html at it.
// Run by `npm run build:demo` after `vite build` into dist/demo. Nothing else in
// webapp/ is touched: the other pages and the index.html template are hand-written.
import console from "node:console";
import {copyFileSync, existsSync, readdirSync, readFileSync, rmSync, writeFileSync} from "node:fs";
import {dirname, join} from "node:path";
import process from "node:process";
import {fileURLToPath} from "node:url";

const root = join(dirname(fileURLToPath(import.meta.url)), "..");
const built = join(root, "dist", "demo", "assets");
const webapp = join(root, "..", "src", "sparql_llm", "agent", "webapp");
const assets = join(webapp, "assets");
const template = join(webapp, "index.html");

function fail(message) {
  console.error(`install-bundle: ${message}`);
  process.exit(1);
}

if (!existsSync(built)) fail(`no build in ${built}; run vite build first`);
let html = readFileSync(template, "utf8");

for (const ext of ["js", "css"]) {
  const pattern = new RegExp(`^index-[\\w-]+\\.${ext}$`);
  const candidates = readdirSync(built).filter(name => pattern.test(name));
  if (candidates.length !== 1) fail(`expected one index-*.${ext} in ${built}, found ${candidates.length}`);
  const fresh = candidates[0];

  const reference = new RegExp(`/assets/(index-[\\w-]+\\.${ext})`, "g");
  const current = [...html.matchAll(reference)].map(match => match[1]);
  if (current.length !== 1) fail(`expected one /assets/index-*.${ext} in ${template}, found ${current.length}`);
  const old = current[0];

  copyFileSync(join(built, fresh), join(assets, fresh));
  if (old !== fresh) {
    html = html.replace(`/assets/${old}`, `/assets/${fresh}`);
    rmSync(join(assets, old), {force: true});
    console.log(`install-bundle: ${old} -> ${fresh}`);
  } else {
    console.log(`install-bundle: ${fresh} unchanged`);
  }
}

writeFileSync(template, html);
