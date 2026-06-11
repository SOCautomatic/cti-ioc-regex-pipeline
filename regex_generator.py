import time
import llm_api
import random
import string
import regex as re

# Escape only single backslashes in the path, keep double backslashes unchanged, and exclude the backslashes before the last file name
def escape_backslashes_in_paths(regex):
    # Use regular expressions to find the path and check if it needs to escape backslashes
    def replace_backslashes(match):
        path = match.group(0)
        # Escape the part before the last backslash, ignore the backslash before the filename, and keep already escaped double backslashes unchanged
        path_before_last_slash = re.sub(r'(?<!\\)\\(?!\\)(?!\.\w+)', r'\\\\', path)
        return path_before_last_slash

    # Detect and handle the path part of the regex; paths usually start with "C:\"
    escaped_regex = re.sub(r'“[A-Za-z]:\\[^”]+”', replace_backslashes, regex)
    return escaped_regex


from uuid import uuid4

def command_line_split(text):
    """
    Improved command-line splitting:
    1. Use an enhanced regex to match quoted segments (handles escape characters).
    2. Replace quoted content with unique placeholders.
    3. Split based on whitespace (and commas if needed).
    4. Restore the original quoted content.
    """
    # Used to store the original quoted content
    quote_map = {}
    
    def replace_quotes(match):
        quoted_content = match.group(0)
        placeholder = f"__QUOTE_{uuid4().hex}__"
        quote_map[placeholder] = quoted_content
        return placeholder

    # Use an improved regex to match quoted content (handles escape characters)
    masked_text = re.sub(r'"(?:\\.|[^"\\])*"', replace_quotes, text)
    
    # Split on whitespace and commas (if commas also need splitting)
    parts = re.split(r'[\s,]+', masked_text)
    
    # Restore the original quoted content
    result = []
    for part in parts:
        # If it's exactly a placeholder
        if part in quote_map:
            result.append(quote_map[part])
        else:
            result.append(part)
    
    # Remove empty strings
    return [r for r in result if r.strip()]


def path_register_split(regex):
    parts = re.findall(
        r'(?:\.\*\?|\.\*|\\\\|\\\.|\\|(?:\\\.)?\w+|\.[^\\]+|[^\\\.]+|\[[\^\\]\*\]\?|\[[\^\\]\+\]|\[[\^\\]\*\]|\.\w+$)',
        regex
    )
    return [p for p in parts if p.strip()]


def ensure_backslashes(text, regex, if_CLI):
    # If if_CLI is True, do not process paths
    if if_CLI:
        return text
    # If the text contains no slashes or backslashes, attempt to insert backslashes between letter blocks
    if ('\\' not in text and '/' not in text):
        parts = re.findall(r'[A-Za-z]+', text)
        if parts and len(parts) > 1:
            return "\\".join(parts)
    # If it contains forward slashes, uniformly replace them with backslashes
    if "/" in text:
        return text.replace("/", "\\")
    return text


def append_debug_step(steps, step_info):
    """
    Add a debug step, ensuring each step has at least a 'token' key (default empty string).
    """
    if 'token' not in step_info:
        step_info['token'] = ""
    steps.append(step_info)


def tokenize_regex(pattern: str):
    """
    Break down the regex into detailed tokens and return a list of tokens.
    Each token is a dict containing:
      - type: The type of token, e.g., 'LITERAL', 'ESCAPED', 'CHARACTER_CLASS', 'GROUP', 'QUANTIFIER', 'META'
      - value: The content of the token
    """
    tokens = []
    i = 0
    n = len(pattern)
    
    while i < n:
        char = pattern[i]
        
        # Handle escape sequences, e.g., \. or \d
        if char == '\\':
            if i + 1 < n:
                token_val = pattern[i:i+2]
                tokens.append({"type": "ESCAPED", "value": token_val})
                i += 2
            else:
                tokens.append({"type": "LITERAL", "value": char})
                i += 1
        
        # Handle character classes, e.g., [abc\d] or [^abc]
        elif char == '[':
            start = i
            i += 1  # Skip '['
            while i < n:
                if pattern[i] == '\\':
                    i += 2  # Skip escaped character
                    continue
                if pattern[i] == ']':
                    i += 1  # Include ']'
                    break
                i += 1
            token_val = pattern[start:i]
            tokens.append({"type": "CHARACTER_CLASS", "value": token_val})
        
        # Handle groups: capturing groups, non-capturing, named, lookahead/lookbehind, etc.
        elif char == '(':
            start = i
            i += 1  # Skip '('
            depth = 1  # Track nesting depth
            if i < n and pattern[i] == '?':
                i += 1  # Include '?' as part of the group header
            while i < n and depth > 0:
                if pattern[i] == '\\':
                    i += 2  # Skip escaped part
                    continue
                if pattern[i] == '(':
                    depth += 1
                elif pattern[i] == ')':
                    depth -= 1
                i += 1
            token_val = pattern[start:i]
            tokens.append({"type": "GROUP", "value": token_val})
        
        # Handle single-character quantifiers: *, +, ?
        elif char in '*+?':
            tokens.append({"type": "QUANTIFIER", "value": char})
            i += 1
        
        # Handle brace quantifiers: {n}, {n,}, {n,m}
        elif char == '{':
            start = i
            i += 1
            while i < n and pattern[i] != '}':
                i += 1
            if i < n and pattern[i] == '}':
                i += 1  # Include '}'
            token_val = pattern[start:i]
            tokens.append({"type": "QUANTIFIER", "value": token_val})
        
        # Handle common meta characters: . ^ $ | etc. (when not part of other categories)
        elif char in '.^$|':
            tokens.append({"type": "META", "value": char})
            i += 1
        
        # Other characters are treated as literals
        else:
            tokens.append({"type": "LITERAL", "value": char})
            i += 1
            
    return tokens


def compare_regex_to_text(text, regex, if_CLI, debug=True):
    """
    Compare a regex and text, providing detailed matching analysis.
    The debug parameter enables step-by-step matching info, similar to regex101 debugger.
    """
    text = ensure_backslashes(text, regex, if_CLI)
    
    # If text is a path and not in CLI mode, remove the file extension from the filename part (assumes extension is at the end)
    if '\\' in text and not if_CLI:
        parts = text.rsplit('\\', 1)
        parts[-1] = re.sub(r'\.\w+$', '', parts[-1])
        text = '\\'.join(parts)
        
    escaped_regex = escape_backslashes_in_paths(regex)
    fully_matches = True
    
    # Initialize debug-related variables
    steps = []
    step_count = 0
    last_successful_match = ""
    match_failure_position = -1
    
    try:
        pattern = re.compile(escaped_regex)
    except re.error as e:
        if debug:
            append_debug_step(steps, {
                "step": step_count + 1,
                "token": escaped_regex,
                "status": "error",
                "error_message": str(e)
            })
        return False, {
            "error": f"Regular expression error: {e}",
            "original_regex": regex,
            "original_text": text,
            "results": [],
            "debug_steps": steps if debug else None
        }

    # Try full match (with timeout handling)
    try:
        full_match = pattern.match(text, timeout=2)
    except TimeoutError:
        if debug:
            append_debug_step(steps, {
                "step": step_count + 1,
                "token": escaped_regex,
                "status": "timeout",
                "error_message": "Matching timed out"
            })
        return False, {
            "error": "Matching timed out",
            "original_regex": regex,
            "original_text": text,
            "results": [],
            "debug_steps": steps if debug else None
        }

    if full_match and full_match.group() == text:
        if debug:
            append_debug_step(steps, {
                "step": step_count + 1,
                "token": escaped_regex,
                "status": "match",
                "matched_text": text,
                "position": f"0-{len(text)}"
            })
        return True, {
            "original_text": text,
            "original_regex": regex,
            "results": [f"Matching part: '{text}' (Position: 0-{len(text)})"],
            "debug_steps": steps if debug else None
        }

    results = []
    
    if if_CLI:
        # In CLI mode, use step-by-step token matching
        tokens = tokenize_regex(escaped_regex)
        current_regex = ""
        token_position = 0  # Accumulated matched length, initially 0

        for token in tokens:
            step_count += 1
            current_regex += token["value"]
            try:
                token_pattern = re.compile(current_regex)
                # Always match from the beginning of the entire text
                token_match = token_pattern.match(text, timeout=2)
            except re.error as e:
                results.append(f"Error in compiling token sequence '{current_regex}': {e}")
                append_debug_step(steps, {
                    "step": step_count,
                    "token": token,
                    "status": "error",
                    "error_message": str(e),
                    "position": token_position
                })
                fully_matches = False
                break
            except TimeoutError:
                append_debug_step(steps, {
                    "step": step_count,
                    "token": token,
                    "status": "timeout",
                    "error_message": "Matching timed out",
                    "position": token_position
                })
                fully_matches = False
                break

            if token_match:
                matched_text = token_match.group(0)
                token_end = token_match.end()  # End position from the full match
                results.append(f"Matching part: '{matched_text}' (Position: 0-{token_end})")
                append_debug_step(steps, {
                    "step": step_count,
                    "token": token,
                    "status": "match",
                    "matched_text": matched_text,
                    "position": f"0-{token_end}"
                })
                token_position = token_end  # Update accumulated matched length
                last_successful_match += token["value"]
            else:
                append_debug_step(steps, {
                    "step": step_count,
                    "token": token,
                    "status": "fail",
                    "remaining_text": (text[token_position:token_position+20] + "...")
                        if len(text[token_position:]) > 20 else text[token_position:],
                    "position": token_position
                })
                results.append(f"Unmatched token sequence: '{current_regex}' cannot match text at position {token_position}")
                match_failure_position = token_position
                fully_matches = False
                break

        if fully_matches and token_position < len(text):
            results.append(f"Unmatched text: remaining text '{text[token_position:]}' not matched")
            append_debug_step(steps, {
                "step": step_count + 1,
                "token": "",  # Add default value
                "status": "fail",
                "remaining_text": text[token_position:],
                "position": token_position
            })
            fully_matches = False

    else:
        # Non-CLI mode: split regex by path/register segments and match step by step
        regex_parts = path_register_split(escaped_regex)
        position = 0
        remaining_text = text

        for part in regex_parts:
            if not part.strip():
                continue

            try:
                # If the part is a special wildcard pattern
                if part in [".*", ".*?", "[^\\]*?"]:
                    next_parts = [p for p in regex_parts if p.strip()][1:]
                    if not next_parts:
                        results.append(f"Matching part: '{remaining_text}' (Position: {position}-{len(text)})")
                        if debug:
                            append_debug_step(steps, {
                                "step": step_count + 1,
                                "token": part,
                                "status": "match",
                                "matched_text": remaining_text,
                                "position": f"{position}-{len(text)}"
                            })
                            step_count += 1
                            last_successful_match += part
                        position = len(text)
                        remaining_text = ""
                        continue

                    current_pos = 0
                    match_found = False
                    while current_pos <= len(remaining_text):
                        match_found = True
                        temp_text = remaining_text[current_pos:]
                        temp_pos = 0
                        for next_part in next_parts:
                            try:
                                next_match = re.search(re.escape(next_part), temp_text[temp_pos:], timeout=2)
                                if not next_match:
                                    match_found = False
                                    break
                                temp_pos += next_match.end()
                            except TimeoutError:
                                match_found = False
                                break
                            except re.error:
                                match_found = False
                                break
                        if match_found:
                            results.append(f"Matching part: '{remaining_text[:current_pos]}' (Position: {position}-{position+current_pos})")
                            if debug:
                                append_debug_step(steps, {
                                    "step": step_count + 1,
                                    "token": part,
                                    "status": "match",
                                    "matched_text": remaining_text[:current_pos],
                                    "position": f"{position}-{position+current_pos}"
                                })
                                step_count += 1
                                last_successful_match += part
                            position += current_pos
                            remaining_text = remaining_text[current_pos:]
                            break
                        current_pos += 1

                    if not match_found:
                        results.append(f"Unmatched part: Regular expression segment '{part}' cannot find a valid match that satisfies all subsequent patterns")
                        if debug:
                            append_debug_step(steps, {
                                "step": step_count + 1,
                                "token": part,
                                "status": "fail",
                                "remaining_text": (remaining_text[:20] + "...")
                                    if len(remaining_text) > 20 else remaining_text,
                                "position": position
                            })
                            match_failure_position = position
                        fully_matches = False
                        break

                    continue

                # Standard regex segment handling
                try:
                    sub_regex = re.compile(part)
                except re.error as e:
                    results.append(f"Error in compiling segment '{part}': {e}")
                    if debug:
                        step_count += 1
                        append_debug_step(steps, {
                            "step": step_count,
                            "token": part,
                            "status": "error",
                            "error_message": str(e),
                            "position": position
                        })
                    fully_matches = False
                    break

                try:
                    sub_match = sub_regex.search(remaining_text, timeout=2)
                except TimeoutError:
                    if debug:
                        append_debug_step(steps, {
                            "step": step_count + 1,
                            "token": part,
                            "status": "timeout",
                            "error_message": "Matching timed out",
                            "position": position
                        })
                    fully_matches = False
                    break

                if sub_match:
                    start, end = sub_match.span()
                    actual_start = position + start
                    actual_end = position + end
                    results.append(f"Matching part: '{text[actual_start:actual_end]}' (Position: {actual_start}-{actual_end})")
                    
                    if debug:
                        # If the segment contains regex meta-characters, break it down into tokens for step-by-step matching
                        if any(c in part for c in '.*+?[](){}\\'):
                            tokens = tokenize_regex(part)
                            current_token_regex = ""
                            token_position = actual_start
                            for token in tokens:
                                step_count += 1
                                current_token_regex += token["value"]
                                try:
                                    token_pattern = re.compile(current_token_regex)
                                    token_match = token_pattern.match(text, pos=token_position, timeout=2)
                                    if token_match:
                                        token_text = token_match.group(0)
                                        token_end = token_match.end()
                                        append_debug_step(steps, {
                                            "step": step_count,
                                            "token": token,
                                            "status": "match",
                                            "matched_text": token_text,
                                            "position": f"{token_position}-{token_end}"
                                        })
                                        token_position = token_end
                                        last_successful_match += token["value"]
                                    else:
                                        append_debug_step(steps, {
                                            "step": step_count,
                                            "token": token,
                                            "status": "fail",
                                            "remaining_text": (text[token_position:token_position+20] + "...")
                                                if len(text[token_position:]) > 20 else text[token_position:],
                                            "position": token_position
                                        })
                                        match_failure_position = token_position
                                        break
                                except TimeoutError:
                                    append_debug_step(steps, {
                                        "step": step_count,
                                        "token": token,
                                        "status": "timeout",
                                        "error_message": "Token matching timed out",
                                        "position": token_position
                                    })
                                    break
                                except re.error as e:
                                    append_debug_step(steps, {
                                        "step": step_count,
                                        "token": token,
                                        "status": "error",
                                        "error_message": str(e),
                                        "position": token_position
                                    })
                                    break
                        else:
                            step_count += 1
                            append_debug_step(steps, {
                                "step": step_count,
                                "token": part,
                                "status": "match",
                                "matched_text": text[actual_start:actual_end],
                                "position": f"{actual_start}-{actual_end}"
                            })
                            last_successful_match += part
                    
                    position = actual_end
                    remaining_text = text[position:]
                else:
                    results.append(f"Unmatched part: Regular expression segment '{part}' cannot match text in '{remaining_text}'")
                    if debug:
                        step_count += 1
                        append_debug_step(steps, {
                            "step": step_count,
                            "token": part,
                            "status": "fail",
                            "remaining_text": (remaining_text[:20] + "...")
                                if len(remaining_text) > 20 else remaining_text,
                            "position": position
                        })
                        match_failure_position = position
                    fully_matches = False
                    break

            except re.error as e:
                results.append(f"Error in regular expression segment '{part}': {e}")
                if debug:
                    step_count += 1
                    append_debug_step(steps, {
                        "step": step_count,
                        "token": part,
                        "status": "error",
                        "error_message": str(e),
                        "position": position
                    })
                fully_matches = False
                break

    # Construct return data
    return_data = {
        "original_text": text,
        "original_regex": regex,
        "results": results,
    }
    
    if debug:
        return_data.update({
            "debug_steps": steps,
            "total_steps": step_count,
            "last_successful_match": last_successful_match,
            "match_failure_position": match_failure_position
        })

    return fully_matches, return_data


def analyze_regex_output(output):
    original_text = output['original_text']
    original_regex = output['original_regex']
    results = output['results']
    
    # Check if there is debug information
    has_debug_info = 'debug_steps' in output and output['debug_steps'] is not None
    
    prompt = f"Original text: {original_text}\n"
    prompt += f"Original regex: {original_regex}\n"
    
    # If there is debug information, use a more detailed analysis
    if has_debug_info:
        debug_steps = output['debug_steps']
        last_successful_match = output.get('last_successful_match', "")
        failure_position = output.get('match_failure_position', -1)
        
        # Check if there are any debug steps
        if not debug_steps:
            prompt += "No debug steps were recorded.\n"
        else:
            # Separate all steps
            successful_steps = [step for step in debug_steps if step['status'] == 'match']
            failed_steps = [step for step in debug_steps if step['status'] == 'fail']
            error_steps = [step for step in debug_steps if step['status'] == 'error']
            
            # Add successful matching steps
            if successful_steps:
                prompt += "Matching steps:\n"
                for step in successful_steps:
                    prompt += f"- Step {step['step']}: '{step['token']}' matched '{step['matched_text']}' at position {step['position']}\n"
            else:
                prompt += "No successful matching steps recorded.\n"
            
            # Add details of the first failure step
            if failed_steps:
                fail_step = failed_steps[0]  # First failure step
                prompt += f"\nFailed at step {fail_step['step']}:\n"
                prompt += f"- Token: '{fail_step['token']}'\n"
                prompt += f"- Position: {fail_step['position']}\n"
                prompt += f"- Remaining text: '{fail_step['remaining_text']}'\n"
            
            # Add details of the first error step if there are errors but no failures
            if error_steps and not failed_steps:
                error_step = error_steps[0]  # First error step
                prompt += f"\nError at step {error_step['step']}:\n"
                prompt += f"- Token: '{error_step['token']}'\n"
                prompt += f"- Error: {error_step['error_message']}\n"
        
        # Add the last successful regex pattern
        if last_successful_match:
            prompt += f"\nLast successful regex pattern: {last_successful_match}\n"
            
        if failure_position >= 0:
            # Show context around the failure point
            context_start = max(0, failure_position - 20)
            context_end = min(len(original_text), failure_position + 20)
            before_fail = original_text[context_start:failure_position]
            after_fail = original_text[failure_position:context_end]
            
            prompt += f"\nFailure context:\n"
            prompt += f"...{before_fail}[FAIL HERE]{after_fail}...\n"
        
        # If no clear failure or error, add extra guidance
        if not failed_steps and not error_steps and failure_position < 0:
            prompt += "\nNo clear failure point was identified, but the regex still doesn't fully match the text.\n"
            
            # Try to extract more info from results
            for item in results:
                if "Unmatched" in item or "Error" in item:
                    prompt += f"Diagnosis from results: {item}\n"
    else:
        # Default analysis if no debug info
        matches = []
        unmatched_detail = ""
        for item in results:
            if item.startswith("Matching part:"):
                match = re.search(r"'(.+?)' \(Position: (\d+)-(\d+)\)", item)
                if match:
                    matches.append((match.group(1), int(match.group(2)), int(match.group(3))))
            elif item.startswith("Unmatched part:"):
                unmatched_detail = item.split(":", 1)[1].strip()
        
        prompt += "Matched parts:\n"
        for part, start, end in matches:
            prompt += f"- {part} (Position: {start}-{end})\n"
        if unmatched_detail:
            prompt += f"Unmatched detail: {unmatched_detail}\n"
    
    prompt += "\nPlease help improve the regex to fully match the original text. Do not add any explanation. Your output format should be: Improved Regex :"
    return prompt


def generate_random_long_string(length=50):
    """Generate a random string of specified length composed of letters and digits."""
    return ''.join(random.choices(string.ascii_letters + string.digits, k=length))


def ensure_regex_properties(regex_str):
    """
    Ensure the regex:
    1. Has a case-insensitive flag (?i)
    2. Starts and ends with .*
    3. Is properly formatted without duplicate modifiers
    """
    regex_str = regex_str.strip()
    # If the regex is enclosed in quotes, remove them
    if (regex_str.startswith('"') and regex_str.endswith('"')) or \
       (regex_str.startswith("'") and regex_str.endswith("'")):
        regex_str = regex_str[1:-1]
    # Extract any existing modifiers like (?i), (?m), etc.
    modifiers = re.findall(r'^\(\?[a-z]+\)', regex_str)
    has_case_insensitive = any('i' in mod for mod in modifiers)
    # If the regex starts with "Improved Regex:", remove that prefix
    if regex_str.startswith("Improved Regex:"):
        regex_str = regex_str.replace("Improved Regex:", "", 1).strip()
    # Remove any existing modifiers, to re-add them cleanly
    regex_str = re.sub(r'^\(\?[a-z]+\)', '', regex_str)
    # Remove leading or trailing .* if present
    regex_str = re.sub(r'^\.(\*|\+)(?!\])', '', regex_str)
    regex_str = re.sub(r'\.(\*|\+)$', '', regex_str)
    # Add case-insensitive flag and wrap with .*
    result = f"(?i).*{regex_str}.*"
    # Replace consecutive .* with a single .*
    result = re.sub(r'\.\*\.\*', '.*', result)
    try:
        re.compile(result)
    except re.error:
        return f"(?i){regex_str}"
    return result


def extract_regex(result):
    # Try to extract from "Improved Regex :" with backticks
    match = re.search(r"Improved Regex\s*:\s*`([^`]+)`", result)
    if match:
        return match.group(1).strip()
    # If no backticks, try without them
    match = re.search(r"Improved Regex\s*:\s*(.+)", result)
    if match:
        return match.group(1).strip()
    # If no "Improved Regex :", fall back to "Regex :"
    match = re.search(r"Regex\s*:\s*`([^`]+)`", result)
    if match:
        return match.group(1).strip()
    match = re.search(r"Regex\s*:\s*(.+)", result)
    if match:
        return match.group(1).strip()
    return result


def extract_core_regex(regex_str):
    """
    Remove surrounding wrappers (e.g., (?i).* and .*) from the regex
    to focus on the core part for optimization.
    """
    regex_str = regex_str.strip()
    # Remove leading (?i).* and trailing .*
    regex_str = re.sub(r'^\(\?i\)\.\*', '', regex_str)
    regex_str = re.sub(r'\.\*$', '', regex_str)
    # If it starts with "Improved Regex:", remove that too
    if regex_str.startswith("Improved Regex:"):
        regex_str = regex_str.replace("Improved Regex:", "", 1).strip()
    return regex_str


def add_wrapping(core_regex):
    """
    After the core regex is finalized, add wrappers to ensure:
    - Case-insensitive matching
    - Ability to match any extra text before and after
    
    If .* already exists at the start or end, do not duplicate it.
    If (?i) already exists, do not duplicate it.
    """
    # Check for existing case-insensitive flag
    case_insensitive = "" if core_regex.startswith("(?i)") else "(?i)"
    
    # Extract the part after (?i) if present
    regex_part = core_regex[4:] if core_regex.startswith("(?i)") else core_regex
    
    # Check for existing .* at the start and end
    prefix = "" if regex_part.startswith(".*") else ".*"
    suffix = "" if regex_part.endswith(".*") else ".*"
    
    # Combine into the final regex
    return f"{case_insensitive}{prefix}{regex_part}{suffix}"


def is_regex_too_loose(regex_str, test_count=10):
    """
    Test the regex against random long strings to see if it is overly broad:
    If it matches test_count consecutive random strings, consider it too loose.
    Note: Test against the core regex directly.
    """
    for _ in range(test_count):
        test_str = generate_random_long_string()
        try:
            # Use re.match with timeout; if no match, return False
            if not re.match(regex_str, test_str, timeout=2):
                return False
        except Exception:
            return False
    return True


def normalize_regex(regex_str):
    """
    Remove backslashes from the regex to normalize it.
    For example, convert "\[Target\.Binary\]" to "[Target.Binary]".
    Note: This is a simple implementation; adjust as needed if some backslashes must be retained.
    """
    return re.sub(r'\\', '', regex_str)


def create_ignored_word_pattern(word):
    """
    Split ignored words by whitespace and join with a non-capturing group
    that allows matching actual spaces, \s, or \s+ patterns.
    
    For example, ignore word "[Target Binary]" becomes:
        \[Target(?:\s|\\s\+?)+Binary\]
    However, if regex is normalized before comparison, both "[Target\sBinary]" and "[Target\s+Binary]" become "[Target Binary]" and match directly.
    """
    tokens = word.split()
    tokens = [re.escape(token) for token in tokens]
    joiner = r'(?:\s|\\s\+?)+'
    pattern = joiner.join(tokens)
    return pattern


def check_ignored_words(regex_str, ignores):
    """
    Check if regex_str contains any ignored words from the list.
    Normalize the regex by removing backslashes first, so that "[Target\sBinary]" and "[Target\s+Binary]" match "[Target Binary]".
    """
    normalized_regex = normalize_regex(regex_str)
    found = []
    for word in ignores:
        if word in ["*", "."] or word.startswith('-'):
            continue
        normalized_word = normalize_regex(word)
        if normalized_word.lower() in normalized_regex.lower():
            found.append(word)
    return found


def optimize_regex_loop(
    api_key,
    initial_regex,
    original_text,
    model,
    ignores,
    temperature,
    if_CLI,
    generator,
    api,
    cmd_api_key=None,
    cmd_model=None,
    cmd_api=None
):
    """
    Optimization loop:
    1. Extract the core regex from the provided initial_regex.
    2. Enter a main loop to refine the regex; each iteration may regenerate the initial_regex via RegexGenerator.
    3. If not in CLI mode and beyond the 2nd iteration, switch to command-line API/model if provided.
    4. If a perfect regex is not found, return the last valid regex that matched and is not too loose; otherwise return "problem IOC".
    """
    # Extract core regex from the initial regex
    core_regex = extract_core_regex(initial_regex)
    main_iteration = 0
    last_valid_regex = None  # Store the last "matched and not too loose" regex

    # Save original API and model settings to switch back later if needed
    original_api_key = api_key
    original_model = model
    original_api = api

    while main_iteration <= 10:
        main_iteration += 1
        inner_iteration = 0
        current_core_regex = core_regex

        # If not CLI and more than 3 iterations have passed, switch to command-line API/model if provided
        if not if_CLI and main_iteration > 8 and cmd_api_key and cmd_model and cmd_api:
            print(f"Attempt {main_iteration-1} failed, switching to command-line API and model for further optimization.")
            api_key = cmd_api_key
            model = cmd_model
            api = cmd_api
            generator.api_key = cmd_api_key
            generator.model = cmd_model
            generator.api = cmd_api

        while inner_iteration <= 10:
            inner_iteration += 1

            # 1) Check if the core regex is too broad
            if is_regex_too_loose(current_core_regex):
                print("Core regex is too broad, regenerating initial_regex using RegexGenerator.")
                prompt = f"Please generate a regex for the following content:\n{original_text}"
                new_initiated = generator.generate_initiated_regex(prompt)
                current_core_regex = extract_core_regex(generator.extract_regex(new_initiated))
                continue

            # 2) Check if the regex fully matches the original text
            is_match, match_output = compare_regex_to_text(
                original_text, current_core_regex, if_CLI
            )
            if is_match:
                # If it matches and is not too broad, store it as last_valid_regex (with wrapping)
                if not is_regex_too_loose(current_core_regex):
                    last_valid_regex = add_wrapping(current_core_regex)

                # Check for ignored words
                found_ignores = check_ignored_words(current_core_regex, ignores)
                if found_ignores:
                    print(f"Found ignored words in regex: {found_ignores}, entering refinement.")
                    prompt = (
                        f"Original text: {original_text}\n"
                        f"Current core regex: {current_core_regex}\n"
                        f"Warning: The regex contains ignored words: {', '.join(found_ignores)}.\n"
                        "Please improve the regex without using these words. "
                        "Output format should be: Improved Regex : <your_regex>"
                    )
                    response = llm_api.get_content(
                        api_key=api_key,
                        content=current_core_regex,
                        prompt=prompt,
                        model=model,
                        temperature=temperature,
                        api=api
                    )
                    current_core_regex = extract_core_regex(
                        generator.extract_regex(response['content'])
                    )
                    continue

                # If it matches and has no ignored words, wrap for final check
                final_regex = add_wrapping(current_core_regex)
                if not is_regex_too_loose(final_regex):
                    print("Found perfect regex, returning final result.")
                    return final_regex
                else:
                    print("Wrapped regex is still too broad, returning to core optimization.")
                    prompt = (
                        f"Original text: {original_text}\n"
                        f"Current core regex after wrapping: {final_regex}\n"
                        "Warning: The final regex (after wrapping) is still overly broad. "
                        "Please refine the core regex to narrow the matching criteria. "
                        "Output format should be: Improved Regex : <your_regex>"
                    )
                    response = llm_api.get_content(
                        api_key=api_key,
                        content=current_core_regex,
                        prompt=prompt,
                        model=model,
                        temperature=temperature,
                        api=api
                    )
                    current_core_regex = extract_core_regex(
                        generator.extract_regex(response['content'])
                    )
                    continue

            # 3) If there's no full match, analyze and improve the regex
            current_core_regex = analyze_regex_output(match_output)
            print(f"Updated core regex: {current_core_regex}")
            prompt = (
                f"Original text: {original_text}\n"
                f"Current core regex: {current_core_regex}\n"
                "Please improve the regex to fully match the text without being overly broad or including ignored words. "
                "Output format should be: Improved Regex : <your_regex>"
            )
            response = llm_api.get_content(
                api_key=api_key,
                content=current_core_regex,
                prompt=prompt,
                model=model,
                temperature=temperature,
                api=api
            )
            updated_core = extract_core_regex(
                generator.extract_regex(response['content'])
            )
            if check_ignored_words(updated_core, ignores):
                print("Updated core regex still contains ignored words, refining immediately.")
            current_core_regex = updated_core
            time.sleep(1)

        # If inner loop completes without success, regenerate initial_regex and restart outer loop
        print(f"Main loop iteration {main_iteration} did not yield a result, regenerating initial_regex and restarting.")
        prompt = (
            "You are a cyber security expert. Help me generate a regex for a SIEM correlation rule based on provided IOCs. "
            "Generate at least one flexible regex, as it will be used to match various test cases. "
            "Do not add any explanation. Before providing the answer, test the regex yourself and only return matching regexes. "
            "Consider case sensitivity. The regex should identify a specific directory, registry key, or command line. "
            "If it's a command-line, consider that parameter order may be interchangeable and sometimes only one parameter is required (e.g., -a, -b, or -c). "
            "Use options like \\-s\\|-r. Add .* at both ends of root key (no \\ between .* and root key). "
            "The directory structure may be flattened; ensure the regex can match directories at shallower depths. "
            "Your output format should be: Regex :"
        )
        new_initiated = generator.generate_initiated_regex(prompt)
        core_regex = extract_core_regex(generator.extract_regex(new_initiated))
        time.sleep(10)

    # After completing all iterations, return the last valid regex or problem IOC if none
    if last_valid_regex:
        print("Could not find a perfect regex; returning the last valid tested regex.")
        return last_valid_regex

    return f'problem IOC     {original_text}'


def ensure_regex_properties(regex_str):
    """
    Ensure the regex:
    1. Has a case-insensitive flag (?i)
    2. Starts and ends with .*
    3. Is properly formatted without duplicate modifiers
    """
    # Strip leading and trailing whitespace
    regex_str = regex_str.strip()
    
    # If the regex is enclosed in quotes, remove them
    if (regex_str.startswith('"') and regex_str.endswith('"')) or \
       (regex_str.startswith("'") and regex_str.endswith("'")):
        regex_str = regex_str[1:-1]
    
    # Extract any existing modifiers like (?i), (?m), etc.
    modifiers = re.findall(r'^\(\?[a-z]+\)', regex_str)
    has_case_insensitive = any('i' in mod for mod in modifiers)
    
    # If the regex starts with "Improved Regex:", remove that prefix
    if regex_str.startswith("Improved Regex:"):
        regex_str = regex_str.replace("Improved Regex:", "", 1).strip()
    
    # Remove all existing modifiers; they'll be re-added
    regex_str = re.sub(r'^\(\?[a-z]+\)', '', regex_str)
    
    # Remove leading or trailing .* if present
    regex_str = re.sub(r'^\.(\*|\+)(?!\])', '', regex_str)
    regex_str = re.sub(r'\.(\*|\+)$', '', regex_str)
    
    # Add case-insensitive flag and wrap with .*
    result = f"(?i).*{regex_str}.*"
    
    # Replace consecutive .* with a single .*
    result = re.sub(r'\.\*\.\*', '.*', result)
    
    # Verify the regex compiles
    try:
        re.compile(result)
    except re.error:
        # If compilation fails, return the raw regex with the case-insensitive flag
        return f"(?i){regex_str}"
    
    return result


class RegexGenerator:
    def __init__(self, api_key, model, temperature, content, ignores, api):
        self.api_key = api_key
        self.model = model
        self.temperature = temperature
        self.content = content
        self.ignores = ignores
        self.api = api

    def generate_regex(self):
        modified_content = re.sub(r'\([^)]*\)', '', self.content)
        modified_content = re.sub(r'([\\\/])([^\\\/]+)\.([a-zA-Z0-9]+)', r'\1*.\3', modified_content)
        pattern = modified_content.replace('\\', '\\\\')
        for ignore in self.ignores:
            pattern = pattern.replace(re.escape(ignore), ".*")
        return pattern

    def test_regex(self, pattern, test_string):
        # Test the regex against a provided string
        return re.match(pattern, test_string)

    def call_api(self, prompt, initial_regex):
        # Use the API to process the regex
        result = llm_api.get_content(
            api_key=self.api_key,
            content=initial_regex,
            prompt=prompt,
            model=self.model,
            temperature=self.temperature,
            api=self.api
        )
        return result['content']

    def generate_initiated_regex(self, prompt):
        # initial_regex = self.generate_regex()
        initial_regex = self.content
        result = self.call_api(prompt, initial_regex)
        return result

    def extract_regex(self, result):
        # Try to extract from "Improved Regex :" with backticks
        match = re.search(r"Improved Regex\s*:\s*`([^`]+)`", result)
        if match:
            return match.group(1).strip()
        
        # If no backticks, try without them
        match = re.search(r"Improved Regex\s*:\s*(.+)", result)
        if match:
            return match.group(1).strip()
        
        # If no "Improved Regex :", fall back to "Regex :"
        match = re.search(r"Regex\s*:\s*`([^`]+)`", result)
        if match:
            return match.group(1).strip()
        
        match = re.search(r"Regex\s*:\s*(.+)", result)
        if match:
            return match.group(1).strip()
        
        return result
