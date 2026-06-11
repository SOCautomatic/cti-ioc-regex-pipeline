# Pipeline internals

This document describes the data contract between the five pipeline stages, the Neo4j graph the normalization stage expects, and the checkpoint/resume mechanics.

## Directory convention

All stages operate on a base directory with one numeric subdirectory per report:

```
data/
├── 1/
│   ├── output.json              # stage 1
│   ├── llm_output.json          # stage 2
│   ├── extracted_analysis.json  # stage 3
│   ├── analyzed_iocs.json       # stage 4
│   └── final_regex.json         # stage 5
├── 2/
│   └── ...
├── processing_summary.json      # stage 3, top level
├── ioc_process_checkpoint.json  # stage 4 checkpoint, top level
├── processing_checkpoint.json   # stage 5 checkpoint, top level
├── problem_IOC_summary.json     # stage 5, top level
└── process.log                  # stage 5 log, top level
```

Subdirectory names must be digits only — stages 2, 4, and 5 enumerate subdirectories with `str.isdigit()` filters and skip everything else. (Stage 3 is the exception: it recursively processes every directory containing an `llm_output.json`, regardless of name.)

## Stage 1 — `pdf_reader.py`

Output `output.json`: a list of page objects.

```json
[
  {
    "page_number": 1,
    "paragraphs": ["First ~5 sentences...", "Next ~5 sentences..."],
    "tables": [[["cell", "cell"], ["cell", "cell"]]],
    "layout": "single-column"
  }
]
```

Pages with no extractable text are rendered at 300 dpi and OCR'd with Tesseract (`eng`). Paragraphs are chunks of up to 5 sentences.

## Stage 2 — `extract_iocs_with_llm.py`

Reads each page's paragraphs (input filename configurable via `--input_filename`; use `output.json` when coming from stage 1) and asks each configured (provider, model) pair to extract IoCs using a built-in cybersecurity system prompt (`--system_prompt` overrides it). Calls run in a thread pool (`--max_workers`).

Output `llm_output.json`: a flattened list with one entry per (page, provider, model, iteration):

```json
[
  {
    "page_number": 1,
    "paragraphs": ["..."],
    "tables": ["..."],
    "layout": "single-column",
    "llm_analysis": "```json\n{\"File Paths\": [...], \"Command Lines\": [...], \"Registry Keys\": [...]}\n```"
  }
]
```

`llm_analysis` is the raw LLM response string (typically a fenced JSON block). On API failure the string is `"ERROR: <message>"`; stage 3 treats such entries as failed analyses.

The tool also accepts a keyword-based input schema (`related_keywords[].matched_paragraphs[]`) produced by older experiments; see the source for details.

## Stage 3 — `parse_llm_output.py`

Walks the directory tree for `llm_output.json` files, extracts and repairs the JSON inside each `llm_analysis` (Markdown fences, broken backslash escaping, malformed arrays), and categorizes the recovered indicators into **File Paths / Command Lines / Registry Keys** using keyword rules plus fuzzy matching.

Run with `--list-format` for the page-list schema shown above (the normal case when coming from stages 1–2).

Output `extracted_analysis.json` per subdirectory:

```json
{
  "directory": "1",
  "extracted_analyses": [
    {
      "page_number": 1,
      "analysis": { "File Paths": ["..."], "Command Lines": ["..."], "Registry Keys": ["..."] },
      "ioc_related": [ { "ioc": "...", "source": ["path"] } ]
    }
  ],
  "failed_analyses": []
}
```

Each `ioc_related` entry's `source` is a **list** of tag strings — `path`, `cli`, or `registry` (or a lowercased category name when the category could not be mapped). Stage 4 reads exactly this `source` key to decide how to treat each IoC.

Top-level `processing_summary.json` records per-run statistics and the list of failed subdirectories, which `--only-failed` consumes on the next run.

## Stage 4 — `normalize_iocs.py` (+ `path_analyzer.py`)

For every IoC from `extracted_analysis.json`:

1. Normalize the string (expand `%TEMP%`-style environment variables to canonical `C:\` paths, canonicalize registry root keys such as `HKLM` → `HKEY_LOCAL_MACHINE`).
2. Split it into components and query Neo4j (`PathAnalyzer`) to decide which components are generic/known (mark `discard`) versus report-specific (mark `keep`).

Output `analyzed_iocs.json` per subdirectory:

```json
{
  "analyzed_paths": [
    {
      "original": "users\\victim\\appdata\\evil",
      "normalized": "...",
      "components": [
        { "element": "appdata", "status": "discard" },
        { "element": "evil", "status": "keep" }
      ]
    }
  ],
  "analyzed_registry_keys": [ ... ],
  "analyzed_command_lines": [ ... ]
}
```

Note that for file paths the stored `original` is already preprocessed: the drive prefix (`C:\`) is removed, the file extension is stripped, and the path is lowercased when an environment variable was expanded — so components never contain extensions like `.exe`.

A checkpoint (`ioc_process_checkpoint.json`) is written after every subdirectory; `--resume` continues from it, `--reprocess` clears outputs first, and `--subdirs` / `--start-dir` / `--end-dir` limit the range.

### Neo4j graph requirements

`path_analyzer.py` issues read-only Cypher and expects:

- Node labels: `Path` (file-path components), `Registry` (registry key components), `CLI` (command-line tokens) — each node carrying a `name_lower` property (lowercased component name). Neo4j labels are case-sensitive, so the spelling matters.
- Relationship types: `LEADS_TO`, `LEADS_TO_Registry`, `CALLS`. Component chains are traversed with the union of all three types (`[:LEADS_TO|LEADS_TO_Registry|CALLS*0..7]`, i.e. up to 7 hops) regardless of IoC kind, and the registry contiguous-chain check accepts any relationship type between adjacent components.

Building this graph is out of scope for this repository — point `NEO4J_URI` / `NEO4J_USER` / `NEO4J_PASSWORD` at an instance that already contains it. `python path_analyzer.py` runs a single smoke-test query so you can verify connectivity.

## Stage 5 — `generate_regexes.py` (+ `regex_generator.py`, `llm_api.py`)

For every IoC whose components are not all `discard`, the script:

1. Asks the LLM for an initial regex (the `keep`/`discard` component statuses tell the LLM which parts must be matched literally and which should be generalized).
2. Validates it: token-level full match against the original IoC (`compare_regex_to_text`), over-broadness test against random strings, ignore-word check.
3. Feeds validation diagnostics back to the LLM and repeats (up to 10 outer × 10 inner iterations) until the regex passes. For file-path/registry IoCs, after 8 failed outer iterations the loop falls back to the command-line API/model/key configuration.
4. Repeats up to 5 times per IoC, producing up to 5 candidate regexes — generation for an IoC stops early when an attempt gives up, leaving the `problem IOC` sentinel as the final list entry.

Two independent LLM configurations are used: `--api/--model/--api_key` for command-line IoCs and `--file_api/--file_model/--file_api_key` for file paths and registry keys (they may be the same values). Subfolders are processed in a 20-thread pool.

Output `final_regex.json` per subdirectory — each category key maps to a list of per-IoC lists of regex strings (the original IoC text is *not* stored; list order matches the non-all-discard entries of `analyzed_iocs.json`), and a key is omitted entirely when its category is empty:

```json
{
  "final_regex_paths": [
    ["(?i).*first-candidate.*", "(?i).*second-candidate.*"],
    ["(?i).*regexes-for-the-next-ioc.*"]
  ],
  "final_regex_registry_keys": [ ... ],
  "final_regex_command_lines": [ ... ]
}
```

When the optimization loop gives up on an IoC, the sentinel string `problem IOC     <original text>` is stored in place of a regex, and the IoC is also listed in the top-level `problem_IOC_summary.json`. **Filter these sentinel entries out before loading the regexes into a SIEM.**

`problem_IOC_summary.json` is a list with one entry per processed subfolder (including subfolders where nothing went wrong):

```json
[
  {
    "subfolder": "1",
    "all_discard_iocs": ["IoCs skipped because every component was marked discard"],
    "problem_regex_iocs": ["IoCs whose regex generation gave up"]
  }
]
```

A checkpoint (`processing_checkpoint.json`) records completed subfolders for `--resume`; `--delete_final_regex` wipes all `final_regex.json` files instead of processing.

## Provenance: original file names

This repository was reorganized from research code. Mapping from the original file names:

| Original | Current |
|---|---|
| `pdf_reader.py` | `pdf_reader.py` |
| `respone_of_snippet.py` | `extract_iocs_with_llm.py` |
| `llm_output_analysis_v2.py` | `parse_llm_output.py` |
| `normazile_path_and_registry_key_v2.py` | `normalize_iocs.py` |
| `generate_all_regex.py` | `generate_regexes.py` |
| `calling_api.py` | `llm_api.py` |
| `extract_data_from_neo4j_v2.py` | `path_analyzer.py` |
| `my_regex.py` | `regex_generator.py` |

Besides the renames, the only code changes were: removing hardcoded database credentials in favor of `NEO4J_*` environment variables, making the Tesseract path configurable via `TESSERACT_CMD`, fixing a swapped-argument bug in `pdf_reader.py --pdf_file` handling, changing `--urls_file` batch mode to use digit-only subdirectory ids (`1`, `2`, … instead of `pdf_1`, `pdf_2`, … which later stages would skip), and updating imports for the new module names (including removing a module self-import).
