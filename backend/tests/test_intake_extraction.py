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
