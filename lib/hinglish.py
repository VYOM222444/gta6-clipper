"""Hindi (Devanagari) -> casual Hinglish in Roman letters, the way people type it ("pigs ko khila diya").
29 Nov: owner chose Hinglish captions for Hindi streamers (same look as the English captions).
Rule-based: letters map to their common Roman spelling, long vowels are written short (aa -> a),
and the silent "a" after a consonant is dropped at the end of a word and in the middle when a vowel
comes on both sides (jaanavar -> janvar). Not perfect, but readable."""

VOWELS = {"अ": "a", "आ": "aa", "इ": "i", "ई": "i", "उ": "u", "ऊ": "u", "ए": "e", "ऐ": "ai", "ओ": "o",
          "औ": "au", "ऋ": "ri", "ऑ": "o", "ॲ": "e"}
SIGNS = {"ा": "a", "ि": "i", "ी": "i", "ु": "u", "ू": "u", "े": "e", "ै": "ai", "ो": "o", "ौ": "au",
         "ृ": "ri", "ॉ": "o", "ॅ": "e"}
CONS = {"क": "k", "ख": "kh", "ग": "g", "घ": "gh", "ङ": "n", "च": "ch", "छ": "chh", "ज": "j", "झ": "jh",
        "ञ": "n", "ट": "t", "ठ": "th", "ड": "d", "ढ": "dh", "ण": "n", "त": "t", "थ": "th", "द": "d",
        "ध": "dh", "न": "n", "प": "p", "फ": "ph", "ब": "b", "भ": "bh", "म": "m", "य": "y", "र": "r",
        "ल": "l", "व": "v", "श": "sh", "ष": "sh", "स": "s", "ह": "h", "ळ": "l"}
NUKTA = {"क": "q", "ख": "kh", "ग": "g", "ज": "z", "ड": "r", "ढ": "rh", "फ": "f"}
NASAL = {"ं": "n", "ँ": "n", "ः": "h"}
VIRAMA, NUKTA_SIGN = "्", "़"
PRECOMPOSED = {"क़": "क़", "ख़": "ख़", "ग़": "ग़", "ज़": "ज़", "ड़": "ड़", "ढ़": "ढ़", "फ़": "फ़"}


def _syllables(word):
    """-> list of [consonant or '', vowel, nasal, has_schwa]"""
    for a, b in PRECOMPOSED.items():
        word = word.replace(a, b)
    out, i = [], 0
    while i < len(word):
        ch = word[i]
        if ch in CONS:
            c = CONS[ch]
            if i + 1 < len(word) and word[i + 1] == NUKTA_SIGN:
                c, i = NUKTA.get(ch, c), i + 1
            nxt = word[i + 1] if i + 1 < len(word) else ""
            if nxt == VIRAMA:
                out.append([c, "", "", False]); i += 2; continue
            if nxt in SIGNS:
                out.append([c, SIGNS[nxt], "", False]); i += 2
            else:
                out.append([c, "a", "", True]); i += 1
        elif ch in VOWELS:
            v = VOWELS[ch]
            out.append(["", "a" if v == "aa" and out else v, "", False]); i += 1
        elif ch in NASAL and out:
            out[-1][2] += NASAL[ch]; i += 1
        else:
            out.append([ch, "", "", False]); i += 1
        if i < len(word) and word[i] in NASAL and out:
            out[-1][2] += NASAL[word[i]]; i += 1
    return out


def word(w):
    if not any("ऀ" <= ch <= "ॿ" for ch in w):
        return w
    syl = _syllables(w.replace("।", ".").replace("॥", "."))
    cons_idx = [k for k, s in enumerate(syl) if s[0] in CONS.values() or s[0] in NUKTA.values()]
    # final silent a (keep it in one-letter words like "na")
    letters = [k for k, s in enumerate(syl) if s[1] or s[0] in CONS.values() or s[0] in NUKTA.values()]
    if len(letters) > 1:
        last = letters[-1]
        if syl[last][3] and not syl[last][2]:
            syl[last][1] = ""
    # middle silent a: vowel before, consonant + vowel after (jaanavar -> janvar)
    for k in range(1, len(syl) - 1):
        s, prev, nxt = syl[k], syl[k - 1], syl[k + 1]
        if s[3] and s[1] == "a" and not s[2] and prev[1] and nxt[0] and nxt[1] and not (k - 1 > 0 and prev[3] and prev[1] == ""):
            if k + 1 < len(syl) and nxt[1]:
                s[1] = ""
                syl[k][3] = False
    out = "".join(c + v + n for c, v, n, _ in syl)
    return out.replace("aa", "a") if len(out) > 3 else out


def text(t):
    return " ".join(word(w) for w in t.split(" "))
