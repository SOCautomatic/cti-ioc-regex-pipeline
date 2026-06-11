import json
from path_analyzer import PathAnalyzer
import os
import re
import glob
from difflib import SequenceMatcher
import sys
import argparse  # Used for handling command-line arguments
import time
import traceback

# Checkpoint file name
CHECKPOINT_FILE = "ioc_process_checkpoint.json"


class RegistryRootNormalizer:
    def __init__(self):
        self.standard_roots = {
            'HKEY_LOCAL_MACHINE',
            'HKEY_CURRENT_USER',
            'HKEY_CLASSES_ROOT',
            'HKEY_USERS',
            'HKEY_CURRENT_CONFIG'
        }
        
        self.root_key_mappings = {
            'HKLM': 'HKEY_LOCAL_MACHINE',
            'HKCU': 'HKEY_CURRENT_USER',
            'HKCR': 'HKEY_CLASSES_ROOT',
            'HKU': 'HKEY_USERS',
            'HKCC': 'HKEY_CURRENT_CONFIG'
        }
        
    def normalize_registry_key(self, key):
        if not key:
            return key
            
        # Standardize separators
        key = key.replace('/', '\\').strip('\\')
        
        parts = key.split('\\')
        if not parts:
            return key
            
        # Handle special case
        if parts[0].upper() == "RUN":
            return "HKEY_LOCAL_MACHINE\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Run"
            
        # Find root key
        root_key = None
        root_index = -1
        
        for i, part in enumerate(parts):
            upper_part = part.upper()
            if upper_part in self.root_key_mappings:
                root_key = self.root_key_mappings[upper_part]
                root_index = i
                break
            elif upper_part in self.standard_roots:
                root_key = upper_part
                root_index = i
                break
                
        # If a root key was found, rebuild the path
        if root_key is not None:
            return root_key + '\\' + '\\'.join(parts[root_index + 1:]) if root_index + 1 < len(parts) else root_key
            
        return key


def normalize_path(path, remove_extension=True):
    """
    Normalize a file path:
    1. First perform environment variable replacement (case-insensitive, then convert to lowercase)
    2. If remove_extension is True, strip the file extension
    3. If remove_extension is True, check for duplicated leading segments and remove the first duplicate block
    """
    import os
    env_vars = {
        "%TEMP%": "C:\\Users\\User\\AppData\\Local\\Temp",
        "%APPDATA%": "C:\\Users\\User\\AppData\\Roaming",
        "%LOCALAPPDATA%": "C:\\Users\\User\\AppData\\Local",
        "%PROGRAMDATA%": "C:\\ProgramData",
        "%PROGRAMFILES%": "C:\\Program Files",
        "%PROGRAMFILES(X86)%": "C:\\Program Files (x86)",
        "%SYSTEMROOT%": "C:\\Windows",
        "%WINDIR%": "C:\\Windows",
        "%USERPROFILE%": "C:\\Users\\User",
        "%SYSTEMDRIVE%": "C:",
        "%HOMEDRIVE%": "C:",
        "%HOMEPATH%": "\\Users\\User",
        "%COMMONPROGRAMFILES%": "C:\\Program Files\\Common Files",
        "%COMMONPROGRAMFILES(X86)%": "C:\\Program Files (x86)\\Common Files",
        "%ALLUSERSPROFILE%": "C:\\ProgramData",
        "%PUBLIC%": "C:\\Users\\Public",
        "%COMSPEC%": "C:\\Windows\\System32\\cmd.exe",
        "%SYSTEM32%": "C:\\Windows\\System32"
    }
    
    normalized = path
    # Replace environment variables (case-insensitive)
    for var, value in env_vars.items():
        if var.upper() in normalized.upper():
            normalized = normalized.upper().replace(var.upper(), value).lower()
    
    # Strip extension if requested
    if remove_extension:
        normalized_no_ext, ext = os.path.splitext(normalized)
        if ext:
            normalized = normalized_no_ext

    # If requested, remove any duplicated leading segments
    if remove_extension:
        segments = normalized.split("\\")
        n = len(segments)
        # Check from the largest possible duplicate block
        for k in range(n // 2, 0, -1):
            if segments[:k] == segments[k:2*k]:
                segments = segments[k:]
                normalized = "\\".join(segments)
                break

    return normalized


def ensure_directory_exists(file_path):
    """Ensure that the directory for the given file path exists."""
    directory = os.path.dirname(file_path)
    if not os.path.exists(directory):
        os.makedirs(directory)
        print(f"Created directory: {directory}")


def extract_iocs_from_analysis_json(json_file_path):
    """
    Extract IOCs from an extracted_analysis.json file.
    """
    with open(json_file_path, 'r', encoding='utf-8') as f:
        data = json.load(f)
    
    file_paths = []
    registry_keys = []
    command_lines = []
    
    # Process each analysis entry
    for analysis in data.get("extracted_analyses", []):
        for ioc_entry in analysis.get("ioc_related", []):
            ioc_value = ioc_entry.get("ioc")
            source_types = ioc_entry.get("source", [])
            
            if not ioc_value or not source_types:
                continue
            
            # Categorize IOCs based on source
            if "registry" in source_types:
                if ioc_value not in registry_keys:
                    registry_keys.append(ioc_value)
            elif "path" in source_types:
                # Special handling: if it looks like a registry path, treat it as registry
                if any(indicator in ioc_value.upper() for indicator in ["HKEY_", "HKLM", "HKCU", "HKCR", "HKU", "HKCC"]):
                    if ioc_value not in registry_keys:
                        registry_keys.append(ioc_value)
                else:
                    if ioc_value not in file_paths:
                        file_paths.append(ioc_value)
            elif "cli" in source_types:
                if ioc_value not in command_lines:
                    command_lines.append(ioc_value)
    
    # Return categorized IOCs
    return {
        "File Paths": file_paths,
        "Registry Keys": registry_keys,
        "Command Lines": command_lines
    }


def process_ioc_file(input_file, output_dir,
                     db_uri=os.environ.get("NEO4J_URI", "neo4j://localhost:7687"),
                     db_user=os.environ.get("NEO4J_USER", "neo4j"),
                     db_password=os.environ.get("NEO4J_PASSWORD")):
    """
    Process an IOC file and analyze its paths.
    """
    ensure_directory_exists(output_dir)
    output_file = os.path.join(output_dir, "analyzed_iocs.json")
    
    # Extract IOCs
    try:
        ioc_data = [extract_iocs_from_analysis_json(input_file)]
    except Exception as e:
        print(f"Error extracting IOCs from {input_file}: {str(e)}")
        return None
    
    # Connect to Neo4j for analysis
    analyzer = PathAnalyzer(
        db_uri,
        db_user,
        db_password
    )
    
    registry_normalizer = RegistryRootNormalizer()
    
    paths_map = {}
    registry_map = {}
    cli_map = {}
    
    # Extract and normalize paths
    for entry in ioc_data:
        for path in entry.get("File Paths", []):
            if path and not path.startswith(("%e%e%e%e%", "zt", "netlogon")):
                normalized_path = normalize_path(path, remove_extension=True)
                paths_map[path] = normalized_path
        
        for key in entry.get("Registry Keys", []):
            if key:
                normalized_key = registry_normalizer.normalize_registry_key(key)
                registry_map[key] = normalized_key

        pattern = re.compile(r'(?i)cmd(?:\.exe)?\s+/c\s+')

        for cli in entry.get("Command Lines", []):
            if not cli:
                continue

            # 1. First do path normalization (but don’t remove parentheses/equal signs yet)
            normalized_cli = normalize_path(cli, remove_extension=False)

            # 2. Keep the version before regex substitution as “original”
            original_before_sub = normalized_cli

            # 3. Remove parentheses, brackets, braces, equals signs
            normalized_cli = re.sub(r'[\(\)\[\]\{\}=]', ' ', normalized_cli)
            
            # 4. If it contains the cmd pattern, strip those segments, then normalize the first .exe token
            if pattern.search(normalized_cli):
                normalized_cli = pattern.sub('', normalized_cli)
                # Remove extra whitespace
                normalized_cli = re.sub(r'\s+', ' ', normalized_cli).strip()

                tokens = normalized_cli.split()
                if tokens and tokens[0].lower().endswith('.exe'):
                    tokens[0] = analyzer.normalize_command(tokens[0])
                normalized_cli = " ".join(tokens)

            else:
                # If no cmd pattern, just normalize the first token
                cli_parts = normalized_cli.split(' ', 1)
                if cli_parts:
                    normalized_command = analyzer.normalize_command(cli_parts[0])
                    if len(cli_parts) > 1:
                        normalized_cli = f"{normalized_command} {cli_parts[1]}"
                    else:
                        normalized_cli = normalized_command

            # Map the original (pre-regex substitution) to the fully normalized version
            cli_map[original_before_sub] = normalized_cli
    
    # Prepare results container
    results = {
        "analyzed_paths": [],
        "analyzed_registry_keys": [],
        "analyzed_command_lines": []
    }
    
    # Analyze file paths
    for original_path in sorted(paths_map.keys()):
        try:
            # Remove extension from the original path
            original_no_ext, _ = os.path.splitext(original_path)
            original_no_ext_nom = normalize_path(original_no_ext, remove_extension=True)
            
            # If it starts with a drive letter (e.g. C:\), remove the drive letter and backslash
            if re.match(r'^[A-Za-z]:[\\/]', original_no_ext_nom):
                original_no_ext_nom = original_no_ext_nom[3:]
            
            analysis = json.loads(analyzer.analyze_input(paths_map[original_path], "Path"))
            results["analyzed_paths"].append({
                "original": original_no_ext_nom,
                "normalized": analysis["normalized"],
                "components": analysis["components"]
            })
        except Exception as e:
            print(f"Error analyzing path {original_path}: {str(e)}")

    # Analyze registry keys
    for original_key in sorted(registry_map.keys()):
        try:
            normalized_key = registry_map[original_key]  # Already normalized
            analysis = json.loads(analyzer.analyze_input(normalized_key, "Registry"))
            results["analyzed_registry_keys"].append({
                "original": normalized_key,
                "normalized": analysis["normalized"],
                "components": analysis["components"]
            })
        except Exception as e:
            print(f"Error analyzing registry key {original_key}: {str(e)}")

    # Analyze command lines
    for original_cli, normed_cli in sorted(cli_map.items(), key=lambda kv: kv[0]):
        try:
            analysis = json.loads(analyzer.analyze_input(normed_cli, "CLI"))
            results["analyzed_command_lines"].append({
                # Store the version before regex substitution as "original"
                "original": original_cli,
                # Store the final version sent to the analyzer as "normalized"
                "normalized": normed_cli,
                "components": analysis["components"]
            })
        except Exception as e:
            print(f"Error analyzing command line {original_cli}: {str(e)}")

    # Write results to disk
    with open(output_file, 'w', encoding='utf-8') as f:
        json.dump(results, f, indent=2, ensure_ascii=False)
    
    analyzer.close()
    print(f"Analysis completed. Results written to {output_file}")
    return results


def get_directories_in_range(base_directory, start_dir=None, end_dir=None):
    """
    Get a list of numeric-named subdirectories within a specified range.

    Parameters:
    base_directory - The root directory containing numeric subdirectories
    start_dir - The directory number to start processing (inclusive)
    end_dir - The directory number to end processing (inclusive)

    Returns:
    A list of subdirectory names (as strings), sorted in numeric order.
    """
    # Collect all numeric subdirectories
    subdirectories = [
        d for d in os.listdir(base_directory)
        if os.path.isdir(os.path.join(base_directory, d)) and d.isdigit()
    ]
    
    # Sort by integer value
    subdirectories = sorted(subdirectories, key=int)
    
    # If a start directory is specified
    if start_dir is not None:
        if start_dir not in subdirectories:
            print(f"Warning: Cannot find specified start directory {start_dir}, starting from the first.")
        else:
            start_index = subdirectories.index(start_dir)
            subdirectories = subdirectories[start_index:]
    
    # If an end directory is specified
    if end_dir is not None:
        if end_dir not in subdirectories:
            print(f"Warning: Cannot find specified end directory {end_dir}, processing until the last one.")
        else:
            end_index = subdirectories.index(end_dir)
            subdirectories = subdirectories[:end_index + 1]
    
    return subdirectories


def clean_output_files(base_directory, selected_subdirectories=None):
    """
    Delete analyzed_iocs.json files in specified subdirectories.
    If none are specified, clean all numeric-named subdirectories.
    Also remove the checkpoint record file if cleaning all.
    """
    if selected_subdirectories is None:
        print(f"Clearing all analysis results in {base_directory}...")
        subdirectories = [
            d for d in os.listdir(base_directory)
            if os.path.isdir(os.path.join(base_directory, d)) and d.isdigit()
        ]
    else:
        print(f"Clearing analysis results in specified subdirectories of {base_directory}...")
        subdirectories = []
        for d in selected_subdirectories:
            full_path = os.path.join(base_directory, d)
            if os.path.isdir(full_path):
                subdirectories.append(d)
            else:
                print(f"Warning: Specified subdirectory {d} does not exist in {base_directory}")
    
    deleted_count = 0
    for subdir in subdirectories:
        subdir_path = os.path.join(base_directory, subdir)
        output_file = os.path.join(subdir_path, "analyzed_iocs.json")
        
        if os.path.exists(output_file):
            try:
                os.remove(output_file)
                deleted_count += 1
                print(f"  Deleted: {output_file}")
            except Exception as e:
                print(f"  Unable to delete {output_file}: {str(e)}")
    
    # Only delete the checkpoint file when cleaning all subdirectories
    if selected_subdirectories is None:
        checkpoint_file = os.path.join(base_directory, CHECKPOINT_FILE)
        if os.path.exists(checkpoint_file):
            try:
                os.remove(checkpoint_file)
                print(f"  Deleted checkpoint: {checkpoint_file}")
            except Exception as e:
                print(f"  Unable to delete checkpoint {checkpoint_file}: {str(e)}")
    
    print(f"Cleanup complete. Deleted {deleted_count} files.")


def save_checkpoint(base_directory, last_processed_dir):
    """
    Save processing progress to the checkpoint file.
    """
    checkpoint_data = {
        "last_processed_directory": last_processed_dir,
        "timestamp": time.time(),
        "date": time.strftime("%Y-%m-%d %H:%M:%S")
    }
    
    checkpoint_file = os.path.join(base_directory, CHECKPOINT_FILE)
    
    try:
        with open(checkpoint_file, 'w', encoding='utf-8') as f:
            json.dump(checkpoint_data, f, indent=2, ensure_ascii=False)
        print(f"Saved checkpoint: last processed directory is {last_processed_dir}")
    except Exception as e:
        print(f"Error saving checkpoint: {str(e)}")


def load_checkpoint(base_directory):
    """
    Load the checkpoint record.
    Returns the last processed directory number, or None if no checkpoint exists.
    """
    checkpoint_file = os.path.join(base_directory, CHECKPOINT_FILE)
    
    if not os.path.exists(checkpoint_file):
        return None
    
    try:
        with open(checkpoint_file, 'r', encoding='utf-8') as f:
            checkpoint_data = json.load(f)
        
        last_dir = checkpoint_data.get("last_processed_directory")
        date = checkpoint_data.get("date", "Unknown time")
        
        print(f"Found checkpoint: last processed directory {last_dir}, time: {date}")
        return last_dir
    except Exception as e:
        print(f"Error reading checkpoint: {str(e)}")
        return None


def process_all_directories(
    base_directory,
    reprocess=False,
    resume=False,
    db_uri=os.environ.get("NEO4J_URI", "neo4j://localhost:7687"),
    db_user=os.environ.get("NEO4J_USER", "neo4j"),
    db_password=os.environ.get("NEO4J_PASSWORD"),
    selected_subdirectories=None,
    start_dir=None,
    end_dir=None
):
    """
    Process all subdirectories under a base directory for extracted_analysis.json files.

    Parameters:
    base_directory - The root directory containing numeric subdirectories
    reprocess - Whether to reprocess all files (deleting existing analysis results)
    resume - Whether to resume from the last checkpoint
    selected_subdirectories - If provided, only process these subdirectories (e.g., ['1','3','5'])
    start_dir - If provided, start processing from this directory (inclusive)
    end_dir - If provided, process up to this directory (inclusive)
    db_uri - Neo4j database URI
    db_user - Neo4j username
    db_password - Neo4j password
    """
    print(f"Start processing directory: {base_directory}")
    
    # Determine which subdirectories to process
    if selected_subdirectories is not None:
        # If a specific list was provided, use it
        subdirectories = [
            d for d in selected_subdirectories
            if os.path.isdir(os.path.join(base_directory, d))
        ]
        # Sort by numeric order
        subdirectories = sorted(subdirectories, key=int)
    else:
        # Otherwise, use the specified range (if any)
        subdirectories = get_directories_in_range(base_directory, start_dir, end_dir)
    
    # If reprocessing, clear existing results for those subdirectories
    if reprocess:
        if selected_subdirectories is not None or start_dir is not None or end_dir is not None:
            print(f"Reprocess: Clearing analysis results in these {len(subdirectories)} subdirectories")
            clean_output_files(base_directory, subdirectories)
        else:
            print("Reprocess: Clearing all subdirectories")
            clean_output_files(base_directory)
        starting_dir = None
    # If resuming, load the last checkpoint
    elif resume:
        starting_dir = load_checkpoint(base_directory)
        if starting_dir is None:
            print("Warning: No valid checkpoint found, starting from the beginning")
    else:
        starting_dir = None
    
    print(f"Found {len(subdirectories)} subdirectories")
    
    # Determine the starting index
    start_index = 0
    if starting_dir is not None:
        try:
            start_index = subdirectories.index(starting_dir) + 1
            if start_index >= len(subdirectories):
                print("All directories have already been processed, nothing left to do")
                return
            print(f"Resuming from directory {subdirectories[start_index]}")
        except ValueError:
            print(f"Warning: Cannot find last processed directory {starting_dir}, starting from the beginning")
            start_index = 0
    
    processed_count = 0
    skipped_count = 0
    error_count = 0
    
    try:
        # Process from the starting index onward
        for i in range(start_index, len(subdirectories)):
            subdir = subdirectories[i]
            subdir_path = os.path.join(base_directory, subdir)
            print(f"Processing directory: {subdir} ({i+1}/{len(subdirectories)})")
            
            # Look specifically for extracted_analysis.json
            analysis_file = os.path.join(subdir_path, "extracted_analysis.json")
            output_file = os.path.join(subdir_path, "analyzed_iocs.json")
            
            # If no extracted_analysis.json, skip
            if not os.path.exists(analysis_file):
                print(f"  No extracted_analysis.json found in {subdir_path}")
                skipped_count += 1
                continue
            
            # If not reprocessing and output already exists, skip
            if not reprocess and os.path.exists(output_file):
                print(f"  Skipping already processed directory: {subdir}")
                skipped_count += 1
                continue
                    
            print(f"  Processing file: extracted_analysis.json")
            
            try:
                # Perform the IOC analysis
                process_ioc_file(analysis_file, subdir_path, db_uri, db_user, db_password)
                processed_count += 1
                
                # Save checkpoint after success
                save_checkpoint(base_directory, subdir)
            except Exception as e:
                print(f"Error processing {analysis_file}: {str(e)}")
                traceback.print_exc()
                error_count += 1
                
                # Save checkpoint even if there was an error
                save_checkpoint(base_directory, subdir)
    
    except KeyboardInterrupt:
        # Handle Ctrl+C
        print("\n\nProcessing interrupted by user!")
        if i > 0:
            interrupted_dir = subdirectories[i-1]
            print(f"Checkpoint saved. Last processed directory: {interrupted_dir}")
            save_checkpoint(base_directory, interrupted_dir)
    
    print("\nProcessing summary:")
    print(f"  Successfully processed: {processed_count} directories")
    print(f"  Skipped: {skipped_count} directories")
    print(f"  Errors: {error_count} directories")
    
    total_to_handle = len(subdirectories) - start_index
    if processed_count + skipped_count + error_count == total_to_handle:
        print("All directories processed!")
    else:
        remaining = total_to_handle - (processed_count + skipped_count + error_count)
        print(f"Note: {remaining} directories were not processed")


def main():
    # Set up command-line argument parsing
    parser = argparse.ArgumentParser(description='Process IOC data in directories')
    parser.add_argument('base_directory', nargs='?', help='Path to the base directory containing numeric subdirectories')
    parser.add_argument('--db-uri', default=os.environ.get("NEO4J_URI", "neo4j://localhost:7687"),
                        help='Neo4j database URI (or set the NEO4J_URI environment variable)')
    parser.add_argument('--db-user', default=os.environ.get("NEO4J_USER", "neo4j"),
                        help='Neo4j username (or set the NEO4J_USER environment variable)')
    parser.add_argument('--db-password', default=os.environ.get("NEO4J_PASSWORD"),
                        help='Neo4j password (or set the NEO4J_PASSWORD environment variable)')
    parser.add_argument('--reprocess', action='store_true', help='Reprocess files (if --subdirs, --start-dir, or --end-dir is given, only those directories are cleared)')
    parser.add_argument('--resume', action='store_true', help='Resume processing from last checkpoint')
    parser.add_argument('--subdirs', default=None, help='Comma-separated list of subdirectories to process, e.g., "1,3,5"')
    parser.add_argument('--start-dir', default=None, help='Directory number to start processing (inclusive)')
    parser.add_argument('--end-dir', default=None, help='Directory number to end processing (inclusive)')
    
    args = parser.parse_args()

    if not args.db_password:
        parser.error("Neo4j password is required: set the NEO4J_PASSWORD environment variable or use --db-password")

    # If no base directory is provided, enter interactive mode
    if args.base_directory is None:
        print("\n=== IOC Analysis Tool ===")
        print("1. Process directories (process only new files)")
        print("2. Reprocess all directories")
        print("3. Resume processing from checkpoint")
        print("4. Clear all analysis results")
        print("5. Exit")
        print("6. Process specific subdirectories")
        print("7. Process directory range (specify start and end directories)")
        
        choice = input("\nPlease select an option [1-7]: ")
        
        if choice in ['1', '2', '3', '6', '7']:
            base_directory = input("Enter the base directory path containing numeric subdirectories: ")
            selected_subdirectories = None
            start_dir = None
            end_dir = None
            
            if choice == '6':
                subdirs_input = input("Enter subdirectories to process (comma-separated, e.g., 1,3,5): ")
                selected_subdirectories = [s.strip() for s in subdirs_input.split(',') if s.strip()]
                reprocess_option = input("Reprocess these directories? (y/n): ").lower().strip()
                reprocess = reprocess_option.startswith('y')
            elif choice == '7':
                start_dir = input("Enter start directory number: ")
                end_dir = input("Enter end directory number: ")
                reprocess_option = input("Reprocess this range of directories? (y/n): ").lower().strip()
                reprocess = reprocess_option.startswith('y')
            else:
                reprocess = (choice == '2')
            
            if choice in ['1', '2', '3']:
                process_all_directories(
                    base_directory,
                    reprocess,
                    (choice == '3'),
                    args.db_uri,
                    args.db_user,
                    args.db_password,
                    selected_subdirectories,
                    start_dir,
                    end_dir
                )
            elif choice == '6':
                process_all_directories(
                    base_directory,
                    reprocess,
                    False,
                    args.db_uri,
                    args.db_user,
                    args.db_password,
                    selected_subdirectories
                )
            elif choice == '7':
                process_all_directories(
                    base_directory,
                    reprocess,
                    False,
                    args.db_uri,
                    args.db_user,
                    args.db_password,
                    None,
                    start_dir,
                    end_dir
                )
        
        elif choice == '4':
            base_directory = input("Enter the base directory path containing numeric subdirectories: ")
            specific_dirs_option = input("Clear only specific directories? (y/n): ").lower().strip()
            
            if specific_dirs_option.startswith('y'):
                range_option = input("Specify a directory range or specific directories? (1: directory range, 2: specific directories): ")
                
                if range_option == '1':
                    start_dir = input("Enter start directory number: ")
                    end_dir = input("Enter end directory number: ")
                    subdirectories = get_directories_in_range(base_directory, start_dir, end_dir)
                    clean_output_files(base_directory, subdirectories)
                elif range_option == '2':
                    subdirs_input = input("Enter subdirectories to clear (comma-separated, e.g., 1,3,5): ")
                    selected_subdirectories = [s.strip() for s in subdirs_input.split(',') if s.strip()]
                    clean_output_files(base_directory, selected_subdirectories)
                else:
                    print("Invalid choice, clearing all directories")
                    clean_output_files(base_directory)
            else:
                clean_output_files(base_directory)
        
        elif choice == '5':
            print("Exiting program")
            return
        
        else:
            print("Invalid choice")
            return
    else:
        # Using command-line arguments
        if args.reprocess and args.resume:
            print("Error: --reprocess and --resume options cannot be used together")
            return
            
        if args.subdirs and (args.start_dir or args.end_dir):
            print("Error: --subdirs cannot be used with --start-dir or --end-dir")
            return
            
        selected_subdirectories = None
        if args.subdirs:
            selected_subdirectories = [s.strip() for s in args.subdirs.split(',') if s.strip()]
            
        process_all_directories(
            args.base_directory,
            args.reprocess,
            args.resume,
            args.db_uri,
            args.db_user,
            args.db_password,
            selected_subdirectories,
            args.start_dir,
            args.end_dir
        )
    
    print("Processing completed!")


if __name__ == "__main__":
    main()
