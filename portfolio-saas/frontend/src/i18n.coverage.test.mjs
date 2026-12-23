// Fails when a label added in English has no Persian entry. The states these
// strings appear in (a filing, a stock split, a server refusal) rarely occur on
// demo data, so walking the pages in Persian kept reporting them as clean.

import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync, readdirSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";

const root = dirname(fileURLToPath(import.meta.url));
const publicWords = readFileSync(join(root, "i18n.fa.public.js"), "utf8");
const allWords = readFileSync(join(root, "i18n.fa.js"), "utf8") + publicWords;
// Staff-only and unrouted pages stay English.
const SKIP = /spec|Ops\.jsx/;
const LABEL =
  /(?:\b(?:title|subtitle|hint|empty|summary|caption|header|blurb|label)\s*[=:]\s*\{?|\b(?:translate|tr|t)\(\s*)"([^"\n]*[A-Za-z]{2}[^"\n]*)"/g;
const EMPTY = /<Empty[^>]*>\s*([A-Z][^<>{}]+?)\s*<\/Empty>/g;

const known = (key, dictionary = allWords) =>
  dictionary.includes(`"${key}":`) || new RegExp(`^\\s*${key.replace(/[^\w]/g, "\\$&")}:`, "m").test(dictionary);

test("every interface label has a Persian entry", () => {
  const missing = new Set();
  for (const dir of ["", "pages", "pages/home", "components"]) {
    for (const name of readdirSync(join(root, dir))) {
      if (!name.endsWith(".jsx") || SKIP.test(name)) continue;
      const source = readFileSync(join(root, dir, name), "utf8")
        .replace(/\/\*[\s\S]*?\*\//g, "")
        .replace(/^\s*\/\/.*$/gm, "");
      for (const re of [LABEL, EMPTY]) {
        for (const match of source.matchAll(re)) {
          if (!known(match[1])) missing.add(`${name}: ${match[1]}`);
        }
      }
    }
  }
  assert.deepEqual([...missing], []);
});

// A first visit downloads only i18n.fa.public.js, so a word missing from it
// shows in English even when the full dictionary has it.
test("the public page needs no other dictionary", () => {
  const source = readFileSync(join(root, "pages/Landing.jsx"), "utf8").replace(/^\s*\/\/.*$/gm, "");
  const words = new Set();
  // Labels, the lines of LIMITS, and the names and states inside the examples.
  for (const re of [LABEL, /\[?"([A-Z][^"\n]*[.])"/g, /\b(?:label|class|status|age|kind):\s*"([^"]+)"/g]) {
    for (const match of source.matchAll(re)) words.add(match[1]);
  }
  assert.ok(words.size > 40, `only ${words.size} labels found; the patterns no longer match the page`);
  assert.deepEqual([...words].filter((word) => !known(word, publicWords)), []);
});
