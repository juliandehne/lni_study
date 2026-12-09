LNI STUDY — MODE 22 RECOVERY UPDATE
Based on the supplied Pipe.zip (New folder/), and the console log ending in 1009/99999 positives.

INSTALLATION (Windows)
1. Stop the pipeline. Back up the current lni_study directory or, at minimum,
   run_pipeline.cmd, src, .workingset, results, goldstandard and prompts.
2. Extract THIS code-only archive directly into the existing lni_study folder
   (the folder containing menu.cmd), allowing replacement of the listed code files.
   Do NOT extract to a separate data directory. No generated data or gold codings
   are included in this archive. Keep your existing .env and checkpoints.
3. The included run_pipeline.cmd retains CAP=100000, narrow=50, gold=100,
   final=500, min_score=2.0, short_pages=6, max_short_frac=0.20. If you have other
   local customisations to the batch file, compare and restore them before running.
   LNI_CAP may override the cap from the environment.

CHOOSE YOUR STUDY DESIGN BEFORE RESUMING
A. Continue the existing Gemma-only study (keeps the existing model methodology,
   reuses the successful Gemma checkpoint, no majority vote):
   Open PowerShell in your current lni_study directory, execute:
       $env:LNI_LEGACY_STUDY_MODEL = 'gemma-4-31b-it'
       .\menu.cmd
   Choose mode 22. Type all as the target and press Enter. Do not select TEST.
   Confirm the same working directory/corpus and supply your SAIA token if asked.
   This explicitly selects the original model and verifies it in SAIA's live catalogue.
   It is not a three-model study. Remove this override before a panel run:
       Remove-Item Env:LNI_LEGACY_STUDY_MODEL

B. Carry out the intended three-model majority-vote study:
   Remove the legacy override if set. Run mode 21 with the full goldstandard
   (blank limit), normal run, and the intended reference coder (blank uses the
   existing default). Review the live candidate list, cost prompt, and benchmark
   report. Only models actually listed by SAIA are benchmarked; candidates that
   fail the coverage threshold are not selected. If fewer than three pass, mode
   21 reports failure and mode 22 does not silently reduce to one model.
   For a low-cost trial first use mode 21 dry, then run the full benchmark.
   To choose a custom candidate slate (PowerShell):
       $env:LNI_BENCH_MODELS = 'model-id-1,model-id-2,model-id-3,model-id-4'
   Use real IDs from the live catalogue, not the placeholder names above.
   Then choose mode 22, optionally first with TEST = Y and a small positive target,
   then a real run with target all. The new panel has an exact ordered-model hash
   in its checkpoint name and its own confirmed directory; the old Gemma-only
   checkpoint and final_confirmed directory are not overwritten or mixed with it.
   A new panel requires new annotations. The old checkpoint does not record
   enough prompt/schema provenance to safely import it into a new panel.

MODE 22 AFTER THE FIX
- Type all (not 99999) for an exhaustive run over eligible final and pool candidates.
  This is not a literal scan/LLM coding of every raw PDF: narrow and gold sets,
  heuristic score threshold, non-paper filtering, cap, and overflow short-paper
  quota still apply. The estimator still has to read/score the corpus, but cached
  scores are reused. It rebuilds manifests; previous manifests are backed up in
  .workingset/_manifest_backups. The corpus is read-only.
- Alternatively type a positive integer if you want that many confirmed positives.
- No separate mode 7 run is required. Mode 22 automatically prepares final/pool
  at the configured canonical sizes, not at the requested positive target.
- A failed refill stops the run before annotation; it no longer proceeds with
  stale manifests. Candidate counts use manifests instead of stray PDFs on disk.
- Duplicate candidate IDs are removed and overflow short-paper quotas are enforced
  after deduplication (even if a legacy manifest was over quota).
- Successful cached annotations are reused; failed/invalid gate rows are archived
  and retried. Fresh positive responses must have all typology dimensions. Existing
  legacy successful rows are not retroactively recoded or audited dimension by dimension.
- SDK automatic retries disabled for the annotation calls to avoid hidden nested
  retries; exponential backoff increased, malformed JSON and empty choices retried.
  Five consecutive new provider/transport errors pause the run with data retained.
  Failed PDF/JSON annotations remain unresolved, not negative. An all-candidates
  study is incomplete until every eligible candidate has a valid decision.
- For a three-model panel, partial votes are not accepted as a completed paper.
  Individual successful votes are cached so a retry only calls failed seats.
- The checkpoint's *_unresolved.csv lists undecided candidates and known errors.
  For a target-limited run, unexamined candidates are expected after the target is met.
- Exit code 0 = success for the requested run; 3 = positive target cannot be reached
  from candidates; 4 = errors/unresolved exhaustive run or missing staged PDFs.
  Other nonzero codes indicate configuration, authentication, refill or other failures.
  The existing menu displays the real exit status. Resume with the same model/panel,
  working directory, schema and settings. Do not delete checkpoints.
- The previous confirmed count (1009 in the supplied log) is cumulative; the actual
  eligible-candidate counts may differ from historical checkpoint counts after
  manifests are rebuilt. The program reports both on exhaustive completion.
- The historical Mistral pin for non-final stages was deliberately not silently
  replaced, because those stages have existing model-family-specific gold/narrowing
  annotations. Mode 22 no longer relies on that pin, and mode 21 filters model IDs
  against the live catalogue. Other legacy stages may still need a separately
  chosen available model if their historical model is retired.

VALIDATION
- Python compile checks completed successfully.
- 11 pytest regression tests passed, including 8 new tests covering the large target,
  explicit all mode, failed refill, nonempty pool, strict panel selection, cache
  retry, incomplete-vote recovery, and nonzero exhaustion status.
- Existing standalone tests: estimator 23 checks; non-paper filter 52 checks;
  short-paper cap 23 checks, all passed (including synthetic PDF tests).
- Tests requiring the OpenAI import ran with an offline import stub outside this
  archive and mocked API calls. The actual OpenAI SDK was unavailable here.
- Live SAIA, the Windows .cmd launcher, actual network corpus and your current
  checkpoints were not accessible for integration testing. No live annotation
  calls were made. Server-side 500 failures cannot be repaired by local code;
  the changes make them recoverable and visible rather than silently successful.
- To reproduce tests in your environment with the installed dependencies and pytest:
      python -m pytest -q tests

FILES INCLUDED
run_pipeline.cmd
src/run_full_study.py (new)
src/pool_manager.py
src/select_candidates.py
src/preflight.py
src/benchmark_models.py
src/annotate_lni.py
src/confirm_positives.py
src/pipeline_menu.py
tests/test_full_study_recovery.py (new)
MODE22_FIX_README.txt
