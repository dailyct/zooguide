/*
 * 相機與影像處理模組：同時保留兩種方案的前端能力。
 * - Camera（方案 B · 215b829）：單張高畫質照片上傳前縮小至 1024px，節省行動網路流量。
 * - ZooCamera（方案 A · 212325d）：開啟手機即時鏡頭串流 → 每 0.5 秒擷取 320px 畫格 →
 *   送往 /api/vision/onnx 推論 → 以指數移動平均（EMA）平滑連續畫格機率。
 */
const Camera = (function () {
    "use strict";

    const DEFAULT_MAX_SIDE = 1024;

    function loadImage(file) {
        return new Promise(function (resolve, reject) {
            const url = URL.createObjectURL(file);
            const img = new Image();
            img.onload = function () { URL.revokeObjectURL(url); resolve(img); };
            img.onerror = function () { URL.revokeObjectURL(url); reject(new Error("無法讀取這張圖片")); };
            img.src = url;
        });
    }

    /* 回傳縮小後的 JPEG Blob；任何一步失敗就回傳原檔，讓後端自己驗證。 */
    async function downscale(file, maxSide) {
        const limit = maxSide || DEFAULT_MAX_SIDE;
        try {
            const img = await loadImage(file);
            const ratio = Math.min(1, limit / Math.max(img.width, img.height));
            const canvas = document.createElement("canvas");
            canvas.width = Math.round(img.width * ratio);
            canvas.height = Math.round(img.height * ratio);
            canvas.getContext("2d").drawImage(img, 0, 0, canvas.width, canvas.height);
            const blob = await new Promise(function (resolve) { canvas.toBlob(resolve, "image/jpeg", 0.85); });
            return blob || file;
        } catch (err) {
            return file;
        }
    }

    return { downscale: downscale };
})();

const ZooCamera = (function () {
    "use strict";

    const FRAME_INTERVAL_MS = 500;   // 擷取間隔（毫秒）
    const FRAME_SIZE = 320;          // 上傳畫格長邊像素（模型輸入 224，320 兼顧準確率與頻寬）
    const EMA_ALPHA = 0.4;           // 新畫格權重；越小越穩定、越大反應越快
    const SHOW_THRESHOLD = 0.45;     // 平滑後信心度門檻

    let stream = null;
    let timer = null;
    let busy = false;
    let ema = {};
    let info = {};
    const canvas = document.createElement("canvas");

    async function start(videoEl, userId, onResult) {
        if (stream) return;
        if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
            throw new Error("目前瀏覽器不支援即時相機串流（請確認使用 HTTPS 網址，或改按旁邊的單張拍照）");
        }
        stream = await navigator.mediaDevices.getUserMedia({
            video: { facingMode: { ideal: "environment" }, width: { ideal: 1280 }, height: { ideal: 720 } },
            audio: false,
        });
        videoEl.srcObject = stream;
        await videoEl.play();
        ema = {};
        timer = setInterval(function () { tick(videoEl, userId, onResult); }, FRAME_INTERVAL_MS);
    }

    function stop(videoEl) {
        clearInterval(timer);
        timer = null;
        if (stream) {
            stream.getTracks().forEach(function (t) { t.stop(); });
        }
        stream = null;
        busy = false;
        if (videoEl) videoEl.srcObject = null;
    }

    async function tick(videoEl, userId, onResult) {
        if (busy || !videoEl.videoWidth) return;
        busy = true;
        try {
            const blob = await grabFrame(videoEl);
            const data = await Api.visionOnnx(userId, blob, "frame.jpg", false);
            onResult(smooth(data));
        } catch (err) {
            onResult({ error: err.message });
        } finally {
            busy = false;
        }
    }

    function grabFrame(videoEl) {
        const s = FRAME_SIZE / Math.max(videoEl.videoWidth, videoEl.videoHeight);
        canvas.width = Math.round(videoEl.videoWidth * s);
        canvas.height = Math.round(videoEl.videoHeight * s);
        canvas.getContext("2d").drawImage(videoEl, 0, 0, canvas.width, canvas.height);
        return new Promise(function (resolve) { canvas.toBlob(resolve, "image/jpeg", 0.85); });
    }

    function smooth(data) {
        const cur = {};
        (data.top_k || []).forEach(function (t) {
            cur[t.key] = t.confidence;
            info[t.key] = t;
        });
        const keys = new Set(Object.keys(ema).concat(Object.keys(cur)));
        keys.forEach(function (k) {
            ema[k] = (1 - EMA_ALPHA) * (ema[k] || 0) + EMA_ALPHA * (cur[k] || 0);
            if (ema[k] < 0.01) delete ema[k];
        });
        const ranked = Object.keys(ema)
            .map(function (k) { return [k, ema[k]]; })
            .sort(function (a, b) { return b[1] - a[1]; })
            .slice(0, 3)
            .map(function (pair) {
                return Object.assign({}, info[pair[0]], { confidence: pair[1] });
            });
        return {
            recognized: ranked.length > 0 && ranked[0].confidence >= SHOW_THRESHOLD,
            best: ranked[0] || null,
            candidates: ranked,
            raw: data,
        };
    }

    function formatSingle(data) {
        const top = data.top_k || [];
        return {
            recognized: !!data.recognized,
            best: top[0] || null,
            candidates: top.slice(0, 3),
            raw: data,
        };
    }

    return {
        start: start,
        stop: stop,
        isRunning: function () { return !!stream; },
        formatSingle: formatSingle,
    };
})();
