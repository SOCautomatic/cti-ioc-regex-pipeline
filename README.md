# CTI IoC Regex Pipeline


A five-stage pipeline that turns **cyber threat intelligence (CTI) PDF reports** into **SIEM-ready detection regexes**. It extracts indicators of compromise (file paths, registry keys, command lines) from reports with LLMs, normalizes them against a Neo4j knowledge graph, and generates and iteratively refines detection regexes with an LLM-in-the-loop optimizer.

```mermaid
flowchart LR
    A[PDF report] -->|1. pdf_reader.py| B[output.json]
    B -->|2. extract_iocs_with_llm.py| C[llm_output.json]
    C -->|3. parse_llm_output.py| D[extracted_analysis.json]
    D -->|4. normalize_iocs.py + Neo4j| E[analyzed_iocs.json]
    E -->|5. generate_regexes.py| F[final_regex.json]
```

## Repository layout

| File | Role |
|---|---|
| `pdf_reader.py` | **Stage 1** – extract text and tables from PDF reports (pdfplumber, with Tesseract OCR fallback for image-only pages) |
| `extract_iocs_with_llm.py` | **Stage 2** – send each page/paragraph to one or more LLMs and collect raw IoC extraction responses |
| `parse_llm_output.py` | **Stage 3** – parse and repair the JSON embedded in LLM responses, categorize IoCs into File Paths / Registry Keys / Command Lines |
| `normalize_iocs.py` | **Stage 4** – normalize paths/registry keys/command lines and mark each component keep/discard using the Neo4j knowledge graph |
| `generate_regexes.py` | **Stage 5** – generate up to 5 candidate detection regexes per IoC and refine them in an LLM feedback loop |
| `llm_api.py` | Library – unified LLM client (`openai`, `deepinfra`, `deepseek`, `claude`) |
| `path_analyzer.py` | Library – `PathAnalyzer`, Neo4j-backed component analysis for paths/registry keys/command lines |
| `regex_generator.py` | Library – regex generation, validation (token-level match debugging), and the optimization loop |

Details about every intermediate JSON format are in [docs/PIPELINE.md](docs/PIPELINE.md).

## Requirements

- Python 3.9+
- [Tesseract OCR](https://github.com/tesseract-ocr/tesseract) (only needed for scanned/image-only PDF pages)
- A running [Neo4j](https://neo4j.com/) instance pre-populated with the path/registry/CLI knowledge graph (only needed for Stage 4; see [docs/PIPELINE.md](docs/PIPELINE.md#neo4j-graph-requirements))
- API key(s) for at least one supported LLM provider: OpenAI, DeepInfra, DeepSeek, or Anthropic (Claude)

```bash
pip install -r requirements.txt
```

## Configuration

Set the following environment variables (no values are hardcoded in the repo):

| Variable | Used by | Default | Description |
|---|---|---|---|
| `NEO4J_URI` | Stage 4 | `neo4j://localhost:7687` | Neo4j connection URI |
| `NEO4J_USER` | Stage 4 | `neo4j` | Neo4j username |
| `NEO4J_PASSWORD` | Stage 4 | *(required)* | Neo4j password |
| `TESSERACT_CMD` | Stage 1 | auto-detect | Full path to the `tesseract` binary if it is not on `PATH` |

LLM API keys are passed as command-line arguments (see below), not environment variables. Stage 4 also accepts `--db-uri` / `--db-user` / `--db-password` flags that override the environment variables, but the environment variables are the recommended way to supply credentials (CLI arguments leak into shell history).

PowerShell example:

```powershell
$env:NEO4J_PASSWORD = "your-neo4j-password"
```

bash example:

```bash
export NEO4J_PASSWORD="your-neo4j-password"
```

## Usage

The pipeline operates on a working directory containing one **numeric subdirectory per report** (e.g. `data/1/`, `data/2/`, …). Each stage reads the previous stage's JSON output from those subdirectories and writes its own next to it.

### 1. Extract text from PDFs

```bash
# single local PDF -> data/1/output.json
python pdf_reader.py --pdf_file report.pdf --id 1 --output_directory data

# single PDF by URL
python pdf_reader.py --url https://example.com/report.pdf --id 1 --output_directory data

# batch: JSON file containing a list of URLs -> data/1/, data/2/, ...
python pdf_reader.py --urls_file urls.json --output_directory data
```

> Use numeric `--id` values – stages 2, 4, and 5 only process subdirectories whose names are digits (batch mode numbers them `1`, `2`, … automatically).

### 2. Extract IoCs with LLMs

```bash
python extract_iocs_with_llm.py \
    --base_directory data \
    --api_keys openai:YOUR_OPENAI_KEY \
    --llm_models openai:gpt-4o \
    --input_filename output.json \
    --max_workers 5
```

Always pass `--input_filename output.json` when coming from stage 1 (the flag's default, `keywords.json`, refers to a legacy input schema). Multiple providers/models can be given at once (`--api_keys openai:K1 claude:K2 --llm_models openai:gpt-4o claude:claude-sonnet-4-5`), and `--repeats N` repeats the extraction N times per model. Writes `llm_output.json` per subdirectory.

### 3. Parse the LLM output

```bash
python parse_llm_output.py data --list-format
```

Use `--list-format` when the input came from `pdf_reader.py` page lists (the normal case). `-r/--reprocess` redoes everything; `--only-failed` retries only the subdirectories that failed last run. Writes `extracted_analysis.json` per subdirectory and a top-level `processing_summary.json`.

### 4. Normalize IoCs against Neo4j

```bash
python normalize_iocs.py data            # NEO4J_PASSWORD must be set
python normalize_iocs.py data --resume   # continue from checkpoint
python normalize_iocs.py data --subdirs "1,3,5"
```

Writes `analyzed_iocs.json` per subdirectory, where every path/registry/command-line component is marked `keep` or `discard` based on the knowledge graph.

### 5. Generate detection regexes

```bash
python generate_regexes.py \
    --parent_folder data \
    --api_key YOUR_KEY_FOR_COMMAND_LINES \
    --file_api_key YOUR_KEY_FOR_PATHS_AND_REGISTRY \
    --model gpt-4o --file_model gpt-4o \
    --resume
```

Generates up to 5 candidate regexes per IoC, each validated (full-match against the IoC, over-broadness test against random strings, ignore-word check) and iteratively refined through the LLM until it passes. Writes `final_regex.json` per subdirectory plus a top-level `problem_IOC_summary.json` for IoCs that could not produce a working regex.

## Supported LLM providers

`llm_api.get_content()` dispatches by provider name: `openai`, `deepinfra`, `deepseek`, `claude`. The provider name is what you use in `--api_keys` / `--llm_models` (Stage 2) and `--api` / `--file_api` (Stage 5).

## Known limitations

- The Neo4j knowledge graph (node labels `Path`/`Registry`/`CLI` with `name_lower` properties and `LEADS_TO`/`LEADS_TO_Registry`/`CALLS` relationships) must be built separately; this repository only queries it.
- The `deepseek` provider does not return token-usage counts.
- Table-cell cleaning in Stage 1 removes all hyphens from table text (intended to undo hyphenated line breaks), which can alter hyphenated indicators that appear inside tables.
- API keys appear in your shell history / process list because they are CLI arguments; prefer per-session keys with limited quota.
- This is research code: some modules retain dead code paths from earlier experiment iterations.

## License

[MIT](LICENSE)

