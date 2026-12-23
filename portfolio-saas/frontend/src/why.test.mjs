import test from "node:test";
import assert from "node:assert/strict";
import { adjustedNote, besideNote, sessionNotes, verdict } from "./pages/home/why.js";

const t = (text, vars = {}) => text.replace(/\{(\w+)\}/g, (_, k) => vars[k]);
const plain = (text) => text && text.replace(/[\u2066-\u2069]/g, "");
const say = (effect, causes, moved = true) => plain(verdict({ effect, causes }, moved, (key) => key, t));
const cause = (name, effect, change, keys = ["a", "b"]) => ({ class: name, effect, change, keys });

test("the sentence names one cause, or two when neither made two thirds", () => {
  assert.equal(
    say(-1300000, [cause("Gold", -1250000, -0.004), cause("Stock", -50000, -0.001)]),
    "Down 1.3M Toman, mostly because your gold fell 0.4%.");
  assert.equal(
    say(100, [cause("Gold", 60, 0.01), cause("Cash", 40, 0.0002, ["Dollar"])]),
    "Up 100 Toman, because your gold rose 1% and Dollar rose 0.02%.");
});

test("a cause is never one that pushed the other way", () => {
  // The largest single effect is a rise, yet the total fell.
  assert.equal(
    say(-20, [cause("Gold", 100, 0.02), cause("Stock", -70, -0.03), cause("Cash", -50, -0.01)]),
    "Down 20 Toman, because your shares fell 3% and your currency fell 1%. On the other side, your gold rose 2%.");
});

test("no move, a cancelled move and no figure are three different things", () => {
  assert.equal(say(0, [], false), "Nothing you hold moved.");
  assert.equal(say(0, [], true), "Rises and falls cancelled each other out.");
  assert.equal(say(null, []), null);
});

test("an older session is dated, and called closed only when the clock says so", () => {
  const rows = [{ session: "2026-12-16", effects: { day: 1 }, item: { class: "Stock" } }];
  const note = (open, today = "2026-12-18") => sessionNotes({ rows, today, markets: [{ market: "stocks", open }] }, t).join();
  assert.match(note(false), /is closed.*last session/);
  assert.match(note(true), /^No new share price since/);
  assert.equal(note(false, "2026-12-16"), "");
});

test("gold is part of a coin's move only when it went the same way and no further", () => {
  const note = (effect) => plain(besideNote({ effects: { day: -100 }, beside: { day: { key: "gold_18k_gram", change: -0.004, effect } } }, "day", t));
  assert.match(note(-60), /-0.4% over the same days. That alone would be -60 of this -100/);
  assert.match(note(-160), /more than this did/);
  assert.match(note(60), /the other way/);
});

test("a price cut is mentioned only inside the days being measured", () => {
  const row = (day) => ({ session: "2026-12-16", changes: { day: { since: "2026-12-15" } }, company: { adjusted_on: [day] } });
  assert.match(adjustedNote(row("2026-12-16"), "day", t), /not part of this change/);
  assert.equal(adjustedNote(row("2026-12-15"), "day", t), null);
});

test("over a longer period the cut is dated, never called left out", () => {
  const row = { session: "2026-12-16", changes: { 30: { since: "2026-11-16" } }, company: { adjusted_on: ["2026-12-01"] } };
  assert.match(plain(adjustedNote(row, "30", t)), /^On .* lowered its price for a dividend or a capital increase\.$/);
});
