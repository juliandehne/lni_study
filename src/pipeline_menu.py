r"""
pipeline_menu.py

Interactive front door for the lni_study pipeline. The pipeline grew a lot of
run configurations (token resolution, LNI_DATA_ROOT redirection, a read-only
corpus, per-stage positional extras like round labels / confirm targets), and
remembering the exact `run_pipeline.cmd <step> <token> "" "" r2` incantation for
each stage is error-prone. This launcher replaces that recall with a dialog:

  1. Pick a STAGE by number (same numbered-prompt style as the project's other
     interactive sessions: build_goldstandard, narrow_categories review, ...).
  2. AFFIRM (and optionally edit) the two paths that decide where data comes from
     and goes to:
        - working dir  (LNI_DATA_ROOT)  -> results/, .workingset/, goldstandard/
        - corpus PDFs  (LNI_CORPUS)     -> the read-only source volumes
  3. The SAIA token is taken from the environment (SAIA_TOKEN / SAIA_API_KEY) and
     ONLY prompted for when the chosen stage needs one and none is found. It is
     handed to the child via the environment, never echoed and never placed on
     THIS launcher's command line.
  4. Any per-stage extras (sample size, confirm set/target, round label, ...) are
     asked for inline, then the whole thing is dispatched to run_pipeline.cmd.

The launcher itself spends no token and runs no network call unless you opt into
the SAIA reachability check at the end (default: no), so it is safe to poke at.

    python src/pipeline_menu.py
"""

import getpass
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import preflight  # noqa: E402  (reuse the path/SAIA checks + default endpoint)

REPO_ROOT = Path(__file__).resolve().parent.parent
RUN_CMD = REPO_ROOT / "run_pipeline.cmd"
DEFAULT_CORPUS = r"Z:\Publikationen\LNI\Proceedings"
# Mirrors run_pipeline.cmd's EXPORT_DEST / IMPORT_SRC default (the KTS shared drive).
# Only the menu's from/to hint uses this; the cmd still owns the real default.
DEFAULT_SHARED = r"P:\24-0012_KTS_RSE-Master\05_Research\lni_study_working_files"

# --- models ------------------------------------------------------------------
# DEFAULT_MODEL mirrors run_pipeline.cmd's MODEL (the full final-grade model).
# The narrowing-loop steps below only MINE candidate subcategories, so they may
# run on a faster/smaller model; affirmed per-run and exported as
# LNI_ADVANCE_MODEL (picked up by run_pipeline.cmd's ADVANCE_MODEL knob).
DEFAULT_MODEL = preflight.DEFAULT_MODEL
LOOP_MODEL_STAGES = {"advance", "round", "reannotate"}

# --- coder -------------------------------------------------------------------
# DEFAULT_CODER mirrors run_pipeline.cmd's CODER. Only the human-coding stages
# below are tied to a coder: they name coding_<coder>.csv and
# gold_human_{confirmed,rejected}_<coder>.csv. Affirmed per-run and exported as
# LNI_CODER (picked up by run_pipeline.cmd's CODER knob) so a second person can
# code into the SAME shared goldstandard folder without clobbering alice's files.
DEFAULT_CODER = "alice"
CODER_STAGES = {"gold", "topup"}

# --- token env vars, in the priority order run_pipeline.cmd uses -------------
TOKEN_ENV_VARS = ("SAIA_TOKEN", "SAIA_API_KEY")
PLACEHOLDER_TOKEN = "<SAIA_TOKEN>"  # the cmd's unset placeholder; treat as "no token"


# --- the stages, grouped exactly like run_pipeline.cmd's usage block ---------
# needs_token: stage spends / requires a SAIA token.
# uses_corpus: stage reads the read-only corpus PDFs (so the corpus path matters).
# extras:      ordered list of per-stage prompts, each (argpos, prompt_fn) where
#              argpos is the run_pipeline.cmd positional slot (2..5) it fills.
class Stage:
    def __init__(self, key, group, desc, *, needs_token=False, uses_corpus=False,
                 extras=None):
        self.key = key
        self.group = group
        self.desc = desc
        self.needs_token = needs_token
        self.uses_corpus = uses_corpus
        self.extras = extras or []  # list of (argpos:int, ask:callable->str)


def _ask_sample_n():
    v = input("    final-study sample size (arg3, blank = pipeline default): ").strip()
    return v


def _ask_full_n():
    v = input("    how many CONFIRMED research-software papers to collect? (arg3; the "
              "run confirms on the fly, topping up from \\pool until it has this many "
              "RS papers; type all to examine every eligible candidate in a real run; blank = default): ").strip()
    while v and v.lower() != "all" and (not v.isdecimal() or int(v) < 1):
        v = input("    Enter a positive integer or all: ").strip()
    return v.lower()


def _ask_full_test():
    v = input("    is this a TEST run? draw the papers into an ISOLATED "
              ".workingset/full_study_pretest set and confirm that subset (own "
              "checkpoint + _confirmed folder) [y/N]: ").strip().lower()
    return "test" if v in ("y", "yes") else ""


def _ask_bench_limit():
    v = input("    how many goldstandard papers to annotate per model? (arg3, blank "
              "= all coded papers with a local PDF; a small number like 30 is the "
              "cheap trial): ").strip()
    return v


def _ask_bench_mode():
    v = input("    mode (arg4): [r]un = call SAIA and spend tokens, [d]ry = print "
              "the plan + cost only, [s]core = re-score predictions already on disk "
              "for free [R/d/s]: ").strip().lower()
    if v.startswith("d"):
        return "dry"
    if v.startswith("s"):
        return "score"
    return ""


def _ask_bench_coder():
    v = input("    reference coder (arg5, blank = the coding_*.csv with the most "
              "decided papers - i.e. the main goldstandard, not an ICR subset): ").strip()
    return v


def _ask_overwrite():
    v = input("    re-annotate ALL gold papers? overwrite existing? [y/N]: ").strip().lower()
    return "overwrite" if v in ("y", "yes") else ""


def _ask_absent_only():
    v = input("    absent-only? fill ONLY blank cells for EVERY paper "
              "(no full refresh of uncoded; much faster) [y/N]: ").strip().lower()
    return "absent-only" if v in ("y", "yes") else ""


def _ask_confirm_set():
    v = input("    working set to confirm (arg4, blank = gold): ").strip()
    return v


def _ask_confirm_target():
    v = input("    target count (arg5, blank = set size): ").strip()
    return v


def _ask_topup_target():
    """The target is CANDIDATES, not keeps. If the coder rejects a fair share of
    the LLM positives, aim above the number of papers actually wanted: at a 67%
    keep rate, 100 buys ~80 kept papers and 150 buys ~100."""
    v = input("    target confirmed RSE papers (arg5, blank = pipeline default "
              "100; this counts CANDIDATES, so raise it by the coder's reject "
              "rate): ").strip()
    return v


def _ask_reannotate_set():
    v = input("    set to re-annotate (arg4, blank = narrow): ").strip()
    return v


def _ask_reannotate_cap():
    v = input("    cap on how many to redo (arg5, blank = all): ").strip()
    return v


def _ask_advance_batch():
    v = input("    advance batch size (arg5, blank = default NARROW): ").strip()
    return v


def _ask_round_label():
    v = input("    round label for saturation tracking, e.g. r2 (arg5, blank = none): ").strip()
    return v


def _ask_export_dest():
    v = input("    destination (arg2, blank = default P: shared folder): ").strip().strip('"')
    return v


def _ask_export_dry():
    v = input("    dry run? preview the copy, copy nothing [y/N]: ").strip().lower()
    return "dry" if v in ("y", "yes") else ""


def _ask_fix_icr():
    v = input("    FIX-ICR pass? re-open ONLY papers where you disagree with the other "
              "coder (shows their choice per dimension; counts CRITICAL papers) "
              "[y/N]: ").strip().lower()
    return "fix-icr" if v in ("y", "yes") else ""


def _ask_reconcile_coder_a():
    v = input("    first coder (arg2, blank = the first two coding_*.csv found): ").strip()
    return v


def _ask_reconcile_coder_b():
    v = input("    second coder (arg3, blank = as above; give BOTH or neither): ").strip()
    return v


def _ask_reconcile_mode():
    v = input("    mode (arg4): [r]eview = read the sampled papers together, [l]ist = "
              "only print the contested categories and stop. Add the research-software "
              "gate to the review (review-only)? [R/l/g = list+gate, rg = review+gate]: "
              ).strip().lower()
    if v.startswith("l"):
        return "list"
    if v in ("g", "lg", "gl"):
        return "list+gate"
    if v in ("rg", "gr"):
        return "gate"
    return ""


def _ask_import_src():
    v = input("    source (arg2, blank = default P: shared folder): ").strip().strip('"')
    return v


def _ask_web_saia_model():
    v = input(f"    SAIA model (arg3, blank = {DEFAULT_MODEL}; the page can switch "
              "models per upload): ").strip()
    return v


def _ask_web_ollama_model():
    installed = _ollama_installed_models()
    if installed:
        print(f"    installed Ollama models: {', '.join(installed)}")
    v = input("    Ollama model (arg3, blank = llama3.1:8b; a model that is not "
              "installed is pulled on start): ").strip()
    return v


def _ask_web_cpu():
    v = input("    force the CPU even if a GPU is available? [y/N]: ").strip().lower()
    return "cpu" if v in ("y", "yes") else ""


def _ollama_installed_models():
    """Names from `ollama list`, or [] if Ollama is missing / not running."""
    try:
        out = subprocess.run(["ollama", "list"], capture_output=True, text=True,
                             timeout=10).stdout
    except (OSError, subprocess.TimeoutExpired):
        return []
    return [ln.split()[0] for ln in out.splitlines()[1:] if ln.strip()]


STAGES = [
    # ---- Setup ----
    Stage("deps", "Setup", "pip install -r requirements.txt (one-time)"),
    Stage("dry", "Setup", "Step 0 - offline dry run: extraction + prompt, NO token",
          uses_corpus=True),
    Stage("preview", "Setup",
          "PRINT all prompts (system + annotation + fill) with sizes, NO token/corpus"),
    Stage("test", "Setup", "Step 1 - 5-paper live test (needs token)",
          needs_token=True, uses_corpus=True),
    # ---- Estimator ----
    Stage("estimate", "Estimator (non-LLM)",
          "stream corpus, fill .workingset narrow/gold/final/pool, NO token",
          uses_corpus=True, extras=[(3, _ask_sample_n)]),
    Stage("manifests", "Estimator (non-LLM)",
          "RECOVERY: rebuild .workingset/*/manifest.csv, NO token",
          uses_corpus=True, extras=[(3, _ask_sample_n)]),
    Stage("pools", "Estimator (non-LLM)",
          "show pool-sizes and refill pools: size-vs-target for narrow/gold/final/"
          "pool/full_study_pretest, top up short sets from the corpus, NO token",
          uses_corpus=True),
    Stage("confirm", "Estimator (non-LLM)",
          "OPTIONAL: LLM-confirm a working set, top up from pool (needs token)",
          needs_token=True, extras=[(4, _ask_confirm_set), (5, _ask_confirm_target)]),
    # ---- Narrowing loop ----
    Stage("round", "Narrowing loop",
          "ONE iteration: advance -> collect -> review (needs token)",
          needs_token=True, extras=[(5, _ask_round_label)]),
    Stage("reannotate", "Narrowing loop",
          "FORCE-REDO confirmed papers under the current schema (needs token)",
          needs_token=True,
          extras=[(4, _ask_reannotate_set), (5, _ask_reannotate_cap)]),
    Stage("advance", "Narrowing loop",
          "LLM-confirm the next NARROW papers, grow narrow_confirmed (needs token)",
          needs_token=True, extras=[(5, _ask_advance_batch)]),
    Stage("collect", "Narrowing loop",
          "mine new_suggestion candidates into category_schema.yaml, NO token",
          extras=[(5, _ask_round_label)]),
    Stage("review", "Narrowing loop",
          "human accept/decline of pending candidates, NO token"),
    # ---- Goldstandard ----
    Stage("a-gold", "Goldstandard",
          "re-annotate gold papers with the enriched prompt (needs token)",
          needs_token=True, extras=[(3, _ask_overwrite)]),
    Stage("fill-gold", "Goldstandard",
          "uncoded papers: re-query all dims (catch new subcats); coded papers: "
          "fill only missing dims; skip human-rejected (rs=0); keep existing "
          "answers (needs token)",
          needs_token=True, extras=[(3, _ask_absent_only)]),
    Stage("gold", "Goldstandard",
          "interactive two-coder goldstandard (auto-runs synccats first); fix-icr "
          "option re-opens only disagreements vs the other coder, NO token",
          extras=[(3, _ask_fix_icr)]),
    Stage("synccats", "Goldstandard",
          "merge coder-created categories into the schema, NO token"),
    Stage("topup", "Goldstandard",
          "separate confirmed/rejected + refill to target (token only if given)",
          needs_token=True,
          extras=[(4, _ask_confirm_set), (5, _ask_topup_target)]),
    Stage("icr", "Goldstandard",
          "intercoder reliability over the shared goldstandard, NO token"),
    Stage("reconcile", "Goldstandard",
          "AFTER icr: resolve the disagreement instead of only measuring it. Picks "
          "the SUBCATEGORIES the two coders really read differently (>= 4 disputed "
          "papers and positive agreement below .65), samples 3-5 disputed papers "
          "each for a JOINT reading, writes goldstandard/disagreement.csv, then "
          "offers to overwrite the losing coder's labels where the review leans "
          "clearly (backup first). Resumable; NO token",
          extras=[(2, _ask_reconcile_coder_a), (3, _ask_reconcile_coder_b),
                  (4, _ask_reconcile_mode)]),
    # ---- Final study ----
    Stage("bench", "Final study",
          "LLM SELECTION: score candidate SAIA models against the human goldstandard "
          "(one F score over all coded papers) and keep the THREE best as the voting "
          "panel in results/model_selection/model_selection.json - 'full' then "
          "annotates every paper with all three and merges them by MAJORITY VOTE. "
          "Also writes per-category and per-paper tables for manual "
          "inspection (see notebooks/model_selection.ipynb). Run this BEFORE 'full'. "
          "Resumable; costs tokens unless you answer dry/score (needs token)",
          needs_token=True,
          extras=[(3, _ask_bench_limit), (4, _ask_bench_mode), (5, _ask_bench_coder)]),
    Stage("full", "Final study",
          "confirm-on-the-fly: annotate .workingset/final (or a TEST pretest subset) "
          "with the panel 'bench' selected (majority vote, one call per paper per "
          "panel model) until N papers are LLM-confirmed research software, or all "
          "eligible candidates are examined. Automatically refills the reservoir (needs token)",
          needs_token=True, uses_corpus=True,
          extras=[(3, _ask_full_n), (4, _ask_full_test)]),
    # ---- Web annotator ----
    Stage("webapp", "Web annotator",
          "WEBSITE: upload a paper PDF in the browser and get the RS gate + all "
          "typology categories annotated by SAIA (one call per paper; serves "
          "http://127.0.0.1:8765, Ctrl+C stops it) (needs token)",
          needs_token=True, extras=[(3, _ask_web_saia_model)]),
    Stage("webapp-local", "Web annotator",
          "same WEBSITE on a LOCAL Ollama model: GPU if Ollama finds one, else "
          "CPU (the page shows which); nothing leaves the machine, NO token",
          extras=[(3, _ask_web_ollama_model), (4, _ask_web_cpu)]),
    # ---- Utilities ----
    Stage("export", "Utilities",
          "DATA only: copy .workingset/results/goldstandard -> shared folder "
          "(additive), NO token. Code + prompts/schema travel via git, not here.",
          extras=[(2, _ask_export_dest), (3, _ask_export_dry)]),
    Stage("import", "Utilities",
          "INVERSE: pull .workingset/results/goldstandard <- shared folder; OVERWRITES "
          "local (asks twice), NO token. For code + prompts/schema, git pull instead.",
          extras=[(2, _ask_import_src), (3, _ask_export_dry)]),
]


def resolve_token():
    """First non-placeholder token found in the env, with the var name; else (None, None)."""
    for var in TOKEN_ENV_VARS:
        val = os.environ.get(var, "").strip()
        if val and val != PLACEHOLDER_TOKEN:
            return val, var
    return None, None


def resolve_data_root():
    v = os.environ.get("LNI_DATA_ROOT", "").strip()
    return v if v else str(REPO_ROOT)


def resolve_corpus():
    v = os.environ.get("LNI_CORPUS", "").strip()
    return v if v else DEFAULT_CORPUS


def resolve_advance_model():
    v = os.environ.get("LNI_ADVANCE_MODEL", "").strip()
    return v if v else DEFAULT_MODEL


def resolve_coder():
    v = os.environ.get("LNI_CODER", "").strip()
    return v if v else DEFAULT_CODER


def affirm_coder(current):
    """For the human-coding stages (gold / topup): keep the current coder [Enter]
    or type a different name. The name decides which coding_<coder>.csv and
    gold_human_*_<coder>.csv are written, so a second coder must change it before
    coding into the shared goldstandard. Returns the chosen coder name."""
    print("\n  Coder  (gold / topup only -> LNI_CODER, names coding_<coder>.csv):")
    print(f"    {current}")
    print("    Each coder owns their own coding_<coder>.csv in the shared goldstandard;")
    print("    a second person MUST change this so they do not overwrite the first coder.")
    new = input("    Press Enter to keep, or type a different coder name: ").strip().strip('"')
    return new if new else current


def affirm_advance_model(current):
    """For the narrowing-loop stages: let the user keep the full model [Enter] or
    type a faster SAIA model id (which mostly cuts the per-paper latency that
    dominates the loop). Returns the chosen model id."""
    print("\n  Loop model  (advance / round / reannotate only -> LNI_ADVANCE_MODEL):")
    print(f"    {current}")
    print("    These steps only MINE candidate subcategories, so a faster/smaller")
    print("    model is fine and cuts the per-paper latency. a-gold/full keep the full model.")
    new = input("    Press Enter to keep, or type a faster SAIA model id: ").strip().strip('"')
    return new if new else current


def print_menu():
    print("\n====================== lni_study pipeline ======================")
    print("  Pick a stage to run (one step at a time; inspect its artifact).\n")
    # Resolve the two endpoints of the export/import copy so the menu shows
    # exactly which folders the last two options move data between. The local
    # side is the current working dir (LNI_DATA_ROOT); the shared side is the
    # cmd's default (a 2nd arg can still override it per run).
    data_root = resolve_data_root()
    shared = DEFAULT_SHARED
    last_group = None
    for i, st in enumerate(STAGES, 1):
        if st.group != last_group:
            print(f"  --- {st.group} ---")
            last_group = st.group
        tok = " [token]" if st.needs_token else ""
        print(f"   {i:>2}. {st.key:<11}{tok:<8} {st.desc}")
        if st.key == "export":
            print(f"        from : {data_root}")
            print(f"        to   : {shared}")
        elif st.key == "import":
            print(f"        from : {shared}")
            print(f"        to   : {data_root}")
    print("\n    0. quit")
    print("================================================================")


def choose_stage():
    while True:
        raw = input("\nStage number > ").strip()
        if raw in ("0", "q", "quit", "exit"):
            return None
        if raw.isdigit() and 1 <= int(raw) <= len(STAGES):
            return STAGES[int(raw) - 1]
        print(f"  Please enter a number 1-{len(STAGES)} (or 0 to quit).")


def affirm_path(label, current, *, must_exist, note=""):
    """Show a path, let the user keep [Enter] or type a replacement. When
    must_exist, re-prompt until the path resolves to an existing directory."""
    while True:
        suffix = f"  {note}" if note else ""
        print(f"\n  {label}:\n    {current}{suffix}")
        new = input(f"    Press Enter to keep, or type a new path: ").strip().strip('"')
        chosen = new if new else current
        if not must_exist:
            return chosen
        if Path(chosen).is_dir():
            return chosen
        print(f"    !! not an existing directory: {chosen}")
        again = input("    Use it anyway? [y/N] ").strip().lower()
        if again in ("y", "yes"):
            return chosen
        current = chosen  # keep the typo visible so the user can fix it


def collect_extras(stage):
    """Run each per-stage prompt; return {argpos: value} for non-empty answers."""
    if not stage.extras:
        return {}
    print(f"\n  --- '{stage.key}' options (press Enter to accept the default) ---")
    out = {}
    for argpos, ask in stage.extras:
        val = ask()
        if val:
            out[argpos] = val
    return out


def build_cmd_args(stage, extras):
    """run_pipeline.cmd positional args after the step.
       arg2 = token (left empty here; token goes via the environment),
       arg3..arg5 = stage extras. Trailing empties are trimmed."""
    slots = {2: "", 3: "", 4: "", 5: ""}
    slots.update(extras)
    ordered = [slots[2], slots[3], slots[4], slots[5]]
    while ordered and ordered[-1] == "":
        ordered.pop()
    return ordered


def main():
    if not RUN_CMD.is_file():
        raise SystemExit(f"run_pipeline.cmd not found at {RUN_CMD}")

    print_menu()
    stage = choose_stage()
    if stage is None:
        print("Nothing selected. Bye.")
        return

    print(f"\nSelected stage: {stage.key}  ({stage.desc})")

    # --- affirm the two paths ------------------------------------------------
    data_root = resolve_data_root()
    in_repo = Path(data_root).resolve() == REPO_ROOT.resolve()
    data_root = affirm_path(
        "Working dir  (LNI_DATA_ROOT -> results/, .workingset/, goldstandard/)",
        data_root, must_exist=False,
        note="(in-repo default; set LNI_DATA_ROOT to redirect)" if in_repo else "")

    corpus = resolve_corpus()
    if stage.uses_corpus:
        corpus = affirm_path(
            "Corpus PDFs  (LNI_CORPUS -> read-only source volumes)",
            corpus, must_exist=True)
    else:
        print(f"\n  Corpus PDFs  (not read by '{stage.key}'):\n    {corpus}")

    # --- token: env first, prompt only if the stage needs one and none found -
    token, token_var = resolve_token()
    if stage.needs_token:
        if token:
            print(f"\n  SAIA token   : found in ${token_var} (passed to the stage).")
        else:
            print("\n  SAIA token   : not found in SAIA_TOKEN / SAIA_API_KEY.")
            token = getpass.getpass(
                "    Paste SAIA token (input hidden, blank = abort): ").strip()
            if not token:
                print("No token provided; aborting (this stage needs one).")
                return
    else:
        note = "available" if token else "not set"
        print(f"\n  SAIA token   : {note} (this stage does not need one).")

    # --- loop model: faster model for the candidate-mining stages ------------
    advance_model = None
    if stage.key in LOOP_MODEL_STAGES:
        advance_model = affirm_advance_model(resolve_advance_model())

    # --- coder: confirm/change who is coding (human-coding stages only) -------
    coder = None
    if stage.key in CODER_STAGES:
        coder = affirm_coder(resolve_coder())

    # --- child environment: redirect paths + supply token via env ------------
    env = os.environ.copy()
    env["LNI_DATA_ROOT"] = data_root
    env["LNI_CORPUS"] = corpus
    if token:
        env["SAIA_TOKEN"] = token  # run_pipeline.cmd picks this up (line ~115)
    if advance_model:
        env["LNI_ADVANCE_MODEL"] = advance_model  # -> ADVANCE_MODEL knob
    if coder:
        env["LNI_CODER"] = coder  # -> CODER knob (names coding_<coder>.csv)

    extras = collect_extras(stage)
    cmd_args = build_cmd_args(stage, extras)

    # --- optional, opt-in SAIA reachability check (the only network call) ----
    if stage.needs_token and token:
        do_check = input(
            "\n  Run a quick SAIA reachability/auth check first? "
            "(near-free models.list call) [y/N]: ").strip().lower()
        if do_check in ("y", "yes"):
            chk = preflight.check_saia(env.get("SAIA_API_ENDPOINT"), token)
            print("  " + chk.line())
            if not chk.ok:
                go = input("  Check failed. Run the stage anyway? [y/N]: ").strip().lower()
                if go not in ("y", "yes"):
                    print("Aborted before launch.")
                    return

    # --- confirm and dispatch ------------------------------------------------
    shown_args = " ".join(f'"{a}"' if (a == "" or " " in a) else a for a in cmd_args)
    print("\n  ----------------------------------------------------------------")
    print(f"  About to run:  run_pipeline.cmd {stage.key} {shown_args}".rstrip())
    print(f"    working dir : {data_root}")
    print(f"    corpus      : {corpus}")
    if advance_model:
        print(f"    loop model  : {advance_model}")
    if coder:
        print(f"    coder       : {coder}")
    print(f"    token       : {'via $SAIA_TOKEN (not on command line)' if token else 'none'}")
    print("  ----------------------------------------------------------------")
    go = input("  Launch this stage now? [Y/n]: ").strip().lower()
    if go in ("n", "no"):
        print("Not launched.")
        return

    full = ["cmd", "/c", str(RUN_CMD), stage.key, *cmd_args]
    print(f"\n>>> launching '{stage.key}' ...\n", flush=True)
    completed = subprocess.run(full, env=env, cwd=str(REPO_ROOT))
    print(f"\n>>> '{stage.key}' finished with exit code {completed.returncode}.")
    sys.exit(completed.returncode)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nInterrupted.")
        sys.exit(130)
