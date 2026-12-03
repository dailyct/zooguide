/*
 * 資料收集與 GPS 定位同意。
 * 同意狀態只放在記憶體：每次開啟或重新整理網頁都會重新詢問，關掉網頁就失效。
 */
const Consent = (function () {
    "use strict";

    const state = { data: false, gps: false };
    let onChange = function () {};

    const $ = function (id) { return document.getElementById(id); };

    function apply(data, gps) {
        state.data = data;
        state.gps = gps;
        const dialog = $("consent-dialog");
        if (dialog.open) dialog.close();
        onChange({ data: data, gps: gps });
    }

    function ask() {
        const dialog = $("consent-dialog");
        $("consent-data").checked = state.data;
        $("consent-gps").checked = state.gps;
        if (!dialog.open) dialog.showModal();
    }

    function start(callback) {
        onChange = callback;
        $("consent-accept").addEventListener("click", function () {
            apply($("consent-data").checked, $("consent-gps").checked);
        });
        $("consent-decline").addEventListener("click", function () { apply(false, false); });
        // 按 Esc 關閉視為都不同意
        $("consent-dialog").addEventListener("cancel", function (event) {
            event.preventDefault();
            apply(false, false);
        });
        $("privacy-btn").addEventListener("click", ask);
        // 用「上一頁」回到快取的頁面時，也要重新詢問
        window.addEventListener("pageshow", function (event) {
            if (event.persisted) {
                apply(false, false);
                ask();
            }
        });
        ask();
    }

    return { start: start, get: function () { return { data: state.data, gps: state.gps }; } };
})();
