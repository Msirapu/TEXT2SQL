import json
from azure.cosmos import CosmosClient, exceptions

# --- CONFIGURATION ---
# Replace these with your values from the Azure Portal
ENDPOINT = "YOUR_COSMOS_DB_ENDPOINT_HERE"
KEY = "YOUR_COSMOS_DB_KEY_HERE"
DATABASE_NAME = "YOUR_DATABASE_NAME_HERE"
CONTAINER_NAME = "YOUR_CONTAINER_NAME_HERE"

def upload_to_cosmos(json_file_path):
    try:
        # Initialize the client
        client = CosmosClient(ENDPOINT, KEY)
        database = client.get_database_client(DATABASE_NAME)
        container = database.get_container_client(CONTAINER_NAME)

        # Load your index file
        with open(json_file_path, 'r') as f:
            schema_data = json.load(f)

        # Add mandatory fields for Cosmos DB
        # 'id' is the unique document identifier
        # 'hrID' is your Partition Key (must match what you set in the Portal)
        schema_data['id'] = 'schema_v1'
        schema_data['hrID'] = 'CORE_MODULE'

        # Upload the data
        # upsert_item will overwrite if 'id' + 'hrID' already exist
        container.upsert_item(schema_data)
        
        print("Success! Schema indexed in Cosmos DB.")

    except exceptions.CosmosHttpResponseError as e:
        print(f"An error occurred: {e.message}")
    except Exception as e:
        print(f"General error: {str(e)}")

if __name__ == "__main__":
    upload_to_cosmos('page_index.json')
