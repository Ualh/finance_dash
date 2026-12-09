import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const read = (path: string) => readFileSync(new URL(path, import.meta.url), "utf8");

test("the Note button comes from the notes service, with no lift and no copy in the app", () => {
  assert.match(read("../../index.html"), /<script src="http:\/\/100\.127\.215\.65:8096\/notes\.js" data-app="Finance"><\/script>/);
});

// Lifted above the bar, the button floated over the figures on a phone.
test("the Noter button sits inside the phone tab bar, which keeps its right side free, so it covers no figure", () => {
  assert.doesNotMatch(read("../styles.css"), /--ship-notes-lift/);
  assert.match(read("../App.tsx"), /<nav className="[^"]*\bpr-24\b[^"]*\bmd:hidden\b/);
});
