"""Which language did the caller speak? Judged from their words, not from the phone line's tag.

Twilio's speech-to-text often tags clear Hindi as Spanish or French, so we check the text ourselves:
the writing system decides first; languages that share one (Hindi/Marathi, Arabic/Urdu, and the
Latin-script ones) are separated by a small model trained on real speech transcripts
(Google FLEURS and Amazon MASSIVE, both CC BY 4.0; see scripts/train_langid.py)."""
from __future__ import annotations
import json, math, os, re, unicodedata

_M = json.load(open(os.path.join(os.path.dirname(__file__), "langid.json"), encoding="utf-8"))
_SCRIPTS = {"devanagari": r"[\u0900-\u097f]", "arabic": r"[\u0600-\u06ff]", "latin": r"[A-Za-z\u00c0-\u024f\u1e00-\u1eff]",
            "ta": r"[\u0b80-\u0bff]", "te": r"[\u0c00-\u0c7f]", "kn": r"[\u0c80-\u0cff]", "ml": r"[\u0d00-\u0d7f]",
            "bn": r"[\u0980-\u09ff]", "gu": r"[\u0a80-\u0aff]", "pa": r"[\u0a00-\u0a7f]", "th": r"[\u0e00-\u0e7f]",
            "ko": r"[\uac00-\ud7af]", "ja": r"[\u3040-\u30ff]", "zh": r"[\u4e00-\u9fff]", "ru": r"[\u0400-\u04ff]"}


def detect(text: str) -> tuple[str | None, float]:
    """(language, confidence 0-1). (None, 0) when there is too little to judge."""
    text = unicodedata.normalize("NFC", text)
    n = {s: len(re.findall(p, text)) for s, p in _SCRIPTS.items()}
    if n["ja"]:
        return "ja", 1.0
    # Hinglish: English words inside an Indian sentence don't make it English
    native = {s: c for s, c in n.items() if s != "latin" and c}
    main = max(native, key=native.get) if native else "latin"
    total = sum(n.values())
    if not total:
        return None, 0.0
    if main != "latin":   # "My name is Rahul शर्मा" is English with one name in another script
        w = text.split()
        if 3 * sum(bool(re.search(_SCRIPTS[main], x)) for x in w) < sum(bool(re.search(_SCRIPTS["latin"], x)) for x in w):
            main = "latin"
    if main not in _M:
        return main, round(n[main] / max(1, total - n["latin"]), 2) if main != "zh" else 1.0
    t = re.sub(r"[^\w\s'\u0900-\u097f]|[\d_]", " ", text.lower())
    words = [w for w in t.split() if main == "latin" or re.search(_SCRIPTS[main], w)]
    m = _M[main]
    score = list(m["bias"])
    grams = set()
    for w in words:
        w = f" {w} "
        for k in range(1, 5):
            grams.update(w[i:i + k] for i in range(max(1, len(w) - k + 1)))
    for g in grams:
        for i, x in enumerate(m["w"].get(g, ())):
            score[i] += x
    top = max(score)
    p = [math.exp(s - top) for s in score]
    i = score.index(top)
    return m["langs"][i], round(p[i] / sum(p), 2)


def size(text: str) -> int:
    """Rough number of words (Japanese, Chinese and Thai don't use spaces)."""
    cjk = len(re.findall(r"[\u3040-\u30ff\u4e00-\u9fff\u0e00-\u0e7f]", text))
    return len(text.split()) if cjk < 4 else cjk // 2
