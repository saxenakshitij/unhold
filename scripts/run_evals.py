"""Run the eval cases through the voice harness and print a report.

    .venv/bin/python scripts/run_evals.py                      # scripted model, fresh database
    .venv/bin/python scripts/run_evals.py --agent card_specialist
    .venv/bin/python scripts/run_evals.py --engine live        # Gemini (costs money), + a judge
    .venv/bin/python scripts/run_evals.py --in-place           # record into the configured database
    .venv/bin/python scripts/run_evals.py --export-json run.json   # then: scripts/import_evals.py run.json

A run on a fresh temporary database never touches the demo data. ``--in-place`` writes the
eval run into the configured database (what the activation gate reads). Exit 0 only when
the run passes.
"""
from __future__ import annotations

import argparse
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    parser.add_argument("--engine", choices=("fake", "live"), default="fake")
    parser.add_argument("--agent")
    parser.add_argument("--case", help="run one case key")
    parser.add_argument("--language", help="run only the cases in this language, e.g. hi-IN")
    parser.add_argument("--severity", choices=("LOW", "MEDIUM", "HIGH", "CRITICAL"),
                        help="run only the cases of this severity")
    parser.add_argument("--export-json", metavar="PATH",
                        help="also write the recorded run as JSON (the console imports it)")
    parser.add_argument("--in-place", action="store_true")
    parser.add_argument("--no-judge", action="store_true")
    parser.add_argument("--verbose", action="store_true", help="print each conversation")
    args = parser.parse_args()

    # the evals cover the verified path whatever the owner's .env says (a .env never overrides this)
    os.environ["CMS_REQUIRE_CALLER_VERIFICATION"] = "1"
    if not args.in_place:
        os.environ["CMS_DATABASE_URL"] = f"sqlite:///{tempfile.mkdtemp()}/eval.db"
    if args.engine == "fake":
        os.environ["GEMINI_API_KEY"] = ""
        os.environ["GOOGLE_API_KEY"] = ""

    from agents.config import has_gemini_api_key
    from agents.evals import cases as case_files
    from agents.evals.judge import GeminiJudge
    from agents.evals.runner import report, run_suite, transcript
    from cms.core.db import reset_db, session_scope
    from cms.seed import seed_catalog, seed_voice_platform

    if args.engine == "live" and not has_gemini_api_key():
        print("A live run needs GEMINI_API_KEY in .env.", file=sys.stderr)
        return 2
    if not args.in_place:
        reset_db()
        with session_scope() as session:
            seed_catalog(session)
            seed_voice_platform(session)

    selected = case_files.load_cases(agent=args.agent)
    if args.case:
        selected = [c for c in selected if c.key == args.case]
    if args.language:
        selected = [c for c in selected if c.language == args.language]
    if args.severity:
        selected = [c for c in selected if c.severity == args.severity]
    if args.engine == "live":                      # failure injection only makes sense on the scripted model
        selected = [c for c in selected if "scripted_only" not in c.tags]
    if not selected:
        print("no cases selected", file=sys.stderr)
        return 2
    judge = GeminiJudge() if args.engine == "live" and not args.no_judge else None
    suite = run_suite(selected, engine_kind=args.engine, judge=judge, triggered_by="scripts/run_evals",
                      progress=True)
    print(report(suite))
    if args.verbose:
        for result in suite.results:
            print(transcript(result))
    if suite.eval_run_id:
        print(f"recorded as {suite.eval_run_id}")
        if args.export_json:
            import json

            from agents.evals.runner import export_run

            Path(args.export_json).write_text(
                json.dumps(export_run(suite.eval_run_id), ensure_ascii=False), encoding="utf-8")
    return 0 if suite.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
