/*
 * 在線／離線模式判斷。
 * 分三層確認：裝置有沒有網路 → 連不連得到伺服器 → 伺服器的 AI 能不能用。
 * 會定期重查，網路恢復、切回頁面時也立刻重查。
 */
const Mode = (function () {
    "use strict";

    const INTERVAL_MS = 30000;
    const RETRY_MS = 3000;
    const TIMEOUT_MS = 8000;

    /* 依序判斷，回傳 { code, label, ok, detail } */
    function classify(deviceOnline, health) {
        if (!deviceOnline) {
            return { code: "no-network", label: "離線：沒有網路", ok: false, detail: "裝置目前沒有網路，恢復後會自動重新連線" };
        }
        if (!health) {
            return { code: "no-server", label: "離線：連不到伺服器", ok: false, detail: "網路可能不穩，或伺服器暫停中；會持續自動重試" };
        }
        if (health.llm === "gemini") {
            return { code: "online", label: "在線模式：Gemini AI", ok: true, detail: "問答與方案 B 相機辨識使用 Gemini" };
        }
        if (health.reason) {
            return { code: "ai-down", label: "在線：AI 暫時無法使用", ok: false, detail: "伺服器正常，但 Gemini 連線或額度有問題；問答改回覆知識庫原文" };
        }
        return { code: "no-key", label: "在線：未啟用 AI", ok: false, detail: "未設定 GEMINI_API_KEY：問答改用知識庫原文，方案 B 改看檔名（方案 A 不受影響）" };
    }

    let onChange = function () {};
    let timer = null;
    let failures = 0;
    let current = null;
    let running = null;

    async function fetchHealth() {
        const controller = new AbortController();
        const timeout = setTimeout(function () { controller.abort(); }, TIMEOUT_MS);
        try {
            const res = await fetch("/api/health", { cache: "no-store", signal: controller.signal });
            if (!res.ok) return null;
            const data = await res.json();
            return data && data.status === "ok" ? data : null;
        } catch (err) {
            return null;
        } finally {
            clearTimeout(timeout);
        }
    }

    async function run() {
        clearTimeout(timer);
        const health = navigator.onLine ? await fetchHealth() : null;
        failures = health || !navigator.onLine ? 0 : failures + 1;
        // 原本連得上時，單次失敗先不改標示，避免訊號抖動造成閃爍
        const wasConnected = current && current.code !== "no-network" && current.code !== "no-server";
        if (!(failures === 1 && wasConnected)) {
            current = classify(navigator.onLine, health);
            onChange(current);
        }
        timer = setTimeout(check, failures ? RETRY_MS : INTERVAL_MS);
    }

    function check() {
        if (!running) running = run().finally(function () { running = null; });
        return running;
    }

    function start(callback) {
        onChange = callback;
        window.addEventListener("online", check);
        window.addEventListener("offline", function () {
            current = classify(false, null);
            onChange(current);
        });
        document.addEventListener("visibilitychange", function () { if (!document.hidden) check(); });
        return check();
    }

    return { start: start, check: check, classify: classify };
})();
