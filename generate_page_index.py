import json
import re

def parse_ddl_robust(file_path):
    page_index = {"version": "1.0.0", "modules": {"CORE": {"tables": {}}}}
    
    with open(file_path, 'r') as f:
        content = f.read()

    # Split by CREATE TABLE to handle multiple tables
    parts = content.split('CREATE TABLE')
    
    for part in parts[1:]:
        # Find the table name (the part between the second and third set of quotes)
        # e.g., "SYSTEM"."TABLE_NAME"
        name_match = re.findall(r'"(\w+)"', part)
        if len(name_match) < 2:
            continue
        
        table_name = name_match[1]
        
        # Extract the content inside the first '(' and the last ')'
        start = part.find('(')
        end = part.rfind(')')
        column_section = part[start+1:end]
        
        # Use regex to find all quoted column names
        # This will find every instance of "COLUMN_NAME" regardless of 
        # line breaks or data types (VARCHAR2, NUMBER, etc)
        columns = re.findall(r'"(\w+)"', column_section)
        
        # Filter out constraint names (which are also in quotes)
        # We only want column names. Oracle constraints usually come at the end.
        # We assume column names appear before any 'CONSTRAINT' keyword.
        final_cols = []
        for col in columns:
            if col.upper().endswith(('_PK', '_FK', '_UK', '_CK')):
                continue # Skip constraints
            final_cols.append(col)
        
        page_index["modules"]["CORE"]["tables"][table_name] = {
            "columns": list(dict.fromkeys(final_cols)), # Remove duplicates while preserving order
            "description": f"Table: {table_name}"
        }
                
    return page_index

index = parse_ddl_robust('clean_database_schema.sql')
with open('page_index.json', 'w') as f:
    json.dump(index, f, indent=4)

print("PageIndex generated successfully.")
