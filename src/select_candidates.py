"""
select_candidates.py

Estimator-driven candidate selection (pipeline step `estimate`).

Instead of scoring the WHOLE corpus and then taking a stratified top-N (which
reads and extracts every PDF on the slow mount before selecting anything), this
step STREAMS the corpus folder-balanced and stops as soon as it has collected
enough likely-research-software papers:

  1. Enumerate the volume folders under --corpus and COUNT the PDFs in each
     (a cheap non-recursive listing — no text extraction, no whole-tree rglob).
  2. Build a folder-weighted draw order (`sampling.folder_weighted_order`): each
     folder is weighted by its file count, so every PDF has the same probability
     of being drawn, but the pass spans all volumes from the start.
  3. Walk that order ONE PDF AT A TIME (tqdm): extract its text, score it with
     the non-LLM `rse_estimator`, drop it if it is not a single contribution
     (`paper_length.is_non_paper`: over --max_pages pages, a Komplettband /
     Tagungsband-style filename, or an LNI front-matter page), and if it clears
     --min_score copy it into the CURRENT working set. The sets are filled in
     sequence:
        narrow (50)  ->  gold (100)  ->  final (500)  ->  pool (the rest)
     and the whole pass stops once --cap estimator-positives have been found
     (default 2000) or the corpus is exhausted.

So the SAIA API (and the human gold-coding) only ever sees papers the estimator
flagged, and we never extract more of the corpus than we have to.

Output: one `.workingset/<name>/` per set (PDFs copied preserving their
corpus-relative path, plus `manifest.csv`). The `pool` set is the reservoir the
optional LLM-confirmation step (`confirm_positives.py`) tops up from.

Scores are cached to `results/rse_scores_<corpus>.csv` as we go, so a re-run (or
the rest of an interrupted pass) skips re-extracting already-scored PDFs.

Usage (from the lni_study repo root):

    python src/select_candidates.py --corpus "Z:\\Publikationen\\LNI\\Proceedings" \
        --min_score 2.0 --narrow 50 --gold 100 --final 500 --cap 2000

Downstream: human steps run against `.workingset/narrow` and `.workingset/gold`,
the final study annotates `.workingset/final`, and `confirm_positives.py` can
LLM-confirm any of these from `.workingset/pool`.
"""

import argparse
import csv
import json
import os
import shutil
import sys
from pathlib import Path

import pandas as pd

try:
    from tqdm import tqdm
except ImportError:  # tqdm is a dependency, but degrade gracefully
    def tqdm(it=None, **_kw):
        return it if it is not None else []

sys.path.insert(0, str(Path(__file__).resolve().parent))
from pdf_text_extraction import extract_text_from_pdf, mupdf_warning_summary  # noqa: E402
from rse_estimator import estimate  # noqa: E402
from sampling import folder_weighted_order, volume_under, paper_id  # noqa: E402
import paper_length  # noqa: E402  (short-paper cap for the pool)

REPO_ROOT = Path(__file__).resolve().parent.parent
# LNI_DATA_ROOT supersedes the in-repo default so generated data (results/,
# .workingset/) can live in an external working dir. See annotate_lni.DATA_ROOT.
DATA_ROOT = Path(os.environ.get("LNI_DATA_ROOT") or REPO_ROOT).resolve()
DEFAULT_WORKROOT = DATA_ROOT / ".workingset"
RESULTS_DIR = DATA_ROOT / "results"

SCORE_COLUMNS = ["id", "volume", "rel_path", "src", "score", "pages", "signals"]
MANIFEST_COLUMNS = ["id", "volume", "rel_path", "src", "dst", "score", "pages", "signals"]


def enumerate_volumes(corpus: Path) -> dict[str, list[Path]]:
    """Map each volume folder under `corpus` to its PDFs (one cheap listing).

    Mirrors annotate_lni.find_pdfs: the corpus is shallow
    (`<corpus>/<volume>/<paper>.pdf`), so a NON-recursive glob per volume avoids
    walking the whole tree on the slow mount and gives the per-folder counts we
    weight the draw by.
    """
    volumes = sorted(d for d in corpus.iterdir() if d.is_dir())
    groups: dict[str, list[Path]] = {}
    pbar = tqdm(volumes, desc="Counting PDFs per volume", unit="vol")
    for vol in pbar:
        files = sorted(vol.glob("*.pdf"))
        if files:
            groups[vol.name] = files
        try:
            pbar.set_postfix_str(f"{sum(len(v) for v in groups.values())} pdfs")
        except AttributeError:
            pass
    return groups


# Legacy cache layout (before the `pages` column was added): same as
# SCORE_COLUMNS but without `pages`. A cache file written by that older code
# carries a 6-field header; the current code only writes a header when the file
# is brand-new (see main()), so it then APPENDS 7-field rows under the stale
# 6-field header. A plain pd.read_csv on such a file dies with
# "Expected 6 fields ..., saw 7". `_read_cache_rows` parses tolerantly instead.
_LEGACY_SCORE_COLUMNS = ["id", "volume", "rel_path", "src", "score", "signals"]


def _read_cache_rows(cache: Path) -> tuple[list[dict], bool]:
    """Tolerantly parse the score cache into canonical dicts (one per SCORE_COLUMNS).

    Handles a cache that mixes the current 7-field rows with legacy 6-field rows
    (and/or a legacy header) by mapping each row to canonical columns BY FIELD
    COUNT — 7 = current, 6 = legacy (no `pages`). Header lines (first field
    "id") and rows of any other width are skipped. `pages` is normalised to ""
    when absent/blank/"nan". Returns (rows, ragged) where `ragged` is True if any
    legacy/malformed line was seen, so the caller can rewrite the file clean.

    The cache is fully regenerable (it only saves re-extraction), so dropping an
    unparseable line just means that PDF is re-scored on the next pass."""
    rows: list[dict] = []
    ragged = bad = 0
    with open(cache, newline="", encoding="utf-8") as fh:
        for fields in csv.reader(fh):
            if not fields or fields[0] == "id":      # blank or header line
                if fields and len(fields) != len(SCORE_COLUMNS):
                    ragged += 1                      # a legacy (6-field) header
                continue
            if len(fields) == len(SCORE_COLUMNS):
                d = dict(zip(SCORE_COLUMNS, fields))
            elif len(fields) == len(_LEGACY_SCORE_COLUMNS):
                d = dict(zip(_LEGACY_SCORE_COLUMNS, fields))
                d["pages"] = ""
                ragged += 1
            else:
                bad += 1
                continue
            if str(d.get("pages", "")).strip().lower() in ("", "nan", "none"):
                d["pages"] = ""
            rows.append(d)
    if bad:
        print(f"  [cache] skipped {bad} malformed line(s) in {cache.name} "
              "(will be re-scored).")
    return rows, bool(ragged or bad)


def _rewrite_cache(cache: Path, rows: list[dict]) -> None:
    """Normalise a ragged/legacy cache to the canonical 7-column layout, so future
    appends align and pandas can read it again. Called once on load."""
    tmp = cache.with_suffix(cache.suffix + ".tmp")
    with open(tmp, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=SCORE_COLUMNS)
        w.writeheader()
        for r in rows:
            w.writerow({c: r.get(c, "") for c in SCORE_COLUMNS})
    os.replace(tmp, cache)
    print(f"  [cache] normalised {cache.name} to {len(SCORE_COLUMNS)} columns "
          f"({len(rows)} row(s)).")


def load_score_cache(cache: Path, rescore: bool) -> dict[str, dict]:
    """id -> {"score": float, "pages": int|None} for already-scored PDFs, so a
    re-run skips re-extraction. `pages` is None when the cache predates the
    page-count column (an old cache); the short-paper cap then recovers it
    lazily with a cheap page_count() on the few positives that need it."""
    if rescore or not cache.is_file():
        return {}
    rows, ragged = _read_cache_rows(cache)
    print(f"Score cache {cache.name}: {len(rows)} PDF(s) already scored "
          "(skipped unless --rescore).")
    if ragged:   # heal a legacy/mixed-width cache so the next append stays clean
        _rewrite_cache(cache, rows)
    out: dict[str, dict] = {}
    for r in rows:
        try:
            score = float(r["score"])
        except (TypeError, ValueError, KeyError):
            continue                       # unscoreable row -> let it re-score
        pages = None
        if r.get("pages", "") != "":
            try:
                pages = int(float(r["pages"]))
            except (TypeError, ValueError):
                pages = None
        out[str(r["id"])] = {"score": score, "pages": pages}
    return out


def write_manifest(workroot: Path, name: str, rows: list[dict]) -> Path:
    """Write one working set's manifest.csv (idempotent — safe to call repeatedly,
    e.g. the moment a set fills AND again at the end of the scan)."""
    manifest = workroot / name / "manifest.csv"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    tmp = manifest.with_suffix(".csv.tmp")
    pd.DataFrame(rows, columns=MANIFEST_COLUMNS).to_csv(tmp, index=False)
    os.replace(tmp, manifest)
    return manifest


def load_cache_rows(cache: Path) -> dict:
    """id -> full cached row (src/score/signals/...), for rebuilding manifests."""
    if not cache.is_file():
        return {}
    rows, _ = _read_cache_rows(cache)
    return {str(r["id"]): r for r in rows}


def manifest_rows_from_disk(set_dir: Path, cache_by_id: dict) -> list[dict]:
    """Reconstruct a set's manifest rows from the PDFs already copied into it.

    Used by --regen_manifests to recover a run that copied the PDFs but was
    interrupted before writing the manifests. id/volume/rel_path come from the
    on-disk paths (the working copy preserves each PDF's corpus-relative path);
    src/score/signals are filled from the score cache when the id is present."""
    vol_of = volume_under(set_dir)
    rows = []
    for pdf in sorted(set_dir.rglob("*.pdf")):
        rel = pdf.relative_to(set_dir)
        pid = paper_id(pdf, set_dir)
        c = cache_by_id.get(pid, {})
        dst = str(pdf.relative_to(DATA_ROOT)) if pdf.is_relative_to(DATA_ROOT) else str(pdf)
        pages = c.get("pages", "")
        if pages == "" or pd.isna(pages):
            # Not cached (old cache): the working copy is local + fast, so just
            # count its pages now so the regenerated manifest carries length too.
            pages = paper_length.page_count(pdf)
        rows.append({
            "id": pid,
            "volume": vol_of(pdf),
            "rel_path": rel.as_posix(),
            "src": c.get("src", ""),
            "dst": dst,
            "score": c.get("score", ""),
            "pages": "" if pages is None else int(pages),
            "signals": c.get("signals", "{}"),
        })
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Stream the corpus folder-balanced and copy estimator-positive "
                    "papers into the narrow/gold/final/pool working sets, stopping "
                    "once --cap positives are found.")
    parser.add_argument("--corpus", required=True,
                        help="Full corpus folder (LNI volume subfolders; on the slow disc).")
    parser.add_argument("--min_score", type=float, default=2.0,
                        help="A paper counts as research-software when its estimator "
                             "score is >= this (default 2.0).")
    parser.add_argument("--narrow", type=int, default=50,
                        help="Size of the subcategory-narrowing set (default 50).")
    parser.add_argument("--gold", type=int, default=100,
                        help="Size of the goldstandard set, disjoint from narrow (default 100).")
    parser.add_argument("--final", type=int, default=500,
                        help="Size of the final-study set, disjoint from the above (default 500).")
    parser.add_argument("--cap", type=int, default=2000,
                        help="Stop after this many estimator-positives total; the leftover "
                             "(cap - narrow - gold - final) becomes the 'pool' reservoir "
                             "for LLM confirmation (default 2000).")
    parser.add_argument("--short_pages", type=int, default=paper_length.SHORT_PAGE_THRESHOLD,
                        help="A paper with fewer than this many pages is 'short' "
                             f"(default {paper_length.SHORT_PAGE_THRESHOLD}).")
    parser.add_argument("--max_short_frac", type=float, default=paper_length.MAX_SHORT_FRACTION,
                        help="At most this fraction of a capped set may be short papers "
                             f"(default {paper_length.MAX_SHORT_FRACTION} = 20%%). Over-quota "
                             "short positives are skipped and the scan keeps going.")
    parser.add_argument("--max_pages", type=int, default=paper_length.MAX_PAPER_PAGES,
                        help="A PDF with more than this many pages is not a single "
                             f"contribution (default {paper_length.MAX_PAPER_PAGES}). "
                             "Together with the Komplettband/Tagungsband filename and "
                             "front-matter checks this drops collected volumes before "
                             "they can enter a set. Use 0 to disable the page rule.")
    parser.add_argument("--keep_non_papers", action="store_true",
                        help="Do NOT drop collected volumes / front matter (debugging).")
    parser.add_argument("--short_cap_sets", default="pool",
                        help="Comma-separated set names the short-paper cap applies to "
                             "(default 'pool'; e.g. 'pool,gold'). Use '' to disable.")
    parser.add_argument("--seed", type=int, default=42,
                        help="Seed for the folder-weighted draw (reproducible).")
    parser.add_argument("--max_text_chars", type=int, default=300000,
                        help="Truncate extracted text before scoring (bounds regex time).")
    parser.add_argument("--workroot", default=str(DEFAULT_WORKROOT),
                        help="Root for working sets (default: .workingset/).")
    parser.add_argument("--scores_csv", default=None,
                        help="Score cache path (default results/rse_scores_<corpus>.csv).")
    parser.add_argument("--rescore", action="store_true",
                        help="Ignore the score cache and re-extract every PDF visited.")
    parser.add_argument("--list_only", action="store_true",
                        help="Score + select + write manifests, but do NOT copy PDFs.")
    parser.add_argument("--regen_manifests", action="store_true",
                        help="Recovery: rebuild each set's manifest.csv from the PDFs "
                             "already in .workingset/<set>/ + the score cache, WITHOUT "
                             "scanning the corpus. Use if a run copied PDFs but was "
                             "interrupted before writing manifests.")
    args = parser.parse_args()

    corpus = Path(args.corpus).resolve()
    if not corpus.is_dir() and not args.regen_manifests:
        raise SystemExit(f"--corpus is not a directory: {corpus}")

    # Working-set targets, filled in this order. 'pool' soaks up the rest up to --cap.
    pool_n = args.cap - (args.narrow + args.gold + args.final)
    if pool_n < 0:
        raise SystemExit(
            f"--cap ({args.cap}) is smaller than narrow+gold+final "
            f"({args.narrow + args.gold + args.final}); raise --cap or lower a set size.")
    targets = [("narrow", args.narrow), ("gold", args.gold),
               ("final", args.final), ("pool", pool_n)]
    targets = [(name, n) for name, n in targets if n > 0]

    # Sets the <=max_short_frac short-paper cap is enforced on while filling.
    short_cap_sets = {s.strip() for s in args.short_cap_sets.split(",") if s.strip()}
    unknown = short_cap_sets - {"narrow", "gold", "final", "pool"}
    if unknown:
        raise SystemExit(
            f"--short_cap_sets names unknown set(s) {sorted(unknown)}; "
            f"valid sets are {[name for name, _ in targets]}.")

    workroot = Path(args.workroot).resolve()
    cache = Path(args.scores_csv).resolve() if args.scores_csv \
        else RESULTS_DIR / f"rse_scores_{corpus.name}.csv"

    # Tell the user exactly what is being read vs. written before doing any work.
    print(f"[config] data root  : {DATA_ROOT}"
          + ("  (in-repo default)" if DATA_ROOT == REPO_ROOT else "  (LNI_DATA_ROOT)"))
    print(f"[config] corpus     : {corpus}  [read-only source]")
    print(f"[config] working set: {workroot}")
    print(f"[config] results    : {RESULTS_DIR}  (scores -> {cache.name})")

    # Safety: never write a working copy into (or over) the read-only corpus.
    if workroot == corpus or workroot.is_relative_to(corpus) or corpus.is_relative_to(workroot):
        raise SystemExit(
            f"Refusing to run: working dir {workroot} overlaps the read-only corpus "
            f"{corpus}. Set LNI_DATA_ROOT to a folder OUTSIDE the corpus "
            f"(or pass --workroot) so working copies never touch the source PDFs.")

    if args.regen_manifests:
        cache_by_id = load_cache_rows(cache)
        print(f"Regenerating manifests from the working sets under {workroot} "
              f"(no corpus scan; {len(cache_by_id)} cached score(s) available).")
        for name, _n in targets:
            set_dir = workroot / name
            if not set_dir.is_dir():
                print(f"  {name:7s}: no folder under {workroot}, skipped.")
                continue
            rows = manifest_rows_from_disk(set_dir, cache_by_id)
            manifest = write_manifest(workroot, name, rows)
            n_cached = sum(1 for r in rows if r["score"] != "")
            print(f"  {name:7s}: {len(rows):5d} paper(s) -> {manifest}  "
                  f"({n_cached} with cached score)")
        return

    groups = enumerate_volumes(corpus)
    total_pdfs = sum(len(v) for v in groups.values())
    if total_pdfs == 0:
        raise SystemExit(f"No PDFs found under {corpus}")
    print(f"Corpus: {total_pdfs} PDF(s) across {len(groups)} volume folder(s).")
    print(f"Targets (in order): "
          + ", ".join(f"{name}={n}" for name, n in targets)
          + f"  | gate score>={args.min_score}, cap={args.cap}")
    if short_cap_sets:
        print(f"Short-paper cap: <={args.max_short_frac:.0%} of "
              f"{sorted(short_cap_sets)} may be short (<{args.short_pages} pages).")
    if args.keep_non_papers:
        print("Non-paper filter: OFF (--keep_non_papers) — collected volumes may enter a set.")
    else:
        print(f"Non-paper filter: skipping PDFs over {args.max_pages} pages "
              "(0 = off), Komplettband/Tagungsband-style filenames and LNI front matter.")

    order = folder_weighted_order(groups, seed=args.seed)

    score_cache = load_score_cache(cache, args.rescore)
    vol_of = volume_under(corpus)

    # Prepare working-set dirs + manifest row buffers.
    set_rows: dict[str, list[dict]] = {name: [] for name, _ in targets}
    for name, _ in targets:
        (workroot / name).mkdir(parents=True, exist_ok=True)

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    # Append newly-scored rows to the cache as we go, so an interrupted pass over
    # the slow mount does not have to re-extract what it already read.
    cache_is_new = not cache.is_file()
    cache_fh = None if args.rescore else open(cache, "a", newline="", encoding="utf-8")
    if args.rescore:  # start the cache fresh
        cache_fh = open(cache, "w", newline="", encoding="utf-8")
        cache_is_new = True
    cache_writer = csv.DictWriter(cache_fh, fieldnames=SCORE_COLUMNS)
    if cache_is_new:
        cache_writer.writeheader()

    ti = 0                       # current target index
    found = {name: 0 for name, _ in targets}
    set_short = {name: 0 for name, _ in targets}   # short papers placed per set
    n_scored = n_extracted = n_positive = n_skipped_short = n_skipped_non_paper = 0
    # --max_pages 0 disables the page rule; the name / front-matter rules stay on.
    max_pages = args.max_pages if args.max_pages and args.max_pages > 0 else 10 ** 9

    pbar = tqdm(order, desc="Scanning corpus", unit="pdf")
    try:
        for pdf in pbar:
            if ti >= len(targets):
                break
            pid = paper_id(pdf, corpus)
            vol = vol_of(pdf)
            rel = pdf.relative_to(corpus)

            if pid in score_cache:
                score = score_cache[pid]["score"]
                pages = score_cache[pid]["pages"]   # may be None for an old cache
                signals = "{}"
                text = None                          # not re-extracted for a cached hit
            else:
                try:
                    text = extract_text_from_pdf(pdf)
                except Exception as exc:  # a broken PDF must not abort the scan
                    text = None
                    tqdm.write(f"  extraction error ({type(exc).__name__}) for {pdf.name}; score 0")
                if text and args.max_text_chars and len(text) > args.max_text_chars:
                    text = text[:args.max_text_chars]
                est = estimate(text)
                score = est["score"]
                pages = paper_length.page_count(pdf)   # cheap: page count, no re-extract
                signals = json.dumps(est["signals"], ensure_ascii=False)
                score_cache[pid] = {"score": score, "pages": pages}
                n_extracted += 1
                cache_writer.writerow({"id": pid, "volume": vol, "rel_path": rel.as_posix(),
                                       "src": str(pdf), "score": score,
                                       "pages": "" if pages is None else pages,
                                       "signals": signals})
                if n_extracted % 50 == 0:
                    cache_fh.flush()
            n_scored += 1

            # Not a single contribution (a collected volume or pure front
            # matter): never place it in a working set, however high it scores.
            # The unit of analysis is ONE paper — a whole proceedings volume has
            # no single research position, software type or evaluation to code,
            # and it double-counts the papers that are sampled individually.
            # (`lni300/SE-2020-Komplettband.pdf`, 254 pages, reached the gold set
            # this way and had to be removed by hand on 2026-07-28.)
            if not args.keep_non_papers:
                why = paper_length.is_non_paper(pdf, pages, text, max_pages=max_pages)
                if why:
                    n_skipped_non_paper += 1
                    tqdm.write(f"  not a single paper, skipped ({why}): {pid}")
                    continue

            if score >= args.min_score:
                n_positive += 1
                name, n = targets[ti]

                # Short-paper cap (pooling): for a capped set, skip a short
                # positive that would push it past --max_short_frac and keep
                # scanning, so the pool stays >=80% full papers. Unknown length
                # (old cache, broken PDF) is recovered with a cheap local
                # page_count and treated as NOT short if still unknown.
                short = False
                if name in short_cap_sets:
                    if pages is None:
                        pages = paper_length.page_count(pdf)
                    short = paper_length.is_short(pages, args.short_pages)
                    if short and not paper_length.short_allowed(
                            set_short[name], found[name], args.max_short_frac):
                        n_skipped_short += 1
                        try:
                            pbar.set_postfix_str(
                                f"pos {n_positive} | filling {name} "
                                f"{found[name]}/{n} | short-skipped {n_skipped_short}")
                        except AttributeError:
                            pass
                        continue   # over short quota: do not place, keep scanning

                dst = workroot / name / rel
                if not args.list_only:
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    if not (dst.exists() and dst.stat().st_size == pdf.stat().st_size):
                        shutil.copy2(pdf, dst)
                set_rows[name].append({
                    "id": pid, "volume": vol, "rel_path": rel.as_posix(),
                    "src": str(pdf),
                    "dst": str(dst.relative_to(DATA_ROOT)) if dst.is_relative_to(DATA_ROOT) else str(dst),
                    "score": score, "pages": "" if pages is None else pages,
                    "signals": signals,
                })
                found[name] += 1
                if short:
                    set_short[name] += 1
                if found[name] >= n:
                    write_manifest(workroot, name, set_rows[name])
                    cap_note = ""
                    if name in short_cap_sets:
                        cap_note = (f", {set_short[name]} short "
                                    f"({paper_length.short_fraction(set_short[name], found[name]):.0%})")
                    tqdm.write(f"==> '{name}' set complete: {found[name]} paper(s){cap_note} "
                               f"-> manifest written (scanned {n_scored}, "
                               f"{n_positive} positives so far).")
                    ti += 1

            try:
                cur = targets[ti][0] if ti < len(targets) else "done"
                fill = f"{found[cur]}/{dict(targets).get(cur, 0)}" if cur != "done" else "all sets full"
                pbar.set_postfix_str(f"pos {n_positive} | filling {cur} {fill}")
            except (AttributeError, KeyError):
                pass
    finally:
        if cache_fh is not None:
            cache_fh.flush()
            cache_fh.close()

    print(f"\n{mupdf_warning_summary()}")
    print(f"Scanned {n_scored}/{total_pdfs} PDF(s) "
          f"({n_extracted} freshly extracted, {n_scored - n_extracted} from cache); "
          f"{n_positive} estimator-positive (score>={args.min_score})"
          + (f"; {n_skipped_short} short positive(s) skipped to honor the cap"
             if n_skipped_short else "")
          + (f"; {n_skipped_non_paper} collected volume(s)/front matter skipped"
             if n_skipped_non_paper else "")
          + ".")

    # Write each set's manifest. Completed sets were already written the moment
    # they filled; this also covers any set the corpus ran dry on (e.g. pool).
    for name, n in targets:
        manifest = write_manifest(workroot, name, set_rows[name])
        status = "OK" if found[name] >= n else f"SHORT (corpus exhausted before {n})"
        cap_note = ""
        if name in short_cap_sets:
            ns, tot = set_short[name], found[name]
            # The running invariant guarantees this for every prefix, so it holds
            # even when the corpus was exhausted before the target was met.
            assert paper_length.fraction_ok(ns, tot, args.max_short_frac), (
                f"short-paper cap violated for '{name}': {ns}/{tot} "
                f"({paper_length.short_fraction(ns, tot):.1%}) > {args.max_short_frac:.0%}")
            cap_note = f"  short {ns}/{tot} ({paper_length.short_fraction(ns, tot):.0%})"
        print(f"  {name:7s}: {found[name]:5d}/{n:<5d} -> {manifest}  [{status}]{cap_note}")

    if any(found[name] < n for name, n in targets):
        print("\nWARNING: at least one set is short — the corpus ran out of "
              "estimator-positives before the targets were met. Lower --min_score "
              "and re-run (cached scores make the re-run fast) if you need more.")

    print("\nNext:")
    print("  - human steps run on .workingset/narrow and .workingset/gold")
    print("  - final study annotates .workingset/final")
    print("  - (optional) LLM-confirm a set, topping up from .workingset/pool:")
    print("      python src/confirm_positives.py --set gold --target 100")


if __name__ == "__main__":
    main()