/* 畫面與流程：把 Api、ZooMap、Camera / ZooCamera、Voice 串起來，並支援方案 A / 方案 B 一鍵切換。 */
(function () {
    "use strict";

    const $ = function (id) { return document.getElementById(id); };
    const el = Dom.el;

    function getUserId() {
        try {
            let id = localStorage.getItem("zoo_user_id");
            if (!id) {
                id = "u-" + Math.random().toString(36).slice(2, 10);
                localStorage.setItem("zoo_user_id", id);
            }
            return id;
        } catch (err) {
            return "u-" + Math.random().toString(36).slice(2, 10);
        }
    }

    function getSavedScheme() {
        try {
            return localStorage.getItem("zoo_vision_scheme") === "gemini" ? "gemini" : "onnx";
        } catch (err) {
            return "onnx";
        }
    }

    const state = {
        userId: getUserId(),
        scheme: getSavedScheme(), // "onnx" (方案 A) | "gemini" (方案 B)
        map: null,                // /api/route/map
        profile: null,            // /api/profile/{id}
        recommendation: null,
        plan: null,
        selected: null,           // 地圖上選取的動物 id
        currentAnimal: null,      // 聊天帶入的地圖動物 id（6 種）
        currentSpecies: null,     // 聊天帶入的方案 A 物種 { key, name, locations }（261 種）
    };

    // ---------- 小工具 ----------
    let statusTimer = null;
    function setStatus(message, isError) {
        const box = $("status");
        box.textContent = message || "";
        box.className = "status" + (isError ? " error" : "");
        clearTimeout(statusTimer);
        if (message) statusTimer = setTimeout(function () { box.textContent = ""; }, isError ? 6000 : 3000);
    }

    async function guarded(button, fn) {
        if (button) button.disabled = true;
        try {
            await fn();
        } catch (err) {
            setStatus(err.message, true);
        } finally {
            if (button) button.disabled = false;
        }
    }

    let queue = Promise.resolve();
    function enqueue(fn) {
        queue = queue.then(fn).catch(function (err) { setStatus(err.message, true); });
        return queue;
    }

    function animalName(id) {
        if (!state.map) return id;
        const found = state.map.animals.find(function (a) { return a.id === id; });
        return found ? found.name : id;
    }

    function invalidateSuggestions() {
        state.recommendation = null;
        state.plan = null;
    }

    // ---------- 雙方案頁籤切換 ----------
    function stopLiveCamera() {
        if (ZooCamera.isRunning()) {
            ZooCamera.stop($("camera-video"));
            $("camera-btn").textContent = "📷 開啟即時辨識";
        }
    }

    function setScheme(scheme) {
        state.scheme = scheme === "gemini" ? "gemini" : "onnx";
        try { localStorage.setItem("zoo_vision_scheme", state.scheme); } catch (err) { /* ignore */ }
        if (state.scheme !== "onnx") stopLiveCamera();

        const isA = state.scheme === "onnx";
        $("tab-scheme-a").setAttribute("aria-selected", isA ? "true" : "false");
        $("tab-scheme-b").setAttribute("aria-selected", isA ? "false" : "true");
        $("panel-scheme-a").hidden = !isA;
        $("panel-scheme-b").hidden = isA;
    }

    $("tab-scheme-a").addEventListener("click", function () { setScheme("onnx"); });
    $("tab-scheme-b").addEventListener("click", function () { setScheme("gemini"); });

    // ---------- 行程 ----------
    function renderTrip() {
        const profile = state.profile;
        $("time-input").value = profile.remaining_time;
        const here = state.map.zones[profile.current_location];
        $("location-label").textContent = here ? here.name : profile.current_location;
        $("visited-count").textContent = profile.visited.length;
        $("animal-total").textContent = state.map.animals.length;

        const box = Dom.clear($("interest-chips"));
        Object.keys(state.map.tags).forEach(function (tag) {
            const on = (profile.interests[tag] || 0) > 0;
            box.appendChild(el("button", {
                type: "button",
                class: "chip",
                "aria-pressed": on ? "true" : "false",
                text: state.map.tags[tag],
                onclick: function () { toggleInterest(tag); },
            }));
        });
    }

    function saveProfile(patch) {
        return enqueue(async function () {
            const merged = Object.assign({}, state.profile, patch);
            state.profile = await Api.saveProfile(state.userId, {
                current_location: merged.current_location,
                remaining_time: merged.remaining_time,
                interests: merged.interests,
                visited: merged.visited,
            });
            invalidateSuggestions();
            renderAll();
        });
    }

    function toggleInterest(tag) {
        const interests = Object.assign({}, state.profile.interests);
        if ((interests[tag] || 0) > 0) delete interests[tag];
        else interests[tag] = 0.9;
        saveProfile({ interests: interests });
    }

    $("time-input").addEventListener("change", function (event) {
        if (!state.profile) return;
        const minutes = Math.max(0, Math.min(1440, parseInt(event.target.value, 10) || 0));
        saveProfile({ remaining_time: minutes });
    });

    $("reset-btn").addEventListener("click", function () {
        if (!state.profile) return;
        state.currentAnimal = null;
        state.currentSpecies = null;
        state.selected = null;
        saveProfile({ visited: [], current_location: "entrance" }).then(function () {
            setStatus("已清除參觀紀錄，剩餘時間請依需要自行調整");
        });
    });

    async function visit(animalId) {
        await enqueue(async function () {
            state.profile = await Api.visit(state.userId, animalId);
            state.currentAnimal = animalId;
            state.selected = animalId;
            invalidateSuggestions();
            $("vision-result").dataset.activeKey = "";
            renderAll();
            setStatus("已標記「" + animalName(animalId) + "」為已參觀，剩餘 " + state.profile.remaining_time + " 分鐘");
        });
    }

    // ---------- 推薦與路線 ----------
    function visitButton(animalId) {
        return el("button", {
            type: "button",
            text: "我到了，標記為已參觀",
            onclick: function (event) { guarded(event.currentTarget, function () { return visit(animalId); }); },
        });
    }

    function renderReco() {
        const box = Dom.clear($("reco-result"));

        if (state.plan) {
            const plan = state.plan;
            if (!plan.route.length) {
                box.textContent = "目前沒有可以安排的展區（可能已經逛完，或剩餘時間不足）。";
                return;
            }
            box.append(
                el("h3", { text: "🗺️ 建議路線" }),
                el("ol", {}, plan.stops.map(function (s) {
                    return el("li", { text: s.name + "：步行約 " + s.walk_minutes + " 分鐘（" + s.distance + " 公尺），參觀 " + s.visit_time + " 分鐘" });
                })),
                el("div", { class: "meta", text: "預估共 " + plan.estimated_time + " 分鐘，約 " + plan.total_distance + " 公尺" })
            );
            return;
        }

        const rec = state.recommendation;
        if (!rec) {
            box.textContent = "按下按鈕，讓導覽員幫你決定下一站。";
            return;
        }
        if (!rec.recommendation) {
            box.textContent = rec.message || "目前沒有可以推薦的展區。";
            return;
        }
        box.append(
            el("h3", { text: "🎯 推薦前往：" + rec.name }),
            el("div", { text: "匹配分數：" + rec.score }),
            el("ul", {}, rec.reason.map(function (r) { return el("li", { text: r }); }))
        );
        if (rec.alternatives.length) {
            box.append(el("div", {
                class: "meta",
                text: "其他選擇：" + rec.alternatives.map(function (a) { return a.name + "（" + a.score + "）"; }).join("、"),
            }));
        }
        box.append(el("div", { class: "actions" }, [visitButton(rec.recommendation)]));
    }

    $("recommend-btn").addEventListener("click", function (event) {
        if (!state.map) return;
        guarded(event.currentTarget, async function () {
            const rec = await Api.recommend(state.userId);
            state.recommendation = rec;
            state.plan = null;
            if (rec.recommendation) state.selected = rec.recommendation;
            renderReco();
            renderMap();
            renderDetail();
        });
    });

    $("route-btn").addEventListener("click", function (event) {
        if (!state.map) return;
        guarded(event.currentTarget, async function () {
            state.plan = await Api.planRoute(state.userId);
            state.recommendation = null;
            renderReco();
            renderMap();
        });
    });

    // ---------- 地圖與動物簡介 ----------
    function renderMap() {
        ZooMap.render($("map-wrap"), state.map, {
            location: state.profile.current_location,
            visited: state.profile.visited,
            recommended: state.recommendation ? state.recommendation.recommendation : null,
            selected: state.selected,
            routeIds: state.plan ? state.plan.route : [],
        }, selectAnimal);
    }

    function selectAnimal(animalId) {
        state.selected = animalId;
        renderDetail();
        renderMap();
    }

    function renderDetail() {
        const box = Dom.clear($("animal-detail"));
        const animal = state.map.animals.find(function (a) { return a.id === state.selected; });
        if (!animal) {
            box.textContent = "點選地圖上的動物，可以看簡介。";
            return;
        }
        const visited = state.profile.visited.indexOf(animal.id) !== -1;
        const buttons = [el("button", {
            type: "button",
            class: "secondary",
            text: "問問牠",
            onclick: function () { askAboutMapAnimal(animal.id); },
        })];
        if (!visited) buttons.push(visitButton(animal.id));

        box.append(
            el("h3", { text: animal.name + (animal.english_name ? "（" + animal.english_name + "）" : "") + (visited ? " ✓" : "") }),
            el("div", { text: animal.description }),
            el("div", {}, animal.tags.map(function (t) { return el("span", { class: "tag", text: state.map.tags[t] || t }); })),
            el("div", { class: "meta", text: "建議參觀時間：" + animal.visit_time + " 分鐘" }),
            el("div", { class: "actions" }, buttons)
        );
    }

    // ---------- 方案 A：zoo_ai 261 種動物本地 ONNX 即時／單張辨識 ----------
    let onnxPreviewUrl = null;

    $("camera-btn").addEventListener("click", async function () {
        const video = $("camera-video");
        const btn = $("camera-btn");
        const out = $("vision-result");
        if (ZooCamera.isRunning()) {
            stopLiveCamera();
            return;
        }
        $("onnx-photo-preview").hidden = true;
        video.hidden = false;
        out.dataset.activeKey = "";
        out.textContent = "啟動相機中…";
        try {
            await ZooCamera.start(video, state.userId, renderOnnxVision);
            btn.textContent = "⏹ 停止辨識";
        } catch (err) {
            out.textContent = "無法開啟即時相機：" + err.message + "（若未使用 HTTPS，可改點旁邊的「拍照／選圖」）";
        }
    });

    $("onnx-photo-input").addEventListener("change", async function (event) {
        const file = event.target.files[0];
        event.target.value = "";
        if (!file) return;

        stopLiveCamera();
        $("camera-video").hidden = true;
        if (onnxPreviewUrl) URL.revokeObjectURL(onnxPreviewUrl);
        onnxPreviewUrl = URL.createObjectURL(file);
        const preview = $("onnx-photo-preview");
        preview.src = onnxPreviewUrl;
        preview.hidden = false;

        const out = $("vision-result");
        out.dataset.activeKey = "";
        out.textContent = "ONNX 模型辨識中…";
        try {
            const blob = await Camera.downscale(file, 480);
            const data = await Api.visionOnnx(state.userId, blob, file.name, true);
            renderOnnxVision(ZooCamera.formatSingle(data));
        } catch (err) {
            out.textContent = "辨識失敗：" + err.message;
        }
    });

    function renderOnnxVision(r) {
        const box = $("vision-result");
        if (r.error) {
            box.dataset.activeKey = "";
            box.textContent = "辨識錯誤：" + r.error;
            return;
        }
        if (!r.recognized || !r.best) {
            box.dataset.activeKey = "";
            Dom.clear(box);
            box.append(el("div", { text: "🔍 辨識中…請將鏡頭對準動物" }));
            if (r.candidates && r.candidates.length) {
                const hint = r.candidates.map(function (c) {
                    return c.name_zh + " " + Math.round(c.confidence * 100) + "%";
                }).join("、");
                box.append(el("div", { class: "meta", text: "可能是：" + hint }));
            }
            return;
        }

        const b = r.best;
        const pct = (b.confidence * 100).toFixed(1) + "%";
        const mappedId = b.mapped_animal_id || (r.raw && r.raw.mapped_animal_id) || null;
        const visited = mappedId && state.profile && state.profile.visited.indexOf(mappedId) !== -1;
        const stateSignature = b.key + "|" + (visited ? "1" : "0");

        // 連續串流時若為同一物種，只更新標題信心度文字，不重建按鈕，確保手機點擊穩定
        if (box.dataset.activeKey === stateSignature) {
            const titleEl = document.getElementById("onnx-result-title");
            if (titleEl) titleEl.textContent = "✅ " + b.name_zh + "（" + pct + "）";
            return;
        }

        box.dataset.activeKey = stateSignature;
        Dom.clear(box);
        const sciLine = b.scientific_name + (b.name_en ? " · " + b.name_en : "");
        const locLine = "📍 館區：" + ((b.locations && b.locations.length) ? b.locations.join("、") : "園區展區");

        box.append(
            el("h3", { id: "onnx-result-title", text: "✅ " + b.name_zh + "（" + pct + "）" }),
            el("div", { class: "meta", text: sciLine }),
            el("div", { text: locLine })
        );
        if (b.conservation) {
            box.append(el("div", { class: "meta", text: "保育等級：" + b.conservation }));
        }

        const actions = [
            el("button", {
                type: "button",
                class: "secondary",
                text: "💬 問問牠",
                onclick: function () {
                    stopLiveCamera();
                    askAboutSpecies(b, mappedId);
                },
            }),
        ];
        if (mappedId && state.profile && !visited) {
            actions.push(visitButton(mappedId));
        }
        box.append(el("div", { class: "actions" }, actions));

        if (mappedId && state.map) {
            state.selected = mappedId;
            renderDetail();
            renderMap();
        }
    }

    // ---------- 方案 B：Gemini 多模態單張拍照導覽 ----------
    let geminiPreviewUrl = null;
    $("photo-input").addEventListener("change", async function (event) {
        const file = event.target.files[0];
        event.target.value = "";
        if (!file || !state.map) return;

        if (geminiPreviewUrl) URL.revokeObjectURL(geminiPreviewUrl);
        geminiPreviewUrl = URL.createObjectURL(file);
        const preview = $("photo-preview");
        preview.src = geminiPreviewUrl;
        preview.hidden = false;

        const box = $("gemini-vision-result");
        box.textContent = "Gemini 辨識中…";
        try {
            const blob = await Camera.downscale(file);
            renderGeminiVision(await Api.visionGemini(state.userId, blob, file.name));
        } catch (err) {
            box.textContent = "辨識失敗：" + err.message;
        }
    });

    function renderGeminiVision(result) {
        const box = Dom.clear($("gemini-vision-result"));
        if (!result.animal) {
            box.textContent = result.mode === "offline"
                ? "目前是離線模式，方案 B 只能依檔名判斷動物（例如 tiger.jpg）。設定 GEMINI_API_KEY 後可用雲端多模態辨識，或切換至「方案 A」使用本地 ONNX 辨識 261 種動物。"
                : "認不出這是導覽地圖上的哪一種動物，換個角度拍一次，或切換至「方案 A」辨識園區全部 261 種動物吧！";
            return;
        }
        state.currentAnimal = result.animal;
        state.currentSpecies = null;
        state.selected = result.animal;
        box.append(
            el("h3", { text: "辨識結果：" + result.name }),
            el("div", { text: "信心度 " + Math.round(result.confidence * 100) + "%" + (result.mode === "offline" ? "（離線模式，依檔名判斷）" : "（Gemini 多模態）") })
        );
        const actions = [el("button", { type: "button", class: "secondary", text: "問問牠", onclick: function () { askAboutMapAnimal(result.animal); } })];
        if (state.profile.visited.indexOf(result.animal) === -1) actions.push(visitButton(result.animal));
        box.append(el("div", { class: "actions" }, actions));
        renderChatContext();
        renderDetail();
        renderMap();
    }

    // ---------- 問答 ----------
    function addBubble(kind, text) {
        const log = $("chat-log");
        const bubble = el("div", { class: "bubble " + kind, text: text });
        log.appendChild(bubble);
        log.scrollTop = log.scrollHeight;
        return bubble;
    }

    function renderChatContext() {
        const line = $("chat-context");
        Dom.clear(line);
        if (!state.currentSpecies && !state.currentAnimal) {
            line.hidden = true;
            return;
        }
        line.hidden = false;
        let label = "";
        if (state.currentSpecies) {
            const loc = (state.currentSpecies.locations && state.currentSpecies.locations.length)
                ? "（" + state.currentSpecies.locations.join("、") + "）"
                : "";
            label = state.currentSpecies.name + loc;
        } else {
            label = animalName(state.currentAnimal);
        }
        line.append(
            "目前聊的動物：" + label + "　",
            el("button", {
                type: "button",
                class: "secondary",
                text: "清除",
                onclick: function () {
                    state.currentAnimal = null;
                    state.currentSpecies = null;
                    renderChatContext();
                },
            })
        );
    }

    function focusChatInput(name) {
        const input = $("chat-input");
        input.placeholder = "問問" + name + "的故事、食性或習性…";
        input.scrollIntoView({ behavior: "smooth", block: "center" });
        input.focus();
    }

    function askAboutMapAnimal(animalId) {
        state.currentAnimal = animalId;
        state.currentSpecies = null;
        renderChatContext();
        focusChatInput(animalName(animalId));
    }

    function askAboutSpecies(speciesObj, mappedId) {
        state.currentSpecies = {
            key: speciesObj.key,
            name: speciesObj.name_zh,
            locations: speciesObj.locations || [],
        };
        state.currentAnimal = mappedId || null;
        renderChatContext();
        focusChatInput(speciesObj.name_zh);
    }

    $("chat-form").addEventListener("submit", async function (event) {
        event.preventDefault();
        const input = $("chat-input");
        const text = input.value.trim();
        if (!text) return;
        input.value = "";
        addBubble("me", text);
        const pending = addBubble("bot pending", "思考中…");
        $("send-btn").disabled = true;
        try {
            const speciesKey = state.currentSpecies ? state.currentSpecies.key : null;
            const res = await Api.chat(state.userId, text, state.currentAnimal, speciesKey);
            pending.className = "bubble bot";
            pending.textContent = res.reply;
            Mode.check();   // AI 可能剛失敗或剛恢復，立即更新標示
            if (res.animal) {
                state.currentAnimal = res.animal;
                state.currentSpecies = null;
                renderChatContext();
            } else if (res.species) {
                state.currentSpecies = {
                    key: res.species.key,
                    name: res.species.name_zh,
                    locations: res.species.locations || [],
                };
                renderChatContext();
            }
            if ($("speak-toggle").checked) Voice.speak(res.reply);
        } catch (err) {
            pending.className = "bubble bot";
            pending.textContent = "抱歉，出了點問題：" + err.message;
            Mode.check();
        } finally {
            $("send-btn").disabled = false;
            input.focus();
        }
    });

    // ---------- 語音 ----------
    let listening = null;
    const mic = $("mic-btn");
    if (!Voice.canListen()) mic.hidden = true;
    if (!Voice.canSpeak()) $("speak-toggle").parentElement.hidden = true;

    function setRecording(on) {
        mic.classList.toggle("recording", on);
        mic.setAttribute("aria-pressed", on ? "true" : "false");
    }

    mic.addEventListener("click", function () {
        if (listening) {
            listening.stop();
            return;
        }
        setRecording(true);
        setStatus("聆聽中…說完後再按一次麥克風");
        try {
            listening = Voice.listen({
                onText: function (text) {
                    $("chat-input").value = text;
                    $("send-btn").click();
                },
                onEnd: function () {
                    listening = null;
                    setRecording(false);
                },
                onError: function (message) { setStatus(message, true); },
            });
        } catch (err) {
            listening = null;
            setRecording(false);
            setStatus("無法啟動語音輸入", true);
        }
    });

    $("speak-toggle").addEventListener("change", function (event) {
        if (!event.target.checked) Voice.stopSpeaking();
    });

    // ---------- 啟動 ----------
    function renderAll() {
        renderTrip();
        renderReco();
        renderMap();
        renderDetail();
        renderChatContext();
    }

    // ---------- 資料收集同意 ----------
    let recordSession = null;     // 本次開啟網頁的紀錄資料夾，只放在記憶體
    let creatingSession = false;
    let gpsZone = null;           // GPS 最後判定的展區

    function renderConsentState() {
        const consent = Consent.get();
        const data = !consent.data ? "未開啟" : (recordSession ? "記錄中" : "等待伺服器連線");
        $("consent-state").textContent = "資料紀錄：" + data + "　｜　GPS 定位：" + (consent.gps ? "已開啟" : "未開啟");
    }

    async function syncRecording() {
        const wanted = Consent.get().data;
        Api.setPrivacy(wanted, recordSession);
        renderConsentState();
        if (!wanted || recordSession || creatingSession) return;
        creatingSession = true;
        try {
            recordSession = (await Api.createRecordSession()).session;
        } catch (err) {
            setStatus("暫時無法開始紀錄：" + err.message, true);
        } finally {
            creatingSession = false;
        }
        // 等待期間使用者可能已經取消同意
        Api.setPrivacy(Consent.get().data, recordSession);
        renderConsentState();
    }

    // ---------- GPS 定位 ----------
    function showGps(text) {
        const line = $("gps-line");
        line.textContent = text;
        line.hidden = !text;
    }

    function onPosition(point, accuracy) {
        if (!state.map || !state.profile) return;
        const found = Geo.locate(state.map.geo, point, accuracy);
        if (!found) return;
        const error = "（誤差約 " + Math.round(accuracy) + " 公尺）";
        if (!found.inZoo) {
            showGps("📡 您目前不在動物園範圍內" + error);
            return;
        }
        showGps("📡 最近的展區：" + animalName(found.id) + "，約 " + Math.round(found.meters) + " 公尺" + error);
        // 只有走到「新的」展區旁才更新，避免蓋掉使用者手動打卡的位置
        if (found.near && found.id !== gpsZone) {
            gpsZone = found.id;
            if (state.profile.current_location !== found.id) saveProfile({ current_location: found.id });
        }
    }

    function applyGps(on) {
        if (!on) {
            Geo.stop();
            gpsZone = null;
            showGps("");
            return;
        }
        showGps("📡 定位中…");
        Geo.start({ onPosition: onPosition, onError: function (message) { showGps("📡 " + message); } });
    }

    let gpsOn = false;
    function onConsentChange(consent) {
        syncRecording();
        if (consent.gps !== gpsOn) {
            gpsOn = consent.gps;
            applyGps(gpsOn);
        }
    }

    // ---------- 在線／離線模式 ----------
    let loading = false;
    function onModeChange(mode) {
        const badge = $("mode-badge");
        badge.textContent = mode.label;
        badge.className = "badge " + (mode.ok ? "ok" : "warn");
        badge.title = mode.detail;
        if (mode.code === "no-network" || mode.code === "no-server") return;
        if (!state.map) loadData();   // 開頁時沒連上，恢復後自動載入
        syncRecording();
    }

    async function loadData() {
        if (loading) return;
        loading = true;
        const onnxBadge = $("onnx-badge");
        onnxBadge.hidden = false;
        try {
            const results = await Promise.all([
                Api.getMap(),
                Api.getProfile(state.userId),
                Api.visionStatus().catch(function () { return { model_loaded: false }; }),
            ]);
            state.map = results[0];
            state.profile = results[1];
            const onnxStatus = results[2];

            if (onnxStatus && onnxStatus.model_loaded) {
                onnxBadge.textContent = "方案 A：ONNX " + onnxStatus.num_classes + " 種就緒";
                onnxBadge.className = "badge ok";
                onnxBadge.title = "本地 ConvNeXt-Tiny ONNX 模型已載入，無需 API Key 即可辨識";
            } else {
                onnxBadge.textContent = "方案 A：ONNX 未載入";
                onnxBadge.className = "badge warn";
                onnxBadge.title = (onnxStatus && onnxStatus.error) || "請安裝 onnxruntime 並確認模型檔案存在";
            }

            renderAll();
        } catch (err) {
            onnxBadge.hidden = true;
            setStatus(err.message, true);
        } finally {
            loading = false;
        }
    }

    setScheme(state.scheme);
    Consent.start(onConsentChange);
    Mode.start(onModeChange);
})();
