// Anonymous community publish contract (issue #144).
// Pure helpers shared by the /api/benchmarks POST route:
//  - FORBIDDEN_FIELDS: keys that must never appear in an anonymous payload
//  - findForbiddenFields(body): returns offending top-level/detail keys
//  - buildMarkdownSnippet(row): leaderboard comparison snippet for CLI --publish

export const FORBIDDEN_FIELDS = [
    "hostname",
    "username",
    "user",
    "user_agent",
    "home",
    "path",
    "paths",
    "serial",
    "serial_number",
    "uuid",
    "machine_id",
    "mac",
    "mac_address",
    "email",
    "ip",
    "ip_address",
];

export function findForbiddenFields(body) {
    if (body == null || typeof body !== "object") return [];
    const offenders = [];
    for (const key of Object.keys(body)) {
        if (FORBIDDEN_FIELDS.includes(key.toLowerCase())) offenders.push(key);
    }
    const detail = body.detail;
    if (detail != null && typeof detail === "object" && !Array.isArray(detail)) {
        for (const key of Object.keys(detail)) {
            if (FORBIDDEN_FIELDS.includes(key.toLowerCase())) offenders.push(`detail.${key}`);
        }
    }
    return offenders;
}

export function buildMarkdownSnippet(row, url) {
    const num = (v) => (typeof v === "number" && isFinite(v) ? v : "-");
    const lines = [
        "| Chip | Model | Quant | Decode tok/s | Prefill tok/s | TTFT ms |",
        "|---|---|---|---|---|---|",
        `| ${row.chipName || "-"} | ${row.modelName || "-"} | ${row.quantization || "-"} | ${num(row.tgTps)} | ${num(row.ppTps)} | ${row.ttftMs == null ? "-" : row.ttftMs} |`,
        "",
        `[View on leaderboard](${url})`,
    ];
    return lines.join("\n");
}
