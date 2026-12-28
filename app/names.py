"""Is this the same person? "संजय Desai", "Sanjay Desai" and "Sanjay" sound the same, but are spelled differently."""
from __future__ import annotations
import re, unicodedata
from difflib import SequenceMatcher

from .speech import to_devanagari

_DEVA = dict(zip("कखगघङचछजझञटठडढणतथदधनपफबभमयरलळवशषसह", "k k g g n c c j j n t t d d n t t d d n p p b b m y r l l v s s s h".split()))
_TITLES = {"mr", "mrs", "ms", "miss", "dr", "shri", "smt", "ji", "जी", "श्री", "श्रीमती", "डॉ"}


def _sound(word: str) -> str:
    """The consonants of a name, the part speech recognition gets right: संजय and Sanjay are both "snjy"."""
    if re.search("[\u0900-\u097F]", word):
        s = "".join("n" if c in "ंँ" else "r" if c == "ृ" else _DEVA.get(c, "") for c in unicodedata.normalize("NFD", word))
    else:
        w = "".join(c for c in unicodedata.normalize("NFD", word.lower()) if not unicodedata.combining(c))
        if not re.fullmatch(r"[a-z'\-]+", w):
            return w                       # another script: compare as written
        w = re.sub(r"ph", "f", w.replace("ch", "C").replace("sh", "s").replace("x", "ks"))
        w = re.sub(r"(?<=[bdgjkptCc])h", "", w)
        w = w.translate(str.maketrans({"c": "k", "q": "k", "w": "v", "z": "j", "f": "p", "C": "c"}))
        s = re.sub(r"[^b-df-hj-np-tv-z]", "", w)
    s = re.sub(r"m(?=[pb])", "n", s)
    return re.sub(r"(.)\1+", r"\1", s)


def _words(name: str) -> list[str]:
    return [w for w in re.findall(r"[^\s.,]+", to_devanagari(name or "").lower()) if w not in _TITLES]


def _fits(a: str, b: str) -> bool:
    if a == b:
        return True
    x, y = _sound(a), _sound(b)
    return len(x) > 1 and len(y) > 1 and (x == y or (min(len(x), len(y)) > 2 and SequenceMatcher(None, x, y).ratio() >= .8))


def was_said(name: str, texts: list[str]) -> bool:
    """Did the caller say at least one word of this name? True when the sound can't be compared (other scripts, very short names)."""
    words = [w for w in _words(name) if len(_sound(w)) > 1 and re.fullmatch(r"[a-z\u00c0-\u024f\u0900-\u097f'\-]+", w)]
    heard = _words(re.sub(r"[?!।;:]", " ", " ".join(texts)))
    if not words or not all(re.search(r"[a-z\u00c0-\u024f\u0900-\u097f]", w) for w in heard if not w.isdigit()):
        return True
    return any(_fits(w, h) for w in words for h in heard)


# Letters as Hindi and Marathi speech recognition may write them: "ज़ेड ए वाय डी ए एन"
_LETTERS = {"ए": "a", "बी": "b", "सी": "c", "डी": "d", "ई": "e", "इ": "e", "एफ": "f", "जी": "g", "एच": "h", "आई": "i", "आय": "i", "जे": "j", "के": "k", "एल": "l", "एम": "m", "एन": "n",
            "ओ": "o", "पी": "p", "क्यू": "q", "आर": "r", "एस": "s", "टी": "t", "यू": "u", "वी": "v", "व्ही": "v", "डब्ल्यू": "w", "एक्स": "x", "वाई": "y", "वाय": "y",
            "ज़ेड": "z", "जेड": "z", "झेड": "z", "झेड्": "z"}
_LETTERS = {unicodedata.normalize("NFC", k): v for k, v in _LETTERS.items()}


def without_titles(name: str) -> str:
    """"Sanjay Ji Singh" -> "Sanjay Singh": जी is politeness, not a name."""
    left = [w for w in name.split() if w.lower().strip(".") not in _TITLES]
    return " ".join(left) or name


def was_said_strict(name: str, text: str) -> bool:
    """"हो, कर्णसिंह बोलतोय": one word of the name was really said."""
    return any(_fits(w, h) for w in _words(name) if len(_sound(w)) > 2 for h in _heard(text))


def _letter_groups(text: str) -> str:
    """Single letters, as separate words where the caller made a stop: "s I. K e r n s I n h. D e s a I" is not "Sikernsinhdesai"
    (28 December). Two pieces of one name ("k a r n. S I n h, Karnsinh") are joined when the whole word was also said."""
    groups = []
    # "k a r n s I nh": two letters written together at the end or in the middle still belong to the run
    text = re.sub(r"(?<![A-Za-z'’])((?:[A-Za-z]\s+){3,})([b-df-hj-np-tv-z]{2})(?![A-Za-z])", lambda m: f"{m[1]}{' '.join(m[2])}", text, flags=re.I)
    for m in re.finditer(r"(?<![A-Za-z'’])(?:[A-Za-z][\s,.\-]+)*[A-Za-z](?![A-Za-z'’])", text):
        gaps = re.findall(r"(?<=[A-Za-z])[\s,.\-]+(?=[A-Za-z])", m[0])
        stops = [g for g in gaps if re.search(r"[.,]", g)]
        parts = re.split(r"[.,]\s*", m[0]) if stops and len(stops) <= len(gaps) / 2 else [m[0]]      # "S. A. N. J" has a stop after every letter
        groups += [g for g in (re.sub(r"[^A-Za-z]", "", p).lower() for p in parts) if g and g != "a"]
    heard, out, i = [w for w in _heard(text) if len(_sound(w)) > 1], [], 0
    while i < len(groups):
        g = groups[i]
        if i + 1 < len(groups):
            both = g + groups[i + 1]
            score = lambda x: max((SequenceMatcher(None, _sound(x), _sound(h)).ratio() for h in heard), default=0)
            if len(both) > 3 and score(both) >= .8 and score(both) > max(score(g), score(groups[i + 1])):
                out.append(both)
                i += 2
                continue
        if len(g) >= 3:
            out.append(g)
        i += 1
    return " ".join(w.capitalize() for w in dict.fromkeys(out))


def spelled(text: str) -> str:
    """"z a y d a n", "Z-A-Y-D-A-N", "ज़ेड ए वाय डी ए एन" or "my spelling is ZAYDAN" -> "Zaydan". Empty when nothing was spelled."""
    got = _letter_groups(text)
    if got:
        return got
    runs = [""]
    for w in re.split(r"[\s,.।\-]+", unicodedata.normalize("NFC", text)):
        if w in _LETTERS:
            runs[-1] += _LETTERS[w]
        elif runs[-1]:
            runs.append("")              # "के ए आर ए एन करन डी ई एस ए आय": two words, each spelled
    if any(len(r) >= 3 for r in runs):
        return " ".join(r.capitalize() for r in runs if len(r) >= 3)
    # The Hindi engine joins the letters: "मेरे नाम का spelling ZAYDANKHAN", or just "ZAYDAN."
    caps = re.findall(r"(?<![A-Za-z])[A-Z]{3,}(?![A-Za-z])", text)
    if caps and (re.search(r"spell|स्पेल", text, re.I) or (re.search(r"\bname\b|नाम|नाव", text, re.I) and max(map(len, caps)) >= 5) or re.fullmatch(r"\W*[A-Z]{3,}(?:\s+[A-Z]{3,})*\W*", text)):
        return " ".join(c.capitalize() for c in caps if c not in ("YES", "SPELLING"))
    return ""


def _heard(text: str) -> list[str]:
    """The ordinary words, without the spelled letters."""
    return [w for w in _words(re.sub(r"[?!।;:]", " ", text)) if unicodedata.normalize("NFC", w) not in _LETTERS and not re.fullmatch(r"[a-z]", w)]


def _same_sound(a: str, b: str) -> bool:
    return len(_sound(a)) > 1 and _sound(a) == _sound(b)


def split_spelling(name: str, texts: list[str]) -> str:
    """"Zaydankhan" -> "Zaydan Khan", "Arandesai" -> "Aran Desai", when the caller also said the last word."""
    heard = _heard(" ".join(texts))
    if " " not in name:
        for k in range(len(name) - 3, 2, -1):
            first, last = name[:k].lower(), name[k:].lower()
            if any(_fits(last, b) and _fits(first, a) for a, b in zip(heard, heard[1:])) or (len(last) > 3 and any(_same_sound(last, h) for h in heard)):
                return f"{name[:k]} {name[k:].capitalize()}"
    return name


def understand(name: str, now: str, texts: list[str], known: list[str]) -> str:
    """Letters get lost on a phone line. On 27 December "Karan Desai" was spelled five times and arrived as
    "arandesai", "desaij" and "erendesai". The words the caller also says, and what they spelled before, settle it."""
    said_now, said, out = _heard(now), _heard(" ".join(texts)), []
    for r in split_spelling(name, texts).lower().split():
        if len(r) > 4 and any(_same_sound(r[:-1], h) for h in said) and not any(_same_sound(r, h) for h in said):
            r = r[:-1]                                                             # one letter too many
        for k in (k.lower() for k in reversed(known)):
            lost = r != k and r in k and len(k) - len(r) <= 2                      # "aran", after "karan"
            wrong = (any(_same_sound(k, h) for h in said_now) and not any(_same_sound(r, h) for h in said_now)
                     and abs(len(k) - len(r)) <= 2 and SequenceMatcher(None, r, k).ratio() >= .4)      # "eren", while saying करन
            if r == k or lost or wrong:
                r = k
                break
        out.append(r.capitalize())
    return " ".join(out)


_NOT_NAMES = set("है हैं हूँ हूं आहे आहेत हे नाव नाम माझं माझे माझा मेरा मेरे मी मैं बोल बोलतोय बोलतेय बोल रहा रही से का के की को पर और आणि स्पेलिंग फक्त नाही नहीं जी सर मॅडम "
                 "is my name spelling spelled spelt and the here speaking please for at on it its dental checkup check-up मतलब म्हणजे साठी साठ".split())


def surname_too(first: str, text: str) -> str:
    """"करन देसाई" when only "Karan" was passed on, else ''."""
    heard = _heard(text)
    for a, b in zip(heard, heard[1:]):
        if _fits(first.lower(), a) and b not in _NOT_NAMES and not _fits(first.lower(), b) and len(_sound(b)) > 1 and not b[0].isdigit():
            return f"{a} {b}"
    return ""


def corrected(old: str, new: str) -> str:
    """The caller corrected one word ("Zaydan") of a longer name ("Zedan Khan"): keep the rest."""
    o, n = old.split(), new.split()
    if len(n) == 1 and len(o) > 1 and len(n[0]) > len(o[-1]) + 1 and n[0].lower().endswith(o[-1].lower()):      # "Zaydankhan"
        return f"{n[0][:-len(o[-1])].capitalize()} {o[-1]}"
    if len(n) != 1 or len(o) < 2:
        return new.strip()
    best = max(range(len(o)), key=lambda i: SequenceMatcher(None, _sound(to_devanagari(o[i])), _sound(to_devanagari(n[0]))).ratio())
    return " ".join([*o[:best], n[0], *o[best + 1:]])


def same_person(said: str, booked: str) -> bool:
    """Every word the caller said must fit a word of the booked name. A first name alone is enough here,
    because callers must also know the day and the time of the booking."""
    said, booked = _words(said), _words(booked)

    return bool(said and booked) and all(any(_fits(a, b) for b in booked) for a in said)
