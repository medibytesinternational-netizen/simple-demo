"""New patient voice intake: reading the patient's details from the consultation transcript.

All names, numbers and transcripts here are synthetic.
"""

from __future__ import annotations

import json
import logging
from dataclasses import replace
from types import SimpleNamespace

import pytest

from app.config import settings
from app.services import intake
from app.services.intake import extract, normalise_fields, parse_transcript

from .helpers import FakeMediBytesHTTP


def values(text: str) -> dict:
    return {key: field["value"] for key, field in parse_transcript(text).items()}


# ------------------------------------------------------------------ rules: name

@pytest.mark.parametrize(
    "text, name",
    [
        ("Patient name is Rahul Kumar.", "Rahul Kumar"),
        ("Name: rahul kumar.", "Rahul Kumar"),
        ("The patient's name is Anita.", "Anita"),
        ("patients name is meena iyer, age 40.", "Meena Iyer"),
        ("Patient name Suresh Rao aged 61, he is a man.", "Suresh Rao"),
        ("Patient name is Mr. Vikram Shetty.", "Vikram Shetty"),
        ("My name is Arjun Menon. I am 45 years old.", "Arjun Menon"),
        ("This is Kavya Pillai.", "Kavya Pillai"),
        ("Patient name is neha joshi male", "Neha Joshi"),  # stops before 'male'; sex is read separately
    ],
)
def test_name_formats(text, name):
    assert values(text)["name"] == name


@pytest.mark.parametrize(
    "text",
    [
        "Patient name is Temperature is 101.",  # the name was lost in transcription: do not invent one
        "Patient name is 101.",
        "Patient name is pulse rate 108.",
        "Patient namej age45 Male.",  # garbled
        "His father's name is Ramesh Gupta.",  # someone else's name
        "This is a 45-year-old woman.",
        "this is fever since morning.",
        "Patient name is fever and cough.",
    ],
)
def test_unclear_or_wrong_names_are_left_out(text):
    assert "name" not in values(text)


# ------------------------------------------------------------------ rules: age

@pytest.mark.parametrize(
    "text, age",
    [
        ("A 42-year-old male with fever.", 42),
        ("A 42 year old man.", 42),
        ("Age 32 female.", 32),
        ("Patient age is 45.", 45),
        ("Aged 45, presents with cough.", 45),
        ("Patient namej age45 Male.", 45),
        ("I am 34 years old.", 34),
        ("I am 34.", 34),
        ("60 years of age.", 60),
        ("45 years, male.", 45),
        ("A 0 year old boy.", 0),
        ("Age: 130.", 130),
    ],
)
def test_age_formats(text, age):
    assert values(text)["age"] == age


@pytest.mark.parametrize(
    "text",
    [
        "Temperature 101 degrees Fahrenheit, pulse 108 beats per minute.",
        "Blood pressure 110/70 mmHg, respiratory rate 28, saturation 98%.",
        "Known diabetic for 5 years.",  # a duration is not an age
        "Age 145.",  # out of range
        "Dosage 500 mg twice daily. Stage 2 disease.",
        "I am 70 kg.",
    ],
)
def test_readings_and_durations_are_not_an_age(text):
    assert "age" not in values(text)


# ------------------------------------------------------------------ rules: common mishearings

@pytest.mark.parametrize(
    "text, name",
    [
        ("Patient nameish Ravi Shankar.", "Ravi Shankar"),
        ("patient name ish ravi shankar, 52 years old.", "Ravi Shankar"),
        ("My nameish Meena Iyer.", "Meena Iyer"),
    ],
)
def test_nameish_is_read_as_name_is(text, name):
    assert values(text)["name"] == name


@pytest.mark.parametrize(
    "text",
    [
        "Patient nameish 52-yar-old male.",  # the name itself was not heard: none is invented
        "Patient nameish A 52-year-old male.",
        "Patient nameish temperature 101.",
        "Nameish Ravi.",  # no 'patient'/'my' before it
        "The fever is nameish.",
    ],
)
def test_nameish_never_invents_a_name(text):
    assert "name" not in values(text)


@pytest.mark.parametrize("text, age", [("Patient nameish 52-yar-old male.", 52), ("A 40 yer old woman.", 40), ("A 7-yars-old boy.", 7)])
def test_misheard_year_old_is_read_as_an_age(text, age):
    assert values(text)["age"] == age


@pytest.mark.parametrize(
    "text",
    ["Yar-old cough.", "Pulse 96 yar.", "A 52-yar male.", "52 yer.", "Temperature 101 yar old.", "Pulse 96 years old.", "BP 130 years old."],
)
def test_misheard_year_needs_a_number_and_old_and_never_reads_a_vital(text):
    assert "age" not in values(text)


def test_the_tested_recording_reads_age_and_sex_but_no_name():
    got = values("Patient nameish 52-yar-old male. Mobile He hase and cough three days. Temperature 101, pulse 96, BP 130/80.")
    assert got == {"age": 52, "sex": "Male"}


# ------------------------------------------------------------------ rules: sex

@pytest.mark.parametrize(
    "text, sex",
    [
        ("A 42-year-old male.", "Male"),
        ("Age 32 female.", "Female"),
        ("He is a man of 50.", "Male"),
        ("A woman with headache.", "Female"),
        ("A 10 year old girl.", "Female"),
        ("Gender: other.", "Other"),
        ("Sex F.", "Female"),
    ],
)
def test_sex_is_normalised_to_the_form_options(text, sex):
    assert values(text)["sex"] == sex


def test_sex_is_never_inferred_from_the_name():
    assert "sex" not in values("Patient name is Priya Sharma. Age 30.")
    assert "sex" not in values("Patient name is Rahul Verma.")


# ------------------------------------------------------------------ rules: phone

def test_phone_is_read_and_readings_are_not_a_phone():
    assert values("Mobile number 98765 43210.")["phone"] == "98765 43210"
    assert values("Phone is +91 98765-43210.")["phone"] == "+91 98765-43210"
    assert "phone" not in values("Pulse 108, BP 110/70, temperature 101, respiratory rate 28.")
    assert "phone" not in values("Number of episodes 3.")


# ------------------------------------------------------------------ rules: allergies

@pytest.mark.parametrize(
    "text, allergies",
    [
        ("He is allergic to penicillin.", ["penicillin"]),
        ("Allergy to penicillin.", ["penicillin"]),
        ("He has an allergy of penicillin rash.", ["penicillin rash"]),
        ("She has an allergy to sulfa drugs.", ["sulfa drugs"]),
        ("Allergic to penicillin and sulfa.", ["penicillin", "sulfa"]),
        ("Allergic to aspirin since childhood.", ["aspirin"]),
        ("Allergies: ibuprofen.", ["ibuprofen"]),
    ],
)
def test_allergies(text, allergies):
    got = values(text)
    assert got["allergies"] == allergies
    assert "no_known_allergies" not in got


@pytest.mark.parametrize("text", ["No known drug allergies.", "No allergies.", "NKDA.", "Denies any drug allergies.", "Not allergic to anything."])
def test_no_known_allergies_keeps_its_representation(text):
    got = values(text)
    assert got["no_known_allergies"] is True and got["allergies"] == []


def test_a_negated_single_allergy_is_not_recorded_as_an_allergy():
    for text in ("No allergy to penicillin.", "Not allergic to penicillin."):
        got = values(text)
        assert "allergies" not in got and "no_known_allergies" not in got


# ------------------------------------------------------------------ rules: known problems

@pytest.mark.parametrize(
    "text, problems",
    [
        ("Known case of type two diabetes mellitus for five years.", ["Type 2 diabetes mellitus"]),
        ("History of bronchial asthma.", ["Bronchial asthma"]),
        ("She has a history of bronchi- bronchial asthma since childhood.", ["Bronchial asthma"]),
        ("Patient has diabetes.", ["Diabetes"]),
        ("Patient has diabetes and hypertension.", ["Diabetes", "Hypertension"]),
        ("K/C/O hypertension, hypothyroidism.", ["Hypertension", "Hypothyroidism"]),
        ("I have asthma.", ["Asthma"]),
    ],
)
def test_known_problems(text, problems):
    assert values(text)["problems"] == problems


@pytest.mark.parametrize(
    "text",
    [
        "No history of diabetes.",
        "Family history of hypertension.",
        "Patient has fever and cough for three days.",
        "He has pain in the abdomen.",
        "Patient has no diabetes.",
    ],
)
def test_unrelated_or_negated_words_are_not_problems(text):
    assert "problems" not in values(text)


# ------------------------------------------------------------------ rules: whole transcripts

def test_a_full_synthetic_consultation():
    text = (
        "Patient name is ravi shankar. A 52-year-old male. Mobile number 91234 56789. "
        "He has fever and cough for three days. Temperature 101 degrees, pulse 96 per minute, BP 130/80. "
        "He is allergic to sulfa drugs. Known case of hypertension. Paracetamol and rest."
    )
    fields = parse_transcript(text)
    assert {k: v["value"] for k, v in fields.items()} == {
        "name": "Ravi Shankar", "age": 52, "sex": "Male", "phone": "91234 56789",
        "allergies": ["sulfa drugs"], "problems": ["Hypertension"],
    }
    assert all(field["source"] and 0 < field["confidence"] <= 1 for field in fields.values())


def test_missing_information_stays_blank():
    assert parse_transcript("Fever and cough for three days. Paracetamol and rest.") == {}
    assert parse_transcript("") == {}


# ------------------------------------------------------------------ model output normalisation

def test_model_output_is_normalised_to_the_form_shape():
    raw = {
        "name": {"value": "mrs. sunita rao", "confidence": 0.9, "source": "name is sunita rao"},
        "age": {"value": "45 years", "confidence": "0.8", "source": "45 years"},
        "sex": {"value": "female", "confidence": 2, "source": "female"},
        "phone": {"value": 9876543210, "source": "9876543210"},
        "allergies": {"value": "penicillin, sulfa", "source": "allergic to penicillin, sulfa"},
        "problems": {"value": ["Asthma", "asthma", "", None, True], "source": "asthma"},
        "address": {"value": "  12 MG Road  "},
        "unknown_key": {"value": "x"},
    }
    out = normalise_fields(raw)
    assert {k: v["value"] for k, v in out.items()} == {
        "name": "Sunita Rao", "age": 45, "sex": "Female", "phone": "9876543210",
        "address": "12 MG Road", "allergies": ["penicillin", "sulfa"], "problems": ["Asthma"],
    }
    assert out["sex"]["confidence"] == 1.0 and out["age"]["confidence"] == 0.8


@pytest.mark.parametrize(
    "key, value",
    [
        ("age", 200), ("age", -1), ("age", True), ("age", 45.5), ("age", "forty"), ("age", None),
        ("sex", "unknown"), ("sex", 1),
        ("name", "Temperature"), ("name", "101"), ("name", ""), ("name", ["Rahul"]),
        ("phone", "110/70"), ("phone", "108"),
        ("allergies", []), ("problems", {"a": 1}),
        ("no_known_allergies", False), ("no_known_allergies", "no"),
    ],
)
def test_bad_model_values_are_dropped(key, value):
    assert key not in normalise_fields({key: {"value": value}})


def test_model_names_and_phones_must_be_in_the_transcript():
    text = "patient name is rahul kumar, phone 98765 43210"
    assert normalise_fields({"name": {"value": "Rahul Kumar"}, "phone": {"value": "9876543210"}}, text).keys() == {"name", "phone"}
    assert normalise_fields({"name": {"value": "Rajesh Kumar"}, "phone": {"value": "9999999999"}}, text) == {}


def test_model_allergy_answers_are_consistent():
    nkda = normalise_fields({"no_known_allergies": {"value": True, "source": "NKDA"}})
    assert nkda["no_known_allergies"]["value"] is True and nkda["allergies"]["value"] == []
    both = normalise_fields({"no_known_allergies": {"value": True}, "allergies": {"value": ["penicillin"]}})
    assert both["allergies"]["value"] == ["penicillin"] and "no_known_allergies" not in both


# ------------------------------------------------------------------ extract(): model + rules

@pytest.fixture()
def live(monkeypatch):
    """Live mode with a fake key; no real provider is called (each test replaces the client or _live)."""
    monkeypatch.setattr(intake, "settings", replace(settings, llm_mode="auto", llm_provider="openai", openai_api_key="test-key"))


TRANSCRIPT = "Patient name is ravi shankar. A 52-year-old male. He is allergic to sulfa drugs. Known case of hypertension."


def test_cached_mode_uses_the_rules_only(monkeypatch):
    monkeypatch.setattr(intake, "_live", lambda *a: pytest.fail("the model must not be called in cached mode"))
    fields, method = extract("audio", TRANSCRIPT)
    assert method == "rules" and fields["name"]["value"] == "Ravi Shankar"


def test_rules_fill_what_the_model_left_out_without_overwriting_it(live, monkeypatch):
    model = {
        "name": intake._field("Ravi Shankar", 0.95, "ravi shankar"),
        "age": intake._field(53, 0.9, "53"),  # the model's value stays even where the rules read 52
    }
    monkeypatch.setattr(intake, "_live", lambda *a: model)
    fields, method = extract("audio", TRANSCRIPT)
    assert method == "model+rules"
    assert fields["name"]["confidence"] == 0.95 and fields["age"]["value"] == 53
    assert fields["sex"]["value"] == "Male" and fields["allergies"]["value"] == ["sulfa drugs"]
    assert fields["problems"]["value"] == ["Hypertension"]


def test_rules_do_not_contradict_the_models_allergy_answer(live, monkeypatch):
    monkeypatch.setattr(intake, "_live", lambda *a: {"allergies": intake._field(["sulfa drugs"], 0.9, "sulfa")})
    fields, _ = extract("audio", "No known drug allergies. Allergic to sulfa drugs.")
    assert "no_known_allergies" not in fields and fields["allergies"]["value"] == ["sulfa drugs"]


def test_a_complete_model_answer_is_used_as_is(live, monkeypatch):
    model = {"name": intake._field("Ravi Shankar", 0.9, "x")}
    monkeypatch.setattr(intake, "_live", lambda *a: model)
    fields, method = extract("audio", "Patient name is ravi shankar.")
    assert method == "model" and fields == model


def test_an_empty_model_answer_falls_back_to_the_rules(live, monkeypatch):
    monkeypatch.setattr(intake, "_live", lambda *a: None)
    fields, method = extract("audio", TRANSCRIPT)
    assert method == "rules" and fields["age"]["value"] == 52


def test_a_provider_failure_falls_back_safely_and_logs_no_patient_text(live, monkeypatch, caplog):
    class ProviderError(Exception):
        status_code = 402

    def boom(*args):
        raise ProviderError("quota exceeded for: Patient name is ravi shankar")

    monkeypatch.setattr(intake, "_live", boom)
    with caplog.at_level(logging.WARNING, logger="app.services.intake"):
        fields, method = extract("audio", TRANSCRIPT)
    assert method == "rules" and fields["name"]["value"] == "Ravi Shankar"
    assert "ProviderError" in caplog.text and "HTTP 402" in caplog.text
    assert "ravi" not in caplog.text.lower() and "test-key" not in caplog.text


# ------------------------------------------------------------------ _live(): the project's client, checked output

class FakeClient:
    def __init__(self, reply: str):
        self.reply, self.calls = reply, []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=self.reply))])


def test_live_uses_the_projects_client_and_normalises_the_reply(live, monkeypatch):
    reply = {"fields": {
        "name": {"value": "ravi shankar", "confidence": 0.9, "source": "ravi shankar"},
        "age": {"value": "52", "confidence": 0.9, "source": "52-year-old"},
        "sex": {"value": "M", "confidence": 0.9, "source": "male"},
        "phone": {"value": "11111 22222", "source": "invented"},  # not in the transcript
    }}
    client = FakeClient(json.dumps(reply))
    monkeypatch.setattr("app.services.llm._client", lambda: client)
    fields, method = extract("audio", TRANSCRIPT)
    assert {k: fields[k]["value"] for k in ("name", "age", "sex")} == {"name": "Ravi Shankar", "age": 52, "sex": "Male"}
    assert "phone" not in fields
    assert method == "model+rules" and fields["allergies"]["value"] == ["sulfa drugs"]
    call = client.calls[0]
    assert call["model"] == intake.settings.active_model and call["response_format"] == {"type": "json_object"}
    assert TRANSCRIPT in call["messages"][1]["content"]


@pytest.mark.parametrize("reply", ["not json", "[]", '{"fields": "x"}', "{}"])
def test_a_malformed_model_reply_falls_back_to_the_rules(live, monkeypatch, reply):
    monkeypatch.setattr("app.services.llm._client", lambda: FakeClient(reply))
    fields, method = extract("audio", TRANSCRIPT)
    assert method == "rules" and fields["age"]["value"] == 52


# ------------------------------------------------------------------ through the intake API

def test_intake_recording_prefills_the_form_from_natural_dictation(client, monkeypatch):
    fake = FakeMediBytesHTTP().install(monkeypatch)
    sent = client.post("/api/intake/audio", files={"file": ("visit.webm", b"abc", "audio/webm")}, data={"consent": "true"})
    assert sent.status_code == 200, sent.text
    fake.set_success(
        next(iter(fake.jobs)),
        "Patient name is ravi shankar. A 52-year-old male with fever for three days. "
        "Temperature 101, pulse 96, BP 130/80. He is allergic to sulfa drugs. Known case of hypertension. Paracetamol and rest.",
    )
    status = client.get(f"/api/intake/{sent.json()['intake_id']}").json()
    assert status["status"] == "ready" and status["method"] == "rules"
    assert {k: v["value"] for k, v in status["fields"].items()} == {
        "name": "Ravi Shankar", "age": 52, "sex": "Male", "allergies": ["sulfa drugs"], "problems": ["Hypertension"],
    }
    assert all(set(v) == {"value", "confidence", "source"} for v in status["fields"].values())


# ------------------------------------------------------------------ regression: a named allergy is never lost

@pytest.mark.parametrize(
    "text, allergies",
    [
        ("No known drug allergies. She is allergic to penicillin.", ["penicillin"]),
        ("She is allergic to penicillin. No known drug allergies.", ["penicillin"]),
        ("NKDA. Allergy to sulfa drugs.", ["sulfa drugs"]),
        ("Denies any allergies. Allergic to aspirin.", ["aspirin"]),
        ("No known drug allergies but she is allergic to latex.", ["latex"]),
        ("Allergic to penicillin. Also allergic to sulfa.", ["penicillin", "sulfa"]),
        ("Allergic to penicillin. Allergic to Penicillin.", ["penicillin"]),
        ("No known drug allergies except penicillin.", ["penicillin"]),
        ("No known drug allergies except for penicillin.", ["penicillin"]),
        ("NKDA, except to penicillin.", ["penicillin"]),
        ("No known allergies other than sulfa drugs.", ["sulfa drugs"]),
        ("No drug allergies apart from aspirin and ibuprofen.", ["aspirin", "ibuprofen"]),
    ],
)
def test_a_named_allergy_always_outranks_no_known_allergies(text, allergies):
    got = values(text)
    assert got["allergies"] == allergies
    assert "no_known_allergies" not in got


@pytest.mark.parametrize(
    "text",
    ["No known drug allergies.", "Not allergic to anything.", "Allergies: none.", "No allergy to penicillin. No known drug allergies."],
)
def test_no_known_allergies_without_a_named_allergy_is_unchanged(text):
    got = values(text)
    assert got["no_known_allergies"] is True and got["allergies"] == []


@pytest.mark.parametrize("text", ["Takes all medicines except aspirin.", "No allergy to penicillin.", "Not allergic to sulfa."])
def test_except_or_a_negated_allergy_alone_records_nothing(text):
    got = values(text)
    assert "allergies" not in got and "no_known_allergies" not in got


def test_rules_named_allergy_outranks_the_models_no_known_allergies(live, monkeypatch):
    model = {
        "name": intake._field("Ravi Shankar", 0.9, "ravi shankar"),
        "allergies": intake._field([], 0.9, "No known drug allergies."),
        "no_known_allergies": intake._field(True, 0.9, "No known drug allergies."),
    }
    monkeypatch.setattr(intake, "_live", lambda *a: model)
    fields, method = extract("audio", "Patient name is ravi shankar. No known drug allergies. He is allergic to penicillin.")
    assert fields["allergies"]["value"] == ["penicillin"] and "no_known_allergies" not in fields
    assert fields["name"]["confidence"] == 0.9 and method == "model+rules"


def test_the_models_named_allergy_still_outranks_rules_none(live, monkeypatch):
    monkeypatch.setattr(intake, "_live", lambda *a: {"allergies": intake._field(["sulfa drugs"], 0.9, "sulfa")})
    fields, _ = extract("audio", "No known drug allergies.")
    assert fields["allergies"]["value"] == ["sulfa drugs"] and "no_known_allergies" not in fields


# ------------------------------------------------------------------ regression: model values must be stated in the transcript

@pytest.mark.parametrize(
    "name, text, ok",
    [
        ("Ram", "patient attends the program", False),
        ("Ravi", "patient name is ravindra", False),
        ("Ram Kumar", "patient name is ram kumar", True),
        ("Ravi Shankar", "Patient name is RAVI SHANKAR.", True),
        ("Mary-Ann Dsouza", "name: mary-ann dsouza", True),
        ("K. Ramesh", "patient name is k. ramesh", True),
    ],
)
def test_a_model_name_must_appear_as_whole_words(name, text, ok):
    assert ("name" in normalise_fields({"name": {"value": name}}, text)) is ok


@pytest.mark.parametrize(
    "phone, text, ok",
    [
        ("1107098", "BP 110/70, pulse 98", False),
        ("987654321", "mobile 98765 43210", False),
        ("9876543210", "mobile 98765 43210", True),
        ("9876543210", "mobile 98765-43210", True),
        ("9876543210", "phone +91 98765 43210", True),
        ("+91 98765 43210", "phone 98765 43210", True),
        ("9876543210", "mobile 98765 43210 and 12345", True),
    ],
)
def test_a_model_phone_must_match_one_spoken_number(phone, text, ok):
    assert ("phone" in normalise_fields({"phone": {"value": phone}}, text)) is ok


@pytest.mark.parametrize(
    "age, text, ok",
    [
        (45, "A 45 year old woman.", True),
        (52, "Patient nameish 52-yar-old male.", True),
        (34, "Patient name is Anita.", False),  # not stated: never guessed
        (45, "Pulse 45 per minute.", False),
        (101, "Temperature 101.", False),
        (45, "BP 145/90.", False),
        (45, "Forty five year old woman.", False),  # number words are not read as digits yet
    ],
)
def test_a_model_age_must_be_stated_and_not_a_reading(age, text, ok):
    assert ("age" in normalise_fields({"age": {"value": age}}, text)) is ok


@pytest.mark.parametrize(
    "sex, text, ok",
    [
        ("Male", "A 52-year-old male.", True),
        ("Female", "Age 32, woman with headache.", True),
        ("Female", "Sex F.", True),
        ("Other", "Gender: other.", True),
        ("Female", "Patient name is Priya Sharma.", False),  # never from the name
        ("Male", "He has fever.", False),  # never from a pronoun
        ("Male", "She is female.", False),
        ("Female", "A 45-year-old male.", False),
        ("Other", "No other complaints.", False),
    ],
)
def test_a_model_sex_must_be_stated_explicitly(sex, text, ok):
    assert ("sex" in normalise_fields({"sex": {"value": sex}}, text)) is ok


@pytest.mark.parametrize(
    "sex, text, ok",
    [
        # Accepted: a clear patient description or clinical age/sex shorthand.
        ("Female", "A 45-year-old lady with fever.", True),
        ("Male", "A 50-year-old gentleman with cough.", True),
        ("Female", "45 year old lady, known diabetic.", True),
        ("Male", "60 yrs gentleman.", True),
        ("Female", "45/F with cough.", True),
        ("Male", "45/M with chest pain.", True),
        ("Female", "Age/sex 45/F.", True),
        ("Male", "Age/sex 45/M.", True),
        ("Female", "45 / F, fever for two days.", True),
        ("Male", "45yrs/M.", True),
        # Rejected: not a clear statement about the patient, or a contradiction.
        ("Female", "Seen by the lady doctor.", False),
        ("Female", "A 30-year-old lady doctor examined him.", False),
        ("Male", "Accompanied by a gentleman attendant.", False),
        ("Female", "Elderly lady with cough.", False),  # no age stated with it: left for staff
        ("Female", "Mrs. Anita, 45.", False),  # never from a title
        ("Male", "Mr. Ravi, 52.", False),
        ("Male", "45/F with cough.", False),
        ("Female", "45/M with chest pain.", False),
        ("Male", "BP 120/80, pulse 96.", False),
        ("Female", "Follow-up 2/52.", False),
    ],
)
def test_a_model_sex_accepts_clear_descriptions_and_shorthand_only(sex, text, ok):
    assert ("sex" in normalise_fields({"sex": {"value": sex}}, text)) is ok


@pytest.mark.parametrize(
    "phone, text, ok",
    [
        # Accepted: one spoken number, even when an age follows without punctuation.
        ("9876543210", "Mobile 9876543210 45 years old male.", True),
        ("9876543210", "Mobile 98765 43210 45 year old female.", True),
        ("9876543210", "Mobile number 98765-43210 45/F.", True),
        ("9876543210", "Mobile 98765.43210.", True),
        ("9876543210", "Mobile 98765.43210, age 45.", True),
        ("9876543210", "Phone +91 98765.43210.", True),
        # Rejected: commas, readings and partial numbers never form a phone number.
        ("9876543210", "Mobile 98765, 43210.", False),
        ("1107098", "BP 110/70, pulse 98.", False),
        ("1107098", "BP 110 70 98.", False),
        ("987654321", "Pulse 98. 7654321 noted.", False),
        ("9876543", "Mobile 9876543210.", False),
        ("98765432104", "Mobile 9876543210 45 years old.", False),
    ],
)
def test_a_model_phone_tolerates_a_following_age_and_dots_but_not_joins(phone, text, ok):
    assert ("phone" in normalise_fields({"phone": {"value": phone}}, text)) is ok


def test_live_drops_model_values_the_transcript_does_not_support(live, monkeypatch):
    reply = {"fields": {
        "name": {"value": "Ram", "source": "program"},
        "age": {"value": 45, "source": "45"},
        "sex": {"value": "Female", "source": "she"},
        "phone": {"value": "1107098", "source": "110/70 98"},
    }}
    monkeypatch.setattr("app.services.llm._client", lambda: FakeClient(json.dumps(reply)))
    fields, method = extract("audio", "She attends the program. BP 110/70, pulse 98. Fever for two days.")
    assert method == "rules"
    assert not {"name", "age", "sex", "phone"} & set(fields)


# ------------------------------------------------------------------ regression: filler after "except" is not an allergy

@pytest.mark.parametrize(
    "text",
    [
        "No known drug allergies except as noted below.",
        "No known allergies other than that, he is fine.",
        "No known drug allergies except this.",
        "No known drug allergies except those mentioned below.",
        "No known drug allergies except mentioned below.",
        "No known drug allergies apart from the above.",
        "No known drug allergies except as noted below: penicillin.",  # never "none known" when exceptions exist
    ],
)
def test_a_filler_exception_records_no_allergy_and_no_nkda(text):
    got = values(text)
    assert "allergies" not in got and "no_known_allergies" not in got


@pytest.mark.parametrize(
    "text, allergies",
    [
        ("No known drug allergies except penicillin.", ["penicillin"]),
        ("No known allergies except penicillin and sulfa drugs.", ["penicillin", "sulfa drugs"]),
        ("No known drug allergies except mentioned below. Allergic to penicillin.", ["penicillin"]),
        ("No known allergies other than thalidomide.", ["thalidomide"]),  # starts with "th" but is not filler
        ("No known allergies except asthmatic reaction to aspirin.", ["asthmatic reaction to aspirin"]),  # starts with "as"
    ],
)
def test_a_named_exception_is_still_an_allergy(text, allergies):
    got = values(text)
    assert got["allergies"] == allergies and "no_known_allergies" not in got


def test_no_known_allergies_then_other_than_that_in_a_new_sentence_is_unchanged():
    got = values("No known drug allergies. Other than that, he is fine.")
    assert got["no_known_allergies"] is True and got["allergies"] == []


# ------------------------------------------------------------------ regression: every named allergy from the model and the rules is kept

@pytest.mark.parametrize(
    "model_allergies, text, expected",
    [
        (["sulfa drugs"], "Allergic to sulfa drugs. Also allergic to penicillin.", ["sulfa drugs", "penicillin"]),
        (["aspirin"], "Allergic to penicillin.", ["aspirin", "penicillin"]),
        (["Penicillin"], "Allergic to penicillin.", ["Penicillin"]),  # same allergy, different case: kept once
        (["penicillin", "latex"], "Allergic to latex. Allergic to penicillin.", ["penicillin", "latex"]),
        (["sulfa drugs"], "No known drug allergies.", ["sulfa drugs"]),
        (["sulfa drugs"], "Fever for two days.", ["sulfa drugs"]),
    ],
)
def test_named_allergies_from_the_model_and_the_rules_are_all_kept(live, monkeypatch, model_allergies, text, expected):
    monkeypatch.setattr(intake, "_live", lambda *a: {"allergies": intake._field(model_allergies, 0.9, "model")})
    fields, _ = extract("audio", text)
    assert fields["allergies"]["value"] == expected
    assert "no_known_allergies" not in fields
    assert fields["allergies"]["confidence"] == 0.9  # the model's field is extended, not replaced


def test_the_model_answer_is_kept_as_is_when_the_rules_add_no_new_allergy(live, monkeypatch):
    model = {"allergies": intake._field(["penicillin"], 0.9, "model")}
    monkeypatch.setattr(intake, "_live", lambda *a: model)
    fields, method = extract("audio", "Allergic to penicillin.")
    assert fields == model and method == "model"


# ------------------------------------------------------------------ regression (fix 1): an exception counts only right after "none known"

@pytest.mark.parametrize(
    "text",
    [
        "No known drug allergies, takes all medicines except aspirin.",
        "No known allergies, no complaints other than cough.",
        "No known drug allergies. Takes everything apart from aspirin.",
        "NKDA; eats everything except fish.",
    ],
)
def test_an_unrelated_except_later_in_the_sentence_keeps_no_known_allergies(text):
    got = values(text)
    assert got["no_known_allergies"] is True and got["allergies"] == []


@pytest.mark.parametrize(
    "text, allergies",
    [
        ("No known drug allergies except penicillin.", ["penicillin"]),
        ("No known drug allergies, except penicillin.", ["penicillin"]),
        ("NKDA except sulfa drugs.", ["sulfa drugs"]),
    ],
)
def test_an_exception_right_after_none_known_is_still_an_allergy(text, allergies):
    got = values(text)
    assert got["allergies"] == allergies and "no_known_allergies" not in got


# ------------------------------------------------------------------ regression (fix 2): an exception stops at the next clause

@pytest.mark.parametrize(
    "text, allergies",
    [
        ("No known drug allergies except penicillin, she has diabetes.", ["penicillin"]),
        ("No known drug allergies except penicillin, which causes rash.", ["penicillin"]),
        ("No known drug allergies except penicillin but he tolerates amoxicillin.", ["penicillin"]),
        ("No known allergies except penicillin and sulfa drugs, otherwise healthy.", ["penicillin", "sulfa drugs"]),
    ],
)
def test_an_exception_ends_at_the_next_clause(text, allergies):
    got = values(text)
    assert got["allergies"] == allergies and "no_known_allergies" not in got


@pytest.mark.parametrize(
    "text",
    [
        "No known allergies except the ones mentioned earlier.",
        "No known allergies except what I said before.",
        "No known allergies except previously mentioned.",
        "No known allergies except the same.",
    ],
)
def test_filler_after_except_is_never_an_allergy(text):
    got = values(text)
    assert "allergies" not in got and "no_known_allergies" not in got


# ------------------------------------------------------------------ regression (fix 3): one allergy is recorded once

@pytest.mark.parametrize(
    "text",
    [
        "No known drug allergies except allergy to penicillin.",
        "No known drug allergies except she is allergic to penicillin.",
        "Allergies: NKDA except penicillin.",
        "No known drug allergies except penicillin. Allergic to penicillin.",
    ],
)
def test_the_same_allergy_found_twice_is_recorded_once(text):
    got = values(text)
    assert got["allergies"] == ["penicillin"] and "no_known_allergies" not in got


# ------------------------------------------------------------------ regression (fix 6): the exception may come first, or after "none"

@pytest.mark.parametrize(
    "text, allergies",
    [
        ("Except for penicillin, no known drug allergies.", ["penicillin"]),
        ("Apart from penicillin, she has no known allergies.", ["penicillin"]),
        ("Other than sulfa drugs and aspirin, no known allergies.", ["sulfa drugs", "aspirin"]),
        ("Allergies: none except penicillin.", ["penicillin"]),
        ("Allergies: nil, except penicillin.", ["penicillin"]),
        ("Allergies: NKDA except penicillin and sulfa drugs.", ["penicillin", "sulfa drugs"]),
    ],
)
def test_an_exception_before_none_known_or_after_none_is_kept(text, allergies):
    got = values(text)
    assert got["allergies"] == allergies and "no_known_allergies" not in got


@pytest.mark.parametrize("text", ["Allergies: none.", "Allergies: nil.", "No known drug allergies."])
def test_plain_none_known_is_unchanged(text):
    got = values(text)
    assert got["no_known_allergies"] is True and got["allergies"] == []


# ------------------------------------------------------------------ regression (safety): a relative's allergy is not the patient's

@pytest.mark.parametrize(
    "text, expected",
    [
        ("No known drug allergies. His mother is allergic to penicillin.", {"allergies": [], "no_known_allergies": True}),
        ("Her husband has an allergy to sulfa.", {}),
        ("Mother has an allergy to sulfa. Patient allergic to aspirin.", {"allergies": ["aspirin"]}),
        ("Her son says she is allergic to penicillin.", {"allergies": ["penicillin"]}),  # the patient's own allergy
        ("Family history of allergy to penicillin.", {}),
    ],
)
def test_a_relatives_allergy_is_not_recorded_for_the_patient(text, expected):
    got = {k: v for k, v in values(text).items() if "allerg" in k}
    assert got == expected


# ------------------------------------------------------------------ regression (fix 4): a model age needs a clear age context

@pytest.mark.parametrize(
    "age, text, ok",
    [
        (45, "45 years old.", True),
        (45, "Age 45.", True),
        (45, "Age is 45, weight 70 kg.", True),
        (45, "A 45-year-old male.", True),
        (45, "45/F with cough.", True),
        (34, "Age/Sex: 34Y/F.", True),
        (45, "45 yo male.", True),
        (45, "45 y/o female.", True),
        (80, "BP 120/80, pulse 96.", False),
        (80, "BP 120 by 80.", False),
        (72, "HR 72, RR 20.", False),
        (20, "HR 72, RR 20.", False),
        (3, "Fever for 3 days.", False),
        (5, "Diabetic for 5 years.", False),
        (6, "Temp 98.6 F.", False),
        (88, "Pulse is about 88.", False),
        (45, "Room 45, Ward 4B.", False),
        (45, "Patient is 45.", False),  # no age word: left for staff rather than guessed
    ],
)
def test_a_model_age_needs_a_clear_age_context(age, text, ok):
    assert ("age" in normalise_fields({"age": {"value": age}}, text)) is ok


# ------------------------------------------------------------------ regression (fix 5): sex only from a statement about the patient

@pytest.mark.parametrize(
    "sex, text, ok",
    [
        ("Male", "Male patient seen by female doctor.", True),
        ("Female", "Male patient seen by female doctor.", False),
        ("Male", "She came with a man from the village.", False),
        ("Male", "Her husband, a man of 50, accompanied her.", False),
        ("Female", "Seen by a female nurse.", False),
        ("Male", "Mother's 60-year-old gentleman friend came.", False),
        ("Male", "Took 1/m dose.", False),
        ("Female", "Lives at Flat 3/F, MG Road.", False),
        ("Male", "Accompanied by husband 50/M.", False),
        ("Male", "Sex: M/F not recorded.", False),
        ("Female", "45/F with cough.", True),
        ("Male", "45/M, chest pain.", True),
        ("Female", "Age/sex 45/F.", True),
        ("Male", "62 Y / M presenting with breathlessness.", True),
        ("Female", "A 45-year-old lady with fever.", True),
        ("Female", "A 32-year-old female with headache.", True),
        ("Male", "Sex: M.", True),
    ],
)
def test_a_model_sex_comes_only_from_a_statement_about_the_patient(sex, text, ok):
    assert ("sex" in normalise_fields({"sex": {"value": sex}}, text)) is ok


# ------------------------------------------------------------------ regression: a denied single allergy is not an allergy

@pytest.mark.parametrize(
    "text",
    [
        "No known drug allergy to penicillin.",
        "No known allergy to penicillin.",
        "No known food allergy to peanuts.",
        "No medication allergy to aspirin.",
        "Denies any known drug allergy to sulfa.",
    ],
)
def test_a_denied_specific_allergy_records_neither_the_allergy_nor_none_known(text):
    got = values(text)
    assert "allergies" not in got and "no_known_allergies" not in got


@pytest.mark.parametrize(
    "text, allergies",
    [
        ("No fever but allergic to penicillin.", ["penicillin"]),
        ("No known drug allergies but allergic to latex.", ["latex"]),
        ("No complaints. Allergic to penicillin.", ["penicillin"]),
        ("No known drug allergy to penicillin. Allergic to sulfa drugs.", ["sulfa drugs"]),
    ],
)
def test_a_real_allergy_near_a_negation_is_still_recorded(text, allergies):
    got = values(text)
    assert got["allergies"] == allergies and "no_known_allergies" not in got


@pytest.mark.parametrize("text", ["Denies any allergies.", "Denies any known drug allergies.", "No known drug allergies."])
def test_a_general_denial_is_still_none_known(text):
    got = values(text)
    assert got["no_known_allergies"] is True and got["allergies"] == []


# ------------------------------------------------------------------ regression: an exception in the next sentence

@pytest.mark.parametrize(
    "text, allergies",
    [
        ("NKDA. Except penicillin.", ["penicillin"]),
        ("No known drug allergies. Except for penicillin and sulfa drugs.", ["penicillin", "sulfa drugs"]),
        ("Allergies: none. Except penicillin.", ["penicillin"]),
        ("NKDA. Apart from aspirin.", ["aspirin"]),
        ("NKDA. Except penicillin. Allergic to penicillin.", ["penicillin"]),  # recorded once
    ],
)
def test_an_exception_sentence_right_after_none_known_is_an_allergy(text, allergies):
    got = values(text)
    assert got["allergies"] == allergies and "no_known_allergies" not in got


@pytest.mark.parametrize(
    "text",
    [
        "No known drug allergies. Other than that, he is fine.",
        "No known drug allergies. Except for mild cough, he is well.",
        "No known drug allergies. Apart from fever, no complaints.",
        "NKDA. Fever for two days. Except penicillin.",  # not the sentence right after
        "No known drug allergies. His mother is allergic to penicillin.",
    ],
)
def test_other_sentences_after_none_known_keep_none_known(text):
    got = values(text)
    assert got["no_known_allergies"] is True and got["allergies"] == []


@pytest.mark.parametrize("text", ["Fever for two days. Except penicillin.", "NKDA. Except as noted below."])
def test_a_lone_or_filler_exception_sentence_records_nothing(text):
    got = values(text)
    assert "allergies" not in got and "no_known_allergies" not in got
