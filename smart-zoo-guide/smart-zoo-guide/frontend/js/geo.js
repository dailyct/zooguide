/*
 * GPS 定位：只在使用者同意、而且網頁在畫面上時追蹤。
 * 經緯度只留在手機裡計算最近的展區，不會上傳。
 */
const Geo = (function () {
    "use strict";

    const MAX_ACCURACY_M = 100; // 誤差大於此值時不自動更新位置

    /* 兩個經緯度之間的距離（公尺，Haversine） */
    function distance(a, b) {
        const rad = Math.PI / 180;
        const dLat = (b.lat - a.lat) * rad;
        const dLng = (b.lng - a.lng) * rad;
        const h = Math.sin(dLat / 2) ** 2 + Math.cos(a.lat * rad) * Math.cos(b.lat * rad) * Math.sin(dLng / 2) ** 2;
        return 2 * 6371000 * Math.asin(Math.sqrt(h));
    }

    /* 回傳 { id, meters, inZoo, near } */
    function locate(geo, point, accuracy) {
        let best = null;
        Object.keys(geo.zones).forEach(function (id) {
            const meters = distance(point, geo.zones[id]);
            if (!best || meters < best.meters) best = { id: id, meters: meters };
        });
        if (!best) return null;
        best.inZoo = best.meters <= geo.zoo_range_meters;
        best.near = best.meters <= geo.near_meters && accuracy <= MAX_ACCURACY_M;
        return best;
    }

    let watchId = null;
    let handlers = null;

    function clearWatch() {
        if (watchId !== null) navigator.geolocation.clearWatch(watchId);
        watchId = null;
    }

    function watch() {
        clearWatch();
        if (!handlers || document.hidden) return;
        watchId = navigator.geolocation.watchPosition(
            function (pos) {
                if (!handlers) return;
                handlers.onPosition({ lat: pos.coords.latitude, lng: pos.coords.longitude }, pos.coords.accuracy);
            },
            function (err) {
                if (!handlers) return;
                const messages = {
                    1: "瀏覽器拒絕了定位權限，請到瀏覽器的網站設定中允許",
                    2: "目前收不到定位訊號",
                    3: "定位逾時，移到空曠處會比較快",
                };
                handlers.onError(messages[err.code] || "定位失敗");
            },
            { enableHighAccuracy: true, maximumAge: 5000, timeout: 20000 }
        );
    }

    function start(callbacks) {
        if (!navigator.geolocation || !window.isSecureContext) {
            callbacks.onError("無法定位：需要用 https:// 網址開啟，且瀏覽器支援定位");
            return;
        }
        handlers = callbacks;
        watch();
    }

    function stop() {
        handlers = null;
        if (navigator.geolocation) clearWatch();
    }

    document.addEventListener("visibilitychange", function () {
        if (!handlers) return;
        if (document.hidden) clearWatch();
        else watch();
    });

    return { start: start, stop: stop, distance: distance, locate: locate };
})();

if (typeof module !== "undefined") module.exports = Geo;
