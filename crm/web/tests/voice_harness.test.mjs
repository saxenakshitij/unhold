// node --test crm/web/tests/voice_harness.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";
import { fileURLToPath } from "node:url";
import path from "node:path";

const dir = path.dirname(fileURLToPath(import.meta.url));
const ctx = vm.createContext({ console, Float32Array, Int16Array, Uint8Array, DataView, Math, Date });
ctx.globalThis = ctx;
vm.runInContext(readFileSync(path.join(dir, "../voice_harness.js"), "utf8"), ctx);
vm.runInContext(readFileSync(path.join(dir, "voice_harness_tests.js"), "utf8"), ctx);
const L = ctx.VoiceHarnessLogic;
const cases = ctx.VoiceHarnessTests(L, (c, m) => assert.ok(c, m));
for (const [name, fn] of cases) test(name, fn);
