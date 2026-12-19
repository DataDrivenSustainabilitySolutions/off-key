import { LOCALE } from "@/lib/locale";

/**
 * A replay recording (`aberration.recording/1`): every port of a graph at every tick, one JSON
 * line per tick after a header. It is a cache the host can always rebuild, never a record.
 */

const RECORDING_FORMAT = "aberration.recording/1";

export type EventValue = { reason: string; strength: number };
type AlarmValue = EventValue & { evidence_from: number; evidence_to: number };
type SingleValue = number | EventValue | AlarmValue | null;
/** A port of width n > 1 is a list of n values; a joint features output is a list of numbers. */
export type PortValue = SingleValue | SingleValue[];

type RecordingHeader = {
  format: typeof RECORDING_FORMAT;
  graph: string;
  host: string;
  from: number;
  to: number;
  ticks: number;
  /** How many ticks apart the host took snapshots. */
  every: number;
};

type Failure = { node: string; instance: number; tick: number; time: number; reason: string };
type RecordedTick = { time: number; ports: Record<string, PortValue> };

export type Recording = { header: RecordingHeader; ticks: RecordedTick[]; failure?: Failure };

const isObject = (value: unknown): value is Record<string, unknown> => !!value && typeof value === "object" && !Array.isArray(value);
const isNumber = (value: unknown): value is number => typeof value === "number" && Number.isFinite(value);

function line(text: string, number: number): unknown {
  try {
    return JSON.parse(text);
  } catch {
    throw new Error(`Line ${number} of this recording is not JSON.`);
  }
}

/** Parse a recording, refusing anything that is not in the recording format, with the line at fault. */
export function parseRecording(text: string): Recording {
  const lines = text.split(/\r?\n/).filter(item => item.trim() !== "");
  if (!lines.length) throw new Error("This recording is empty.");
  const header = line(lines[0]!, 1);
  if (!isObject(header) || header.format !== RECORDING_FORMAT) {
    throw new Error(`This file is not a recording in the ${RECORDING_FORMAT} format.`);
  }
  if (typeof header.graph !== "string" || typeof header.host !== "string"
    || ![header.from, header.to, header.ticks, header.every].every(isNumber)) {
    throw new Error("The first line of this recording lacks its graph, host, from, to, ticks or every.");
  }
  const ticks: RecordedTick[] = [];
  let failure: Failure | undefined;
  for (const [index, text] of lines.slice(1).entries()) {
    const value = line(text, index + 2);
    if (failure) throw new Error("This recording goes on after a failure.");
    if (isObject(value) && isObject(value.failure)) {
      const found = value.failure;
      if (typeof found.node !== "string" || typeof found.reason !== "string" || !Number.isInteger(found.time)) {
        throw new Error(`Line ${index + 2} of this recording is a failure without its node, time or reason.`);
      }
      failure = found as Failure;
    } else if (isObject(value) && isNumber(value.time) && isObject(value.ports)) {
      if (!Number.isInteger(value.time)) throw new Error(`Line ${index + 2} of this recording has a time that is not a whole number of milliseconds.`);
      ticks.push(value as RecordedTick);
    } else throw new Error(`Line ${index + 2} of this recording is not a tick.`);
  }
  const expected = header.ticks as number;
  if (failure ? ticks.length >= expected : ticks.length !== expected) {
    throw new Error(`This recording should have ${expected} ticks but has ${ticks.length}.`);
  }
  return { header: header as RecordingHeader, ticks, failure };
}

const isEvent = (value: SingleValue): value is EventValue => !!value && typeof value === "object" && "reason" in value;

/** Whether something fired on this port at this tick: an event or alarm on any of its features. */
export const fired = (value: PortValue | undefined) =>
  Array.isArray(value) ? value.some(item => isEvent(item)) : value !== undefined && isEvent(value);

/** The ticks at which a port fired, in order. */
export function firings(recording: Recording, ref: string): number[] {
  const found: number[] = [];
  recording.ticks.forEach((tick, index) => { if (fired(tick.ports[ref])) found.push(index); });
  return found;
}

/** Every tick at which any port fired, in order. */
export function anyFirings(recording: Recording): number[] {
  const found: number[] = [];
  recording.ticks.forEach((tick, index) => { if (Object.values(tick.ports).some(fired)) found.push(index); });
  return found;
}

const SHORT = new Intl.NumberFormat(LOCALE, { maximumSignificantDigits: 4 });

function short(value: SingleValue): string {
  if (value === null) return "–";
  if (typeof value === "number") return SHORT.format(value);
  return "fired";
}

/** A port's value at one tick, in a few characters for its node: "41.2", "180 · 184 · 188", "fired". */
export function shortValue(value: PortValue | undefined): string {
  if (value === undefined) return "–";
  return Array.isArray(value) ? value.map(short).join(" · ") : short(value);
}

/** The same value in full, for the details panel: every number as recorded, and an event's reason. */
export function fullValue(value: PortValue | undefined): string[] {
  if (value === undefined || value === null) return ["Nothing this tick"];
  const one = (item: SingleValue, index?: number) => {
    const prefix = index === undefined ? "" : `Feature ${index + 1}: `;
    if (item === null) return `${prefix}nothing`;
    if (typeof item === "number") return `${prefix}${item}`;
    return `${prefix}fired, ${item.reason}`;
  };
  return Array.isArray(value) ? value.map((item, index) => one(item, index)) : [one(value)];
}

/** What an input port receives from its wire: a joint port gets a vector only when every feature has a value. */
export const arriving = (port: { shape: "per-feature" | "joint" }, value: PortValue | undefined): PortValue | undefined =>
  port.shape === "joint" && Array.isArray(value) && value.some(item => item === null) ? null : value;
