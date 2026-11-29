from lib import hinglish


def test_common_phrases():
    cases = {"पिग्स को खिला दिया": "pigs ko khila diya", "दोनों को मार डाला": "donon ko mar dala",
             "क्या हुआ भाई": "kya hua bhai", "जानवर": "janvar", "लड़कियों": "larkiyon", "गाड़ी": "gari",
             "मज़ा आ गया": "maza aa gaya", "करना": "karna", "ज़्यादा": "zyada", "नहीं": "nahin"}
    for hi, en in cases.items():
        assert hinglish.text(hi) == en


def test_latin_and_punctuation_kept():
    assert hinglish.text("GTA 6") == "GTA 6"
    assert hinglish.text("चलो!") == "chalo!"
