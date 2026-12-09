import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const read = (path: string) => readFileSync(new URL(path, import.meta.url), "utf8");

test("the LLM Monitor bubble stands above the phone tab bar", () => {
  assert.match(read("../../index.html"), /<script src="http:\/\/monitor\.home\/widget\.js" data-above="#tab-bar" defer><\/script>/);
});
