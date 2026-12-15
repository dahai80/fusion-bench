import { test } from "node:test";
import assert from "node:assert/strict";
import { checkRateLimit, resetRateLimit } from "../src/lib/ratelimit.mjs";

test("allows up to max requests in window", () => {
    resetRateLimit();
    for (let i = 0; i < 5; i++) {
        assert.equal(checkRateLimit("1.2.3.4", 1000 + i, 5, 60_000).allowed, true);
    }
});

test("rejects beyond max with retry-after >= 1s", () => {
    resetRateLimit();
    for (let i = 0; i < 5; i++) checkRateLimit("1.2.3.4", 1000 + i, 5, 60_000);
    const r = checkRateLimit("1.2.3.4", 2000, 5, 60_000);
    assert.equal(r.allowed, false);
    assert.equal(r.retryAfterSec, 59);
});

test("window slides: old hits expire", () => {
    resetRateLimit();
    for (let i = 0; i < 5; i++) checkRateLimit("1.2.3.4", 1000 + i, 5, 60_000);
    assert.equal(checkRateLimit("1.2.3.4", 61_500, 5, 60_000).allowed, true);
});

test("clients are isolated", () => {
    resetRateLimit();
    for (let i = 0; i < 5; i++) checkRateLimit("1.1.1.1", 1000 + i, 5, 60_000);
    assert.equal(checkRateLimit("2.2.2.2", 1100, 5, 60_000).allowed, true);
    assert.equal(checkRateLimit("1.1.1.1", 1200, 5, 60_000).allowed, false);
});

test("ipv6-mapped ipv4 prefix is normalized", () => {
    resetRateLimit();
    for (let i = 0; i < 5; i++) checkRateLimit("::ffff:3.3.3.3", 1000 + i, 5, 60_000);
    assert.equal(checkRateLimit("3.3.3.3", 1100, 5, 60_000).allowed, false);
});

test("missing ip is allowed (fail-open for localhost proxies)", () => {
    resetRateLimit();
    assert.equal(checkRateLimit(undefined, 1000, 5, 60_000).allowed, true);
});
