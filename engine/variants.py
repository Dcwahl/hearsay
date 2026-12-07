"""Dialect rulesets: what counts as native variation (0 penalty) vs. a real error.

A ruleset has:
  fix_reference(seq) -> seq
      pt-br only: patch espeak quirks in the expected phones *before* vocab mapping.
      seq items are dicts {p, wi, word, stress, tag}.
  acceptable(phones, i, alt) -> bool
      phones: list[vocab_map.Phone]; alt: vocab token heard instead (None = deleted).
      True = a native speaker of this variety might say it that way.
  expansions(phones, i) -> [[tok, ...], ...]
      accepted multi-token realisations of phone i (e.g. nasal vowel heard as V + ŋ).
  hint(phones, i, alt) -> (key, text)
      short articulatory coaching for a flagged substitution.

Everything runs on *vocab tokens* (NFD Unicode; this file is kept NFD so literals
match). For Mandarin those are tone-family representatives, so `base()` strips any
pitch digit first.

Rules marked MODEL-LIMIT accept something only because wav2vec2-xlsr-53-espeak-cv-ft
cannot reliably hear the difference on *native* audio; they keep native speech from
being flagged, at the cost of not grading that contrast.
"""

from __future__ import annotations

import re
import unicodedata


def _n(s):
    return unicodedata.normalize("NFD", s)


VOWELS = {_n(v) for v in "a e i o u ɐ ɛ ɔ ə ɪ ʊ æ ɑ ɨ y ɐ̃ ẽ ĩ õ ũ ã ɐ̃ʊ̃ eɪ aɪ oɪ ɔɪ eʊ aʊ iʊ oʊ ɛʊ".split()}
NASAL_V = {_n(v) for v in "ɐ̃ ẽ ĩ õ ũ ã ɐ̃ʊ̃ ɑ̃ ɔ̃ ɛ̃ ẽː".split()}
ORAL_OF = {_n(k): [_n(x) for x in v.split()] for k, v in {
    "ɐ̃": "ɐ a", "ẽ": "e ɛ eɪ", "ĩ": "i", "õ": "o ɔ", "ũ": "u ʊ", "ɐ̃ʊ̃": "ɐ̃ ɐ a ɔ o",
}.items()}
NASAL_C = {"m", "n", "ŋ", "ɲ"}
STRONG_R = {"x", "h", "χ", "ʁ", "ħ", "r", "ɣ", "ʀ"}
TONE_DIGITS = "12ɜ45"


def base(tok):
    if tok is None:
        return None
    if len(tok) >= 2 and tok[-1] in TONE_DIGITS and not tok[:-1].isdigit():
        return tok[:-1]
    return tok


def _is_vowel(tok):
    return tok is not None and (tok in VOWELS or tok.rstrip("ː") in VOWELS)


def _length_variant(p, a):
    return a is not None and (a == p + "ː" or p == a + "ː")


# ---------------------------------------------------------------------------
# Brazilian Portuguese

_CODA_L = re.compile(r"l(?![aeiouáéíóúâêôãõàh])", re.I)
_LEXICON = {  # espeak spellings that are simply wrong for Brazilian speech
    "muito": "m ũ j t ʊ", "muita": "m ũ j t ɐ", "muitos": "m ũ j t ʊ s", "muitas": "m ũ j t ɐ s",
}


class BrazilianPortuguese:
    name = "pt-br: Brazilian Portuguese (Rio / São Paulo standard)"
    units = None

    # -- reference fixes ----------------------------------------------------
    def fix_reference(self, seq):
        seq = self._lexicon(seq)
        out = []
        n = len(seq)
        skip = set()
        for k, d in enumerate(seq):
            if k in skip:
                continue
            p, wi, word = d["p"], d["wi"], d["word"]
            prev = out[-1] if out and out[-1]["wi"] == wi else None
            nxt = seq[k + 1] if k + 1 < n and seq[k + 1]["wi"] == wi else None
            word_final = nxt is None
            d = dict(d)
            # espeak inserts ə after a coda r before a consonant: português, perto
            if p == "ə" and prev and prev["p"] in ("ɾ", "r") and nxt and not _is_vowel(nxt["p"]):
                continue
            if p == "æ":  # espeak's unstressed a; Brazilian unstressed a is [ɐ]
                d["p"] = "ɐ"
            elif p == "y":  # espeak's final unstressed -e: [ɪ], or a glide after a vowel (mãe)
                d["p"] = "j" if prev and _is_vowel(prev["p"]) else "ɪ"
            elif p == "j" and word_final and prev and not _is_vowel(prev["p"]):
                d["p"] = "ɪ"  # noite "tʃ j", de "dʒ j" -> [ɪ]
            elif p == "w" and word_final and prev and not _is_vowel(prev["p"]):
                d["p"] = "ʊ"  # quero "ɾ w" -> [ʊ]
            elif p == "l" and nxt and nxt["p"] == "j" and "lh" in word.lower():
                d["p"], d["tag"] = "ʎ", "lh"  # filho: espeak "l j" -> palatal lateral
                skip.add(k + 1)
            elif p == "r":
                d["p"] = "ɾ"
                d["tag"] = "cluster_r" if prev and not _is_vowel(prev["p"]) else "coda_r"
            elif p == "ɾ" and (word_final or (nxt and not _is_vowel(nxt["p"]))):
                d["tag"] = "coda_r"
            elif p == "x":
                d["tag"] = "strong_r"
            elif p == "ɾ":
                d["tag"] = "tap"
            # coda l written as a ʊ-diphthong (Brasil "iʊ", alto "aʊ"): split V + ʊ so the
            # vocalised and the dark-l pronunciations can both be accepted on the ʊ.
            if len(d["p"]) == 2 and d["p"].endswith("ʊ") and d["p"] != _n("ɐ̃ʊ̃") and _CODA_L.search(word):
                out.extend([dict(d, p=d["p"][0]), dict(d, p="ʊ", stress=False, tag="coda_l")])
                continue
            if d["p"] in ("s", "z", "ʃ", "ʒ") and (word_final or (nxt and not _is_vowel(nxt["p"]))):
                d["tag"] = "coda_s"
            if word_final and d["p"] in ("ʊ", "ɪ", "ɐ") and not d["stress"]:
                d["tag"] = d["tag"] or "final_unstressed"
            out.append(d)
        return [d for d in out if d["p"]]

    def _lexicon(self, seq):
        lex = {_n(k): _n(v).split() for k, v in _LEXICON.items()}
        out, done = [], set()
        for d in seq:
            w = _n(d["word"].lower())
            if w in lex:
                if d["wi"] not in done:
                    done.add(d["wi"])
                    for j, p in enumerate(lex[w]):  # muito: stress on the first vowel
                        out.append({"p": p, "wi": d["wi"], "word": d["word"], "stress": j == 1, "tag": ""})
                continue
            out.append(d)
        return out

    # -- variant acceptance -------------------------------------------------
    def acceptable(self, phones, i, alt):
        ph = phones[i]
        p = ph.tok
        prev = phones[i - 1] if i > 0 else None
        nxt = phones[i + 1] if i + 1 < len(phones) else None
        word_final = nxt is None or nxt.unit != ph.unit
        word_initial = prev is None or prev.unit != ph.unit
        next_tok = nxt.tok if nxt and nxt.unit == ph.unit else None
        prev_tok = prev.tok if prev and prev.unit == ph.unit else None
        tag = ph.tag

        if alt is None:  # deletion
            if tag == "coda_r" and word_final:
                return True  # falar -> falá
            if p in ("ɪ", "i") and word_final and prev_tok in ("tʃ", "dʒ"):
                return True  # noite -> noitch, de -> dj
            if p == "j" and prev_tok is not None and (_is_vowel(prev_tok) or prev_tok in NASAL_V):
                return True  # glide merged into the vowel (muito, mãe)
            if _is_vowel(p) and word_final and not ph.stress and nxt is not None and nxt.unit != ph.unit and _is_vowel(nxt.tok):
                return True  # vowel merger across words: quero um -> querum
            if _is_vowel(p) and word_initial and prev is not None and prev.unit != ph.unit and _is_vowel(prev.tok):
                return True  # avô é -> avôé, quero um -> queru'm
            if p in ("e", "ɪ", "i") and word_initial and next_tok in ("s", "ʃ"):
                return True  # está -> 'tá
            if p == "w" and prev_tok in ("o", "ɔ"):
                return True  # ou -> [o] (roupa, pouco)
            if tag == "coda_l":
                return True  # ʊ merged into a long vowel
            if p in NASAL_C and word_final and prev_tok is not None and _is_vowel(prev_tok):
                return True  # bem, bom: word-final nasal is nasalisation, no closure
            return False

        if _length_variant(p, alt):
            return True  # Portuguese has no vowel length contrast
        pair = {p, alt}
        if p in STRONG_R and alt in STRONG_R:
            return True  # carro, rato: [x h χ ʁ ħ r] all native
        if tag == "coda_r" and alt in STRONG_R | {"ɾ", "ɻ"}:
            return True  # porta: [ɾ x h χ] or caipira [ɻ]
        if tag == "cluster_r" and alt == "r":
            return True
        if p in ("tʃ", "t") and alt in ("tʃ", "t", "ts") and (p == "tʃ" or next_tok in ("i", "ɪ", "j")):
            return True  # dental palatalisation before i (noite, tia)
        if p in ("dʒ", "d") and alt in ("dʒ", "d", "dz", "ʒ", "z") and (p == "dʒ" or next_tok in ("i", "ɪ", "j")):
            return True  # bom dia (model often labels native [dʒi] as [zi])
        if tag == "coda_s" and alt in ("s", "z", "ʃ", "ʒ"):
            return True  # carioca/regional coda s
        if tag == "coda_l" and alt in ("w", "ʊ", "u", "o", "l", "ɫ"):
            return True  # Brasil, alto: vocalised l (or the older dark l)
        if (tag == "final_unstressed" or (word_final and not ph.stress)) and pair <= {"ʊ", "u", "o"}:
            return True  # final -o raising
        if (tag == "final_unstressed" or (word_final and not ph.stress)) and pair <= {"ɪ", "i", "e", "ɨ"}:
            return True  # final -e raising
        if not ph.stress and pair <= {"ɐ", "a", "ə", "æ"}:
            return True  # unstressed a
        if not ph.stress and p in ("e", "o") and alt in {"e": ("i", "ɪ", "ɨ"), "o": ("u", "ʊ")}[p]:
            return True  # pretonic raising (menino, costume, português)
        if not ph.stress and (pair <= {"ɛ", "e"} or pair <= {"ɔ", "o"}):
            return True  # open/closed only contrasts under stress
        if pair <= {"w", "u", "ʊ"} or pair <= {"j", "i", "ɪ"}:
            return True  # vowel vs glide
        if p == "e" and alt in ("eɪ", _n("ẽ")) and (next_tok in ("ɲ", "s", "z", "ʃ", "ʒ") or next_tok in NASAL_C):
            return True  # tenho [tẽjɲu], português [-ejs]: native glide before nh / coda s
        if p in ("eɪ", "oʊ") and alt in {"eɪ": tuple(_n(x) for x in ("e", "ẽ", "ẽː", "ɛ̃")), "oʊ": ("o", _n("õ"))}[p]:
            return True  # monophthongisation (beijo -> bejo) and nasal "em" -> [ẽ]
        if p == "eʊ" and alt in ("e", "eɪ", "ɛʊ", "o"):
            return True  # MODEL-LIMIT: native meu/eu/roeu are heard as [e]/[eɪ]
        if p in NASAL_C and alt in NASAL_C and (word_final or (next_tok is not None and not _is_vowel(next_tok))):
            return True  # coda nasal is just nasalisation; place follows the next consonant
        if p == "j" and prev_tok in NASAL_V and alt in ("ŋ", "n", "ɲ", _n("ĩ")):
            return True  # nasal glide after a nasal vowel (muito [mũj̃tu], mãe) heard as a nasal
        if p in ORAL_OF and alt in ORAL_OF[p] and next_tok is not None and (next_tok in NASAL_C or next_tok == "j"):
            return True  # nasality carried by the following nasal / nasal glide
        if p == "ɲ" and alt in ("ŋ", "j", _n("ĩ")):
            return True  # BR nh is often a nasal palatal glide [j̃] (minha, vinho)
        if p in ORAL_OF and alt in {_n("ã"), _n("ɑ̃"), _n("ɔ̃"), _n("ɛ̃")}:
            return True  # model's nasal vowel labels drift in quality; nasality is what counts
        if p == _n("ɐ̃") and alt in ("ɐ", "a") and next_tok in NASAL_C:
            return True  # nasality carried by the following nasal consonant (manha, branco)
        if pair <= {"ɡ", "ɣ"}:
            return True
        return False

    def expansions(self, phones, i):
        """Nasal vowels are often heard by the model as oral vowel + [ŋ] (pão -> [p ɔ ŋ],
        um -> [u ŋ]). Accept that two-token reading; a plain oral vowel stays an error."""
        p = phones[i].tok
        if p in ORAL_OF:
            out = [[o, "ŋ"] for o in [p] + ORAL_OF[p]]
            if p == _n("ɐ̃ʊ̃"):
                out += [[_n("ɐ̃"), "w"], [_n("ɐ̃"), "ʊ"]]
            return out
        if p == "eɪ" and i + 1 < len(phones) and phones[i + 1].tok in NASAL_C:
            return [[_n("ẽ"), "j"]]
        return []

    # -- coaching -----------------------------------------------------------
    def hint(self, phones, i, alt):
        p = phones[i].tok
        if p in NASAL_V and (alt is None or alt in {"a", "ɐ", "aʊ", "e", "ɛ", "o", "ɔ", "u", "i"}):
            return "nasal_lost", f"Nasal vowel [{p}] came out oral [{alt or '∅'}]: let air flow through the nose for the whole vowel (lower the soft palate), and don't close it off with a full [n]."
        if p == "ɾ" and alt in ("ɹ", "ɻ", "ɚ"):
            return "tap_english_r", "Expected a quick tongue-tip tap [ɾ] (like the tt in American 'butter'); heard an English-style [ɹ] with the tongue curled back."
        if p in STRONG_R and alt in ("ɹ", "ɾ", "ɚ", "l"):
            return "strong_r", f"Expected the strong R [x]/[h] (a breathy h-like sound at the back of the mouth, as in 'rato', 'carro'); heard [{alt}]."
        if {p, alt} == {"ɛ", "e"} or {p, alt} == {"ɔ", "o"}:
            target = {"ɛ": "open [ɛ] (as in 'bet', jaw lower)", "e": "closed [e] (tense, like 'say' without the glide)",
                      "ɔ": "open [ɔ] (as in British 'lot', mouth wider)", "o": "closed [o] (lips rounded, like 'go' without the glide)"}[p]
            return "open_closed_vowel", f"Stressed vowel should be {target}; it changes meaning (avó vs avô)."
        if p == "ʎ":
            return "lh_palatal", f"Expected palatal [ʎ] (lh): press the middle of the tongue flat against the hard palate, like 'million' said as one sound; heard [{alt or '∅'}]."
        if p == "ɲ":
            return "nh_palatal", f"Expected palatal [ɲ] (nh): tongue body against the palate as in 'canyon', not the tongue tip [n]; heard [{alt or '∅'}]."
        if p in ("tʃ", "dʒ") and alt in ("t", "d"):
            return "palatalize", f"Before [i], Brazilian t/d become [tʃ]/[dʒ] ('tchia', 'djia'); heard plain [{alt}]."
        if p in ("p", "t", "k") and alt in ("pʰ", "tʰ", "kʰ", "ph", "th", "kh"):
            return "aspiration_extra", f"Portuguese [{p}] has no puff of air; heard aspirated [{alt}]."
        return "generic", f"Expected [{p}], heard something closer to [{alt or '∅'}]."


# ---------------------------------------------------------------------------
# Mandarin

RETROFLEX = {"ts.", "ts.h", "s.", "ʐ", "ʂ", "ʈʂ", "ɻ"}
PALATAL = {"tɕ", "tɕh", "ɕ", "tɕʰ", "dʑ"}
DENTAL = {"ts", "tsh", "s", "tsʰ", "dz"}
ENGLISH_POST = {"tʃ", "dʒ", "ʃ", "ɹ", "ʒ", "tʃʰ"}
ASPIRATED = {"p": "ph", "t": "th", "k": "kh", "ts": "tsh", "tɕ": "tɕh", "ts.": "ts.h"}
ASP_EQUIV = [{"ph", "pʰ"}, {"th", "tʰ"}, {"kh", "kʰ"}, {"tsh", "tsʰ"}, {"tɕh", "tɕʰ"}, {"ts.h"}]
UNASP_VOICED = [{"p", "b"}, {"t", "d"}, {"k", "ɡ"}, {"ts", "dz"}, {"tɕ", "dʑ"}]
# aspirated initial -> its own unaspirated (or voiced-label) counterpart; same place of articulation only
ASP_TO_PLAIN = {"ph": {"p", "b"}, "th": {"t", "d"}, "kh": {"k", "ɡ"}, "tsh": {"ts", "dz"}, "tɕh": {"tɕ", "dʑ"},
                "ts.h": {"ts."}}
CMN_DIPHTHONG_IPA = {"ai": ("aɪ",), "ei": ("eɪ",), "ɑu": ("aʊ",), "ou": ("oʊ",)}
MID = {"o", "ə", "ɤ", "e", "ɛ", "ʌ", "ɘ", "ɜ", "ɯ"}
APICAL = {"i.", _n("i̪"), "ɨ", "ɯ", "z", "i"}  # "i": MODEL-LIMIT, native 是 is often heard as [s. i]
FRONT_ROUNDED_AS_I = {"y": ("i",), "yɛ": ("iɛ",), "yæ": ("iɛ", "ɛ"), "yə": ("i", "ə")}


class MandarinStandard:
    name = "cmn: Standard Mandarin (Putonghua)"

    def __init__(self):
        self.units = None  # set per utterance by the scorer (for neutral-tone checks)

    def fix_reference(self, seq):
        return seq

    def _fin(self, ph):
        m = re.search(r"fin:([^,]+)", ph.tag)
        return m.group(1) if m else ""

    def acceptable(self, phones, i, alt):
        ph = phones[i]
        p, a = base(ph.tok), base(alt)
        prev = phones[i - 1] if i > 0 else None
        same_syl_prev = prev if prev and prev.unit == ph.unit else None
        fin = self._fin(ph)
        neutral = bool(self.units) and self.units[ph.unit].tone == 5

        if a is None:
            if ph.role == "medial" and "zero_initial" in ph.tag:
                return True  # yi -> i, wu -> u: the glide is orthographic
            if ph.role == "medial" and same_syl_prev and same_syl_prev.tok in PALATAL:
                return True  # xiao: palatal initial already carries the i-glide
            return False

        if _length_variant(p, a):
            return True
        if {p, a} <= {"χ", "x", "h"}:
            return True  # h is velar/uvular [x ~ χ]; [h] is a common light realisation
        for eq in ASP_EQUIV:
            if {p, a} <= eq:
                return True  # same aspirated stop, different label in the model
        for eq in UNASP_VOICED:
            if {p, a} <= eq:
                return True  # Mandarin contrasts aspiration, not voicing; wav2vec2 hears intervocalic b/d/g as voiced
        if ph.role == "initial" and p in ASP_TO_PLAIN and a in ASP_TO_PLAIN[p]:
            nxt = phones[i + 1] if i + 1 < len(phones) and phones[i + 1].unit == ph.unit else None
            if nxt is not None and self._fin(nxt).startswith("a"):
                return True  # MODEL-LIMIT: native ta (他) / pa (怕) / cai (菜) / ka (咖) are heard unaspirated before a-finals
        if {p, a} <= {"s.", "ʂ"} or {p, a} <= {"ʐ", "ɻ"}:
            return True
        after_palatal = same_syl_prev is not None and same_syl_prev.tok in PALATAL
        if ph.role in ("nucleus", "medial") and after_palatal:
            # i-medial absorbed into the palatal initial: xiang -> [ɕaŋ], jie -> [tɕɛ]
            if p in ("iɑ", "iɛ", "iou", "j") and a in {"iɑ": ("ɑ", "a"), "iɛ": ("ɛ", "e"), "iou": ("ou", "o"), "j": ("i",)}[p]:
                return True
            if p in FRONT_ROUNDED_AS_I and a in FRONT_ROUNDED_AS_I[p]:
                return True  # MODEL-LIMIT: native xué/qù are heard as xié/qì; ü is only graded after n/l
        if ph.role == "nucleus":
            if p in CMN_DIPHTHONG_IPA and a in CMN_DIPHTHONG_IPA[p]:
                return True  # Mandarin fused diphthong token vs standard IPA diphthong token
            if {p, a} <= {"a", "ɑ"}:
                return True  # an/ang nucleus quality; the coda carries the contrast
            if fin in ("e", "en", "eng", "uen", "ueng") and p in MID and a in MID | {"uə"}:
                return True  # ə / ɤ / e allophony
            if fin in ("-i.", _n("-i̪")) and a in APICAL:
                return True  # the apical "buzzing" vowel after zh/ch/sh/r, z/c/s
            if fin == "uei" and a in ("ei", "ə"):
                return True  # the u-glide of -ui is weak after retroflex/velar initials (水 shuǐ)
            if fin == "er" and a in ("ɚ", "ə", "ɑ", "a", "ɜ"):
                return True  # er / erhua
            if neutral and a in MID | {"ɐ", "a", "ɑ"}:
                return True  # neutral-tone vowels reduce towards schwa
        if ph.role == "medial" and ({p, a} <= {"w", "u", "ʊ"} or {p, a} <= {"j", "i", "ɪ"}):
            return True
        return False

    def expansions(self, phones, i):
        p = base(phones[i].tok)
        if p == "uei":
            return [["w", "ei"], ["w", "eɪ"]]
        if p == "uə":
            return [["w", "ə"]]
        if p == "uo":
            return [["w", "o"], ["u", "o"]]
        if p == "ai":
            return [["a", "i"], ["ɑ", "i"], ["a", "ɪ"]]
        if p == "ei":
            return [["e", "i"], ["e", "ɪ"]]
        if p == "ɑu":
            return [["ɑ", "u"], ["a", "u"], ["ɑ", "ʊ"], ["a", "ʊ"]]
        if p == "ou":
            return [["o", "u"], ["o", "ʊ"]]
        return []

    def hint(self, phones, i, alt):
        p, a = base(phones[i].tok), base(alt)
        fam = lambda s: "retroflex" if s in RETROFLEX else "palatal" if s in PALATAL else "dental" if s in DENTAL else "english" if s in ENGLISH_POST else None
        fp, fa = fam(p), fam(a)
        if fp and fa and fp != fa:
            how = {
                "retroflex": "tongue tip curled up behind the alveolar ridge (zh/ch/sh/r)",
                "palatal": "tongue tip down behind the lower teeth, tongue body raised to the palate, lips spread (j/q/x)",
                "dental": "tongue tip flat against the back of the upper teeth (z/c/s)",
                "english": "English-style lip-rounded [ʃ]/[tʃ]",
            }
            return f"place_{fp}", f"Expected {fp} [{p}]: {how[fp]}. Heard {fa} [{a}] ({how[fa]})."
        for plain, asp in ASPIRATED.items():
            if (p, a) == (asp, plain):
                return "aspiration_missing", f"[{p}] needs a strong puff of air after the release (hold a tissue in front of your mouth: it should move). Heard unaspirated [{a}]."
            if (p, a) == (plain, asp):
                return "aspiration_extra", f"[{p}] is unaspirated: no puff of air (pinyin b/d/g/z/j/zh are voiceless but soft). Heard aspirated [{a}]."
        if p == "y" and a in ("i", "u", "ju", "uː", "iː"):
            return "front_rounded", f"Expected ü [y]: say [i] (ee) and round your lips tightly without moving the tongue. Heard [{a}]."
        if {p, a} == {"n", "ŋ"}:
            return "nasal_coda", f"Final -{'n' if p == 'n' else 'ng'}: {'tongue tip touches the ridge behind the teeth' if p == 'n' else 'back of the tongue against the soft palate, tip stays down'}. Heard [{a}]."
        if p in ("i.", _n("i̪")) and a in ("iː", "ɪ"):
            return "apical_vowel", "After zh/ch/sh/r (and z/c/s) the 'i' is not [i]: keep the tongue in the consonant position and just voice it (a buzzing vowel)."
        a_short = a.rstrip("ː") if a else ""
        if p == "uo" and a_short in ("o", "oʊ", "ɔ", "u"):
            return "uo_glide", f"Keep the [w] lip-rounding glide before [o] ('gwo'/'shwo', not flat English [{a}])."
        if p == "ɑu" and a_short in ("ɑ", "a"):
            return "ao_offglide", f"Finish the -ao diphthong by rounding into [u] at the end ('hao', not flat [{a}])."
        return "generic", f"Expected [{p}], heard something closer to [{a or '∅'}]."


class Strict:
    name = "strict (no variants)"
    units = None

    def fix_reference(self, seq):
        return seq

    def acceptable(self, phones, i, alt):
        return False

    def expansions(self, phones, i):
        return []

    def hint(self, phones, i, alt):
        return "generic", f"Expected [{phones[i].tok}], heard [{alt or '∅'}]."


def for_language(lang):
    if lang == "pt-br":
        return BrazilianPortuguese()
    if lang == "cmn":
        return MandarinStandard()
    return Strict()


# ---------------------------------------------------------------------------
# Known confusions: always offered to GOP as alternatives for that expected phone
# (on top of whatever the model itself puts posterior mass on), so the classic
# English-speaker substitutions get an explicit best_alt + hint.

_PT_CONF = {_n(k): [_n(x) for x in v.split()] for k, v in {
    "ɾ": "ɹ ɻ r x h l d ɚ", "x": "ɹ ɾ h r ʁ χ",
    "ɐ̃": "a ɐ ã", "ɐ̃ʊ̃": "aʊ a ɐ oʊ ɔ o", "aʊ": "ɐ̃ʊ̃ a aː ɔ",
    "õ": "o ɔ", "ẽ": "e ɛ", "ĩ": "i", "ũ": "u",
    "ɛ": "e eɪ", "e": "ɛ eɪ i", "ɔ": "o oʊ ɑ", "o": "ɔ oʊ u",
    "ʎ": "l j ɫ", "ɲ": "n ŋ j", "n": "ɲ ŋ m", "l": "ʎ ɫ w",
    "tʃ": "t ʃ ts tʰ", "dʒ": "d ʒ z", "t": "tʰ tʃ", "d": "dʒ",
    "p": "pʰ b", "k": "kʰ ɡ", "b": "p", "s": "z ʃ", "z": "s ʒ",
    "eɪ": "e ẽ ɛ", "ŋ": "n m", "ʊ": "u o l ɫ w", "ɪ": "i e",
}.items()}
_GROUPS = [RETROFLEX | {"ʈʂ"}, PALATAL, DENTAL, ENGLISH_POST]
_CMN_INITIAL_POOL = set().union(*_GROUPS)
_CMN_CONF = {_n(k): [_n(x) for x in v.split()] for k, v in {
    "y": "i u iː uː ju", "n": "ŋ", "ŋ": "n",
    "i.": "i ɨ ə ɚ", "i̪": "i ɨ ə u", "onɡ": "ʊ u o ŋ ə",
    "ər": "ɚ ə ɑ", "o": "ə u uo", "ə": "o ɐ a",
    "χ": "h x", "f": "p ph", "l": "n", "uo": "o u",
}.items()}
for _plain, _asp in ASPIRATED.items():
    _CMN_CONF.setdefault(_plain, []).append(_asp)
    _CMN_CONF.setdefault(_asp, []).append(_plain)


def confusions(lang: str, tok: str) -> list[str]:
    if lang == "pt-br":
        return _PT_CONF.get(tok, [])
    b = base(tok)
    out = list(_CMN_CONF.get(b, []))
    if b in _CMN_INITIAL_POOL:
        out += sorted(_CMN_INITIAL_POOL - {b})
    return out
