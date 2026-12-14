export declare function checkRateLimit(
    ip: string | undefined,
    now?: number,
    max?: number,
    windowMs?: number,
): { allowed: boolean; retryAfterSec: number };
export declare function resetRateLimit(): void;
