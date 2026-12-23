import json

from elf_elysia.corpus.analysis import (
    SimpleTokenizer,
    analyze,
    log_odds_z,
    normalize_text,
    split_sentences,
)
from elf_elysia.corpus.cli import main as corpus_main
from elf_elysia.corpus.dataset import Line, collect_lines, import_lines
from elf_elysia.corpus.fewshot import jaccard, select_fewshots
from elf_elysia.corpus.paths import CorpusPaths, write_jsonl
from elf_elysia.corpus.speaker import centroid, cosine, label_rows

TARGET = [
    "ふふっ、あなたって本当に面白いわね♪",
    "あら、もう帰っちゃうの？ 寂しいわ。",
    "私のこと、ちゃんと覚えていてくれるかしら？",
    "ねえ、一緒にお散歩しましょう♪",
    "ふふっ、そんなに照れなくてもいいのよ。",
    "かわいいものは、いくら見ても飽きないわね。",
]
BASELINE = [
    "えーっとここで右に行って、ボス戦ですね。",
    "うわ、強い強い。回復します。",
    "はい、というわけで今日はここまでです。",
    "コメントありがとうございます。",
]


def test_normalize_and_split():
    assert normalize_text("すごい!!…~") == "すごい！！…〜"
    assert normalize_text("えっと...") == "えっと…"
    sents = split_sentences("ふふっ、素敵♪ 本当にそう思う？ ええ。")
    assert sents == ["ふふっ、素敵♪", "本当にそう思う？", "ええ。"]


def test_simple_tokenizer():
    tok = SimpleTokenizer()
    assert tok.ending("面白いわね") == "わね"
    assert tok.ending("お散歩しましょう") == "ましょう"
    assert tok.ending("素敵") is None
    assert tok.opener("ふふっ、そうね") == "ふふっ"


def test_analyze_counts():
    r = analyze(TARGET, BASELINE, tokenizer=SimpleTokenizer(), min_ngram_count=2)
    assert r["n_lines"] == 6 and r["n_sentences"] == 7
    forms = {e["form"]: e["count"] for e in r["sentence_endings"]}
    assert forms["わね"] == 1 and forms["ないわね"] == 1 and forms["かしら"] == 1
    assert r["first_person"][0]["form"] == "私"
    assert r["second_person"][0]["form"] == "あなた"
    assert r["sentence_openers"][0]["form"] == "ふふっ"
    assert r["symbols_per_sentence"]["♪"] > 0
    grams = [g["ngram"] for g in r["distinctive_ngrams"]]
    assert any("ふふ" in g for g in grams)
    assert all(g["z"] > 0 for g in r["distinctive_ngrams"][:3])


def test_log_odds_direction():
    from collections import Counter

    z = log_odds_z(Counter({"a": 50, "b": 5}), Counter({"a": 5, "b": 50}))
    assert z["a"] > 0 > z["b"]


def test_import_lines_keeps_context(tmp_path):
    paths = CorpusPaths(tmp_path)
    src = tmp_path / "lines.txt"
    src.write_text("# メモ\n手伝って\t例文その一なのよ\n例文その二かしら\n", encoding="utf-8")
    assert import_lines(paths, src, "manual") == 2
    assert import_lines(paths, src, "manual") == 0
    target, _ = collect_lines(paths)
    assert [(x.context, x.text) for x in target] == [
        ("手伝って", "例文その一なのよ"),
        (None, "例文その二かしら"),
    ]
    shots = select_fewshots(target, {}, n=2)
    assert {s["text"]: s["context"] for s in shots}["例文その一なのよ"] == "手伝って"


def test_fewshot_diverse_selection():
    lines = [Line(t, "test") for t in TARGET + [TARGET[0]] + ["短い", "a" * 30]]
    stats = analyze(TARGET, BASELINE, tokenizer=SimpleTokenizer(), min_ngram_count=2)
    shots = select_fewshots(lines, stats, n=4)
    texts = [s["text"] for s in shots]
    assert len(texts) == 4 and len(set(texts)) == 4
    assert "短い" not in texts and "a" * 30 not in texts
    assert jaccard({"abc"}, {"abc"}) == 1.0


class FakeEmbedder:
    """平均値が正なら対象話者、負なら別人という単純な特徴量。"""

    def embed(self, samples):
        m = sum(samples) / max(len(samples), 1)
        return [1.0, 0.1] if m > 0 else [-1.0, 0.1]


def test_speaker_labeling():
    rate = 16000
    pcm = [0.5] * (2 * rate) + [-0.5] * (2 * rate)
    rows = [
        {"id": "x:0", "start": 0.0, "end": 1.5, "text": "対象"},
        {"id": "x:1", "start": 2.2, "end": 3.8, "text": "別人"},
        {"id": "x:2", "start": 3.8, "end": 3.9, "text": "短すぎ"},
    ]
    ref = centroid([[1.0, 0.0], [0.9, 0.1]])
    out = label_rows(rows, pcm, FakeEmbedder(), ref, threshold=0.5)
    assert [r["is_target"] for r in out] == [True, False, False]
    assert out[2]["skip_reason"]
    assert abs(cosine([1, 0], [1, 0]) - 1.0) < 1e-9


def test_collect_and_cli_pipeline(tmp_path, capsys):
    paths = CorpusPaths(tmp_path)
    paths.ensure()
    rows = (
        [
            {
                "id": f"k:{i}",
                "key": "k",
                "audio": "a.wav",
                "start": i,
                "end": i + 2,
                "text": t,
                "avg_logprob": -0.2,
                "no_speech_prob": 0.1,
                "is_target": True,
            }
            for i, t in enumerate(TARGET)
        ]
        + [
            {
                "id": f"k:b{i}",
                "key": "k",
                "audio": "a.wav",
                "start": i,
                "end": i + 2,
                "text": t,
                "avg_logprob": -0.2,
                "no_speech_prob": 0.1,
                "is_target": False,
            }
            for i, t in enumerate(BASELINE)
        ]
        + [
            {
                "id": "k:bad",
                "key": "k",
                "audio": "a.wav",
                "start": 0,
                "end": 1,
                "text": "低信頼",
                "avg_logprob": -2.0,
                "no_speech_prob": 0.1,
                "is_target": True,
            }
        ]
    )
    write_jsonl(paths.labeled / "k.jsonl", rows)
    src = tmp_path / "manual.txt"
    src.write_text("# コメント\n手で集めた台詞よ♪\n手で集めた台詞よ♪\n", encoding="utf-8")
    assert import_lines(paths, src, "manual") == 1
    assert import_lines(paths, src, "manual") == 0
    target, baseline = collect_lines(paths)
    assert len(target) == 7 and len(baseline) == 4
    assert all(t.text != "低信頼" for t in target)

    import pytest

    for cmd in (["analyze", "--tokenizer", "simple"], ["fewshot", "-n", "5"], ["status"]):
        with pytest.raises(SystemExit) as e:
            corpus_main(["--data-dir", str(tmp_path), *cmd])
        assert e.value.code == 0, cmd
    stats = json.loads((paths.style / "style_stats.json").read_text(encoding="utf-8"))
    assert stats["n_lines"] == 7 and stats["baseline_lines"] == 4
    shots = (paths.style / "fewshot.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(shots) == 5
