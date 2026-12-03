"""Registration intake: pre-fill a new patient's details from the consultation recording or an old
prescription / discharge summary, before the patient exists.

The file is held under ``uploads/intake/<id>/`` until registration. Nothing found here is saved as
patient data until a person checks it on the form and registers. At registration the intake is
attached: the document becomes the patient's document (read again and confirmed as usual), and the
recording becomes the consent record, the transcript and the OPD draft.
"""

from __future__ import annotations

import base64
import json
import logging
import re
import uuid
from pathlib import Path
from typing import Any

from ..config import settings

logger = logging.getLogger(__name__)

DOC_TYPES = ("prescription", "discharge_summary")
FIELDS = ("name", "age", "sex", "phone", "address", "allergies", "problems")


# ------------------------------------------------------------------ storage

def _dir(intake_id: str) -> Path:
    if not re.fullmatch(r"itk_[0-9a-f]{12}", intake_id or ""):
        raise KeyError(intake_id)
    return settings.uploads_dir / "intake" / intake_id


def create(kind: str, filename: str, mime: str, contents: bytes, **extra: Any) -> dict[str, Any]:
    intake_id = f"itk_{uuid.uuid4().hex[:12]}"
    folder = _dir(intake_id)
    folder.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(filename or "upload").name)[:80] or "upload"
    path = folder / safe
    path.write_bytes(contents)
    meta = {"id": intake_id, "kind": kind, "filename": filename, "mime": mime, "path": str(path), "status": "pending", **extra}
    save(meta)
    return meta


def load(intake_id: str) -> dict[str, Any]:
    try:
        meta_path = _dir(intake_id) / "meta.json"
    except KeyError:
        raise KeyError(intake_id) from None
    if not meta_path.is_file():
        raise KeyError(intake_id)
    return json.loads(meta_path.read_text(encoding="utf-8"))


def save(meta: dict[str, Any]) -> None:
    (_dir(meta["id"]) / "meta.json").write_text(json.dumps(meta), encoding="utf-8")


# ------------------------------------------------------------------ reading text

def document_text(path: Path, mime: str) -> str:
    from .ocr import _pdf_text

    if mime == "application/pdf" or path.suffix.lower() == ".pdf":
        return _pdf_text(path)
    return ""


_RX_LINE = re.compile(r"^\s*(?:\d+[.)]\s*)?(?:tab|tablet|cap|capsule|syp|syrup|inj|injection|oint|drops?)\b\.?\s", re.I | re.M)


def guess_doc_type(text: str, filename: str = "") -> str:
    """prescription or discharge_summary, from what the document says (and its name as a hint)."""
    lowered = (text or "").lower()
    name = filename.lower()
    if "discharge" in lowered or "discharge" in name:
        return "discharge_summary"
    if len(_RX_LINE.findall(text or "")) >= 1 or "prescription" in lowered or "rx" in name or "prescription" in name:
        return "prescription"
    return "discharge_summary"


# ------------------------------------------------------------------ extraction

def _field(value: Any, confidence: float, source: str = "") -> dict[str, Any]:
    return {"value": value, "confidence": round(confidence, 2), "source": source.strip()[:160]}


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip(" .,:;-")


def _split(text: str) -> list[str]:
    return [_clean(p) for p in re.split(r"[,;]|\band\b", text) if _clean(p)]


_NONE = re.compile(r"^(nil|none|no|nkda|nka|no known( drug)? allerg(y|ies))\b", re.I)
_SEX = {"m": "Male", "male": "Male", "f": "Female", "female": "Female", "o": "Other", "other": "Other"}


def _allergies(raw: str, source: str, fields: dict[str, Any]) -> None:
    raw = _clean(raw)
    if not raw:
        return
    if _NONE.match(raw):
        fields["allergies"] = _field([], 0.85, source)
        fields["no_known_allergies"] = _field(True, 0.85, source)
    else:
        fields["allergies"] = _field(_split(raw), 0.8, source)


def parse_document(text: str) -> dict[str, Any]:
    """Labelled lines from a prescription or discharge summary ('Name: ...', 'Age/Sex: 34/F' ...)."""
    fields: dict[str, Any] = {}
    for line in (ln.strip() for ln in text.splitlines()):
        if not line:
            continue
        if "name" not in fields and (m := re.search(r"\b(?:patient(?:'s)?\s+)?name\s*[:\-]\s*(?:(?:mrs|miss|master|mr|ms|dr)\b\.?\s*)?([A-Za-z][A-Za-z .'-]{1,60}?)(?=\s{2,}|\s+(?:age|sex|gender|mrn|uhid|ip|op|date)\b|$)", line, re.I)):
            fields["name"] = _field(_clean(m.group(1)).title(), 0.85, line)
        if (m := re.search(r"\bage\s*/\s*(?:sex|gender)\s*[:\-]?\s*(\d{1,3})\s*(?:y(?:rs?|ears?)?)?\s*/\s*([MFO]|male|female|other)\b", line, re.I)):
            fields.setdefault("age", _field(int(m.group(1)), 0.85, line))
            fields.setdefault("sex", _field(_SEX[m.group(2).lower()], 0.85, line))
        if "age" not in fields and (m := re.search(r"\bage\s*[:\-]?\s*(\d{1,3})\b", line, re.I)):
            fields["age"] = _field(int(m.group(1)), 0.85, line)
        if "sex" not in fields and (m := re.search(r"\b(?:sex|gender)\s*[:\-]?\s*(male|female|other|[MFO])\b", line, re.I)):
            fields["sex"] = _field(_SEX[m.group(1).lower()], 0.85, line)
        if "phone" not in fields and (m := re.search(r"\b(?:phone|mobile|mob|contact|tel)\b\.?\s*(?:no\.?)?\s*[:\-]?\s*(\+?\d[\d \-]{6,17}\d)", line, re.I)):
            fields["phone"] = _field(_clean(m.group(1)), 0.8, line)
        if "address" not in fields and (m := re.search(r"\baddress\s*[:\-]\s*(.+)", line, re.I)):
            fields["address"] = _field(_clean(m.group(1)), 0.7, line)
        if "allergies" not in fields and (m := re.search(r"\ballerg(?:y|ies)\b\s*(?:to)?\s*[:\-]\s*(.+)", line, re.I)):
            _allergies(m.group(1), line, fields)
        if (m := re.search(r"\b(?:diagnos[ie]s|final diagnosis|provisional diagnosis|known case of|k/c/o|past history|co-?morbidities|problems?)\b\s*[:\-]\s*(.+)", line, re.I)):
            current = fields.get("problems", {}).get("value", [])
            fields["problems"] = _field(current + [p for p in _split(m.group(1)) if p not in current], 0.75, line)
    return fields


_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9}


# Spoken sex words and labels, normalised to the form's options: Male, Female or Other.
_SEX_SPOKEN = {
    "m": "Male", "male": "Male", "man": "Male", "boy": "Male",
    "f": "Female", "female": "Female", "woman": "Female", "girl": "Female",
    "o": "Other", "other": "Other", "transgender": "Other", "non-binary": "Other", "nonbinary": "Other",
    "intersex": "Other",
}

# --- name: "Patient name is Rahul Kumar", "Name: rahul kumar", "The patient's name is Anita", "My name is ..."
_NAME_TRIGGER = re.compile(
    # Speech recognition sometimes runs "name is" together ("Patient nameish ..."); read only after patient/my.
    r"\b(?:(?:(?:the\s+)?patient(?:'s|’s|s)?|my)\s+name\s?ish\b"
    r"|my\s+name\s+is|i\s+am\s+called|(?:the\s+)?patient(?:'s|’s|s)?\s+name\b(?:\s+is)?|name\s+is|name\s*[:\-])\s*[:\-]?\s*",
    re.I,
)
# "This is Arjun Menon" was read before; it is still read, but only before a capitalised word.
_THIS_IS = re.compile(r"\b[Tt]his\s+is\s+")
# "His father's name is ..." is somebody else's name.
_RELATIVE = re.compile(
    r"\b(?:father|mother|husband|wife|son|daughter|brother|sister|doctor|guardian|attendant|relative|friend)(?:'s|’s|s)?\s*$",
    re.I,
)
_TITLE = re.compile(r"^(?:mrs|mr|ms|miss|master|dr|smt|shri|sri)\.?\s+", re.I)
_NAME_WORDS = re.compile(r"[A-Za-z][A-Za-z'’\-]*(?:\s+[A-Za-z][A-Za-z'’\-]*)*")
# Words that end a spoken name: "Rahul Kumar aged 45", "Anita is a female", "Ravi and he ...".
_NAME_STOP = {
    "age", "aged", "is", "was", "and", "a", "an", "the", "he", "she", "his", "her", "who", "with", "from",
    "has", "have", "had", "of", "years", "year", "yrs", "old", "male", "female", "man", "woman", "boy", "girl",
    "sex", "gender", "phone", "mobile", "number", "contact", "address", "presents", "presented", "complains",
    "complaining", "came", "comes", "reports", "patient", "by", "for", "since", "at", "on", "in", "to",
    "please", "okay", "ok", "uh", "um",
}
# A "name" that is really a measurement, a symptom or filler is not a name.
_NOT_A_NAME = {
    "temperature", "temp", "pulse", "bp", "blood", "pressure", "spo2", "oxygen", "saturation", "respiratory",
    "rate", "weight", "height", "sugar", "glucose", "fever", "cough", "pain", "headache", "vomiting",
    "breathlessness", "complaint", "complaints", "history", "examination", "diagnosis", "unknown", "not",
    "none", "nil", "no", "na", "patient", "doctor", "sir", "madam", "mister", "the", "this", "that", "it",
    "there", "here", "what", "your", "my",
}

# --- age: "42-year-old", "42 year old", "Age 32", "Age is 45", "Aged 45", "age45", "I am 34 years old".
# Every pattern needs an age word ("age", "years old"...), so pulse, BP or temperature values are never read.
_NOT_AGE_UNIT = r"(?!\d|\.\d|/|%)(?!\s*(?:%|kg|kgs|kilos?|cm|mm|mg|feet|ft|inch(?:es)?|bpm|degrees?|beats?|per)\b)"
_AGE_PATTERNS = (
    # "yar"/"yer" are common mishearings of "year"; accepted only between a number and "old" ("52-yar-old").
    re.compile(r"\b(\d{1,3})\s*-?\s*(?:years?|yrs?|yr|yars?|yers?)\s*-?\s*old\b", re.I),
    re.compile(r"\b(\d{1,3})\s*(?:years?|yrs?)\s+of\s+age\b", re.I),
    re.compile(r"\baged?\s*(?:is|was|of|:|-|=)?\s*(?:about\s+|around\s+)?(\d{1,3})" + _NOT_AGE_UNIT, re.I),
    re.compile(r"\b(?:i\s+am|i'm|i’m)\s+(\d{1,3})(?:\s*(?:years?|yrs?))?\b" + _NOT_AGE_UNIT, re.I),
    # "45 years, male" / "45 yrs female". "For 5 years" (a duration) is not an age.
    re.compile(r"\b(\d{1,3})\s*-?\s*(?:years?|yrs?)\s*,?\s*(?=(?:male|female|man|woman|boy|girl)\b)", re.I),
)

# --- sex
_SEX_LABEL = re.compile(r"\b(?:sex|gender)\s*(?:is|:|-)?\s*(male|female|other|transgender|non-?binary|intersex|m|f)\b", re.I)
_SEX_WORD = re.compile(r"\b(male|female|man|woman|boy|girl)\b", re.I)

# --- phone: needs a phone word and 7-15 digits, so "BP 110/70" or "pulse 108" never count.
_PHONE = re.compile(r"\b(?:phone|mobile|cell|contact|number)\b[^0-9+]{0,20}(\+?\d[\d \-]{6,17}\d)", re.I)

# --- allergies
_NKDA = re.compile(
    r"\bno\s+(?:known\s+)?(?:drug\s+)?allerg(?:y|ies)\b(?!\s+(?:to|of|with|for)\b)|\bnot\s+allergic\b(?!\s+to\s+(?!any(?:thing)?\b))"
    r"|\bnkda\b|\bdenie[sd]\s+(?:any\s+)?(?:known\s+)?(?:drug\s+)?allerg(?:y|ies)\b(?!\s+(?:to|of|with|for)\b)",
    re.I,
)
_ALLERGY = re.compile(r"\b(?:allergic\s+to|allerg(?:y|ies)\s+(?:to|of|with|for)|allerg(?:y|ies)\s*[:\-])\s*([a-zA-Z][a-zA-Z ,/-]*)", re.I)
_ALLERGY_END = re.compile(r"\s+(?:since|for|from|but|which|that|who|when|so|because|and\s+(?:he|she|is|was|has|had|developed|gets))\b.*$", re.I)
_NEGATED_BEFORE = re.compile(r"\b(?:no|not|denies|denied|without|negative\s+for|family)\s+(?:[a-z']+\s+)?$", re.I)
# "No known drug allergies except penicillin": the exception is a named allergy, not "none known".
# It counts only directly after the "none known" statement (optionally after a comma), so
# "No known allergies, takes all medicines except aspirin" stays "none known".
_EXCEPTION = r"(?:except(?:\s+for)?|other\s+than|apart\s+from)\s+(?:to\s+)?"
_NKDA_EXCEPT = re.compile(r"\s*,?\s*" + _EXCEPTION + r"([a-zA-Z][a-zA-Z ,/-]*)", re.I)
# "Except for penicillin, no known drug allergies": the exception comes first.
_EXCEPT_FIRST = re.compile(r"\s*" + _EXCEPTION + r"(.+)$", re.I)
# "NKDA. Except penicillin.": an exception sentence of its own, right after a "none known" sentence.
_SPLIT_EXCEPTION = re.compile(r"\s*" + _EXCEPTION + r"([a-zA-Z][a-zA-Z ,/-]*?)\s*[.!?]?\s*$", re.I)
# "No known drug allergy to penicillin" denies that one allergy (the general negation rule above
# allows only one word between "no" and the allergy, so "known drug" needs its own pattern).
_NEGATED_ALLERGY_BEFORE = re.compile(
    r"\b(?:no|not|denies|denied|without|negative\s+for)\s+(?:any\s+)?(?:known\s+)?(?:drug\s+|medication\s+|food\s+)?$",
    re.I,
)
# "Allergies: none except penicillin" / "Allergies: nil, except penicillin".
_NONE_EXCEPT = re.compile(r"(?:nil|none|no|nkda|nka|no known(?: drug)? allerg(?:y|ies))\b\s*,?\s*" + _EXCEPTION + r"(.+)$", re.I)
# "...except as noted below", "...other than that": the exception names no allergy here.
_EXCEPT_FILLER = re.compile(
    r"(?:as|that|this|these|those|what|which|the\s+(?:above|below|following|ones?|same)|ones?|mentioned|noted|stated|"
    r"listed|documented|discussed|previously|earlier|before|above|below|said)\b",
    re.I,
)
# An exception ends at the next clause: "penicillin, she has diabetes" is only "penicillin".
_CLAUSE_BREAK = re.compile(
    r"(?:^|[,;]|\s)\s*(?:she|he|they|it|the\s+patient|patient|who|which|but|so|because|since|has|have|had|is|was|"
    r"are|were|will|otherwise)\b.*$",
    re.I,
)
_ALLERGY_PREFIX = re.compile(r"^(?:an?\s+)?(?:allerg(?:y|ies)|allergic)\s+(?:to|of)\s+", re.I)
# "His mother is allergic to penicillin" is somebody else's allergy.
_RELATIVE_ALLERGY = re.compile(
    r"\b(?:mother|father|wife|husband|son|daughter|brother|sister|sibling|grandmother|grandfather|uncle|aunt|"
    r"cousin|relative|friend|attendant|neighbou?r)(?:'s|’s)?\s+(?:(?:is|was|has|had|also)\s+)*(?:an?\s+|known\s+)?$"
    r"|\bfamily\s+(?:history\s+)?(?:of\s+)?$",  # "Family history of allergy to penicillin"
    re.I,
)


def _exception_allergies(text: str) -> list[str]:
    """The allergies named in an exception ("except penicillin and sulfa drugs"), cut at the next clause.
    Filler ("as noted below", "the ones mentioned earlier") names none, so it gives an empty list."""
    text = _CLAUSE_BREAK.sub("", _ALLERGY_END.sub("", text)).strip(" ,;")
    if not text or _EXCEPT_FILLER.match(text):
        return []
    items = []
    for item in _split(text):
        item = _ALLERGY_PREFIX.sub("", item).strip()  # "allergy to penicillin" is "penicillin"
        if item and not _EXCEPT_FILLER.match(item) and len(item.split()) <= 5:
            items.append(item)
    return items

# --- known problems: only these conditions are read, and only after a history phrase.
_PROBLEM_TRIGGER = re.compile(
    r"\b(?:i\s+have|i've\s+got|i\s+suffer\s+from|known\s+case\s+of|k/?c/?o|(?:past\s+)?history\s+of|h/o"
    r"|suffer(?:s|ing)\s+from|diagnosed\s+with|(?:the\s+)?patient\s+has|(?:he|she)\s+has)\b",
    re.I,
)
_CONDITIONS = (  # most specific first
    (r"type\s*(?:1|one|i)\s+diabetes(?:\s+mellitus)?", "Type 1 diabetes mellitus"),
    (r"type\s*(?:2|two|ii)\s+diabetes(?:\s+mellitus)?", "Type 2 diabetes mellitus"),
    (r"diabetes\s+mellitus", "Diabetes mellitus"),
    (r"diabetes", "Diabetes"),
    (r"(?:systemic\s+)?hypertension", "Hypertension"),
    (r"high\s+blood\s+pressure", "High blood pressure"),
    (r"bronchial\s+asthma", "Bronchial asthma"),
    (r"asthma", "Asthma"),
    (r"hypothyroidism", "Hypothyroidism"),
    (r"hyperthyroidism", "Hyperthyroidism"),
    (r"thyroid(?:\s+disease|\s+disorder|\s+problem)?", "Thyroid"),
    (r"copd|chronic\s+obstructive\s+pulmonary\s+disease", "COPD"),
    (r"coronary\s+artery\s+disease", "Coronary artery disease"),
    (r"isch(?:a)?emic\s+heart\s+disease", "Ischaemic heart disease"),
    (r"heart\s+disease", "Heart disease"),
    (r"chronic\s+kidney\s+disease|ckd", "Chronic kidney disease"),
    (r"kidney\s+disease", "Kidney disease"),
    (r"epilepsy|seizure\s+disorder", "Epilepsy"),
    (r"tuberculosis", "Tuberculosis"),
)
# Up to three words may sit between the phrase and the condition ("type two", "a history of", "uncontrolled").
_CONDITION_RES = tuple((re.compile(r"^(?:[a-z'’\-]+\s+){0,3}?(?:%s)\b" % pattern, re.I), label) for pattern, label in _CONDITIONS)
_NEGATION = re.compile(r"\b(?:no|not|never|without|denies|denied)\b", re.I)


def _spoken_name(s: str) -> str | None:
    triggers = [(m, False) for m in _NAME_TRIGGER.finditer(s)] + [(m, True) for m in _THIS_IS.finditer(s)]
    for m, needs_capital in triggers:
        if _RELATIVE.search(s[: m.start()]):
            continue
        rest = _TITLE.sub("", s[m.end():].lstrip())
        if needs_capital and not rest[:1].isupper():
            continue
        found = _NAME_WORDS.match(rest)
        if not found:
            continue
        words: list[str] = []
        for word in found.group(0).split():
            if word.lower().strip("'’-") in _NAME_STOP:
                break
            words.append(word)
            if len(words) == 4:
                break
        if not words or len(words[0]) < 2 or any(w.lower().strip("'’-") in _NOT_A_NAME for w in words):
            continue
        end = re.match(r"\s+".join(map(re.escape, words)), rest).end()
        if re.match(r"\s*(?:is|was|:|-|=)?\s*\d", rest[end:]):
            continue  # "Temperature is 101": a reading, not a name
        return " ".join(w[:1].upper() + w[1:] if w.islower() else w for w in words)
    return None


# A number straight after a reading's name ("Temperature 101 ...", "pulse 96 ...") is that reading, not the age.
_VITAL_BEFORE = re.compile(
    r"\b(?:temperature|temp|pulse|bp|blood\s+pressure|rate|saturation|spo2|sugar|glucose|weight|height)\s*(?:is|was|of|:|-|=)?\s*$",
    re.I,
)


def _spoken_age(s: str) -> int | None:
    for pattern in _AGE_PATTERNS:
        for m in pattern.finditer(s):
            age = int(m.group(1))
            if 0 <= age <= 130 and not _VITAL_BEFORE.search(s[: m.start(1)]):
                return age
    return None


def _spoken_problems(s: str) -> list[str]:
    found: list[str] = []
    for m in _PROBLEM_TRIGGER.finditer(s):
        if _NEGATED_BEFORE.search(s[: m.start()]):
            continue  # "no history of", "family history of"
        for item in re.split(r",|;|\band\b|&|\bas well as\b", s[m.end():]):
            item = item.strip()
            if not item or _NEGATION.search(item):
                continue
            for regex, label in _CONDITION_RES:
                if regex.match(item):
                    if label not in found:
                        found.append(label)
                    break
    return found


def parse_transcript(text: str) -> dict[str, Any]:
    """What was said about the patient ('patient name is ...', '42-year-old male', 'allergic to ...').

    Only details stated in the transcript are returned; anything unclear is left out for the form."""
    fields: dict[str, Any] = {}
    # Allergies are read from every sentence: a named allergy anywhere outranks "no known allergies".
    named_allergies: list[str] = []
    allergy_source = nkda_source = ""
    previous_was_nkda = False  # the sentence before said "no known allergies" with no exception
    nkda_cancelled = False  # a later "Except as noted below." means exceptions exist: never "none known"
    # A title's full stop ("Mr. Rahul") does not end the sentence.
    for sentence in re.split(r"(?<![Mm]r\.)(?<![Mm]rs\.)(?<![Mm]s\.)(?<![Dd]r\.)(?<=[.?!])\s+|\n", text or ""):
        s = sentence.strip()
        if not s:
            continue
        if "name" not in fields and (name := _spoken_name(s)):
            fields["name"] = _field(name, 0.7, s)
        if "age" not in fields and (age := _spoken_age(s)) is not None:
            fields["age"] = _field(age, 0.7, s)
        if "sex" not in fields:
            if m := _SEX_LABEL.search(s):
                fields["sex"] = _field(_SEX_SPOKEN[m.group(1).lower()], 0.7, s)
            elif m := _SEX_WORD.search(s):
                fields["sex"] = _field(_SEX_SPOKEN[m.group(1).lower()], 0.6, s)
        if "phone" not in fields:
            for m in _PHONE.finditer(s):
                if 7 <= len(re.sub(r"\D", "", m.group(1))) <= 15:
                    fields["phone"] = _field(_clean(m.group(1)), 0.6, s)
                    break
        found: list[str] = []
        sentence_was_nkda = False
        if nkda := _NKDA.search(s):
            before = _EXCEPT_FIRST.match(s[: nkda.start()])  # "Except for penicillin, no known ..."
            after = _NKDA_EXCEPT.match(s, nkda.end())  # "No known ... except penicillin"
            if not (before or after):
                nkda_source = nkda_source or s
                sentence_was_nkda = True
            for exception in (before, after):
                if exception:
                    found += _exception_allergies(exception.group(1))
            # An exception names allergies, so the sentence never records "none known". A filler
            # exception ("except as noted below") names none: nothing is recorded, left for staff.
        elif previous_was_nkda and (split := _SPLIT_EXCEPTION.match(s)):
            # "NKDA. Except penicillin." Only a sentence that is nothing but the exception list counts:
            # "Other than that, he is fine" or "Apart from fever, no complaints" name no allergy.
            listed = split.group(1)
            if not _CLAUSE_BREAK.search(listed) and not re.search(r"\b(?:no|not|none|nil)\b", listed, re.I):
                named = _exception_allergies(listed)
                found += named
                if not named:  # "NKDA. Except as noted below.": exceptions exist but are not named here,
                    nkda_source = ""  # so "none known" is not recorded either; left for staff
                    nkda_cancelled = True
        for m in _ALLERGY.finditer(s):
            if (
                _NEGATED_BEFORE.search(s[: m.start()])
                or _NEGATED_ALLERGY_BEFORE.search(s[: m.start()])  # "No known drug allergy to penicillin"
                or _RELATIVE_ALLERGY.search(s[: m.start()])
            ):
                continue
            raw = _clean(_ALLERGY_END.sub("", m.group(1)))
            if none_except := _NONE_EXCEPT.match(raw):  # "Allergies: none except penicillin"
                found += _exception_allergies(none_except.group(1))
            elif _NONE.match(raw):  # "Allergies: none"
                nkda_source = nkda_source or s
                sentence_was_nkda = True
            elif raw:
                found += _split(raw)
            break
        previous_was_nkda = sentence_was_nkda
        for allergy in found:
            if allergy.lower() not in {a.lower() for a in named_allergies}:
                named_allergies.append(allergy)
                allergy_source = allergy_source or s
        if problems := _spoken_problems(s):
            current = fields.get("problems", {}).get("value", [])
            added = [p for p in problems if p not in current]
            if added:
                fields["problems"] = _field(current + added, 0.6, s)
    if named_allergies:
        fields["allergies"] = _field(named_allergies, 0.8, allergy_source)
    elif nkda_source and not nkda_cancelled:
        _allergies("none", nkda_source, fields)
    return fields


# ------------------------------------------------------------------ model output, checked

LIVE_KEYS = ("name", "age", "sex", "phone", "address", "allergies", "no_known_allergies", "problems")
_ALLERGY_KEYS = ("allergies", "no_known_allergies")

_SYSTEM_PROMPT = (
    "You read one {source} and return the patient's own registration details as JSON:\n"
    '{{"fields": {{"<key>": {{"value": ..., "confidence": 0-1, "source": "<the exact words it came from>"}}}}}}\n'
    "Keys, each included only when clearly stated:\n"
    "- name: string, the patient's own full name without titles (never a relative's or a doctor's name)\n"
    "- age: integer, years, 0-130\n"
    '- sex: exactly "Male", "Female" or "Other", only when stated (male, female, man, woman...); never inferred from the name\n'
    "- phone: string, the phone number as stated\n"
    "- address: string\n"
    "- allergies: list of strings (substance, and reaction when stated)\n"
    "- no_known_allergies: true only when the text says the patient has no known allergies\n"
    "- problems: list of strings, the patient's known long-term conditions or past diagnoses (not today's symptoms)\n"
    "The text may be an automatic transcription: names can be in lower case; write them capitalised. "
    "Blood pressure, pulse, temperature, saturation and other readings are never the age or the phone number. "
    "Leave out anything unclear, garbled or not stated. Never guess."
)


def _confidence(value: Any, default: float = 0.7) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return default if number != number else min(max(number, 0.0), 1.0)


def _norm_name(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    name = _TITLE.sub("", re.sub(r"\s+", " ", value).strip(" .,:;-"))
    if not 2 <= len(name) <= 80 or not re.search(r"[^\W\d_]", name) or re.search(r"[\d@#/\\()\[\]{}<>=+*_%$&|~^:;!?]", name):
        return None
    if any(w.lower().strip(".'’-") in _NOT_A_NAME for w in name.split()):
        return None
    return " ".join(w[:1].upper() + w[1:] if w.islower() else w for w in name.split())


def _norm_age(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, float):
        if not value.is_integer():
            return None
        value = int(value)
    if isinstance(value, str):
        m = re.fullmatch(r"\s*(\d{1,3})(?:\.0+)?\s*(?:y|yr|yrs|years?)?(?:\s*old)?\s*", value, re.I)
        value = int(m.group(1)) if m else None
    return value if isinstance(value, int) and 0 <= value <= 130 else None


def _norm_sex(value: Any) -> str | None:
    return _SEX_SPOKEN.get(value.strip().lower()) if isinstance(value, str) else None


def _norm_phone(value: Any) -> str | None:
    if isinstance(value, int) and not isinstance(value, bool):
        value = str(value)
    if not isinstance(value, str):
        return None
    phone = re.sub(r"\s+", " ", value).strip(" .,;")
    if not re.fullmatch(r"\+?\d[\d \-]{5,18}\d", phone) or not 7 <= len(re.sub(r"\D", "", phone)) <= 15:
        return None
    return phone


def _norm_text(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    text = re.sub(r"\s+", " ", value).strip()
    return text[:200] if text else None


def _norm_list(value: Any) -> list[str] | None:
    if isinstance(value, str):
        value = _split(value)
    if not isinstance(value, list):
        return None
    out: list[str] = []
    for item in value:
        if isinstance(item, bool) or not isinstance(item, (str, int, float)):
            continue
        text = re.sub(r"\s+", " ", str(item)).strip(" .,;")[:120]
        if text and text.lower() not in {x.lower() for x in out}:
            out.append(text)
    return out


def _norm_true(value: Any) -> bool | None:
    if value is True or (isinstance(value, str) and value.strip().lower() in {"true", "yes"}):
        return True
    return None


_NORMALISERS = {
    "name": _norm_name, "age": _norm_age, "sex": _norm_sex, "phone": _norm_phone, "address": _norm_text,
    "allergies": _norm_list, "no_known_allergies": _norm_true, "problems": _norm_list,
}


# Digit groups joined by spaces, hyphens, or a dot written between digits ("98765.43210"). Commas,
# slashes and words always separate numbers, so "BP 110/70, pulse 98" stays three numbers.
_NUMBER_SPAN = re.compile(r"\+?\d+(?:(?:[ \-]+|\.(?=\d))\d+)*")
# Words that make a sex word describe somebody else: "female doctor", "gentleman friend".
_OTHER_PERSON_AFTER = re.compile(
    r"\s+(?:doctor|nurse|attendant|relative|companion|staff|visitor|consultant|resident|colleague|friend|"
    r"physician|surgeon|therapist|technician)s?\b",
    re.I,
)
# ...or that introduce somebody else: "with a man", "seen by a female", "her husband, a man".
_OTHER_PERSON_BEFORE = re.compile(
    r"\b(?:with|by|his|her|their|wife|husband|mother|father|son|daughter|brother|sister|relative|friend)"
    r",?\s+(?:[\w'-]+\s+){0,2}$",
    re.I,
)
# "45-year-old lady", "50 year old gentleman": a clear description of the patient, not "lady doctor".
_SEX_DESCRIPTION = re.compile(r"\b\d{1,3}\s*-?\s*(?:years?|yrs?|yr)\s*-?\s*(?:old\s+)?(lady|gentleman)\b", re.I)
_SEX_DESCRIPTION_WORDS = {"lady": "Female", "gentleman": "Male"}
# Clinical age/sex shorthand: "45/F", "Age/sex 45/M". A reading such as "120/80" has no letter.
_AGE_SEX_SHORTHAND = re.compile(r"(?<![\d/])(\d{1,3})\s*(?:y(?:rs?|ears?)?)?\s*/\s*([mf])\b(?![/\w])", re.I)
# The shorthand must end its phrase ("45/F with cough", "45/M."), so "1/m dose" is not a sex.
_SHORTHAND_END = re.compile(
    r"\s*(?:$|[,.;:)\-]|(?:with|c/o|complaining|complains|presents?|presenting|known|k/c/o|came|admitted|"
    r"brought|having|has|for|and)\b)",
    re.I,
)
# ...and must not be part of an address or a place ("Flat 3/F", "Ward 2/M").
_SHORTHAND_PLACE_BEFORE = re.compile(r"\b(?:flat|floor|house|door|block|plot|room|ward|bed|apt|apartment|no)\.?\s*$", re.I)
# "45 yo", "45 y/o": an age abbreviation the age rules do not read.
_AGE_YO = re.compile(r"\b(\d{1,3})\s*(?:yo|y/o|y\.o\.?)(?![\w/])", re.I)


def _age_sex_shorthand(text: str) -> list[tuple[int, str]]:
    """(age, sex) pairs from clinical shorthand that clearly describes a person's age and sex."""
    pairs = []
    for m in _AGE_SEX_SHORTHAND.finditer(text):
        before = text[: m.start()]
        if (
            int(m.group(1)) <= 130
            and _SHORTHAND_END.match(text, m.end())
            and not _SHORTHAND_PLACE_BEFORE.search(before)
            and not _OTHER_PERSON_BEFORE.search(before)
        ):
            pairs.append((int(m.group(1)), _SEX_SPOKEN[m.group(2).lower()]))
    return pairs


def _stated_ages(text: str) -> set[int]:
    """Ages said in a clear age context ("45 years old", "age 45", "45-year-old", "45/F"), never a
    reading (BP, pulse, temperature) or a duration ("fever for 3 days")."""
    ages = set()
    for pattern in (*_AGE_PATTERNS, _AGE_YO):
        for m in pattern.finditer(text):
            if not _VITAL_BEFORE.search(text[: m.start(1)]):
                ages.add(int(m.group(1)))
    ages |= {age for age, _ in _age_sex_shorthand(text)}
    return {age for age in ages if 0 <= age <= 130}


def _stated_sexes(text: str) -> set[str]:
    """Sexes said explicitly about the patient: a sex word, a sex/gender label, "45-year-old lady", or
    "45/F". Never from a name, pronoun or title, and never a word describing somebody else."""
    lowered = text.lower()
    stated = set()
    for m in re.finditer(r"[a-z-]+", lowered):
        word = m.group(0)
        if (
            len(word) > 1 and word != "other" and word in _SEX_SPOKEN
            and not _OTHER_PERSON_AFTER.match(lowered, m.end())
            and not _OTHER_PERSON_BEFORE.search(lowered[: m.start()])
        ):
            stated.add(_SEX_SPOKEN[word])
    for m in _SEX_LABEL.finditer(text):
        if not text[m.end(): m.end() + 1] == "/":  # "Sex: M/F not recorded" states neither
            stated.add(_SEX_SPOKEN[m.group(1).lower()])
    for m in _SEX_DESCRIPTION.finditer(text):
        if not _OTHER_PERSON_AFTER.match(text, m.end()) and not _OTHER_PERSON_BEFORE.search(text[: m.start()]):
            stated.add(_SEX_DESCRIPTION_WORDS[m.group(1).lower()])
    stated |= {sex for _, sex in _age_sex_shorthand(text)}
    return stated


def _phone_in_text(digits: str, text: str) -> bool:
    """True when the phone's digits are exactly one spoken number: whole consecutive digit groups of
    one number span (so a following "45 years" does not block it), optionally with a 91 or 0 prefix.
    A span right after a reading's name (BP, pulse...) is never a phone number."""
    for m in _NUMBER_SPAN.finditer(text):
        if _VITAL_BEFORE.search(text[: m.start()]):
            continue
        groups = [g for g in re.split(r"[ \-.+]+", m.group(0)) if g]
        for i in range(len(groups)):
            for j in range(i + 1, len(groups) + 1):
                run = "".join(groups[i:j])
                if digits in (run, "91" + run, "0" + run) or run in ("91" + digits, "0" + digits):
                    return True
    return False


def _grounded(key: str, value: Any, text: str) -> bool:
    """A name, phone number, age or sex the model gives must be stated in the text it read (a guard
    against invented values). Matching is whole-word / whole-number, so "Ram" is not found in
    "program" and digits from separate readings ("BP 110/70, pulse 98") never join into a phone."""
    lowered = text.lower()
    if key == "name":
        return all(
            re.search(r"(?<!\w)" + re.escape(word.lower().strip(".")) + r"(?!\w)", lowered)
            for word in value.split()
        )
    if key == "phone":
        return _phone_in_text(re.sub(r"\D", "", value), text)
    if key == "age":
        # Only an age said in a clear age context counts ("45 years old", "age 45", "45/F").
        return value in _stated_ages(text)
    if key == "sex":
        # Only an explicit statement about the patient counts (never a name, pronoun or title, and
        # never a word about somebody else). "other" alone is an ordinary English word.
        return value in _stated_sexes(text)
    return True


def normalise_fields(raw: Any, text: str = "") -> dict[str, Any]:
    """Model output in the form's shape: {key: {value, confidence, source}}, with checked types and values.
    Unknown keys and values of the wrong type or out of range are dropped."""
    if not isinstance(raw, dict):
        return {}
    out: dict[str, Any] = {}
    for key in LIVE_KEYS:
        item = raw.get(key)
        if item is None:
            continue
        if not isinstance(item, dict):
            item = {"value": item}
        if "value" not in item:
            continue
        value = _NORMALISERS[key](item["value"])
        if value is None or value == [] or (text and not _grounded(key, value, text)):
            continue
        source = item.get("source")
        out[key] = _field(value, _confidence(item.get("confidence")), source if isinstance(source, str) else "")
    if "allergies" in out and "no_known_allergies" in out:
        del out["no_known_allergies"]  # a named allergy outranks "none known"
    if "no_known_allergies" in out:
        nkda = out["no_known_allergies"]
        out["allergies"] = _field([], nkda["confidence"], nkda["source"])
    return out


def _live(text: str, image: tuple[bytes, str] | None, kind: str) -> dict[str, Any] | None:
    """Model extraction through the project's configured provider (OpenAI or Hugging Face, see llm._client).
    Values are checked before use; ones that are not in the source are left out."""
    from .llm import _client

    client = _client()
    source = "consultation transcript" if kind == "audio" else "previous prescription or discharge summary"
    content: Any
    if image:
        data, mime = image
        content = [
            {"type": "text", "text": f"Extract the patient's details from this {source}."},
            {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"}},
        ]
    else:
        content = f"Extract the patient's details from this {source}. Treat it as the only source.\n\n{text[:20000]}"
    response = client.chat.completions.create(
        model=settings.active_model,
        temperature=0,
        response_format={"type": "json_object"},
        messages=[
            {"role": "system", "content": _SYSTEM_PROMPT.format(source=source)},
            {"role": "user", "content": content},
        ],
        timeout=60,
    )
    data = json.loads(response.choices[0].message.content or "{}")
    fields = normalise_fields(data.get("fields") if isinstance(data, dict) else None, "" if image else text)
    return fields or None


def _combine(model: dict[str, Any], rules: dict[str, Any]) -> tuple[dict[str, Any], str]:
    """Model values stay; the rule reader only fills keys the model left out. Allergies and
    "no known allergies" are one answer: when the model gave either, the rules do not add the other,
    except that named allergies are never dropped: every distinct allergy named by the model or by the
    rules is kept, and any named allergy outranks "none known"."""
    merged = dict(model)
    model_answered_allergies = any(key in model for key in _ALLERGY_KEYS)
    filled = False
    rule_allergies = (rules.get("allergies") or {}).get("value") or []
    model_allergies = (model.get("allergies") or {}).get("value") or []
    if rule_allergies and not model_allergies:
        merged.pop("no_known_allergies", None)
        merged["allergies"] = rules["allergies"]
        model_answered_allergies = filled = True
    elif rule_allergies:
        seen = {a.lower() for a in model_allergies}
        extra = [a for a in rule_allergies if a.lower() not in seen]
        if extra:
            merged.pop("no_known_allergies", None)
            merged["allergies"] = _field(model_allergies + extra, model["allergies"]["confidence"], model["allergies"]["source"])
            filled = True
    for key, field in rules.items():
        if key in merged or (key in _ALLERGY_KEYS and model_answered_allergies):
            continue
        merged[key] = field
        filled = True
    return merged, ("model+rules" if filled else "model")


def extract(kind: str, text: str, image: tuple[bytes, str] | None = None) -> tuple[dict[str, Any], str]:
    """(fields, method). The model first when live, with the rule reader filling what it left out;
    the rule reader alone otherwise. method is "model", "model+rules" or "rules"."""
    rules = parse_transcript(text) if kind == "audio" else parse_document(text)
    if settings.effective_llm_mode != "live" or not (text or image):
        return rules, "rules"
    try:
        model = _live(text, image, kind)
    except Exception as exc:  # any provider or format failure: the rule reader still answers
        status = getattr(exc, "status_code", None)
        # Only the error type and HTTP status are logged: never the message, which can echo patient text.
        logger.warning(
            "Intake %s: AI extraction failed (%s%s, provider %s); using the rule reader.",
            kind, type(exc).__name__, f", HTTP {status}" if status else "", settings.active_llm_provider,
        )
        return rules, "rules"
    if not model:
        return rules, "rules"
    return _combine(model, rules)
