import test from "node:test";
import assert from "node:assert/strict";
import { growthSince } from "./pages/home/growth.js";

const today = new Date("2026-12-23T09:00:00Z");
const row = (x, you, gold) => ({ x: `${x}T00:00:00+00:00`, you, gold });

test("growth starts N days ago, not at the server's spare days", () => {
  // The server sent 36 days for "1 month". From the first row the dollar grew
  // by a fifth more than it did in the month the page names.
  const series = [row("2026-11-18", 100, 100), row("2026-11-22", 110, 100), row("2026-11-24", 111, 101), row("2026-12-23", 121, 100)];
  const { lines, start, short } = growthSince(series, 30, today);
  assert.equal(start.slice(0, 10), "2026-11-22"); // the last day at or before 30 days ago
  assert.equal(short, false);
  assert.equal(lines[0].you, 0);
  assert.ok(Math.abs(lines.at(-1).you - 0.1) < 1e-12);
});

test("a history shorter than the period says so", () => {
  const { short, start } = growthSince([row("2026-10-01", 100, 100), row("2026-12-23", 120, 100)], 365, today);
  assert.equal(short, true);
  assert.equal(start.slice(0, 10), "2026-10-01");
});

test("All starts where the server says tracking began, whatever its length", () => {
  const series = [row("2026-07-28", 100, 100), row("2026-08-01", 110, 100), row("2026-12-23", 121, 100)];
  const { start, short } = growthSince(series, 144, today); // requested_window_days
  assert.equal(start.slice(0, 10), "2026-08-01");
  assert.equal(short, false);
});

test("a line without a price at either end stays empty, never zero", () => {
  const { lines } = growthSince([{ x: "last_close", you: 100, gold: null }, { x: "now", you: 101, gold: 100 }], 0);
  assert.equal(lines.at(-1).gold, null);
  assert.deepEqual(growthSince([], 30).lines, []);
});
