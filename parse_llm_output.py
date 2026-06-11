import os
import json
import re
import time
import argparse
import sys
import difflib
from typing import Any, Dict, List, Set, Tuple, Union

# New keyword search function (adapted from existing logic)
def search_keyword_in_content(keyword, content):
    """
    Enhanced keyword search function, optimized especially for filesystem path keywords:
    1. Allows a path keyword to appear in the middle of a full path
    2. Handles the %username% wildcard flexibly
    3. Excludes the username 'public'
    """
    if not content:
        return []
    
    # Special handling for keywords containing %username%
    if "%username%" in keyword:
        parts = keyword.split("%username%")
        prefix = parts[0]
        suffix = parts[1] if len(parts) > 1 else ""
        # Modify: allow matching backslashes with or without surrounding spaces
        prefix_escaped = re.escape(prefix).replace(r"\\", r"(?:\\|\s*\\\s*)")
        suffix_escaped = re.escape(suffix).replace(r"\\", r"(?:\\|\s*\\\s*)")
        username_pattern = "([^\\\\]+)"  # Match any characters except backslash
        path_fragment = f"{prefix_escaped}{username_pattern}{suffix_escaped}"
        regex_pattern = f"(?i){path_fragment}"
    
    elif "\\" in keyword:
        # Modify: allow matching backslashes with or without surrounding spaces
        path_fragment = re.escape(keyword).replace(r"\\", r"(?:\\|\s*\\\s*)")
        regex_pattern = f"(?i){path_fragment}"
    
    else:
        regex_pattern = f"(?i){re.escape(keyword)}"
    
    # Debug output
    print(f"Searching keyword: '{keyword}'")
    print(f"Translated regex pattern: '{regex_pattern}'")
    
    pattern = re.compile(regex_pattern)
    matched_paragraphs = []
    
    def process_match(match, text, path=""):
        if "%username%" in keyword and match.groups():
            username = match.group(1)
            if username.lower() == "public":
                return None
        matched_text = text[match.start():match.end()]
        context_start = max(0, match.start() - 150)
        context_end = min(len(text), match.end() + 150)
        context = text[context_start:context_end]
        if context_start > 0:
            context = "..." + context
        if context_end < len(text):
            context += "..."
        result = {
            "text": context,
            "snippet": context[:150] + "..." if len(context) > 150 else context,
            "matched_keyword": matched_text
        }
        if path:
            result["path"] = path
        return result
    
    if isinstance(content, list):
        for idx, item in enumerate(content):
            if isinstance(item, dict):
                if 'paragraphs' in item and isinstance(item['paragraphs'], list):
                    for p_idx, paragraph in enumerate(item['paragraphs']):
                        if isinstance(paragraph, str):
                            for match in pattern.finditer(paragraph):
                                result = process_match(match, paragraph, f"[{idx}].paragraphs[{p_idx}]")
                                if result:
                                    matched_paragraphs.append(result)
                if 'table' in item and isinstance(item['table'], list):
                    for row_idx, row in enumerate(item['table']):
                        if isinstance(row, list):
                            for col_idx, cell in enumerate(row):
                                if isinstance(cell, str):
                                    for match in pattern.finditer(cell):
                                        result = process_match(match, cell, f"[{idx}].table[{row_idx}][{col_idx}]")
                                        if result:
                                            matched_paragraphs.append(result)
    elif isinstance(content, str):
        paragraphs = re.split(r'\n\s*\n', content)
        for paragraph in paragraphs:
            for match in pattern.finditer(paragraph):
                result = process_match(match, paragraph)
                if result:
                    matched_paragraphs.append(result)
    
    print(f"Found {len(matched_paragraphs)} matching paragraphs")
    return matched_paragraphs

# New helper to search IOC lists for a keyword
def normalize_ioc_value(val):
    """
    Replace '\\\\' with '\\' in strings, and extract pure value from a dict if present.
    """
    if isinstance(val, str):
        return val.replace('\\\\', '\\')
    elif isinstance(val, dict):
        # If it's a dict, prefer the 'indicator' field
        if "indicator" in val:
            return normalize_ioc_value(val["indicator"])
        # Otherwise return the first string value
        for v in val.values():
            if isinstance(v, str):
                return normalize_ioc_value(v)
    return val

def normalize_ioc(ioc):
    """
    If IOC is a string, normalize directly; if it’s a dict, normalize all its string values and return a string.
    """
    if isinstance(ioc, str):
        return normalize_ioc_value(ioc)
    elif isinstance(ioc, dict):
        # If there’s an 'indicator' field, prefer that
        if "indicator" in ioc:
            return normalize_ioc_value(ioc["indicator"])
        # Otherwise return the first string value
        for v in ioc.values():
            if isinstance(v, str):
                return normalize_ioc_value(v)
    return ioc

def search_iocs_for_keyword(keyword, iocs):
    """
    Search the extracted IOC list for the given keyword.
    Returns a list of IOC values (not dictionaries) that match the keyword.
    """
    related_iocs = []
    for ioc in iocs:
        normalized = normalize_ioc(ioc)
        if isinstance(normalized, str):
            result = search_keyword_in_content(keyword, normalized)
            if result:
                related_iocs.append(normalized)
        # Skip non-string normalized values
    return related_iocs

# The original extract_json_from_llm_analysis function remains unchanged
def extract_json_from_llm_analysis(llm_analysis_text: Union[str, Dict, List, None]) -> Union[Dict, List, None]:
    """
    Extract JSON data from the llm_analysis field, which might be embedded in Markdown code blocks
    or other formats with varying structures.
    
    Args:
        llm_analysis_text: The LLM analysis text to extract JSON from. Can be string, dict, list or None.
        
    Returns:
        Dict, List, or None: The extracted JSON data, or None if extraction fails.
    """
    # Check for empty or None
    if not llm_analysis_text:
        return None
    
    original_text = llm_analysis_text
    
    # If not a string, just return it
    if not isinstance(llm_analysis_text, str):
        return llm_analysis_text

    # Special case for empty array: ```json\n[]\n```
    if "```json" in llm_analysis_text and "[]" in llm_analysis_text:
        empty_array_pattern = r"```json\s*\[\s*\]\s*```"
        if re.search(empty_array_pattern, llm_analysis_text.replace('\n', '')):
            return []
        
    # Special case for empty object: ```json\n{}\n```
    if "```json" in llm_analysis_text and "{}" in llm_analysis_text:
        empty_object_pattern = r"```json[\s\n]*\{[\s\n]*\}[\s\n]*```"
        if re.search(empty_object_pattern, llm_analysis_text):
            return {}
    
    # Try to extract JSON from Markdown code blocks if present
    code_block_pattern = r"```(?:json)?\s*([\s\S]*?)\s*```"
    match = re.search(code_block_pattern, llm_analysis_text)
    
    if match:
        json_str = match.group(1).strip()
        
        if json_str == "[]":
            return []
        if json_str == "{}":
            return {}
    else:
        # If no code block is found, use the entire text
        json_str = llm_analysis_text
    
    # Fix common issues with Windows paths in JSON strings
    json_str = json_str.replace('\\\\', '\\\\\\\\')  # Convert \\ to \\\\ 
    
    # Try to parse the extracted JSON directly
    try:
        return json.loads(json_str)
    except json.JSONDecodeError:
        # If initial parsing failed, attempt manual path-escaping fix
        try:
            corrected = re.sub(r'(\\+)([^"\\])', r'\\\\\2', json_str)
            return json.loads(corrected)
        except json.JSONDecodeError:
            pass
        
        # Try a more aggressive backslash-escaping approach
        try:
            corrected = re.sub(r'(\\[A-Za-z0-9_]+)+\\?', lambda m: m.group(0).replace('\\', '\\\\'), json_str)
            return json.loads(corrected)
        except json.JSONDecodeError:
            pass
        
        # Specific parsing for IOC formats
        try:
            if "IOCs" in json_str:
                ioc_pattern = r'"IOCs"\s*:\s*\[(.*?)\]'
                ioc_match = re.search(ioc_pattern, json_str, re.DOTALL)
                if ioc_match:
                    ioc_content = ioc_match.group(1)
                    ioc_items = re.findall(r'"([^"\\]*(?:\\.[^"\\]*)*)"', ioc_content)
                    if ioc_items:
                        return {"IOCs": ioc_items}
        except Exception:
            pass
        
        # Cleanup attempts
        cleaned = re.sub(r'^[^{[\n]*', '', json_str)
        cleaned = re.sub(r'[^}\]\n]*$', '', cleaned)
        
        try:
            return json.loads(cleaned)
        except json.JSONDecodeError:
            pass
        
        # Find JSON-like structures
        json_object_pattern = r'({[^{}]*({[^{}]*})*[^{}]*})'
        json_array_pattern = r'(\[[^\[\]]*(\[[^\[\]]*\])*[^\[\]]*\])'
        
        object_match = re.search(json_object_pattern, json_str)
        if object_match:
            try:
                return json.loads(object_match.group(1))
            except json.JSONDecodeError:
                pass
        
        array_match = re.search(json_array_pattern, json_str)
        if array_match:
            try:
                return json.loads(array_match.group(1))
            except json.JSONDecodeError:
                pass
        
        # Last‐ditch manual extraction for IOCs or similar arrays
        try:
            if "IOCs" in json_str:
                patterns = [
                    r'"IOCs"\s*:\s*\[\s*((?:"[^"]*"(?:\s*,\s*)?)+)\s*\]',  # Comma-separated
                    r'"IOCs"\s*:\s*\[\s*((?:"[^"]+"\s*)+)\s*\]'           # Space-separated
                ]
                for pattern in patterns:
                    ioc_match = re.search(pattern, json_str, re.DOTALL)
                    if ioc_match:
                        raw_iocs = ioc_match.group(1)
                        items = []
                        current_item = ""
                        in_quotes = False
                        for char in raw_iocs:
                            if char == '\"' and (not current_item or current_item[-1] != '\\'):
                                in_quotes = not in_quotes
                            if char == ',' and not in_quotes:
                                if current_item.strip():
                                    item = current_item.strip()
                                    if item.startswith('"') and item.endswith('"'):
                                        item = item[1:-1]
                                    items.append(item)
                                current_item = ""
                            else:
                                current_item += char
                        if current_item.strip():
                            item = current_item.strip()
                            if item.startswith('"') and item.endswith('"'):
                                item = item[1:-1]
                            items.append(item)
                        if items:
                            return {"IOCs": items}
        except Exception:
            pass
        
        # Final fallback: reconstruct from code block in original_text
        try:
            if "```json" in original_text:
                raw_content = original_text.split("```json")[1].split("```")[0].strip()
                if raw_content.strip() == "[]":
                    return []
                if raw_content.strip() == "{}":
                    return {}
                if "\"IOCs\"" in raw_content:
                    ioc_start = raw_content.find("\"IOCs\"")
                    array_start = raw_content.find("[", ioc_start)
                    array_end = raw_content.rfind("]")
                    if array_start > 0 and array_end > array_start:
                        array_content = raw_content[array_start+1:array_end].strip()
                        items = []
                        current_item = ""
                        in_quotes = False
                        for char in array_content:
                            if char == '\"' and (not current_item or current_item[-1] != '\\'):
                                in_quotes = not in_quotes
                            if char == ',' and not in_quotes:
                                if current_item.strip():
                                    item = current_item.strip()
                                    if item.startswith('"') and item.endswith('"'):
                                        item = item[1:-1]
                                    items.append(item)
                                current_item = ""
                            else:
                                current_item += char
                        if current_item.strip():
                            item = current_item.strip()
                            if item.startswith('"') and item.endswith('"'):
                                item = item[1:-1]
                            items.append(item)
                        if items:
                            return {"IOCs": items}
        except Exception:
            pass
            
        # Last resort: return raw text
        print(f"Warning: Could not parse JSON from: {original_text[:100]}...")
        return {"raw_text": original_text}


# Helper: extract all string values from nested dicts/lists
def extract_all_string_values(obj: Union[dict, list]) -> List[str]:
    results: List[str] = []
    if isinstance(obj, dict):
        for v in obj.values():
            if isinstance(v, str):
                results.append(v)
            elif isinstance(v, (dict, list)):
                results.extend(extract_all_string_values(v))
    elif isinstance(obj, list):
        for i in obj:
            if isinstance(i, str):
                results.append(i)
            elif isinstance(i, (dict, list)):
                results.extend(extract_all_string_values(i))
    return results

# Dynamic categorization rules
DYNAMIC_RULES: List[Tuple[re.Pattern, str]] = [
    (re.compile(r'file|path'), 'File Paths'),
    (re.compile(r'command|cli|cmd'), 'Command Lines'),
    (re.compile(r'registry|hive'), 'Registry Keys'),
]
# Fuzzy fallback map
CANONICAL: Dict[str, str] = {
    'filepath': 'File Paths',
    'commandline': 'Command Lines',
    'registrykey': 'Registry Keys',
}
# Map canonical category to source tag
SOURCE_TAGS: Dict[str, str] = {
    'File Paths': 'path',
    'Command Lines': 'cli',
    'Registry Keys': 'registry',
}

def normalize_key(k: str) -> str:
    # Lowercase and remove non-alphanumeric
    return re.sub(r'[^0-9a-z]', '', k.lower())

def guess_category(raw_key: str) -> str:
    norm = normalize_key(raw_key)
    # 1) dynamic rules
    for pattern, category in DYNAMIC_RULES:
        if pattern.search(norm):
            return category
    # 2) fuzzy match
    closest = difflib.get_close_matches(norm, CANONICAL.keys(), n=1, cutoff=0.7)
    if closest:
        return CANONICAL[closest[0]]
    # 3) fallback
    return 'Unknown'

def category_to_tag(category: str) -> str:
    return SOURCE_TAGS.get(category, category.lower())

def process_file(file_path: str, support_list_format: bool = False) -> Tuple[bool, bool, int, int]:
    """
    Process a single llm_output.json and produce extracted_analysis.json.
    If support_list_format=True, use the new list-based logic; otherwise, fall back to original related_keywords logic.
    Returns: (success, has_failed_analyses, success_count, fail_count)
    """
    dir_name = os.path.basename(os.path.dirname(file_path))
    success_count = 0
    fail_count = 0

    try:
        with open(file_path, 'r', encoding='utf-8') as f:
            data = json.load(f)

        extracted_data: Dict[str, Any] = {
            'url': data.get('url') if isinstance(data, dict) else None,
            'id': data.get('id') if isinstance(data, dict) else None,
            'directory': dir_name,
            'extracted_analyses': [],
            'failed_analyses': []
        }

        # New logic: list format processing
        if support_list_format and isinstance(data, list):
            for page in data:
                llm_analysis = page.get('llm_analysis')
                if not llm_analysis:
                    continue
                try:
                    extracted_json = extract_json_from_llm_analysis(llm_analysis)
                    # Treat empty or raw_text-only as failure
                    if (extracted_json is None or
                        (isinstance(extracted_json, dict) and 'raw_text' in extracted_json and len(extracted_json) == 1)):
                        extracted_data['failed_analyses'].append({
                            'page_number': page.get('page_number'),
                            'original_analysis': llm_analysis
                        })
                        fail_count += 1
                    else:
                        # Categorize and collect IOCs
                        categorized: Dict[str, Set[str]] = {}
                        if isinstance(extracted_json, dict):
                            for raw_key, val in extracted_json.items():
                                category = guess_category(raw_key)
                                if isinstance(val, str):
                                    ioc_list = [val]
                                else:
                                    ioc_list = extract_all_string_values(val)
                                for ioc in ioc_list:
                                    categorized.setdefault(category, set()).add(ioc)
                        elif isinstance(extracted_json, list):
                            for ioc in extract_all_string_values(extracted_json):
                                categorized.setdefault('Unknown', set()).add(ioc)
                        elif isinstance(extracted_json, str):
                            categorized.setdefault('Unknown', set()).add(extracted_json)

                        # Reverse mapping: for each IOC, list all source tags
                        ioc_source_map: Dict[str, List[str]] = {}
                        for category, ioc_set in categorized.items():
                            tag = category_to_tag(category)
                            for ioc in ioc_set:
                                ioc_source_map.setdefault(ioc, []).append(tag)

                        ioc_related = [
                            {'ioc': ioc, 'source': sources}
                            for ioc, sources in ioc_source_map.items()
                        ]

                        extracted_data['extracted_analyses'].append({
                            'page_number': page.get('page_number'),
                            'analysis': extracted_json,
                            'ioc_related': ioc_related
                        })
                        success_count += 1
                except Exception as e:
                    extracted_data['failed_analyses'].append({
                        'page_number': page.get('page_number'),
                        'error': str(e),
                        'original_analysis': llm_analysis
                    })
                    fail_count += 1

            # Write output file and return
            output_path = os.path.join(os.path.dirname(file_path), 'extracted_analysis.json')
            with open(output_path, 'w', encoding='utf-8') as f_out:
                json.dump(extracted_data, f_out, ensure_ascii=False, indent=2)
            return True, (fail_count > 0), success_count, fail_count

        # Original logic: related_keywords processing
        if isinstance(data, dict) and 'related_keywords' in data:
            for keyword_data in data['related_keywords']:
                keyword = keyword_data.get('keyword', '')
                for paragraph in keyword_data.get('matched_paragraphs', []):
                    if 'llm_analysis' not in paragraph:
                        continue
                    llm_analysis = paragraph['llm_analysis']
                    try:
                        extracted_json = extract_json_from_llm_analysis(llm_analysis)
                        if (extracted_json is None or
                            (isinstance(extracted_json, dict) and 'raw_text' in extracted_json and len(extracted_json) == 1)):
                            extracted_data['failed_analyses'].append({
                                'keyword': keyword,
                                'text': paragraph.get('text', ''),
                                'original_analysis': llm_analysis
                            })
                            fail_count += 1
                        else:
                            all_iocs: List[str] = []
                            if isinstance(extracted_json, dict):
                                if 'IOCs' in extracted_json:
                                    all_iocs.extend(extract_all_string_values(extracted_json['IOCs']))
                                else:
                                    for v in extracted_json.values():
                                        if isinstance(v, (dict, list)):
                                            all_iocs.extend(extract_all_string_values(v))
                                        elif isinstance(v, str):
                                            all_iocs.append(v)
                            elif isinstance(extracted_json, list):
                                all_iocs.extend(extract_all_string_values(extracted_json))
                            elif isinstance(extracted_json, str):
                                all_iocs.append(extracted_json)

                            # Keyword filtering
                            ioc_related_list: List[Dict[str, Any]] = []
                            sources = list({d.get('source') for d in keyword_data.get('details', []) if 'source' in d})
                            for ioc in all_iocs:
                                norm = ioc.replace('\\\\', '\\')
                                if search_keyword_in_content(keyword, norm):
                                    ioc_related_list.append({'ioc': norm, 'source': sources})

                            extracted_data['extracted_analyses'].append({
                                'keyword': keyword,
                                'text': paragraph.get('text', ''),
                                'analysis': extracted_json,
                                'ioc_related': ioc_related_list
                            })
                            success_count += 1
                    except Exception as e:
                        extracted_data['failed_analyses'].append({
                            'keyword': keyword,
                            'text': paragraph.get('text', ''),
                            'original_analysis': llm_analysis,
                            'error': str(e)
                        })
                        fail_count += 1

        # Final output
        output_path = os.path.join(os.path.dirname(file_path), 'extracted_analysis.json')
        with open(output_path, 'w', encoding='utf-8') as f_out:
            json.dump(extracted_data, f_out, indent=2, ensure_ascii=False)

        print(f"Processed {dir_name}: {success_count + fail_count} analyses, {success_count} success, {fail_count} failed")
        return True, (fail_count > 0), success_count, fail_count

    except Exception as e:
        print(f"Error processing {dir_name}: {str(e)}")
        raise

def get_subdirectory_id(path):
    """Extract numeric ID from directory path; minimum ID is 1."""
    dir_name = os.path.basename(path)
    
    # Try direct conversion
    try:
        dir_id = int(dir_name)
        return max(1, dir_id)  # Ensure minimum is 1
    except ValueError:
        pass
    
    # Try to extract numeric parts
    matches = re.findall(r'\d+', dir_name)
    if matches:
        return max(1, int(matches[0]))  # Ensure minimum is 1
    
    # Return path if no number found
    return path

# def process_directory(directory: str, reprocess_all=False, only_failed=False, failed_dirs=None) -> None:
def process_directory(directory: str, reprocess_all=False, only_failed=False, failed_dirs=None, support_list_format: bool=False) -> None:
    """
    Recursively process all subdirectories containing llm_output.json files.
    
    Args:
        directory (str): Directory to process
        reprocess_all (bool): If True, reprocess all directories even if processed before
        only_failed (bool): If True, only process directories that failed previously
        failed_dirs (list): List of directory IDs that failed previously
        support_list_format (bool): If True, use the new list-based logic
    """
    processed_count = 0
    skipped_count = 0
    completely_successful_dirs = []  # Directories with all analyses parsed successfully
    partially_successful_dirs = []   # Directories with some analyses parsed successfully
    failed_dirs_in_run = []          # Directories that completely failed to process
    
    total_analyses = 0
    total_success_analyses = 0
    total_failed_analyses = 0
    
    for root, dirs, files in os.walk(directory):
        if "llm_output.json" in files:
            file_path = os.path.join(root, "llm_output.json")
            extracted_file_path = os.path.join(root, "extracted_analysis.json")
            
            # Get directory ID
            dir_id = get_subdirectory_id(root)
            
            # Skip if not in failed_dirs list when only_failed is True
            if only_failed and failed_dirs and dir_id not in failed_dirs:
                print(f"Skipping {dir_id}: not in failed list")
                skipped_count += 1
                continue
                
            # Check if this directory has already been processed and should be skipped
            if not reprocess_all and os.path.exists(extracted_file_path) and not only_failed:
                print(f"Skipping {dir_id}: already processed (use --reprocess to reprocess)")
                skipped_count += 1
                continue
            
            try:
                # process_file now returns (success, has_failed_analyses, success_count, fail_count)
                result = process_file(os.path.join(root, "llm_output.json"), support_list_format)
                processed_count += 1
                
                success, has_failed_analyses, success_count, fail_count = result
                total_analyses += (success_count + fail_count)
                total_success_analyses += success_count
                total_failed_analyses += fail_count
                
                # If any analysis failed, count the directory as partially failed
                if has_failed_analyses:
                    partially_successful_dirs.append(dir_id)
                else:
                    completely_successful_dirs.append(dir_id)
                    
            except Exception as e:
                print(f"Error processing directory {dir_id}: {str(e)}")
                failed_dirs_in_run.append(dir_id)
                # Count this directory as having completely failed
    
    # Sort the directory IDs for readability
    def custom_sort(item):
        return (0, item) if isinstance(item, int) else (1, str(item))
    
    completely_successful_dirs.sort(key=custom_sort)
    partially_successful_dirs.sort(key=custom_sort)
    failed_dirs_in_run.sort(key=custom_sort)
    
    # All failed directories (either partial or complete failures)
    all_failed_dirs = partially_successful_dirs + failed_dirs_in_run
    
    print(f"\n=========== Processing Statistics ===========")
    print(f"Total files processed: {processed_count}")
    if skipped_count > 0:
        print(f"Files skipped: {skipped_count} (already processed)")
    print(f"Total analyses: {total_analyses}")
    print(f"Successful parses: {total_success_analyses}")
    print(f"Failed parses: {total_failed_analyses}")
    
    print(f"\nCompletely successful subdirectories: {len(completely_successful_dirs)}")
    print(f"Partially successful subdirectories: {len(partially_successful_dirs)}")
    print(f"Completely failed subdirectories: {len(failed_dirs_in_run)}")
    
    if all_failed_dirs:
        print(f"\nSubdirectories with failed analyses ({len(all_failed_dirs)}):")
        for dir_id in all_failed_dirs:
            print(f"  - {dir_id}")
    else:
        print("\nAll subdirectories processed successfully.")
    
    # Create a summary file with statistics
    summary_path = os.path.join(directory, "processing_summary.json")
    summary_data = {
        "total_subdirectories_processed": len(completely_successful_dirs) + len(partially_successful_dirs) + len(failed_dirs_in_run),
        "completely_successful_subdirectories": len(completely_successful_dirs),
        "partially_successful_subdirectories": len(partially_successful_dirs),
        "completely_failed_subdirectories": len(failed_dirs_in_run),
        "skipped_subdirectories": skipped_count,
        "total_analyses": total_analyses,
        "successful_parses": total_success_analyses,
        "failed_parses": total_failed_analyses,
        "subdirectories_with_failures": all_failed_dirs if all(isinstance(d, int) for d in all_failed_dirs) else [str(d) for d in all_failed_dirs]
    }
    
    with open(summary_path, 'w', encoding='utf-8') as f:
        json.dump(summary_data, f, indent=2, ensure_ascii=False)
    
    print(f"\nSummary saved to: {summary_path}")

def main():
    parser = argparse.ArgumentParser(description='Process LLM analysis output JSON and extract useful information')
    parser.add_argument('directory', help='Path of the directory to process')
    parser.add_argument('-r','--reprocess', action='store_true', help='Reprocess all directories')
    parser.add_argument('--only-failed', action='store_true', help='Only process previously failed subdirectories')
    parser.add_argument('--list-format', action='store_true', dest='support_list_format',
                        help='Enable support for list-format llm_output.json')
    args = parser.parse_args()

    # Get directory path
    if args.directory:
        directory = args.directory
    else:
        directory = input("Enter the directory path to process: ")
    
    # Initialize failed directories list
    failed_dirs = None
    
    # Handle --only-failed without --reprocess
    if args.only_failed and not args.reprocess:
        print("Note: --only-failed will process only subdirectories that failed in the last run")
        
        summary_path = os.path.join(directory, "processing_summary.json")
        if os.path.exists(summary_path):
            try:
                with open(summary_path, 'r', encoding='utf-8') as f:
                    summary_data = json.load(f)
                failed_dirs = summary_data.get("subdirectories_with_failures", [])
                if failed_dirs:
                    print(f"Found {len(failed_dirs)} failed subdirectories; processing only those")
                else:
                    print("No failed subdirectories found; processing all subdirectories")
                    args.only_failed = False
            except Exception as e:
                print(f"Could not read previous summary file: {str(e)}")
                print("Processing all subdirectories")
                args.only_failed = False
        else:
            print("No previous summary file found; processing all subdirectories")
            args.only_failed = False
    
    # Track performance
    start_time = time.time()
    
    # Process directory
    process_directory(
        args.directory,
        reprocess_all=args.reprocess,
        only_failed=args.only_failed,
        failed_dirs=failed_dirs,
        support_list_format=args.support_list_format
    )
    
    elapsed_time = time.time() - start_time
    print(f"\nTotal execution time: {elapsed_time:.2f} seconds")

if __name__ == "__main__":
    main()
