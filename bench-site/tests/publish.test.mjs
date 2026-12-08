import { test } from "node:test";
import assert from "node:assert/strict";
import { findForbiddenFields, buildMarkdownSnippet, FORBIDDEN_FIELDS } from "../src/lib/publish.mjs";

test("clean payload passes forbidden-field check", () => {
    const body = {
        chip_name: "M4 Pro",
        memory_gb: 24,
        gpu_cores: 14,
        model_name: "qwen3.5-9b",
        quantization: "4bit",
        context_length: 32768,
        submission_group: "cli-doctor-quick",
        owner_hash: "abcd1234",
        detail: { power_state: "ac" },
    };
    assert.deepEqual(findForbiddenFields(body), []);
});

test("forbidden top-level key is rejected case-insensitively", () => {
    assert.deepEqual(findForbiddenFields({ HostName: "mbp.local" }), ["HostName"]);
    assert.deepEqual(findForbiddenFields({ USERNAME: "dahai" }), ["USERNAME"]);
});

test("forbidden key nested in detail is rejected with detail prefix", () => {
    assert.deepEqual(findForbiddenFields({ detail: { serial_number: "FVFX" } }), ["detail.serial_number"]);
});

test("forbidden key in arrays inside detail is not matched (object check only)", () => {
    assert.deepEqual(findForbiddenFields({ detail: ["hostname"] }), []);
});

test("null and non-object bodies pass", () => {
    assert.deepEqual(findForbiddenFields(null), []);
    assert.deepEqual(findForbiddenFields("string"), []);
});

test("every forbidden field is caught when present at top level", () => {
    for (const field of FORBIDDEN_FIELDS) {
        assert.deepEqual(findForbiddenFields({ [field]: "x" }), [field]);
    }
});

test("markdown snippet renders table row and link", () => {
    const md = buildMarkdownSnippet(
        { chipName: "M4 Pro", modelName: "qwen3.5-9b", quantization: "4bit", tgTps: 42.1, ppTps: 512.3, ttftMs: 180 },
        "https://bench.dpdns.org/benchmarks/1",
    );
    assert.match(md, /\| M4 Pro \| qwen3\.5-9b \| 4bit \| 42\.1 \| 512\.3 \| 180 \|/);
    assert.match(md, /\[View on leaderboard\]\(https:\/\/bench\.dpdns\.org\/benchmarks\/1\)/);
});

test("markdown snippet renders dashes for missing metrics", () => {
    const md = buildMarkdownSnippet({ chipName: "M2", modelName: "m", quantization: "4bit" }, "http://x/1");
    assert.match(md, /\| - \| - \| - \|/);
});
