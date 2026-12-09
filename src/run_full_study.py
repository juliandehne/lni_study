"""Orchestrate mode 22. Refilling is offline; annotation only starts on success."""
import argparse
import os
import subprocess
import sys
from pathlib import Path

from dotenv import load_dotenv
import preflight

SRC = Path(__file__).resolve().parent


def run_study(args, runner=subprocess.run):
    # Validate before touching working sets or making paid calls.
    raw = args.sample.strip().lower()
    if raw == "all":
        if args.test:
            raise SystemExit("'all' is only valid for a real study, not a pretest.")
        target_args = ["--all_candidates"]
    else:
        try:
            n = int(raw) if raw else (5 if args.test else args.final)
        except ValueError:
            raise SystemExit("Enter a positive integer or 'all'.")
        if n < 1:
            raise SystemExit("Enter a positive integer or 'all'.")
        target_args = ["--target", str(n)]
    if args.cap <= args.narrow + args.gold + args.final:
        raise SystemExit("CAP must exceed narrow + gold + final to retain an overflow pool.")
    if not Path(args.corpus).is_dir():
        raise SystemExit(f"Corpus unavailable: {args.corpus}")
    load_dotenv()
    token = os.getenv("SAIA_TOKEN")
    if token and token != "<SAIA_TOKEN>":
        os.environ["SAIA_API_KEY"] = token
    panel = preflight.require_study_panel(args.data_root)
    env = os.environ.copy()
    env["LNI_DATA_ROOT"] = str(Path(args.data_root).resolve())
    root = Path(env["LNI_DATA_ROOT"]) / ".workingset"
    refill = [sys.executable, str(SRC / "pool_manager.py"), "--mode",
              "draw-pretest" if args.test else "prepare-study", "--corpus", args.corpus,
              "--workroot", str(root), "--min_score", str(args.min_score),
              "--narrow", str(args.narrow), "--gold", str(args.gold),
              "--final", str(args.final), "--cap", str(args.cap),
              "--short_pages", str(args.short_pages), "--max_short_frac", str(args.max_short_frac)]
    if args.test:
        refill += ["--pretest_n", str(n)]
    rc = runner(refill, env=env, cwd=str(SRC.parent)).returncode
    if rc:
        print(f"INCOMPLETE: candidate preparation failed (exit {rc}); no annotation started.", flush=True)
        return rc
    name = "full_study_pretest" if args.test else "final"
    pool = "final" if args.test else "pool"
    if not (root / name / "manifest.csv").is_file():
        print("INCOMPLETE: candidate manifest missing; no annotation started.", flush=True)
        return 1
    command = [sys.executable, str(SRC / "confirm_positives.py"), "--set", name,
               "--pool", pool, "--workroot", str(root), "--models", ",".join(panel),
               "--run", "run_1", "--short_pages", str(args.short_pages),
               "--max_short_frac", str(args.max_short_frac)] + target_args
    return runner(command, env=env, cwd=str(SRC.parent)).returncode


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--data-root", required=True)
    p.add_argument("--corpus", required=True)
    p.add_argument("--sample", default="")
    p.add_argument("--test", action="store_true")
    p.add_argument("--min-score", type=float, default=2.0)
    p.add_argument("--narrow", type=int, default=50)
    p.add_argument("--gold", type=int, default=100)
    p.add_argument("--final", type=int, default=500)
    p.add_argument("--cap", type=int, default=100000)
    p.add_argument("--short-pages", type=int, default=6)
    p.add_argument("--max-short-frac", type=float, default=0.2)
    raise SystemExit(run_study(p.parse_args()))


if __name__ == "__main__":
    main()
