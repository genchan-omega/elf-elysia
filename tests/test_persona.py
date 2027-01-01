import json
import re

from elf_elysia.config import PROJECT_ROOT
from elf_elysia.persona import (
    FewShot,
    Persona,
    PersonaStore,
    build_system_prompt,
    load_fewshots,
)


def test_prompt_contains_rules_and_only_given_examples():
    persona = Persona.from_yaml(PROJECT_ROOT / "config" / "persona.yaml")
    prompt = build_system_prompt(persona, None, [FewShot(reply="渡した例文よ", user="ねえ")])
    assert "妖精エリ" in prompt
    assert "## 口調の規則" in prompt
    assert prompt.count("\nエリ: ") == 1 and "相手: ねえ\nエリ: 渡した例文よ" in prompt
    assert "## 話し方の例" not in build_system_prompt(persona, None, [])
    assert "## 実際の発話の統計" not in prompt


def test_store_uses_stats_and_fewshots(tmp_path):
    style = tmp_path / "style"
    style.mkdir()
    stats = {
        "n_sentences": 120,
        "sentence_endings": [{"form": "よ", "count": 30, "ratio": 0.25}],
        "first_person": [{"form": "私", "count": 10, "ratio": 1.0}],
        "symbols_per_sentence": {"♪": 0.3},
        "sentence_length": {"median": 14},
        "distinctive_ngrams": [{"ngram": "かしら", "z": 4.2, "count": 9}],
    }
    (style / "style_stats.json").write_text(json.dumps(stats, ensure_ascii=False), "utf-8")
    (style / "fewshot.jsonl").write_text(
        '{"text": "例文その一よ"}\n{"text": "例文その二かしら"}\nbroken\n', "utf-8"
    )
    store = PersonaStore(PROJECT_ROOT / "config" / "persona.yaml", style, fewshot_limit=1)
    prompt = store.system_prompt
    assert "「よ」25%" in prompt and "「かしら」" in prompt and "120 文" in prompt
    assert "例文その一よ" in prompt and "例文その二かしら" not in prompt
    h1 = store.prompt_hash
    (style / "fewshot.jsonl").write_text('{"text": "差し替えた例文"}\n', "utf-8")
    import os

    st = (style / "fewshot.jsonl").stat()
    os.utime(style / "fewshot.jsonl", (st.st_atime, st.st_mtime + 5))
    assert store.prompt_hash != h1


def test_address_for_default():
    store = PersonaStore(PROJECT_ROOT / "config" / "persona.yaml", PROJECT_ROOT / "nope", 5)
    assert store.address_for(1) == "艦長"


def test_invalid_user_id_message(settings):
    import pytest

    from elf_elysia.config import InvalidIdError

    settings.allowed_user_ids = "genchan_omega"
    settings.__dict__.pop("allowed_users", None)
    with pytest.raises(InvalidIdError, match="ELF_ALLOWED_USER_IDS"):
        _ = settings.allowed_users


def test_committed_style_files_are_valid():
    """data/style/ は push と /update でラズパイに届くので、壊れたファイルを載せない。"""
    style = PROJECT_ROOT / "data" / "style"
    rows = [json.loads(x) for x in (style / "fewshot.jsonl").read_text("utf-8").splitlines() if x]
    assert rows and all(row["text"].strip() for row in rows)
    if (style / "style_stats.json").exists():
        assert json.loads((style / "style_stats.json").read_text("utf-8"))["n_sentences"] > 0


def test_no_ojousama_tone_in_the_real_settings():
    """丁寧語に「わ」「の」を付ける言い方を、例文に入れず、規則で止める（2027-01-01 ユーザーの指示）。"""
    shots = load_fewshots(PROJECT_ROOT / "data" / "style" / "fewshot.jsonl", 100)
    polite = re.compile(r"(です|ます|ません|ました|でした)(わ|の|こと|って)|ましてよ|ございま")
    assert shots and not [s.reply for s in shots if polite.search(s.reply)]
    rules = Persona.from_yaml(PROJECT_ROOT / "config" / "persona.yaml").speech_rules
    assert any("お嬢様" in r for r in rules)
