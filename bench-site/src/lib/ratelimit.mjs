// Per-IP sliding-window rate limit for anonymous submissions (issue #149).
// In-memory on purpose: bench-site is a single-host SQLite deployment; a
// Redis-backed limiter would add an operational dependency for no gain.
// State lives for the process lifetime — a restart resets counters, which is
// acceptable for anti-abuse (not billing).

const WINDOW_MS = 60_000;
const MAX_REQUESTS = Number(process.env.BENCH_SUBMIT_RATE_LIMIT || 30);

const hits = new Map(); // ip -> number[] (timestamps)

export function checkRateLimit(ip, now = Date.now(), max = MAX_REQUESTS, windowMs = WINDOW_MS) {
    if (!ip) return { allowed: true, retryAfterSec: 0 };
    const key = String(ip).replace(/^::ffff:/, "");
    const list = (hits.get(key) || []).filter((t) => now - t < windowMs);
    if (list.length >= max) {
        const retryAfterMs = windowMs - (now - list[0]);
        hits.set(key, list); // keep pruning state even on rejection
        return { allowed: false, retryAfterSec: Math.max(1, Math.ceil(retryAfterMs / 1000)) };
    }
    list.push(now);
    hits.set(key, list);
    if (hits.size > 10_000) {
        // Bound memory: drop every entry that is fully outside the window.
        for (const [k, v] of hits) {
            if (v.every((t) => now - t >= windowMs)) hits.delete(k);
        }
    }
    return { allowed: true, retryAfterSec: 0 };
}

export function resetRateLimit() {
    hits.clear();
}
