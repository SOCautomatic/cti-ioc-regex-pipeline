import os
import json
import argparse
import concurrent.futures
import threading
import regex_generator
from tqdm import tqdm
import logging

checkpoint_lock = threading.Lock()


def process_ioc_json(json_path, cmd_api_key, model, temperature, prompt, subfolder_name, api, file_api, file_model, file_api_key):
    with open(json_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    result = {}
    problem_iocs = {
        "subfolder": subfolder_name,
        "all_discard_iocs": [],
        "problem_regex_iocs": []
    }

    num_regexes = 5

    final_regex_paths = []
    for item in data.get("analyzed_paths", []):
        content_item = item.get("original") or item.get("normalized")
        if not content_item:
            continue

        all_discarded = all(comp["status"] == "discard" for comp in item.get("components", []))
        if all_discarded and item.get("components", []):
            problem_iocs["all_discard_iocs"].append({
                "type": "path",
                "content": content_item,
                "components": item.get("components", [])
            })
            continue

        ignores = [comp["element"] for comp in item.get("components", []) if comp["status"] == "discard"]

        regex_list = []
        for _ in range(num_regexes):
            generator = regex_generator.RegexGenerator(file_api_key, file_model, temperature, content_item, ignores, api=file_api)
            initial_result = generator.generate_initiated_regex(prompt)
            extracted_regex = generator.extract_regex(initial_result)
            final_regex = regex_generator.optimize_regex_loop(
                file_api_key, extracted_regex, content_item, file_model, ignores,
                temperature=temperature, if_CLI=False, generator=generator, api=file_api,
                cmd_api_key=cmd_api_key, cmd_model=model, cmd_api=api
            )
            if final_regex.startswith("problem IOC"):
                problem_iocs["problem_regex_iocs"].append({
                    "type": "path",
                    "content": content_item,
                    "final_regex": final_regex,
                    "components": item.get("components", [])
                })
                regex_list.append(final_regex)
                break
            regex_list.append(final_regex)
        final_regex_paths.append(regex_list)
    if final_regex_paths:
        result["final_regex_paths"] = final_regex_paths

    final_regex_registry_keys = []
    for item in data.get("analyzed_registry_keys", []):
        content_item = item.get("original") or item.get("normalized")
        if not content_item:
            continue

        all_discarded = all(comp["status"] == "discard" for comp in item.get("components", []))
        if all_discarded and item.get("components", []):
            problem_iocs["all_discard_iocs"].append({
                "type": "registry_key",
                "content": content_item,
                "components": item.get("components", [])
            })
            continue

        ignores = [comp["element"] for comp in item.get("components", []) if comp["status"] == "discard"]

        regex_list = []
        for _ in range(num_regexes):
            generator = regex_generator.RegexGenerator(file_api_key, file_model, temperature, content_item, ignores, api=file_api)
            initial_result = generator.generate_initiated_regex(prompt)
            extracted_regex = generator.extract_regex(initial_result)
            final_regex = regex_generator.optimize_regex_loop(
                file_api_key, extracted_regex, content_item, file_model, ignores,
                temperature=temperature, if_CLI=False, generator=generator, api=file_api,
                cmd_api_key=cmd_api_key, cmd_model=model, cmd_api=api
            )
            if final_regex.startswith("problem IOC"):
                problem_iocs["problem_regex_iocs"].append({
                    "type": "registry_key",
                    "content": content_item,
                    "final_regex": final_regex,
                    "components": item.get("components", [])
                })
                regex_list.append(final_regex)
                break
            regex_list.append(final_regex)
        final_regex_registry_keys.append(regex_list)
    if final_regex_registry_keys:
        result["final_regex_registry_keys"] = final_regex_registry_keys

    final_regex_command_lines = []
    for item in data.get("analyzed_command_lines", []):
        content_item = item.get("original") or item.get("normalized")
        if not content_item:
            continue

        all_discarded = all(comp["status"] == "discard" for comp in item.get("components", []))
        if all_discarded and item.get("components", []):
            problem_iocs["all_discard_iocs"].append({
                "type": "command_line",
                "content": content_item,
                "components": item.get("components", [])
            })
            continue

        ignores = [comp["element"] for comp in item.get("components", []) if comp["status"] == "discard"]

        regex_list = []
        for _ in range(num_regexes):
            generator = regex_generator.RegexGenerator(cmd_api_key, model, temperature, content_item, ignores, api=api)
            initial_result = generator.generate_initiated_regex(prompt)
            extracted_regex = generator.extract_regex(initial_result)
            final_regex = regex_generator.optimize_regex_loop(
                cmd_api_key, extracted_regex, content_item, model, ignores,
                temperature=temperature, if_CLI=True, generator=generator, api=api
            )
            if final_regex.startswith("problem IOC"):
                problem_iocs["problem_regex_iocs"].append({
                    "type": "command_line",
                    "content": content_item,
                    "final_regex": final_regex,
                    "components": item.get("components", [])
                })
                regex_list.append(final_regex)
                break
            regex_list.append(final_regex)
        final_regex_command_lines.append(regex_list)
    if final_regex_command_lines:
        result["final_regex_command_lines"] = final_regex_command_lines

    return result, problem_iocs


def load_checkpoint(checkpoint_path):
    if os.path.exists(checkpoint_path):
        try:
            with open(checkpoint_path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            print(f"Error reading checkpoint file: {e}")
            return {"processed_folders": []}
    return {"processed_folders": []}


def update_checkpoint(checkpoint_path, subfolder):
    """
    Update checkpoint information by adding a newly processed subfolder
    """
    checkpoint = load_checkpoint(checkpoint_path)
    if subfolder not in checkpoint["processed_folders"]:
        checkpoint["processed_folders"].append(subfolder)

    with open(checkpoint_path, "w", encoding="utf-8") as f:
        json.dump(checkpoint, f, indent=4, ensure_ascii=False)


def delete_final_regex(parent_folder):
    """
    Delete all final_regex.json files in subfolders
    """
    subfolders = [
        d for d in os.listdir(parent_folder)
        if os.path.isdir(os.path.join(parent_folder, d)) and d.isdigit()
    ]
    for subfolder in subfolders:
        file_path = os.path.join(parent_folder, subfolder, "final_regex.json")
        if os.path.exists(file_path):
            try:
                os.remove(file_path)
                print(f"Deleted {file_path}")
            except Exception as e:
                print(f"Error deleting {file_path}: {e}")
    print("All final_regex.json files have been processed.")


def process_folder(subfolder, parent_folder, cmd_api_key, model, temperature, prompt, api, file_api, file_model, file_api_key):
    """
    Process a single subfolder, generate regex, and save to final_regex.json
    """
    folder_path = os.path.join(parent_folder, subfolder)
    json_file = os.path.join(folder_path, "analyzed_iocs.json")
    output_path = os.path.join(folder_path, "final_regex.json")
    result = None
    problem_iocs = None

    if os.path.exists(json_file):
        try:
            result, problem_iocs = process_ioc_json(
                json_file,
                cmd_api_key, model, temperature, prompt, subfolder,
                api, file_api, file_model, file_api_key
            )
            with open(output_path, "w", encoding="utf-8") as outfile:
                json.dump(result, outfile, indent=4, ensure_ascii=False)
            print(f"Processed subfolder {subfolder}, results saved to: {output_path}")
        except Exception as e:
            print(f"Error processing subfolder {subfolder}: {e}")
    else:
        print(f"analyzed_iocs.json not found in subfolder {subfolder}")

    return subfolder, problem_iocs


def main(args):
    parent_folder = args.parent_folder
    # Set up the log file path under parent_folder
    log_file_path = os.path.join(parent_folder, "process.log")
    logging.basicConfig(
        filename=log_file_path,  # Log file exists in parent_folder
        filemode="w",            # Overwrite the old file on each execution
        level=logging.INFO,
        format="%(asctime)s - %(levelname)s - %(message)s",
        encoding="utf-8"
    )

    cmd_api_key = args.api_key        # API key used for command line
    model = args.model                # Model name used for command line
    temperature = args.temperature
    prompt = args.prompt
    resume = args.resume
    api = args.api                    # API parameter used for command line
    file_api = args.file_api          # API parameter used for file path and registry key
    file_model = args.file_model      # Model name used for file path and registry key
    file_api_key = args.file_api_key  # API key used for file path and registry key

    checkpoint_path = os.path.join(parent_folder, "processing_checkpoint.json")

    # Get all subfolders named with digits
    subfolders = sorted(
        [
            d for d in os.listdir(parent_folder)
            if os.path.isdir(os.path.join(parent_folder, d)) and d.isdigit()
        ],
        key=lambda x: int(x)
    )

    processed_folders = []
    if resume:
        checkpoint = load_checkpoint(checkpoint_path)
        processed_folders = checkpoint["processed_folders"]
        msg = f"Loaded processing history from checkpoint; number of subfolders already processed: {len(processed_folders)}"
        print(msg)
        logging.info(msg)

    all_problem_iocs = []
    total_to_process = len(subfolders)

    # Use ThreadPoolExecutor to process subfolders in parallel (20 threads)
    with concurrent.futures.ThreadPoolExecutor(max_workers=20) as executor:
        futures = {}
        index = 0  # Counter: which folder is currently being processed
        for subfolder in subfolders:
            if resume and subfolder in processed_folders:
                msg = f"Subfolder {subfolder} already processed (per checkpoint); skipping."
                print(msg)
                logging.info(msg)
                continue
            index += 1
            msg = f"Processing folder {index}/{total_to_process}: {subfolder}"
            print(msg)
            logging.info(msg)
            future = executor.submit(
                process_folder, subfolder, parent_folder,
                cmd_api_key, model, temperature, prompt,
                api, file_api, file_model, file_api_key
            )
            futures[future] = subfolder

        for future in tqdm(concurrent.futures.as_completed(futures), total=len(futures), desc="Processing subfolders"):
            subfolder, problem_iocs = future.result()
            if problem_iocs:
                all_problem_iocs.append(problem_iocs)
            with checkpoint_lock:
                update_checkpoint(checkpoint_path, subfolder)
            msg = f"Completed processing subfolder: {subfolder}"
            print(msg)
            logging.info(msg)

    if all_problem_iocs:
        problem_summary_path = os.path.join(parent_folder, "problem_IOC_summary.json")
        with open(problem_summary_path, "w", encoding="utf-8") as outfile:
            json.dump(all_problem_iocs, outfile, indent=4, ensure_ascii=False)
        msg = f"Problem IOC summary saved to: {problem_summary_path}"
        print(msg)
        logging.info(msg)

    msg = f"Processing complete; checkpoint saved to: {checkpoint_path}"
    print(msg)
    logging.info(msg)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Automatically process each digit-named subfolder's analyzed_iocs.json in parallel to generate final regular expressions and save them to final_regex.json (supports interruption and resume with a separate checkpoint mechanism)"
    )
    parser.add_argument(
        "--parent_folder",
        type=str,
        required=True,
        help="Path to the parent folder containing digit-named subfolders"
    )
    parser.add_argument(
        "--api_key",
        type=str,
        required=True,
        help="API key for command-line processing"
    )
    parser.add_argument(
        "--api",
        type=str,
        default="openai",
        help="API parameter passed to regex_generator module (for command-line processing)"
    )
    parser.add_argument(
        "--file_api_key",
        type=str,
        required=True,
        help="API key for file path and registry key processing"
    )
    parser.add_argument(
        "--file_api",
        type=str,
        default="openai",
        help="API parameter for file path and registry key processing"
    )
    parser.add_argument(
        "--model",
        type=str,
        default="gpt-4o",
        help="Model name used for command-line processing"
    )
    parser.add_argument(
        "--file_model",
        type=str,
        default="gpt-4o",
        help="Model name used for file path and registry key processing"
    )
    parser.add_argument(
        "--temperature",
        type=float,
        default=1,
        help="Temperature parameter for API output"
    )
    parser.add_argument(
        "--prompt",
        type=str,
        default=(
            "you are a cyber security expert, help me to generate regex for SIEM correlation rule based on the IOCs I provide to you, "
            "you should generate at least 1 regexes, and I will use your regex to match other test case, therefore, you need to consider a "
            "flexible regex. Do not add any explanation!!! Before you give me the answers, you should test by yourself, and only return the "
            "matches regexes. You should consider the case sensitivity issue. The regex you create will be used to identify a specific "
            "directory, registry key, or command line. If it is a command-line, you should also consider that the order of parameters can "
            "be interchangeable, and sometimes, only one parameter needs to be present. For example, -a, -b, or -c—any one of them will "
            "suffice(-a|-b|-c). In this case, you can use options such as \\-s|-r\". You should also add .* at the end and .* in front of "
            "root key(no \\ between .* and root key). The directory structure may be flattened. When the depth of a directory changes, you "
            "should ensure that the regex you generate can match directories at shallower depths. Your output format should be Regex :"
        ),
        help="Prompt text passed to the API"
    )
    parser.add_argument(
        "--resume",
        action="store_true",
        help="Enable resume functionality using a separate checkpoint to record processed subfolders"
    )
    parser.add_argument(
        "--delete_final_regex",
        action="store_true",
        help="Delete all final_regex.json files"
    )
    args = parser.parse_args()

    if args.delete_final_regex:
        delete_final_regex(args.parent_folder)
    else:
        main(args)
