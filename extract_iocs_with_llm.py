#!/usr/bin/env python3
import os
import sys
import json
import logging
import argparse
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Dict, List, Optional, Tuple

import llm_api

#——— Logging Configuration —————————————————————————————
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S"
)
logger = logging.getLogger(__name__)


class KeywordsProcessor:
    def __init__(
        self,
        base_directory: Path,
        api_keys: Dict[str, str],
        temperature: float = 1,
        llm_models: Optional[List[str]] = None,
        repeats: int = 1,
        system_prompt: Optional[str] = None,
        input_filename: str = "keywords.json",
        max_workers: int = 5
    ):
        """
        Initialize processor:
          - base_directory: root directory containing subdirectories named by number
          - api_keys: dictionary mapping each LLM provider to its API key
          - temperature: temperature parameter
          - llm_models: ['openai:gpt-4', 'llama:meta-3b', ...]
          - repeats: number of repeated calls per (api, model)
          - system_prompt: LLM system prompt
          - input_filename: the JSON filename to read in each subdirectory
          - max_workers: number of concurrent threads
        """
        self.base_directory = base_directory
        self.api_keys = api_keys
        self.temperature = temperature
        self.input_filename = input_filename
        self.max_workers = max_workers
        self.system_prompt = system_prompt or (
            "I will provide you with a text. Today, you are a cybersecurity expert. "
            "Please help me identify all possible entities that are file paths, command "
            "lines (including API call or cmdlet), and registry keys, without making excessive guesses. "
            "Additionally, please include any program names or service names as part of File Paths, "
            "and any command such as get-childitem as part of Command Lines. "
            "Do not add any explanation or additional words! Please output in the strict json formats "
            "with 'File Paths' 'Command Lines' 'Registry Keys'. If none, just say NO; do not add any explanation, "
            "note, or additional words. If I don't provide text explicitly, you should also say NO. "
            "Some command lines may include file paths and registry keys. "
            "Please also make sure to retrieve the complete command lines. Do not add explanation."
        )

        # Build a list of (api, model) pairs
        self.modes: List[Tuple[str, str]] = []
        if llm_models:
            for spec in llm_models:
                api_name, model_name = spec.split(':', 1)
                self.modes.append((api_name.strip(), model_name.strip()))
        else:
            raise ValueError("Must specify --llm_models api:model ...")

        self.repeats = repeats

    def process_directory(
        self,
        dir_number: str,
        output_filename: str = "llm_output.json"
    ) -> bool:
        dir_path = self.base_directory / str(dir_number)
        if not dir_path.exists() or not dir_path.is_dir():
            logger.error(f"Directory {dir_number} not found: {dir_path}")
            return False

        input_path = dir_path / self.input_filename
        if not input_path.exists():
            logger.error(f"Missing {self.input_filename} in {dir_path}")
            return False

        try:
            data = json.loads(input_path.read_text(encoding='utf-8'))
        except Exception as e:
            logger.error(f"Failed to read {input_path}: {e}")
            return False

        if isinstance(data, dict) and "related_keywords" in data:
            processed = self._build_skeleton(data)
            self._fill_llm_analysis(processed)
        elif isinstance(data, list):
            processed = data
            self._fill_generic_analysis(processed)
        else:
            logger.error(f"Unsupported JSON structure in {input_path}")
            return False

        output_path = dir_path / output_filename
        try:
            output_path.write_text(
                json.dumps(processed, indent=4, ensure_ascii=False),
                encoding='utf-8'
            )
            logger.info(f"Saved LLM results to {output_path}")
            return True
        except Exception as e:
            logger.error(f"Failed to write {output_path}: {e}")
            return False

    def _build_skeleton(self, data: Dict[str, Any]) -> Dict[str, Any]:
        skeleton = {
            "url": data.get("url", ""),
            "id": data.get("id", ""),
            "related_keywords": []
        }
        for kw in data.get("related_keywords", []):
            item = {
                "keyword": kw.get("keyword", ""),
                "details": kw.get("details", []),
                "matched_paragraphs": []
            }
            for para in kw.get("matched_paragraphs", []):
                item["matched_paragraphs"].append({
                    "text": para.get("text", ""),
                    "snippet": para.get("snippet", ""),
                    "matched_keyword": para.get("matched_keyword", ""),
                    "llm_analysis": []
                })
            skeleton["related_keywords"].append(item)
        return skeleton

    def _fill_llm_analysis(self, processed: Dict[str, Any]) -> None:
        """
        Perform multi-model × multi-iteration analysis on structures with related_keywords:
        - Each original matched_paragraph is split into multiple entries based on self.modes × self.repeats
        - Each entry contains only text/snippet/matched_keyword + llm_analysis (code block string)
        Finally replace processed['related_keywords'][...]['matched_paragraphs']
        """
        tasks = []
        # 1. Collect all tasks: (kw_idx, text, snippet, matched_keyword, api_name, model_name, iter_idx)
        for kw_idx, kw in enumerate(processed["related_keywords"]):
            for para in kw["matched_paragraphs"]:
                text            = para.get("text", "")
                snippet         = para.get("snippet", "")
                matched_keyword = para.get("matched_keyword", "")
                for api_name, model_name in self.modes:
                    for i in range(self.repeats):
                        tasks.append((kw_idx, text, snippet, matched_keyword, api_name, model_name, i))

        if not tasks:
            logger.info("No paragraphs to analyze.")
            return

        def worker(task):
            kw_idx, text, snippet, matched_keyword, api_name, model_name, iter_idx = task
            key = self.api_keys.get(api_name)
            if not key:
                raise ValueError(f"Missing API key for provider: {api_name}")
            try:
                res = llm_api.get_content(
                    api_key=key,
                    prompt=self.system_prompt,
                    content=text,
                    model=model_name,
                    temperature=self.temperature,
                    api=api_name
                )
                content = res.get("content", "").strip()
            except Exception as e:
                logger.error(f"{api_name}:{model_name} iter#{iter_idx+1} error: {e}")
                content = f"ERROR: {e}"
            # Only keep the code block string
            return kw_idx, text, snippet, matched_keyword, content

        # 2. Execute concurrently
        new_matched = {idx: [] for idx in range(len(processed["related_keywords"]))}

        with ThreadPoolExecutor(max_workers=self.max_workers) as executor:
            futures = {executor.submit(worker, t): t for t in tasks}
            for future in as_completed(futures):
                kw_idx, text, snippet, matched_keyword, wrapped = future.result()
                new_matched[kw_idx].append({
                    "text": text,
                    "snippet": snippet,
                    "matched_keyword": matched_keyword,
                    "llm_analysis": wrapped
                })
                logger.info(f"Filled [{kw_idx}] new matched_paragraph entry")

        # 3. Replace original matched_paragraphs
        for kw_idx, kw in enumerate(processed["related_keywords"]):
            kw["matched_paragraphs"] = new_matched.get(kw_idx, [])


    def _fill_generic_analysis(self, pages: List[Dict[str, Any]]) -> None:
        """
        Perform multi-model × repeated analysis on list-format inputs, outputting a flattened list of entries:
        Each (page, provider, model, iteration) generates a new dict,
        where llm_analysis is a single string containing a ```json``` code block.
        The original pages list will be cleared and replaced with these flattened entries.
        """
        tasks = []
        # Collect all tasks: (page_number, paragraphs, tables, layout, provider, model, iter_idx, text)
        for page in pages:
            page_number = page.get("page_number")
            paragraphs  = page.get("paragraphs", [])
            tables      = page.get("tables", [])
            layout      = page.get("layout", "")
            if not paragraphs:
                continue
            text = "\n".join(paragraphs)
            for api_name, model_name in self.modes:
                for i in range(self.repeats):
                    tasks.append((
                        page_number,
                        paragraphs,
                        tables,
                        layout,
                        api_name,
                        model_name,
                        i,
                        text
                    ))

        if not tasks:
            logger.info("No page content to analyze.")
            return

        def worker(task):
            page_number, paragraphs, tables, layout, api_name, model_name, iter_idx, text = task
            key = self.api_keys.get(api_name)
            if not key:
                raise ValueError(f"Missing API key for provider: {api_name}")
            try:
                res = llm_api.get_content(
                    api_key=key,
                    prompt=self.system_prompt,
                    content=text,
                    model=model_name,
                    temperature=self.temperature,
                    api=api_name
                )
                content = res.get("content", "").strip()
            except Exception as e:
                logger.error(
                    f"Generic analysis {api_name}:{model_name} iter#{iter_idx+1} error: {e}"
                )
                content = f"ERROR: {e}"

            # Ensure content is formatted as a JSON code block
            return page_number, paragraphs, tables, layout, content

        # Execute concurrently
        flattened = []
        with ThreadPoolExecutor(max_workers=self.max_workers) as executor:
            futures = {executor.submit(worker, t): t for t in tasks}
            for future in as_completed(futures):
                page_number, paragraphs, tables, layout, llm_result = future.result()
                entry = {
                    "page_number": page_number,
                    "paragraphs": paragraphs,
                    "tables": tables,
                    "layout": layout,
                    "llm_analysis": llm_result
                }
                flattened.append(entry)
                logger.info(
                    f"Filled generic [{entry['page_number']}] llm_analysis entry"
                )

        # Replace original pages list with flattened results
        pages.clear()
        pages.extend(flattened)


    def process_all_directories(self, output_filename: str = "llm_output.json") -> None:
        subdirs = [d for d in os.listdir(self.base_directory)
                   if (self.base_directory / d).is_dir() and d.isdigit()]
        subdirs.sort(key=int)
        success = fail = 0
        for d in subdirs:
            if self.process_directory(d, output_filename):
                success += 1
            else:
                fail += 1
        logger.info(f"Completed: {success} succeeded, {fail} failed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Process JSON with LLM and extract IOCs in JSON format."
    )
    parser.add_argument(
        '--base_directory', type=Path, required=True,
        help="Root folder path containing numbered subfolders"
    )
    parser.add_argument(
        '--api_keys', nargs='+', required=True,
        help="List of API keys in format provider:key, e.g. openai:KEY1 llama:KEY2 claude:KEY3"
    )
    parser.add_argument(
        '--llm_models', nargs='+', required=True,
        help="List of LLM specs in format provider:model, e.g. openai:gpt-4 llama:meta-3b"
    )
    parser.add_argument(
        '--repeats', type=int, default=1,
        help="Number of times to repeat analysis per (provider,model)"
    )
    parser.add_argument(
        '--system_prompt', type=str, default=None,
        help="Custom system prompt for the LLM"
    )
    parser.add_argument(
        '--input_filename', type=str, default="keywords.json",
        help="Input JSON filename per subdirectory"
    )
    parser.add_argument(
        '--max_workers', type=int, default=5,
        help="Maximum parallel LLM calls"
    )
    parser.add_argument(
        '--specific_dir', type=str,
        help="Only process the specified numbered subfolder"
    )
    parser.add_argument(
        '--output_filename', type=str, default="llm_output.json",
        help="Output JSON filename"
    )

    args = parser.parse_args()

    # Parse api_keys list into a dictionary
    api_key_map: Dict[str, str] = {}
    for spec in args.api_keys:
        prov, key = spec.split(':', 1)
        api_key_map[prov.strip()] = key.strip()

    if not api_key_map:
        logger.error("Must provide at least one --api_keys provider:key")
        sys.exit(1)

    processor = KeywordsProcessor(
        base_directory=args.base_directory,
        api_keys=api_key_map,
        temperature=1,
        llm_models=args.llm_models,
        repeats=args.repeats,
        system_prompt=args.system_prompt,
        input_filename=args.input_filename,
        max_workers=args.max_workers
    )

    if args.specific_dir:
        processor.process_directory(args.specific_dir, args.output_filename)
    else:
        processor.process_all_directories(args.output_filename)
