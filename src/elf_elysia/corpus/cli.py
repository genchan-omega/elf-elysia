"""elf-corpus コマンド。

elf-corpus fetch                 config/sources.yaml の取得元から音声を取得する
elf-corpus separate              BGM と声を分離する（demucs）
elf-corpus transcribe            文字起こしする（faster-whisper）
elf-corpus speaker-filter        対象キャラの発話だけを選ぶ（speechbrain）
elf-corpus import-lines F --source NAME   手作業で集めた台詞（1行1台詞）を追加する
elf-corpus analyze               頻度を数えて data/style/style_stats.json を書く
elf-corpus fewshot               例文を選んで data/style/fewshot.jsonl を書く
elf-corpus export-tts            音声合成の学習データを書き出す
elf-corpus run-all               separate〜fewshot を順に実行する（GPUサーバーの定期実行用）
elf-corpus status                各段階の件数を表示する
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from pathlib import Path

from elf_elysia.config import PROJECT_ROOT
from elf_elysia.corpus.paths import CorpusPaths, iter_audio, read_jsonl, write_jsonl

log = logging.getLogger("elf_corpus")


def _paths(args: argparse.Namespace) -> CorpusPaths:
    data_dir = Path(args.data_dir or os.environ.get("ELF_DATA_DIR") or PROJECT_ROOT / "data")
    p = CorpusPaths(data_dir.expanduser())
    p.ensure()
    return p


def cmd_fetch(args: argparse.Namespace) -> int:
    from elf_elysia.corpus.fetch import fetch_all

    results = fetch_all(Path(args.sources), _paths(args), only=args.only)
    for sid, n in results.items():
        print(f"{sid}: {'失敗' if n < 0 else f'{n} 件追加'}")
    return 1 if any(n < 0 for n in results.values()) else 0


def cmd_separate(args: argparse.Namespace) -> int:
    from elf_elysia.corpus.transcribe import separate_all

    print(f"分離: {separate_all(_paths(args))} 件")
    return 0


def cmd_transcribe(args: argparse.Namespace) -> int:
    from elf_elysia.corpus.transcribe import transcribe_all

    n = transcribe_all(
        _paths(args), args.model, args.device, args.compute_type, args.initial_prompt or None
    )
    print(f"文字起こし: {n} 件")
    return 0


def cmd_speaker_filter(args: argparse.Namespace) -> int:
    from elf_elysia.corpus.speaker import filter_all

    hit, total = filter_all(_paths(args), args.threshold, args.device, force=args.force)
    print(f"対象と判定: {hit} / {total} 区間")
    return 0


def cmd_import_lines(args: argparse.Namespace) -> int:
    from elf_elysia.corpus.dataset import import_lines

    n = import_lines(_paths(args), Path(args.file), args.source)
    print(f"追加: {n} 行")
    return 0


def cmd_analyze(args: argparse.Namespace) -> int:
    from elf_elysia.corpus.analysis import analyze, get_tokenizer
    from elf_elysia.corpus.dataset import collect_lines

    paths = _paths(args)
    target, baseline = collect_lines(paths)
    if not target:
        print("対象キャラの台詞が0件。transcribe → speaker-filter か import-lines を先に行う")
        return 1
    report = analyze(
        [x.text for x in target],
        [x.text for x in baseline],
        tokenizer=get_tokenizer(args.tokenizer),
    )
    out = paths.style / "style_stats.json"
    tmp = out.with_suffix(".tmp")
    tmp.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(out)
    print(f"{out} を書いた（{report['n_sentences']} 文、解析器: {report['tokenizer']}）")
    top = "、".join(f"{e['form']}({e['count']})" for e in report["sentence_endings"][:10])
    print(f"よく使う文末: {top}")
    return 0


def cmd_fewshot(args: argparse.Namespace) -> int:
    from elf_elysia.corpus.dataset import collect_lines
    from elf_elysia.corpus.fewshot import select_fewshots

    paths = _paths(args)
    stats_path = paths.style / "style_stats.json"
    stats = json.loads(stats_path.read_text(encoding="utf-8")) if stats_path.exists() else {}
    target, _ = collect_lines(paths)
    shots = select_fewshots(target, stats, n=args.n, diversity=args.diversity)
    out = paths.style / "fewshot.jsonl"
    write_jsonl(out, shots)
    print(f"{out} に {len(shots)} 件を書いた")
    return 0 if shots else 1


def cmd_export_tts(args: argparse.Namespace) -> int:
    from elf_elysia.corpus.dataset import export_tts_dataset

    paths = _paths(args)
    out = Path(args.out) if args.out else paths.data_dir / "tts_dataset"
    n = export_tts_dataset(paths, out, speaker=args.speaker)
    print(f"{out} に {n} 区間を書き出した")
    return 0


def cmd_run_all(args: argparse.Namespace) -> int:
    steps = [
        ("separate", cmd_separate),
        ("transcribe", cmd_transcribe),
        ("speaker-filter", cmd_speaker_filter),
        ("analyze", cmd_analyze),
        ("fewshot", cmd_fewshot),
    ]
    if args.skip_separate:
        steps = steps[1:]
    for name, fn in steps:
        log.info("=== %s ===", name)
        code = fn(args)
        if code != 0:
            log.error("%s が終了コード %d で止まった", name, code)
            return code
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    from elf_elysia.corpus.dataset import collect_lines

    p = _paths(args)
    target, baseline = collect_lines(p)
    rows = [
        ("取得済み音声", sum(1 for _ in iter_audio(p.raw))),
        ("分離済み", sum(1 for _ in p.vocals.glob("*.wav"))),
        ("文字起こし済み", sum(1 for _ in p.transcripts.glob("*.jsonl"))),
        ("話者判定済み", sum(1 for _ in p.labeled.glob("*.jsonl"))),
        ("参照音声", sum(1 for _ in iter_audio(p.reference))),
        ("対象キャラの台詞", len(target)),
        ("比較用の発話", len(baseline)),
        ("例文", len(read_jsonl(p.style / "fewshot.jsonl"))),
    ]
    for name, n in rows:
        print(f"{name:<12}: {n}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="elf-corpus")
    parser.add_argument("--data-dir", help="既定は ELF_DATA_DIR または ./data")
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("fetch")
    p.add_argument("--sources", default=str(PROJECT_ROOT / "config" / "sources.yaml"))
    p.add_argument("--only", help="この id の取得元だけを処理する")
    p.set_defaults(func=cmd_fetch)

    p = sub.add_parser("separate")
    p.set_defaults(func=cmd_separate)

    def add_asr_opts(p: argparse.ArgumentParser) -> None:
        p.add_argument("--model", default="large-v3")
        p.add_argument("--device", default="auto", help="auto / cuda / cpu")
        p.add_argument("--compute-type", default="default")
        p.add_argument(
            "--initial-prompt",
            default="崩壊3rd、妖精エリ、エリシア、艦長、武装人形、律者、崩壊エネルギー。",
            help="固有名詞の書き起こしを安定させるヒント（空文字で無効）",
        )

    def add_speaker_opts(p: argparse.ArgumentParser) -> None:
        p.add_argument("--threshold", type=float, default=0.55)
        p.add_argument("--force", action="store_true", help="判定済みのものもやり直す")

    p = sub.add_parser("transcribe")
    add_asr_opts(p)
    p.set_defaults(func=cmd_transcribe)

    p = sub.add_parser("speaker-filter")
    add_speaker_opts(p)
    p.add_argument("--device", default="cpu", help="cpu / cuda")
    p.set_defaults(func=cmd_speaker_filter)

    p = sub.add_parser("import-lines")
    p.add_argument("file")
    p.add_argument("--source", required=True, help="取り込み元の名前（英数字）")
    p.set_defaults(func=cmd_import_lines)

    def add_analyze_opts(p: argparse.ArgumentParser) -> None:
        p.add_argument("--tokenizer", default="auto", choices=["auto", "fugashi", "simple"])

    def add_fewshot_opts(p: argparse.ArgumentParser) -> None:
        p.add_argument("-n", type=int, default=40)
        p.add_argument("--diversity", type=float, default=0.35)

    p = sub.add_parser("analyze")
    add_analyze_opts(p)
    p.set_defaults(func=cmd_analyze)

    p = sub.add_parser("fewshot")
    add_fewshot_opts(p)
    p.set_defaults(func=cmd_fewshot)

    p = sub.add_parser("export-tts")
    p.add_argument("--out")
    p.add_argument("--speaker", default="elf_elysia")
    p.set_defaults(func=cmd_export_tts)

    p = sub.add_parser("run-all")
    add_asr_opts(p)
    add_speaker_opts(p)
    add_analyze_opts(p)
    add_fewshot_opts(p)
    p.add_argument("--skip-separate", action="store_true")
    p.set_defaults(func=cmd_run_all)

    p = sub.add_parser("status")
    p.set_defaults(func=cmd_status)
    return parser


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    sys.exit(args.func(args))


if __name__ == "__main__":
    main()
