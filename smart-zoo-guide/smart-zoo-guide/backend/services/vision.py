"""動物影像辨識服務：同時支援兩種獨立方案。

- 方案 A（212325d · zoo_ai 本地即時辨識）：
  使用 ConvNeXt-Tiny INT8 ONNX 模型（backend/models/zoo_classifier.onnx），
  離線辨識臺北市立動物園 261 種動物，回傳 top-5、館區、學名與保育等級。
- 方案 B（215b829 · Gemini 多模態拍照導覽）：
  單張高畫質縮圖上傳至 Gemini 多模態辨識園區導覽地圖動物；未設定 API Key 時退回檔名提示。
"""
import io
import json
import os
import threading
from typing import Dict, List, Optional

from PIL import Image, ImageOps, UnidentifiedImageError

from backend import config
from backend.agent.tools import find_animal_in_text
from backend.services import llm

MODEL_DIR = os.path.join(config.BACKEND_DIR, "models")
MODEL_PATH = os.path.join(MODEL_DIR, "zoo_classifier.onnx")
LABELS_PATH = os.path.join(MODEL_DIR, "labels.json")
CONFIG_PATH = os.path.join(MODEL_DIR, "model_config.json")

ZOO_AI_DATA_DIR = os.path.join(config.BASE_DIR, "zoo_ai", "data")
SPECIES_JSON_PATH = os.path.join(ZOO_AI_DATA_DIR, "species.json")
TAIPEI_ZOO_RAW_PATH = os.path.join(ZOO_AI_DATA_DIR, "raw", "taipei_zoo_animals_raw.json")

# 方案 A：最高機率低於此門檻時視為「無法確定」（畫面中可能無動物或角度不佳）
CONFIDENCE_THRESHOLD = float(os.getenv("VISION_CONFIDENCE_THRESHOLD", "0.45"))

# 方案 A 物種 key 對應到園區導覽地圖（animals.json）展區代號，讓兩套系統可連動打卡
ONNX_KEY_TO_MAP_ANIMAL: Dict[str, str] = {
    "Panthera_tigris": "tiger",
    "Ailuropoda_melanoleuca": "panda",
    "Macaca_cyclopis": "monkey",
    "Panthera_leo": "lion",
    "Loxodonta_africana": "elephant",
    "Elephas_maximus": "elephant",
    "Aptenodytes_patagonicus": "penguin",
    "Spheniscus_demersus": "penguin",
}


class InvalidImage(ValueError):
    """上傳的檔案不是可讀取的圖片。"""


# =====================================================================
# 方案 A：zoo_ai 本地 ONNX Runtime 物種辨識（261 種臺北市立動物園物種）
# =====================================================================
class ZooVisionClassifier:
    def __init__(
        self,
        model_path: str = MODEL_PATH,
        labels_path: str = LABELS_PATH,
        config_path: str = CONFIG_PATH,
    ):
        import numpy as np
        import onnxruntime as ort

        with open(labels_path, encoding="utf-8") as f:
            self.labels: List[Dict] = json.load(f)
        with open(config_path, encoding="utf-8") as f:
            cfg = json.load(f)
        self.size = int(cfg["input_size"])
        self.mean = np.array(cfg["mean"], dtype=np.float32).reshape(3, 1, 1)
        self.std = np.array(cfg["std"], dtype=np.float32).reshape(3, 1, 1)

        providers = [
            p for p in ("CUDAExecutionProvider", "CPUExecutionProvider")
            if p in ort.get_available_providers()
        ]
        opts = ort.SessionOptions()
        opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        self.session = ort.InferenceSession(model_path, sess_options=opts, providers=providers)
        self.input_name = self.session.get_inputs()[0].name

    def preprocess(self, img: Image.Image):
        import numpy as np

        img = ImageOps.exif_transpose(img).convert("RGB")
        # 短邊縮放後中央裁切（與訓練時的評估轉換一致，crop_pct=0.95）
        scale = self.size / 0.95 / min(img.size)
        img = img.resize(
            (max(self.size, round(img.width * scale)), max(self.size, round(img.height * scale))),
            Image.BICUBIC,
        )
        left = (img.width - self.size) // 2
        top = (img.height - self.size) // 2
        img = img.crop((left, top, left + self.size, top + self.size))
        x = np.asarray(img, dtype=np.float32).transpose(2, 0, 1) / 255.0
        return ((x - self.mean) / self.std)[None]

    def predict(self, image_bytes: bytes, top_k: int = 5) -> Dict:
        import numpy as np

        try:
            img = Image.open(io.BytesIO(image_bytes))
            img.load()
        except (UnidentifiedImageError, OSError) as exc:
            raise InvalidImage("無法讀取圖片，請確認檔案格式（JPG、PNG 等）") from exc

        logits = self.session.run(None, {self.input_name: self.preprocess(img)})[0][0]
        e = np.exp(logits - logits.max())
        probs = e / e.sum()
        idx = np.argsort(-probs)[:top_k]
        top = [self._label_out(int(i), float(probs[i])) for i in idx]
        best = top[0]
        recognized = best["confidence"] >= CONFIDENCE_THRESHOLD
        mapped_id = ONNX_KEY_TO_MAP_ANIMAL.get(best["key"]) if recognized else None
        return {
            "scheme": "onnx",
            "recognized": recognized,
            "threshold": CONFIDENCE_THRESHOLD,
            "animal": best["key"],
            "name": best["name_zh"],
            "confidence": round(best["confidence"], 4),
            "mapped_animal_id": mapped_id,
            "top_k": top,
        }

    def _label_out(self, i: int, p: float) -> Dict:
        lab = self.labels[i]
        return {
            "key": lab["key"],
            "name_zh": lab["name_zh"],
            "name_en": lab.get("name_en", ""),
            "scientific_name": lab["scientific_name"],
            "locations": lab.get("locations", []),
            "conservation": lab.get("conservation", ""),
            "mapped_animal_id": ONNX_KEY_TO_MAP_ANIMAL.get(lab["key"]),
            "confidence": round(p, 4),
        }


_classifier: Optional[ZooVisionClassifier] = None
_classifier_lock = threading.Lock()


def model_available() -> bool:
    return os.path.exists(MODEL_PATH) and os.path.exists(LABELS_PATH) and os.path.exists(CONFIG_PATH)


def get_classifier() -> ZooVisionClassifier:
    """延遲載入（第一次請求時才載入模型），並確保只載入一次。"""
    global _classifier
    if _classifier is None:
        with _classifier_lock:
            if _classifier is None:
                if not model_available():
                    raise FileNotFoundError(
                        f"找不到模型 {MODEL_PATH}，請確認 backend/models/zoo_classifier.onnx 是否存在"
                    )
                _classifier = ZooVisionClassifier()
    return _classifier


# =====================================================================
# 方案 A 延伸：臺北市立動物園開放資料知識查詢（供 261 種動物問答連動）
# =====================================================================
_species_kb: Optional[Dict[str, Dict]] = None
_species_kb_lock = threading.Lock()


def _clean_field(value: object) -> str:
    return " ".join(str(value or "").replace("\r", "\n").split()).strip()


def _load_species_kb() -> Dict[str, Dict]:
    global _species_kb
    if _species_kb is not None:
        return _species_kb
    with _species_kb_lock:
        if _species_kb is not None:
            return _species_kb
        kb: Dict[str, Dict] = {}
        if not os.path.exists(LABELS_PATH):
            _species_kb = kb
            return kb

        with open(LABELS_PATH, encoding="utf-8") as f:
            labels = json.load(f)

        raw_by_id: Dict[int, dict] = {}
        if os.path.exists(TAIPEI_ZOO_RAW_PATH):
            try:
                with open(TAIPEI_ZOO_RAW_PATH, encoding="utf-8") as f:
                    raw_items = json.load(f).get("result", {}).get("results", [])
                for r in raw_items:
                    if str(r.get("_id", "")).isdigit():
                        raw_by_id[int(r["_id"])] = r
            except OSError:
                raw_by_id = {}

        record_ids_by_key: Dict[str, List[int]] = {}
        if os.path.exists(SPECIES_JSON_PATH):
            try:
                with open(SPECIES_JSON_PATH, encoding="utf-8") as f:
                    for c in json.load(f).get("classes", []):
                        record_ids_by_key[c["key"]] = c.get("zoo_record_ids", [])
            except OSError:
                record_ids_by_key = {}

        for lab in labels:
            key = lab["key"]
            chunks: List[str] = []
            loc_text = "、".join(lab.get("locations") or []) or "園區展區"
            header = f"{lab['name_zh']}（學名：{lab['scientific_name']}"
            if lab.get("name_en"):
                header += f"，英文：{lab['name_en']}"
            header += f"），位於臺北市立動物園「{loc_text}」。"
            if lab.get("conservation"):
                header += f"保育等級：{lab['conservation']}。"
            chunks.append(header)

            rec_ids = record_ids_by_key.get(key, [])
            rec = next((raw_by_id[rid] for rid in rec_ids if rid in raw_by_id), None)
            if rec:
                fields = [
                    ("形態特徵", rec.get("a_feature")),
                    ("生態習性", rec.get("a_behavior")),
                    ("食性", rec.get("a_diet")),
                    ("棲地與分布", "；".join(x for x in [_clean_field(rec.get("a_habitat")), _clean_field(rec.get("a_distribution"))] if x)),
                    ("保育危機", rec.get("a_crisis")),
                    ("園區解說", rec.get("a_interpretation")),
                ]
                for title, val in fields:
                    cleaned = _clean_field(val)
                    if cleaned:
                        chunks.append(f"【{lab['name_zh']}・{title}】{cleaned}")

            aliases = list({lab["name_zh"], *(lab.get("names_zh") or [])})
            kb[key] = {
                "key": key,
                "name_zh": lab["name_zh"],
                "name_en": lab.get("name_en", ""),
                "scientific_name": lab["scientific_name"],
                "locations": lab.get("locations", []),
                "conservation": lab.get("conservation", ""),
                "aliases": [a for a in aliases if len(a) >= 2],
                "chunks": chunks,
            }

        _species_kb = kb
        return kb


def get_species_profile(species_key: Optional[str]) -> Optional[Dict]:
    if not species_key:
        return None
    return _load_species_kb().get(species_key)


def find_species_in_text(text: str) -> Optional[str]:
    """從使用者提問中比對 261 種臺北市立動物園物種名稱（優先比對較長名稱避免誤判）。"""
    if not text:
        return None
    kb = _load_species_kb()
    candidates = []
    for key, info in kb.items():
        for alias in info["aliases"]:
            if alias in text:
                candidates.append((len(alias), key))
    if not candidates:
        return None
    candidates.sort(reverse=True)
    return candidates[0][1]


# =====================================================================
# 方案 B：Gemini 多模態單張拍照辨識 ＋ 離線檔名備援（215b829）
# =====================================================================
def prepare_image(data: bytes) -> bytes:
    """驗證、轉成 RGB JPEG，並把最長邊縮到 MAX_IMAGE_SIDE 以內。"""
    try:
        image = Image.open(io.BytesIO(data))
        image.load()
    except (UnidentifiedImageError, OSError) as exc:
        raise InvalidImage("無法讀取圖片，請確認檔案格式（JPG、PNG 等）") from exc

    image = ImageOps.exif_transpose(image).convert("RGB")
    image.thumbnail((config.MAX_IMAGE_SIDE, config.MAX_IMAGE_SIDE))
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=85)
    return buffer.getvalue()


def _build_prompt(animals: Dict[str, dict]) -> str:
    listing = "\n".join(
        f'- {aid}: {info["name"]}（{info.get("english_name", "")}）'
        for aid, info in animals.items()
    )
    return (
        "你是動物園的影像辨識助手。請判斷這張照片中的主要動物是下列哪一種，只能從清單中選擇：\n"
        f"{listing}\n"
        "如果照片中沒有動物，或不是清單中的任何一種，animal 請填 \"unknown\"。\n"
        "請只回傳 JSON：{\"animal\": \"<id 或 unknown>\", \"confidence\": <0 到 1 的數字>}"
    )


def _parse_result(raw: str, animals: Dict[str, dict]) -> dict:
    """解析模型回傳的 JSON，並驗證 id 與信心度。"""
    text = raw.strip()
    if text.startswith("```"):
        text = text.strip("`")
        text = text[4:] if text.lower().startswith("json") else text
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return {"animal": None, "confidence": 0.0}

    animal = data.get("animal")
    try:
        confidence = float(data.get("confidence", 0))
    except (TypeError, ValueError):
        confidence = 0.0
    confidence = max(0.0, min(1.0, confidence))
    if animal not in animals:
        return {"animal": None, "confidence": 0.0}
    return {"animal": animal, "confidence": round(confidence, 2)}


def recognize(image_bytes: bytes, filename: Optional[str], animals: Dict[str, dict]) -> dict:
    """方案 B 回傳 {"scheme": "gemini", "animal": id|None, "name": str|None, "confidence": float, "mode": "gemini"|"offline"}。"""
    jpeg = prepare_image(image_bytes)  # 無論哪種模式都先驗證圖片

    if llm.is_available():
        from google.genai import types

        raw = llm.generate_with_parts(
            _build_prompt(animals),
            [types.Part.from_bytes(data=jpeg, mime_type="image/jpeg")],
            json_output=True,
        )
        result = _parse_result(raw, animals)
        mode = "gemini"
    else:
        hinted = find_animal_in_text(filename or "", animals)
        result = {"animal": hinted, "confidence": 0.5 if hinted else 0.0}
        mode = "offline"

    animal_id = result["animal"]
    result["scheme"] = "gemini"
    result["name"] = animals[animal_id]["name"] if animal_id else None
    result["mode"] = mode
    return result
