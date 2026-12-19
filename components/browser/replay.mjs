// Replay readings through a component transpiled by jco, in a browser or in
// Node, and write the same lines as `aberration-host replay --format bits`.

const bits = (x) => {
  const view = new DataView(new ArrayBuffer(8));
  view.setFloat64(0, x);
  return view.getBigUint64(0).toString(16).padStart(16, "0");
};

function settings(card, given) {
  return Object.entries(given).map(([name, value]) => {
    const spec = card.settings.find((s) => s.name === name);
    if (!spec) throw new Error(`there is no setting called ${name}`);
    const tag = spec.kind.tag;
    const val = tag === "integer" ? BigInt(value) : value;
    return { name, value: { tag, val } };
  });
}

// The decimal numbers Rust's f64 parser and Number() read alike, and the
// non-finite spellings Rust reads, which the component sees as missing.
const DECIMAL = /^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$/;
const NON_FINITE = /^([+-]?)(inf|infinity|nan)$/i;

function number(cell, row) {
  if (DECIMAL.test(cell)) return Number(cell);
  const special = NON_FINITE.exec(cell);
  if (!special) throw new Error(`row ${row}: ${JSON.stringify(cell)} is not a number`);
  if (special[2].toLowerCase() === "nan") return NaN;
  return special[1] === "-" ? -Infinity : Infinity;
}

function ticks(card, csv) {
  const [head, ...rows] = csv.split(/\r?\n/).filter((line) => line !== "");
  const header = head.split(",");
  if (header[0] !== "time") throw new Error("the CSV's first column must be time");
  const columns = card.inputs.map((port) => {
    const column = header.indexOf(port.name);
    if (column < 0) throw new Error(`the CSV has no column for input ${port.name}`);
    return column;
  });
  return rows.map((line, index) => {
    const cells = line.split(",");
    const row = index + 2;
    if (cells.length !== header.length) {
      throw new Error(`row ${row} has ${cells.length} cells; the header has ${header.length}`);
    }
    return {
      time: BigInt(cells[0]),
      inputs: columns.map((c) => (cells[c] === "" ? undefined : { tag: "number", val: number(cells[c], row) })),
    };
  });
}

// Keys sorted as serde_json writes them.
function value(port) {
  if (port === undefined) return null;
  switch (port.tag) {
    case "number":
      return bits(port.val);
    case "vector":
      return [...port.val].map(bits);
    case "event":
      return { reason: port.val.reason, strength: bits(port.val.strength) };
    case "alarm":
      return {
        evidence_from: Number(port.val.evidenceFrom),
        evidence_to: Number(port.val.evidenceTo),
        reason: port.val.event.reason,
        strength: bits(port.val.event.strength),
      };
  }
  throw new Error(`unknown port value ${port.tag}`);
}

export function replay(runtime, csv, given = {}) {
  const card = runtime.describe();
  const instance = runtime.init(settings(card, given));
  const lines = [];
  const started = performance.now();
  for (const tick of ticks(card, csv)) {
    const outputs = instance.step(tick);
    const named = {};
    const ports = card.outputs.map((port, i) => [port.name, i]).sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0));
    for (const [name, i] of ports) named[name] = value(outputs[i]);
    lines.push(JSON.stringify({ outputs: named, time: Number(tick.time) }));
  }
  return { lines, ms: performance.now() - started };
}
