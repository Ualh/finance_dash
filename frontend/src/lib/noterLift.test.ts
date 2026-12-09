import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const read = (path: string) => readFileSync(new URL(path, import.meta.url), "utf8");

test("the Note button comes from the notes service, with no lift and no copy in the app", () => {
  assert.match(read("../../index.html"), /<script src="http:\/\/100\.127\.215\.65:8096\/notes\.js" data-app="Finance" data-above="#tab-bar"><\/script>/);
});

// The Note button and the GPU bubble stand 12px above the phone tab bar (data-above), so they cover no tab.
test("the phone tab bar is the one the Note button and the GPU bubble stand above", () => {
  assert.doesNotMatch(read("../styles.css"), /--ship-notes-lift/);
  assert.match(read("../App.tsx"), /<nav id="tab-bar" className="[^"]*\bfixed\b[^"]*\bbottom-0\b[^"]*\bmd:hidden\b/);
});
