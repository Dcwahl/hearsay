"""Text -> expected phone sequence, expressed strictly in the acoustic model's vocab.

wav2vec2-xlsr-53-espeak-cv-ft has a fixed 392-token vocab (NFD-normalised IPA, plus
Mandarin espeak finals with a fused pitch digit such as "uo5" / "onɡɜ"). Anything we
want to score must be spelled with exactly those tokens, otherwise a naive
`vocab[p]` lookup crashes. This module owns that guarantee:

  * pt-br: espeak-ng (via phonemizer) -> dialect fixes (variants.py) -> vocab tokens,
    decomposing anything missing (diphthongs, nasal glides, length marks ...).
  * cmn:   pypinyin (with our own tone sandhi) -> hand-built pinyin -> espeak-style
    token table (initials + finals) -> vocab tokens.

Mandarin finals carry a pitch digit in the vocab. The digit is the *first* Chao tone
number espeak wrote: T1 (55) -> 5, T2 (35) -> 3 (spelled "ɜ"), T3 (214) -> 2,
T4 (51) -> 5, neutral -> 1. The model's tone resolution is poor (it hears "5" for
almost everything), so segmental scoring collapses every tone variant of a final into
one "family" (see ToneFamilies) and tones are graded by the pitch engine instead.
"""

from __future__ import annotations

import os
import re
import threading
import unicodedata
from dataclasses import dataclass, field

os.environ.setdefault("PHONEMIZER_ESPEAK_LIBRARY", "/opt/homebrew/lib/libespeak-ng.dylib")

MODEL_NAME = "facebook/wav2vec2-xlsr-53-espeak-cv-ft"

# ---------------------------------------------------------------------------
# data model


@dataclass
class Phone:
    tok: str  # vocab token used for scoring (tone-family representative for cmn)
    disp: str  # what we show the learner (no pitch digit)
    unit: int  # word (pt-br) / syllable (cmn) index
    role: str = "seg"  # pt-br: seg | cmn: initial / medial / nucleus / coda
    src: str = ""  # original espeak / table symbol, for debugging the mapping
    stress: bool = False  # pt-br: vowel of the stressed syllable
    tag: str = ""  # rule hints: pt-br "coda_l" / "coda_r" / ..., cmn "fin:<final>"


@dataclass
class Unit:
    i: int
    text: str
    pinyin: str | None = None  # citation pinyin with tone marks (cmn)
    citation_tone: int | None = None
    tone: int | None = None  # expected surface tone after sandhi (cmn)
    tones_ok: list[int] = field(default_factory=list)  # every acceptable surface tone
    phrase_final: bool = False
    sandhi: str | None = None  # human note, e.g. "3-3 sandhi: nǐ -> ní"


@dataclass
class Expected:
    lang: str
    text: str
    units: list[Unit]
    phones: list[Phone]
    mapping_notes: list[str] = field(default_factory=list)  # decompositions performed

    @property
    def ipa(self) -> str:
        out, cur = [], None
        for p in self.phones:
            if cur is not None and p.unit != cur:
                out.append("|")
            out.append(p.disp)
            cur = p.unit
        return " ".join(out)


class OOVError(ValueError):
    pass


# ---------------------------------------------------------------------------
# vocab + tone families

TONE_DIGITS = "12ɜ45"
CHAO_DIGIT = {1: "5", 2: "ɜ", 3: "2", 4: "5", 5: "1"}
_STRIP = set("ˈˌ͡‿-")
_ASCII_FIX = {"g": "ɡ", "ɫ": "l"}


def nfd(s: str) -> str:
    return unicodedata.normalize("NFD", s)


def load_vocab() -> dict[str, int]:
    from transformers import AutoTokenizer

    return AutoTokenizer.from_pretrained(MODEL_NAME).get_vocab()


class ToneFamilies:
    """Group Mandarin pitch-digit tokens ("uo", "uo1", "uo2", "uoɜ", "uo5") by base."""

    def __init__(self, vocab: dict[str, int]):
        fam: dict[str, list[str]] = {}
        for t in vocab:
            if len(t) >= 2 and t[-1] in TONE_DIGITS and not t[:-1].isdigit():
                fam.setdefault(t[:-1], []).append(t)
        for base in list(fam):
            if base in vocab:
                fam[base].append(base)
        self.members = {b: sorted(set(m)) for b, m in fam.items()}
        self.base_of = {t: b for b, ms in self.members.items() for t in ms}

    def rep(self, base: str) -> str:
        """Canonical token standing for the whole family (the bare base if it exists)."""
        ms = self.members[base]
        return base if base in ms else ms[0]


class VocabMap:
    def __init__(self, vocab: dict[str, int]):
        self.vocab = vocab
        self.fam = ToneFamilies(vocab)

    def __contains__(self, t):
        return t in self.vocab

    def lookup(self, sym: str, notes: list[str] | None = None) -> list[str]:
        """Map one espeak symbol to >= 1 vocab tokens, decomposing if needed."""
        s = nfd(sym)
        s = "".join(_ASCII_FIX.get(c, c) for c in s)
        if s in self.vocab:
            return [s]
        out, i = [], 0
        while i < len(s):
            for j in range(len(s), i, -1):
                if s[i:j] in self.vocab:
                    out.append(s[i:j])
                    i = j
                    break
            else:
                c = s[i]
                if unicodedata.combining(c) or c in _STRIP or c == "ː":
                    i += 1  # drop a diacritic / length / tie the vocab doesn't have here
                    continue
                raise OOVError(f"cannot map {sym!r} (stuck at {c!r} U+{ord(c):04X}) to model vocab")
        if not out:
            raise OOVError(f"{sym!r} maps to nothing")
        if notes is not None:
            notes.append(f"{sym} -> {' '.join(out)}")
        return out


# ---------------------------------------------------------------------------
# Brazilian Portuguese

_WORD_RE = re.compile(r"[^\W\d_]+(?:['’-][^\W\d_]+)*", re.UNICODE)
_backend = None


def _espeak():
    global _backend
    if _backend is None:
        from phonemizer.backend import EspeakBackend

        _backend = EspeakBackend("pt-br", language_switch="remove-flags", with_stress=True)
    return _backend


_espeak_lock = threading.Lock()  # libespeak-ng is one global C state: never call it from two threads


def _phonemize_words(words: list[str]) -> list[list[str]]:
    from phonemizer.separator import Separator

    sep = Separator(phone=" ", word=" | ", syllable="")
    with _espeak_lock:
        be = _espeak()
        ph = be.phonemize([" ".join(words)], separator=sep, strip=True)[0]
        chunks = [c.split() for c in ph.split("|")]
        if len(chunks) == len(words) and all(chunks):
            return chunks
        # espeak merged/split something (numbers, clitics): fall back to word-by-word.
        return [be.phonemize([w], separator=sep, strip=True)[0].replace("|", " ").split() for w in words]


def expected_pt_br(text: str, vmap: VocabMap, rules) -> Expected:
    words = _WORD_RE.findall(text)
    if not words:
        raise ValueError("no words in text")
    raw = _phonemize_words(words)
    seq = []
    for wi, chunk in enumerate(raw):
        for p in chunk:
            p = nfd(p)
            stress = p[0] == "ˈ"  # primary stress only; secondary-stressed vowels reduce like unstressed
            seq.append({"p": p.lstrip("ˈˌ"), "wi": wi, "word": words[wi], "stress": stress, "tag": ""})
    seq = rules.fix_reference(seq)
    notes: list[str] = []
    phones = []
    for d in seq:
        for t in vmap.lookup(d["p"], notes):
            phones.append(Phone(tok=t, disp=t, unit=d["wi"], role="seg", src=d["p"], stress=d["stress"], tag=d["tag"]))
    units = [Unit(i=i, text=w) for i, w in enumerate(words)]
    return Expected("pt-br", text, units, phones, sorted(set(notes)))


# ---------------------------------------------------------------------------
# Mandarin: pinyin + tone sandhi

INITIALS = ["zh", "ch", "sh", "b", "p", "m", "f", "d", "t", "n", "l", "g", "k", "h", "j", "q", "x", "r", "z", "c", "s", "y", "w"]
INITIAL_TOK = {
    "b": "p", "p": "ph", "m": "m", "f": "f", "d": "t", "t": "th", "n": "n", "l": "l",
    "g": "k", "k": "kh", "h": "χ", "j": "tɕ", "q": "tɕh", "x": "ɕ",
    "zh": "ts.", "ch": "ts.h", "sh": "s.", "r": "ʐ", "z": "ts", "c": "tsh", "s": "s",
}
# "*" marks the tone-bearing (pitch-digit) token. Spellings follow espeak-ng cmn, which
# is what the model was trained on (Common Voice zh-CN phonemised by espeak).
FINALS = {
    "a": ["ɑ*"], "o": ["o*"], "e": ["o*"], "ai": ["ai*"], "ei": ["ei*"], "ao": ["ɑu*"], "ou": ["ou*"],
    "an": ["a*", "n"], "en": ["ə*", "n"], "ang": ["ɑ*", "ŋ"], "eng": ["ə*", "ŋ"], "ong": ["onɡ*"], "er": ["ər*"],
    "i": ["i*"], "ia": ["iɑ*"], "ie": ["iɛ*"], "iao": ["j", "ɑu*"], "iou": ["iou*"], "ian": ["iɛ*", "n"],
    "in": ["i*", "n"], "iang": ["iɑ*", "ŋ"], "ing": ["i*", "ŋ"], "iong": ["j", "onɡ*"],
    "u": ["u*"], "ua": ["w", "ɑ*"], "uo": ["uo*"], "uai": ["uai*"], "uei": ["uei*"], "uan": ["w", "a*", "n"],
    "uen": ["uə*", "n"], "uang": ["w", "ɑ*", "ŋ"], "ueng": ["uə*", "ŋ"],
    "ü": ["y*"], "üe": ["yɛ*"], "üan": ["yæ*", "n"], "ün": ["yə*", "n"],
    "-i.": ["i.*"],  # apical vowel after zh ch sh r
    "-i̪": ["i̪*"],  # apical vowel after z c s
}
W_FINALS = {  # zero-initial w- syllables, spelled the way espeak does
    "u": ["w", "u*"], "uo": ["w", "o*"], "ua": ["w", "ɑ*"], "uai": ["w", "ai*"], "uei": ["w", "ei*"],
    "uan": ["w", "ɑ*", "n"], "uen": ["w", "ə*", "n"], "uang": ["w", "ɑ*", "ŋ"], "ueng": ["w", "ə*", "ŋ"],
}  # wen/weng: espeak writes "w uə", but the model hears native wén as [w ə n]
Y_FINALS = {"i": "i", "a": "ia", "e": "ie", "ao": "iao", "ou": "iou", "an": "ian", "in": "in", "ang": "iang",
            "ing": "ing", "ong": "iong", "u": "ü", "ue": "üe", "uan": "üan", "un": "ün"}
W_MAP = {"u": "u", "o": "uo", "a": "ua", "ai": "uai", "ei": "uei", "an": "uan", "en": "uen", "ang": "uang", "eng": "ueng"}

NEUTRALIZABLE = set("个们子么吧的了着过呢吗啊得地头")
# Words whose later syllable is unstressed in everyday Mandarin (the xie in 谢谢, the you in 朋友). pypinyin gives nearly
# all of them a full tone. "·" goes before each neutral syllable. Words where the full tone is just as
# common (知道, 天气, 太阳) are left out.
_NEUTRAL = """谢·谢 姐·姐 妈·妈 爸·爸 哥·哥 弟·弟 妹·妹 爷·爷 奶·奶 叔·叔 宝·宝 太·太 娃·娃 星·星 猩·猩
朋·友 认·识 客·气 学·生 先·生 名·字 时·候 喜·欢 漂·亮 东·西 衣·服 明·白 关·系 休·息 消·息 眼·睛 耳·朵 头·发
豆·腐 月·亮 早·上 晚·上 告·诉 多·少 舒·服 麻·烦 聪·明 厉·害 热·闹 故·事 事·情 地·方 窗·户 丈·夫 便·宜 意·思
葡·萄 石·榴 黄·瓜 点·心 味·道 生·意 行·李 护·士 师·傅 打·听 打·扮 咳·嗽 商·量 清·楚 凉·快 暖·和 脑·袋 胳·膊
嘴·巴 尾·巴 骆·驼 狐·狸 力·气 脾·气 运·气 福·气 收·拾 答·应 招·呼 老·婆 东·边 西·边 南·边 北·边 左·边 右·边
对·不起"""
NEUTRAL_WORDS = {w.replace("·", ""): w.index("·") for w in _NEUTRAL.split()}
# longer words that contain one of the above but keep the full tone
NEUTRAL_NOT = ("东西方", "东西南北", "大学生", "中学生", "小学生", "意思意思", "名字典")
NUMERALS = set("零〇一二两三四五六七八九十百千万亿第")
_HANZI = re.compile(r"[㐀-鿿豈-﫿]")


def parse_pinyin(syl: str) -> tuple[str, str]:
    """'zhuang' -> ('zh', 'uang'); 'yu' -> ('y', 'ü'); 'shi' -> ('sh', '-i.')."""
    s = syl.lower().replace("v", "ü").replace("u:", "ü")
    ini = next((i for i in INITIALS if s.startswith(i) and len(s) > len(i)), "")
    fin = s[len(ini):]
    if ini == "y":
        fin = Y_FINALS.get(fin, fin)
    elif ini == "w":
        fin = W_MAP.get(fin, fin)
    elif ini in ("j", "q", "x") and fin.startswith("u"):
        fin = "ü" + fin[1:]
    if ini in ("j", "q", "x", "n", "l") and fin == "ue":
        fin = "üe"
    if fin == "ui":
        fin = "uei"
    elif fin == "iu":
        fin = "iou"
    elif fin == "un":
        fin = "ün" if ini in ("j", "q", "x", "y") else "uen"
    if fin == "i" and ini in ("zh", "ch", "sh", "r"):
        fin = "-i."
    elif fin == "i" and ini in ("z", "c", "s"):
        fin = "-i̪"
    return ini, fin


def syllable_phones(syl: str, tone: int, unit: int, vmap: VocabMap, notes: list[str]) -> list[Phone]:
    ini, fin = parse_pinyin(syl)
    if ini == "w":
        spelled = W_FINALS.get(fin)
    elif ini == "y":
        spelled = FINALS.get(fin)
        if spelled is not None and spelled[0] != "j":
            spelled = ["j"] + spelled
    else:
        spelled = FINALS.get(fin)
    if spelled is None:
        raise OOVError(f"unknown pinyin final {fin!r} in {syl!r}")
    out = []
    if ini and ini not in ("y", "w"):
        out.append(Phone(tok=nfd(INITIAL_TOK[ini]), disp=INITIAL_TOK[ini], unit=unit, role="initial", src=ini))
    for s in spelled:
        if s.endswith("*"):
            base = nfd(s[:-1])
            if base in vmap.fam.members:
                out.append(Phone(tok=vmap.fam.rep(base), disp=base, unit=unit, role="nucleus",
                                 src=base + CHAO_DIGIT[tone], tag=f"fin:{fin}"))
            else:
                for t in vmap.lookup(base, notes):
                    out.append(Phone(tok=t, disp=t, unit=unit, role="nucleus", src=base, tag=f"fin:{fin}"))
        else:
            role = "coda" if s in ("n", "ŋ") else "medial"
            for t in vmap.lookup(s, notes):
                out.append(Phone(tok=t, disp=t, unit=unit, role=role, src=s, tag=f"fin:{fin}"))
    if ini == "" or ini in ("y", "w"):
        for p in out:
            p.tag += ",zero_initial"
    for p in out:
        if p.tok not in vmap:
            raise OOVError(f"{p.tok!r} from {syl!r} not in vocab")
    return out


def _tone_of(t3: str) -> tuple[str, int]:
    if t3 and t3[-1].isdigit():
        return t3[:-1], int(t3[-1])
    return t3, 5


def _neutral_at(run: str) -> set[int]:
    """Positions in a hanzi run that are neutral because of the word they're in."""
    out, k = set(), 0
    while k < len(run):
        skip = next((w for w in NEUTRAL_NOT if run.startswith(w, k)), None)
        w = skip or next((run[k:k + n] for n in (3, 2) if run[k:k + n] in NEUTRAL_WORDS), None)
        if w and not skip:
            out.add(k + NEUTRAL_WORDS[w])
        k += len(w) if w else 1
    return out


def _unmarked(py: str) -> str:
    return unicodedata.normalize("NFC", "".join(c for c in nfd(py) if c not in "\u0300\u0301\u0304\u030c"))


def mandarin_units(text: str) -> tuple[list[Unit], list[str]]:
    """Hanzi -> syllable units with citation tone, surface (post-sandhi) tone and the
    set of acceptable surface tones. Punctuation splits sandhi domains (phrases)."""
    from pypinyin import Style, lazy_pinyin

    units: list[Unit] = []
    syls: list[str] = []
    phrase_id: list[int] = []
    phrase = 0
    for run in re.findall(r"[㐀-鿿豈-﫿]+|[^㐀-鿿豈-﫿]+", text):
        if not _HANZI.match(run):
            if run.strip():
                phrase += 1  # punctuation / spaces end a sandhi domain
            continue
        t3 = lazy_pinyin(run, style=Style.TONE3, neutral_tone_with_five=True)
        marks = lazy_pinyin(run, style=Style.TONE)
        if len(t3) != len(run):  # pypinyin should be 1:1 on pure hanzi runs
            raise ValueError(f"pinyin length mismatch for {run!r}: {t3}")
        neutral = _neutral_at(run)
        for k, (ch, py, mk) in enumerate(zip(run, t3, marks)):
            syl, tone = _tone_of(py)
            if k in neutral:
                tone, mk = 5, _unmarked(mk)
            units.append(Unit(i=len(units), text=ch, pinyin=mk, citation_tone=tone, tone=tone, tones_ok=[tone]))
            syls.append(syl)
            phrase_id.append(phrase)
    n = len(units)
    for k in range(n):
        units[k].phrase_final = k == n - 1 or phrase_id[k + 1] != phrase_id[k]
    same = lambda a, b: b < n and phrase_id[a] == phrase_id[b]

    for k, u in enumerate(units):
        nxt = units[k + 1] if same(k, k + 1) else None
        prv = units[k - 1] if k > 0 and same(k, k - 1) else None
        if u.text == "不" and u.tone == 4 and nxt and nxt.citation_tone == 4:
            u.tone, u.sandhi = 2, "不 before T4: bù -> bú"
        if u.text == "一" and u.tone == 1 and nxt and nxt.text not in NUMERALS and not (prv and prv.text in NUMERALS):
            if nxt.citation_tone == 4 or (nxt.citation_tone == 5 and nxt.text == "个"):
                u.tone, u.sandhi = 2, "一 before T4: yī -> yí"
            elif nxt.citation_tone in (1, 2, 3):
                u.tone, u.sandhi = 4, "一 before T1/2/3: yī -> yì"
        u.tones_ok = [u.tone]
        if prv and (u.text in NEUTRALIZABLE or u.text == prv.text) and u.tone != 5:
            u.tones_ok.append(5)  # function words / reduplicated 2nd syllables are often neutral

    # 3-3 sandhi over runs of T3 inside a phrase: the last stays T3, the one before it
    # must rise (T2), earlier ones depend on prosodic grouping, so accept both 2 and 3.
    k = 0
    while k < n:
        j = k
        while j + 1 < n and same(j, j + 1) and units[j + 1].tone == 3 and units[k].tone == 3:
            j += 1
        if j > k:
            for m in range(k, j):
                u = units[m]
                u.tone = 2
                u.tones_ok = [2] if m == j - 1 else [2, 3]
                u.sandhi = f"3-3 sandhi: {u.pinyin} -> T2" + (" (or half-T3 by phrasing)" if m < j - 1 else "")
        k = j + 1
    return units, syls


def expected_cmn(text: str, vmap: VocabMap) -> Expected:
    units, syls = mandarin_units(text)
    if not units:
        raise ValueError("no hanzi in text")
    notes: list[str] = []
    phones = []
    for u, syl in zip(units, syls):
        phones.extend(syllable_phones(syl, u.tone, u.i, vmap, notes))
    return Expected("cmn", text, units, phones, sorted(set(notes)))


def expected(lang: str, text: str, vmap: VocabMap, rules) -> Expected:
    if lang == "cmn":
        return expected_cmn(text, vmap)
    if lang == "pt-br":
        return expected_pt_br(text, vmap, rules)
    raise ValueError(f"unsupported lang {lang!r}")


def self_check(drills: dict[str, dict], vmap: VocabMap, rules_for) -> dict:
    """Map every phrase and minimal-pair word through the pipeline. Returns
    {"ok": bool, "errors": [...], "decompositions": {...}, "n_items": int}."""
    errors, decomp, n = [], {}, 0
    for lang, d in drills.items():
        texts = [p["text"] for p in d.get("phrases", [])]
        for pair in d.get("pairs", []):
            texts += [pair["a"]["text"], pair["b"]["text"]]
        for t in texts:
            n += 1
            try:
                e = expected(lang, t, vmap, rules_for(lang))
                for note in e.mapping_notes:
                    decomp.setdefault(note, []).append(t)
            except Exception as ex:  # noqa: BLE001 - report every failure, don't stop
                errors.append(f"[{lang}] {t}: {ex}")
    return {"ok": not errors, "errors": errors, "decompositions": decomp, "n_items": n}
