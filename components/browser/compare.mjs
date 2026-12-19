// Run one component on the server (Wasmtime), in Chromium and in Node, and
// check that every output is the same to the bit.
//
//   node compare.mjs <component> <readings.csv> '<settings json>'
import { execFileSync } from "node:child_process";
import { existsSync, readFileSync } from "node:fs";
import { createServer } from "node:http";
import { dirname, extname, join, relative, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright";
import { replay } from "./replay.mjs";

const here = dirname(fileURLToPath(import.meta.url));
const components = resolve(here, "..");
const [name, readings, settings = "{}"] = process.argv.slice(2);
const csvPath = resolve(readings);

const builtin = join(components, "builtin", name);
if (existsSync(builtin)) {
  execFileSync(join(components, "component"), ["build", builtin], { stdio: ["ignore", "ignore", "inherit"] });
}

execFileSync(
  join(here, "node_modules/.bin/jco"),
  ["transpile", join(components, "dist", `${name}.wasm`), "-o", join(here, "out", name), "--name", name, "--quiet"],
  { stdio: "inherit" },
);

const server = execFileSync(
  join(components, "component"),
  ["replay", name, csvPath, "--settings", settings, "--format", "bits"],
  { encoding: "utf8", stdio: ["ignore", "pipe", "inherit"] },
).trim().split("\n");

const { runtime } = await import(join(here, "out", name, `${name}.js`));
const node = replay(runtime, readFileSync(csvPath, "utf8"), JSON.parse(settings));

const types = { ".html": "text/html", ".mjs": "text/javascript", ".js": "text/javascript", ".wasm": "application/wasm" };
const http = createServer((request, response) => {
  const url = new URL(request.url, "http://localhost");
  const path = url.pathname === "/readings.csv" ? csvPath : resolve(here, `.${decodeURIComponent(url.pathname)}`);
  if (path !== csvPath && relative(here, path).startsWith("..")) {
    response.writeHead(403).end();
    return;
  }
  try {
    response.writeHead(200, { "content-type": types[extname(path)] ?? "text/plain" });
    response.end(readFileSync(path));
  } catch {
    response.writeHead(404).end();
  }
});
await new Promise((ready) => http.listen(0, "127.0.0.1", ready));
const browser = await chromium.launch();
const page = await browser.newPage();
const query = new URLSearchParams({ component: name, readings: "/readings.csv", settings });
await page.goto(`http://127.0.0.1:${http.address().port}/index.html?${query}`);
await page.waitForFunction(() => window.replayResult, null, { timeout: 30_000 });
const chromiumResult = await page.evaluate(() => window.replayResult);
const userAgent = await page.evaluate(() => navigator.userAgent);
await browser.close();
http.close();

let failed = false;
for (const [where, result] of [["Node", node], ["Chromium", chromiumResult]]) {
  const length = Math.max(server.length, result.lines.length);
  const index = Array.from({ length }, (_, i) => i).find((i) => server[i] !== result.lines[i]);
  if (index !== undefined) {
    failed = true;
    console.log(`${where} differs from Wasmtime at tick ${index}:\n  wasmtime ${server[index] ?? "(no tick)"}\n  ${where} ${result.lines[index] ?? "(no tick)"}`);
  } else {
    console.log(`${where}: all ${server.length} ticks match Wasmtime to the bit (${result.ms.toFixed(1)} ms)`);
  }
}
console.log(`browser: ${userAgent}`);
process.exit(failed ? 1 : 0);
