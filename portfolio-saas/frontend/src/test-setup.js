import "@testing-library/jest-dom";
import { configure } from "@testing-library/react";

// The specs read English labels, and a new browser now starts in Persian. The
// dictionary is loaded up front so a spec that switches language is synchronous.
if (typeof localStorage !== "undefined") localStorage.setItem("lang", "en");
const { loadDictionary } = await import("./i18n.js");
await loadDictionary();

// testing-library polls `waitFor` for 1000 ms by default, which is a wall-clock
// budget on a machine whose speed is not part of what these tests assert. Under
// CPU contention -- a CI runner, or a backend suite running alongside this one
// -- a promise rejection plus its state flush can miss it, and the failure
// lands on whichever spec happened to be scheduled unluckily rather than on a
// spec that is wrong. Observed here: the same run reported Dashboard failing,
// then useApi, with no change in between.
//
// This does not weaken an assertion. A correct component still settles in
// milliseconds and the test still passes immediately; only a slow machine gets
// the extra room. A genuinely stuck update still fails, five seconds later.
configure({ asyncUtilTimeout: 5000 });
