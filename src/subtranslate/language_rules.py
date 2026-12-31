"""Language detection helpers, scoped register markers, and language-specific rules."""

from __future__ import annotations

import re
from typing import Any

BURMESE_NAMES = {"burmese", "myanmar", "my", "my-mm", "မြန်မာ", "မြန်မာဘာသာ"}
FORBIDDEN_BURMESE_PUNCT = re.compile(r"[။?!？！‽⁇⁈⁉]")
BURMESE_SCRIPT_RE = re.compile(r"[\u1000-\u109f\uaa60-\uaa7f]")

LANGUAGE_ALIASES = {
    "ko": "ko", "kor": "ko", "korean": "ko", "한국어": "ko",
    "zh": "zh", "zho": "zh", "chi": "zh", "cmn": "zh", "mandarin": "zh", "chinese": "zh", "中文": "zh",
    "yue": "yue", "cantonese": "yue", "粵語": "yue",
    "ja": "ja", "jpn": "ja", "japanese": "ja", "日本語": "ja",
    "th": "th", "tha": "th", "thai": "th", "ไทย": "th",
    "vi": "vi", "vie": "vi", "vietnamese": "vi", "tiếng việt": "vi",
    "id": "id", "ind": "id", "indonesian": "id", "bahasa indonesia": "id",
    "es": "es", "spa": "es", "spanish": "es", "español": "es",
    "fr": "fr", "fra": "fr", "french": "fr", "français": "fr",
    "de": "de", "deu": "de", "german": "de", "deutsch": "de",
    "pt": "pt", "por": "pt", "portuguese": "pt", "português": "pt",
    "en": "en", "eng": "en", "english": "en",
    "my": "my", "mya": "my", "burmese": "my", "myanmar": "my", "မြန်မာ": "my", "မြန်မာဘာသာ": "my",
}

# Extensible target-language pronoun & politeness packs so any language benefits
# from gender, hierarchy, and address-consistency rules without hardcoding one language.
TARGET_LANGUAGE_PRONOUN_PACKS: dict[str, dict[str, Any]] = {
    "my": {
        "name": "Burmese",
        "self_example": "ကျွန်တော်, ကျွန်မ, ကျွန်တော်မျိုး, ငါ",
        "particle_example": "ဗျာ, ရှင့်, ဘုရား",
        "address_example": "နောင်တော်, အစ်ကို, ကို, မင်း, ခင်ဗျား, သူဌေး, အရှင်မင်းကြီး",
        "default_male_self": "ကျွန်တော်",
        "default_male_particle": "ဗျာ",
        "default_female_self": "ကျွန်မ",
        "default_female_particle": "ရှင့်",
        "male_only_re": re.compile(
            r"(?<![\u1000-\u109f])(?:ကျွန်တော်မျိုး|ကျွန်တော်|ကျနော်|ဗျာ(?![\u1000-\u109f])|ခင်ဗျ(?![\u1000-\u109f]))"
        ),
        "female_only_re": re.compile(
            r"(?<![\u1000-\u109f])(?:ကျွန်မ|ကျမ(?:က|ကို|ရဲ့|တို့|မှာ|လည်း|ပဲ|ဟာ|နဲ့)?(?![\u1000-\u109f])|ရှင့်(?![\u1000-\u109f]))"
        ),
        "informal_re": re.compile(
            r"(?<![\u1000-\u109f])(?:ငါ(?:့|က|ကို|တို့|ရဲ့|လည်း|ပဲ|ဟာ|မှာ|နဲ့)?|မင်း(?:က|ကို|တို့|ရဲ့|လည်း|ပဲ|ဟာ|မှာ|နဲ့)?)(?![\u1000-\u109f])"
        ),
        "address_synonym_groups": (
            ("နောင်တော်", "အစ်ကိုတော်", "အစ်ကိုကြီး", "အစ်ကို"),
            ("အစ်မတော်", "အစ်မကြီး", "အစ်မ"),
            ("ခမည်းတော်", "အဖေ", "ဖေဖေ"),
            ("မယ်တော်", "အမေ", "မေမေ"),
        ),
        "self_pronoun_groups": (
            ("ကျွန်တော်မျိုး", "ကျွန်တော်", "ကျနော်", "ကျုပ်", "ငါ"),
            ("ကျွန်မ", "ကျမ", "ကျုပ်", "ငါ"),
        ),
        "self_pronoun_patterns": {
            "ကျွန်တော်မျိုး": re.compile(r"(?<![\u1000-\u109f])ကျွန်တော်မျိုး(?!တို့)"),
            "ကျွန်တော်": re.compile(r"(?<![\u1000-\u109f])ကျွန်တော်(?!မျိုး|တို့)"),
            "ကျနော်": re.compile(r"(?<![\u1000-\u109f])ကျနော်(?!တို့)"),
            "ကျွန်မ": re.compile(r"(?<![\u1000-\u109f])ကျွန်မ(?!တို့)"),
            "ကျမ": re.compile(r"(?<![\u1000-\u109f])ကျမ(?!တို့)(?:က|ကို|ရဲ့|မှာ|လည်း|ပဲ|ဟာ|နဲ့)?(?![\u1000-\u109f])"),
            "ကျုပ်": re.compile(r"(?<![\u1000-\u109f])ကျုပ်(?!တို့)"),
            "ငါ": re.compile(r"(?<![\u1000-\u109f])ငါ(?!တို့|း)(?:့|က|ကို|ရဲ့|မှာ|လည်း|ပဲ|ဟာ|နဲ့)?(?![\u1000-\u109f])"),
        },
        "guidance": (
            "Burmese specifics: Male polite forms use ကျွန်တော်/ကျွန်တော်မျိုး/ဗျာ; female polite forms use ကျွန်မ/ရှင့်. "
            "Subordinate -> Superior must stay respectful and NEVER use ငါ or မင်း unless an explicit pair rule allows it. "
            "Superior -> Subordinate may use ငါ/မင်း naturally without needless rudeness. "
            "Explicit kinship/romantic forms (ကို/မောင်, နောင်တော်, အစ်ကို, အစ်မ, သား) override generic workplace forms."
        ),
    },
    "th": {
        "name": "Thai",
        "self_example": "ผม, ดิฉัน, ฉัน, ข้า, เรา",
        "particle_example": "ครับ, ค่ะ, คะ, พ่ะย่ะค่ะ",
        "address_example": "คุณ, พี่, น้อง, ท่าน, นายท่าน, เธอ",
        "default_male_self": "ผม",
        "default_male_particle": "ครับ",
        "default_female_self": "ดิฉัน",
        "default_female_particle": "ค่ะ",
        "male_only_re": re.compile(r"(?:กระผม|ผม|ครับ)"),
        "female_only_re": re.compile(r"(?:ดิฉัน|ค่ะ|คะ)"),
        "informal_re": re.compile(r"(?:กู|มึง)"),
        "address_synonym_groups": (),
        "self_pronoun_groups": (
            ("กระผม", "ผม", "ข้า", "กู"),
            ("ดิฉัน", "ฉัน", "ข้า", "กู"),
        ),
        "self_pronoun_patterns": {
            "กระผม": re.compile(r"กระผม"),
            "ผม": re.compile(r"(?<!กระ)ผม"),
            "ดิฉัน": re.compile(r"ดิฉัน"),
            "ฉัน": re.compile(r"(?<!ดิ)ฉัน"),
            "ข้า": re.compile(r"ข้า(?!เจ้า|พระพุทธเจ้า)"),
            "กู": re.compile(r"กู"),
        },
        "guidance": (
            "Thai specifics: Match speaker gender consistently (male ผม/ครับ vs female ดิฉัน/ฉัน/ค่ะ/คะ). "
            "Subordinate -> Superior must use polite particles/address (คุณ/ท่าน/พี่) and NEVER กู/มึง."
        ),
    },
    "ja": {
        "name": "Japanese",
        "self_example": "私, 僕, 俺, あたし",
        "particle_example": "です/ます, 敬語",
        "address_example": "あなた, 君, お兄さん, 先輩, 社長",
        "informal_re": re.compile(r"(?:お前|てめえ|貴様)"),
        "address_synonym_groups": (),
        "self_pronoun_groups": (("私", "僕", "俺", "あたし"),),
        "self_pronoun_patterns": {
            "私": re.compile(r"私(?!(?:たち|達|ら))"),
            "僕": re.compile(r"僕(?!(?:たち|達|ら))"),
            "俺": re.compile(r"俺(?!(?:たち|達|ら))"),
            "あたし": re.compile(r"あたし(?!(?:たち|達|ら))"),
        },
        "guidance": (
            "Japanese specifics: Keep each character's first-person pronoun (私/僕/俺/あたし) and speech level "
            "(keigo / desu-masu vs casual plain form) locked per relationship pair."
        ),
    },
    "ko": {
        "name": "Korean",
        "self_example": "저, 나, 소인",
        "particle_example": "하십시오체, 해요체",
        "address_example": "형님, 오빠, 선배, 사장님, 폐하, 너",
        "informal_re": re.compile(r"(?<![가-힣])(?:너|니가|네가)(?![가-힣])"),
        "address_synonym_groups": (),
        "guidance": (
            "Korean specifics: Keep speech levels (하십시오체/해요체 vs 반말) and first-person forms (저 vs 나) "
            "strictly consistent for every speaker-listener pair."
        ),
    },
    "vi": {
        "name": "Vietnamese",
        "self_example": "tôi, em, anh, chị, con, ta",
        "particle_example": "ạ, thưa",
        "address_example": "anh, chị, em, ngài, sếp, bố, mẹ",
        "address_synonym_groups": (),
        "guidance": (
            "Vietnamese specifics: Lock exact self/listener kinship pronouns (anh/em, chị/em, con/bố, tôi/ngài) "
            "for each pair and keep polite particles (ạ/thưa) consistent for subordinates."
        ),
    },
    "es": {
        "name": "Spanish",
        "self_example": "yo",
        "particle_example": "usted (formal) / tú (informal)",
        "address_example": "usted, tú, señor, jefe",
        "informal_re": re.compile(r"\bt[úu]\b", re.IGNORECASE),
        "address_synonym_groups": (),
        "guidance": (
            "Spanish specifics: Lock formal `usted` vs informal `tú`/`vos` consistently for every speaker-listener pair."
        ),
    },
    "fr": {
        "name": "French",
        "self_example": "je",
        "particle_example": "vous (formal) / tu (informal)",
        "address_example": "vous, tu, monsieur, madame",
        "informal_re": re.compile(r"\btu\b", re.IGNORECASE),
        "address_synonym_groups": (),
        "guidance": (
            "French specifics: Lock formal `vous` vs informal `tu` consistently for every speaker-listener pair."
        ),
    },
    "de": {
        "name": "German",
        "self_example": "ich",
        "particle_example": "Sie (formal) / du (informal)",
        "address_example": "Sie, du, Herr, Frau",
        "informal_re": re.compile(r"\bdu\b", re.IGNORECASE),
        "address_synonym_groups": (),
        "guidance": (
            "German specifics: Lock formal `Sie` vs informal `du` consistently for every speaker-listener pair."
        ),
    },
    "zh": {
        "name": "Chinese",
        "self_example": "我, 晚辈, 属下, 臣",
        "particle_example": "请, 您",
        "address_example": "您, 你, 兄长, 师兄, 老板, 陛下",
        "address_synonym_groups": (),
        "guidance": (
            "Chinese specifics: Keep formal `您` vs informal `你`, titles, and period-appropriate self-address locked per pair."
        ),
    },
}


# Generic kinship, honorific, and title words that MUST NEVER be stored as a
# character's name alias (they belong in relationship listener_address or category="title").
GENERIC_KINSHIP_AND_TITLE_WORDS: set[str] = {
    # English / Romanized Korean / Japanese / Chinese / Thai
    "oppa", "nuna", "noona", "hyung", "hyeong", "hyungnim", "hyung-nim", "unnie", "eonni",
    "sunbae", "sunbaenim", "sunbae-nim", "hoobae", "sajangnim", "sajang-nim",
    "hoejangnim", "hoejang-nim", "teamjangnim", "team-jang-nim", "ajusshi", "ahjussi", "ajumma",
    "boss", "ceo", "chairman", "chairwoman", "director", "manager", "president", "chief",
    "sir", "madam", "ma'am", "master", "mistress", "lord", "lady", "majesty", "your majesty",
    "your highness", "king", "queen", "emperor", "empress", "prince", "princess", "general",
    "commander", "captain", "doctor", "professor", "teacher", "coach", "officer", "detective",
    "mom", "mommy", "mother", "dad", "daddy", "father", "brother", "sister",
    "older brother", "younger brother", "older sister", "younger sister",
    "uncle", "aunt", "grandpa", "grandfather", "grandma", "grandmother",
    "husband", "wife", "honey", "dear", "baby", "babe",
    "senpai", "sensei", "aniki", "oniisan", "onii-san", "oniichan", "onii-chan",
    "oneesan", "onee-san", "oneechan", "onee-chan", "shachou", "buchou", "sama",
    "shixiong", "shijie", "shifu", "laoban", "gege", "jiejie", "dage",
    "phi", "nong", "khun", "ajarn",
    # Korean Hangul
    "오빠", "누나", "형", "형님", "언니", "선배", "선배님", "후배", "사장님", "회장님", "팀장님",
    "부장님", "과장님", "대표님", "선생님", "교수님", "감독님", "박사님", "장군", "장군님", "대장군",
    "폐하", "대왕 폐하", "황제 폐하", "전하", "마마", "나리", "대감", "여왕", "임금", "왕",
    "엄마", "어머니", "아빠", "아버지", "할아버지", "할머니", "아저씨", "아줌마", "여보", "자기", "자기야",
    # Japanese
    "お兄さん", "お兄ちゃん", "兄さん", "兄貴", "お姉さん", "お姉ちゃん", "姉さん",
    "先輩", "先生", "社長", "部長", "課長", "監督", "陛下", "殿下", "王様", "お母さん", "お父さん",
    # Chinese
    "哥", "哥哥", "大哥", "姐", "姐姐", "师兄", "師兄", "师姐", "師姐", "师父", "師父",
    "老板", "老闆", "经理", "經理", "总裁", "總裁", "老师", "老師", "陛下", "皇上", "殿下", "大人", "将军", "將軍",
    "妈妈", "媽媽", "爸爸", "父亲", "父親", "母亲", "母親",
    # Thai
    "พี่", "น้อง", "คุณ", "ท่าน", "บอส", "อาจารย์", "แม่", "พ่อ", "ฝ่าบาท", "พระองค์",
}


def is_generic_kinship_or_title(text: str) -> bool:
    """Return True if ``text`` is purely a generic kinship/title/honorific word, not a character name."""
    cleaned = re.sub(r"[\s\-_'’.,!?]+", " ", (text or "").strip()).strip().casefold()
    if not cleaned:
        return True
    if cleaned in GENERIC_KINSHIP_AND_TITLE_WORDS:
        return True
    compact = cleaned.replace(" ", "")
    return compact in GENERIC_KINSHIP_AND_TITLE_WORDS


def get_target_pronoun_pack(target_language: str) -> dict[str, Any] | None:
    """Return the optional pronoun/register pack for a target language, if available."""
    code = normalize_language_code(target_language)
    return TARGET_LANGUAGE_PRONOUN_PACKS.get(code)

PINYIN_INITIALS = {
    "c": "စ",
    "y": "ယ",
    "j": "ကျ",
    "q": "ချ",
    "s": "ဆ",
    "x": "ရှ",
    "sh": "ရှ",
}

PINYIN_EXAMPLES = {
    "ci": "စီ",
    "cao": "စောင်း",
    "ceng": "စန်း",
    "ye": "ယဲ့",
    "yan": "ယန်",
    "jing": "ကျင်",
    "qian": "ချန်",
    "si": "ဆီ",
    "xiang": "ရှန်း",
}

KOREAN_TITLE_DEFAULTS = {
    "사장님 / Sajang-nim": "သူဌေး",
    "회장님 / Hoejang-nim": "ဥက္ကဋ္ဌကြီး",
    "팀장님 / Team-jang-nim": "အဖွဲ့မှူး",
    "선배 / Sunbae": "စီနီယာ",
    "오빠 / Oppa": "အစ်ကို (brother/senior) or ကို/မောင် (confirmed romantic partner)",
    "형 / Hyung": "အစ်ကို",
    "누나 / Nuna, 언니 / Unnie": "အစ်မ",
}

REGISTER_RULES: dict[str, list[tuple[str, str, list[str]]]] = {
    "ko": [
        ("Deferential/Formal", "ko:formal", [r"(?:습니까|습니다|하십시오)(?:[\s.!?]|$)"]),
        ("Polite", "ko:polite", [r"(?:세요|어요|아요|해요|죠|주세요|봐주세요)(?:[\s.!?]|$)"]),
        ("Banmal/Informal", "ko:informal", [r"(?:야|어|아|지|냐|니)(?:[\s.!?]|$)"]),
    ],
    "zh": [
        ("Deferential/Formal", "zh:formal", [r"您老|您|阁下|閣下|微臣|陛下|本宫|本宮|殿下|请|請"]),
        ("Polite", "zh:polite", [r"请问|請問|师兄|師兄|老板|老闆|经理|經理|哥|姐"]),
        ("Informal", "zh:informal", [r"(?:老|小)[\u3400-\u9fff]"]),
    ],
    "yue": [
        ("Deferential/Formal", "yue:formal", [r"您|閣下|阁下|陛下|殿下|本宮|本宫"]),
        ("Polite", "yue:polite", [r"唔該|多謝|大佬|師兄|师兄"]),
        ("Informal", "yue:informal", [r"咪|哩|佢|仔|嘞|㗎|囉"]),
    ],
    "th": [
        ("Deferential/Formal", "th:formal", [r"เจ้าค่ะ|กระผม|ดิฉัน|ท่าน|พระองค์|ฝ่าบาท"]),
        ("Polite", "th:polite", [r"ครับ|ค่ะ|คุณ|พี่|น้อง"]),
        ("Informal/Intimate", "th:informal", [r"กู|มึง|แก|เค้า|เตง"]),
    ],
    "ja": [
        ("Formal/Keigo", "ja:formal", [r"ございます|いたします|申し上げます|いらっしゃい|くださいます"]),
        ("Polite/Desu-Masu", "ja:polite", [r"(?:です|ます|でした|ました|ません|でしょう)(?:[\s。！？!?]|$)"]),
        ("Casual/Plain", "ja:casual", [r"(?:だろ|だぜ|だよな|じゃねえ|てめえ|お前)(?:[\s。！？!?]|$)"]),
    ],
}

KOREAN_HONORIFIC_PATTERNS: list[tuple[str, str, str]] = [
    ("oppa", r"(?<![가-힣])오빠(?:님)?(?![가-힣])|\boppa\b", "အစ်ကို / ကို"),
    ("nuna", r"(?<![가-힣])누나(?:님)?(?![가-힣])|\b(?:nuna|noona)\b", "အစ်မ"),
    ("hyung", r"(?<![가-힣])형(?:님)?(?![가-힣])|\b(?:hyung|hyeong)\b", "အစ်ကို"),
    ("unnie", r"(?<![가-힣])언니(?:님)?(?![가-힣])|\b(?:unnie|eonni)\b", "အစ်မ"),
    ("sajangnim", r"(?<![가-힣])사장님(?![가-힣])|\bsajang-?nim\b", "သူဌေး"),
    ("hoejangnim", r"(?<![가-힣])회장님(?![가-힣])|\bhoejang-?nim\b", "ဥက္ကဋ္ဌကြီး"),
    ("teamjangnim", r"(?<![가-힣])팀장님(?![가-힣])|\bteam-?jang-?nim\b", "အဖွဲ့မှူး"),
    ("sunbae", r"(?<![가-힣])선배(?:님)?(?![가-힣])|\bsunbae(?:-?nim)?\b", "စီနီယာ"),
]


def is_burmese(language: str) -> bool:
    return (language or "").strip().casefold() in BURMESE_NAMES


def normalize_language_code(language: str | None) -> str:
    if not language:
        return ""
    cleaned = language.strip().casefold()
    return LANGUAGE_ALIASES.get(cleaned, cleaned)


def infer_script_language(texts: list[str]) -> str:
    """Heuristically infer source language code from subtitle text when unspecified."""
    sample = "\n".join(texts[:80])
    hangul = len(re.findall(r"[\uac00-\ud7af]", sample))
    kana = len(re.findall(r"[\u3040-\u30ff]", sample))
    thai = len(re.findall(r"[\u0e00-\u0e7f]", sample))
    han = len(re.findall(r"[\u4e00-\u9fff]", sample))
    latin = len(re.findall(r"[A-Za-z]", sample))

    if hangul >= 20:
        return "ko"
    if kana >= 15:
        return "ja"
    if thai >= 20:
        return "th"
    if han >= 20 and kana < 5:
        return "zh"
    if latin >= 40:
        return "en"
    return ""


def clean_translation(text: str, language: str, strip_burmese_punctuation: bool = True) -> str:
    """Normalize whitespace and apply optional Burmese punctuation rules."""
    cleaned = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    if is_burmese(language) and strip_burmese_punctuation:
        cleaned = FORBIDDEN_BURMESE_PUNCT.sub(" ", cleaned)
    cleaned = "\n".join(re.sub(r"[ \t]+", " ", line).strip() for line in cleaned.splitlines())
    cleaned = "\n".join(line for line in cleaned.splitlines() if line)
    if not cleaned.strip():
        raise ValueError("Translation is empty after normalization")
    return cleaned


def detect_source_register(text: str | None, source_language: str | None = None) -> list[str]:
    """Return compact register tags scoped to the source language (e.g., ['ko:formal'])."""
    if not text:
        return []
    lang_code = normalize_language_code(source_language)
    if lang_code and lang_code in REGISTER_RULES:
        languages = [lang_code]
    elif not lang_code:
        # Infer from script inside this cue only if source_language wasn't specified
        inferred = infer_script_language([text])
        languages = [inferred] if inferred in REGISTER_RULES else []
    else:
        languages = []

    tags: list[str] = []
    for code in languages:
        for _category, tag, patterns in REGISTER_RULES[code]:
            if any(re.search(pat, text) for pat in patterns):
                if tag not in tags:
                    tags.append(tag)
    return tags


def detect_korean_honorifics(text: str | None) -> list[str]:
    """Flag explicit Korean kinship/title words present in source text or ASR."""
    if not text:
        return []
    hits: list[str] = []
    for name, pattern, _default in KOREAN_HONORIFIC_PATTERNS:
        if re.search(pattern, text, re.IGNORECASE):
            hits.append(name)
    return hits


def transliterate_pinyin_checks(reading: str) -> list[str]:
    """Return expected Burmese syllable anchors for known Mandarin pinyin syllables."""
    syllables = re.findall(r"[A-Za-züÜvV]+[1-5]?", reading or "")
    anchors: list[str] = []
    for raw in syllables:
        syllable = re.sub(r"[1-5]$", "", raw).casefold().replace("ü", "v")
        if syllable in PINYIN_EXAMPLES:
            anchors.append(PINYIN_EXAMPLES[syllable])
    return anchors


def build_mandarin_pinyin_guidance() -> str:
    """Compact Mandarin pinyin-to-Burmese phonetic rules (only injected for Mandarin + transliterate)."""
    return (
        "Mandarin name transliteration rules (for verified Mandarin names/places/titles only): "
        "C -> စ (never ဆ; Ci=စီ, Cao=စောင်း, Ceng=စန်း), "
        "Y -> ယ/ယဲ့ (never ရ; Ye=ယဲ့, Yan=ယန်), "
        "J/Q -> ကျ/ချ (never ကြ/ခြ; Jing=ကျင်, Qian=ချန်), "
        "S -> ဆ (Si=ဆီ), X/SH -> ရှ (Xiang=ရှန်း)."
    )


def build_korean_honorific_guidance() -> str:
    """Compact Korean title/kinship defaults for Burmese (only injected for Korean source)."""
    pairs = "; ".join(f"{k} -> {v}" for k, v in KOREAN_TITLE_DEFAULTS.items())
    return (
        "Korean honorific & title conventions (unless overridden by user rules or glossary): "
        + pairs
        + ". Respect source speech levels (formal/polite vs banmal) naturally."
    )
