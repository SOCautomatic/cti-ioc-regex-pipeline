from neo4j import GraphDatabase
import json
import os
import re

class PathAnalyzer:
    def __init__(self, uri, user, password):
        self.driver = GraphDatabase.driver(uri, auth=(user, password))
        self.cache = {}
        self.sid_pattern = re.compile(r"^S-\d+(-\d+)+$")

    def close(self):
        self.driver.close()
        
    def _is_drive_identifier(self, component):


        drive_pattern = r'^[a-zA-Z](:|\$)?$'
        return bool(re.match(drive_pattern, component))

    def _is_registry_root_key(self, component):


        root_keys = [
            'HKEY_LOCAL_MACHINE', 'HKLM',
            'HKEY_CURRENT_USER', 'HKCU',
            'HKEY_USERS', 'HKU',
            'HKEY_CLASSES_ROOT', 'HKCR',
            'HKEY_CURRENT_CONFIG', 'HKCC',
            '<HOST>', '<SID>',  
            'REGISTRY', 'REG'   
        ]
        return component.upper() in [key.upper() for key in root_keys]
        
    def is_component_known(self, component, label):

        comp = component.lower().strip()
        cache_key = (label, comp)
        

        if cache_key in self.cache:
            return self.cache[cache_key]
            
        query = f"""
        MATCH (n:{label})
        WHERE n.name_lower = $component
        RETURN n LIMIT 1
        """
        with self.driver.session() as session:
            result = session.run(query, component=comp)
            known = result.single() is not None
            self.cache[cache_key] = known
            return known

    def is_contiguous_chain(self, tokens, label):

        if len(tokens) < 2:
            return True
            
        with self.driver.session() as session:
            for i in range(len(tokens) - 1):
                token1 = tokens[i].lower().strip()
                token2 = tokens[i+1].lower().strip()
                query = f"""
                MATCH (a:{label} {{name_lower: $token1}}), (b:{label} {{name_lower: $token2}})
                MATCH (a)-[]->(b)
                RETURN COUNT(*) AS cnt
                """
                result = session.run(query, token1=token1, token2=token2)
                record = result.single()
                cnt = record["cnt"] if record else 0
                if cnt == 0:
                    return False
            return True

    def _split_filename(self, filename):
        """Split filename into base name and extension"""
        if '.' in filename:
            name_parts = filename.split('.')
            extension = '.' + name_parts[-1]
            basename = '.'.join(name_parts[:-1])
            return basename, extension
        return filename, None

    def _query_is_known_command(self, tx, command_name):
        """Query database to check if a command is known"""
        query = """
        MATCH (cmd:CLI)
        WHERE cmd.name_lower = $command_lower
        RETURN cmd.name as name
        """
        result = tx.run(query, command_lower=command_name.lower())
        records = list(result)
        return records[0]["name"] if records else None

    def normalize_command(self, command):
        """
        Normalize Windows command names by checking against database
        Example: rundll32, rundll32.exe, C:\\Windows\\System32\\rundll32.exe -> rundll32.exe
        """
        # Function to extract command name from a path
        def extract_command_name(path):
            # Split path by backslash and get the last component
            filename = path.split('\\')[-1]
            # Remove any quotes
            filename = filename.strip('"\'')
            return filename
        
        # Get the command name from the path
        command_name = extract_command_name(command.lower().strip())
        
        # If the command doesn't end with .exe, add it
        # if not command_name.endswith('.exe'):
        #     command_name = command_name + '.exe'
        
        # Check if this is a known command in the database
        with self.driver.session() as session:
            normalized_name = session.execute_read(
                self._query_is_known_command, 
                command_name
            )
            
            if normalized_name:
                return normalized_name
            
        # For unknown commands, return the normalized name
        return command_name

    def _is_url(self, path):
        """Check if the path is a URL"""
        url_prefixes = ['http://', 'https://', 'ftp://', 'sftp://', 'file://', '\\\\']
        return any(path.lower().startswith(prefix.lower()) for prefix in url_prefixes)


    def _get_components(self, input_str, input_type):
        """Split input string into components based on type"""
        if input_type.upper() == 'PATH':
        
            components = [comp for comp in input_str.strip('\\').split('\\') if len(comp) > 1]
            return components
        elif input_type.upper() == 'REGISTRY':
           
            components = [comp for comp in input_str.strip('\\').split('\\') if len(comp) > 1]
            return components
        elif input_type.upper() == 'CLI':
         
            def preserve_quoted(s):
                temp = []
                in_quotes = False
                quote_start = 0

                for i, char in enumerate(s):
                    if char == '"':
                        if not in_quotes:
                            in_quotes = True
                            quote_start = i
                        else:
                            quoted_part = s[quote_start:i+1]
                            quoted_part = quoted_part.replace(' ', '§SPACE§')
                            temp.append(quoted_part)
                            in_quotes = False
                    elif not in_quotes:
                        temp.append(char)

                return ''.join(temp)

            
            temp_str = preserve_quoted(input_str)
            space_split = temp_str.split()

            
            components = []
            for i, item in enumerate(space_split):
                
                item = item.replace('§SPACE§', ' ')
                
                item = item.strip('"')
                
                comma_split = item.split(',')

                
                for j, comp in enumerate(comma_split):
                    comp = comp.strip()
                    
                    if len(comp) == 1:
                        continue

                    
                    if (i == 0 and j == 0) or j > 0:
                        comp = self.normalize_command(comp)
                        components.append(comp)
                    else:
                        
                        if self._is_url(comp):
                            
                            components.append(comp)
                        
                        elif '\\' in comp:  
                            path_parts = comp.strip('\\').split('\\')
                            components.extend(path_parts)
                        elif '.' in comp and not self._is_url(comp):  
                            components.append(comp)
                        else:
                            components.append(comp)

            return components

    def _query_element_and_subsequent(self, tx, element, input_type):
        """Query for a specific element and its subsequent nodes within 7 steps"""
        query = """
        MATCH (start:{node_label})
        WHERE start.name_lower = $element_lower
        MATCH path = (start)-[:LEADS_TO|LEADS_TO_Registry|CALLS*0..7]->(subsequent)
        RETURN DISTINCT subsequent.name as name, subsequent.name_lower as name_lower
        """.format(node_label=input_type)
        
        results = tx.run(query, element_lower=element.lower())
        return [record["name"] for record in results]

    def extract_longest_registry_substring(self, reg_key):

        
        tokens = []
        components = reg_key.replace("/", "\\").strip("\\").split("\\")
        
        skip_next = False
        for i, component in enumerate(components):
            if skip_next:
                skip_next = False
                continue
                
            
            if self._is_registry_root_key(component):
                if component.upper() in ["REGISTRY", "REG"] and i + 1 < len(components):
                    skip_next = True  
                continue
                
            
            if self.sid_pattern.match(component):
                continue
                
            
            guid_pattern = r'^\{[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\}$'
            if re.match(guid_pattern, component):
                continue
                
            tokens.append(component.strip())
        
        n = len(tokens)
        longest_seq = []
        
        
        for i in range(n):
            current_seq = []
            for j in range(i, n):
                token = tokens[j]
                
                
                if not current_seq:
                    if self.is_component_known(token, "Registry"):
                        current_seq.append(token)
                    else:
                        break
                else:
                    
                    new_seq = current_seq + [token]
                    if self.is_contiguous_chain(new_seq, "Registry") and self.is_component_known(token, "Registry"):
                        current_seq.append(token)
                    else:
                        break
                        
            
            if len(current_seq) > len(longest_seq) and self.is_contiguous_chain(current_seq, "Registry"):
                longest_seq = current_seq
                
        if longest_seq:
            return "\\".join(longest_seq)
        return ""

    
    def analyze_input(self, input_str, input_type):

        if input_type.upper() == 'REGISTRY':
            
            normalized = self.extract_longest_registry_substring(input_str)
            
            
            components = []
            original_components = [c for c in input_str.strip('\\').split('\\') if len(c) >= 2]
            normalized_components = [c for c in (normalized.split('\\') if normalized else []) if len(c) >= 2]
            
            for component in original_components:
                status = "keep" if component in normalized_components else "discard"
                components.append({
                    "element": component,
                    "status": status
                })
                
            return json.dumps({
                "components": components,
                "normalized": normalized
            }, ensure_ascii=False, indent=2)
        else:
            
            raw_components = self._get_components(input_str, input_type)
            components = [c for c in raw_components if len(c) >= 2]
            result = []
            normalized_parts = []
            
            with self.driver.session() as session:
                subsequent_elements_cache = {}
                i = 0
                first_valid_element = True
                
                while i < len(components):
                    component = components[i]
                    
                    
                    if input_type.upper() == 'PATH' and self._is_drive_identifier(component):
                        result.append({
                            "element": component,
                            "status": "discard"
                        })
                        i += 1
                        continue
                    
                    
                    if input_type.upper() == 'PATH' and component.startswith('.') and i == len(components) - 1:
                        result.append({
                            "element": component,
                            "status": "discard"
                        })
                        i += 1
                        continue

                    subsequent_elements = session.execute_read(
                        self._query_element_and_subsequent, 
                        component,
                        input_type
                    )
                    
                    if not subsequent_elements:
                        result.append({
                            "element": component,
                            "status": "discard"
                        })
                        i += 1
                        continue
                    
                    subsequent_elements_cache[i] = [e.lower() for e in subsequent_elements]
                    
                    found_in_previous = False
                    for prev_idx, prev_result in enumerate(result):
                        if prev_result["status"] == "keep" and prev_idx in subsequent_elements_cache:
                            if component.lower() in subsequent_elements_cache[prev_idx]:
                                found_in_previous = True
                                break
                    
                    leads_to_future = False
                    for future_component in components[i + 1:]:
                        if not future_component.startswith('.') and future_component.lower() in subsequent_elements_cache[i]:
                            leads_to_future = True
                            break
                    
                    all_previous_discarded = all(r["status"] == "discard" for r in result)
                    
                    if first_valid_element or all_previous_discarded or found_in_previous or leads_to_future:
                        result.append({
                            "element": component,
                            "status": "keep"
                        })
                        normalized_parts.append(component)
                        first_valid_element = False
                    else:
                        result.append({
                            "element": component,
                            "status": "discard"
                        })
                    
                    i += 1
            
            
            if input_type.upper() == 'PATH':
                normalized = '\\'.join(normalized_parts) if normalized_parts else ''
            else:  # CLI
                normalized = ' '.join(normalized_parts) if normalized_parts else ''
            
            return json.dumps({
                "components": result,
                "normalized": normalized
            }, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    
    uri = os.environ.get("NEO4J_URI", "neo4j://localhost:7687")
    user = os.environ.get("NEO4J_USER", "neo4j")
    password = os.environ.get("NEO4J_PASSWORD")
    if not password:
        raise SystemExit("Set the NEO4J_PASSWORD environment variable before running this test script.")
    
    analyzer = PathAnalyzer(uri, user, password)
    
    # Test cases
    test_inputs = [
        ("Restart-Computer -Force", "CLI")
    ]
    
    for input_str, input_type in test_inputs:
        print(f"\nAnalyzing {input_type}: {input_str}")
        result = analyzer.analyze_input(input_str, input_type)
        print(result)
    
    analyzer.close()