import os
from threading import Lock

from dotenv import load_dotenv
from google import genai

from src.chunking import chunk_portfolio_by_section
from src.config import Settings
from src.provider import http_options, log_provider_failure
from src.index_store import EMBEDDING_MODEL, EMBEDDING_DIMENSIONS
from src.diagnostics import phase
from src.usage import paid_call


load_dotenv()

api_key = os.getenv("GOOGLE_API_KEY")

settings = Settings.from_env()
client = None
_client_lock = Lock()


def get_client():
    global client
    with phase("embedding_client_initialization"), _client_lock:
        if client is None:
            if not api_key:
                raise ValueError("GOOGLE_API_KEY is required for embedding requests.")
            options = http_options(
                settings.embedding_timeout_ms, network_policy=settings.gemini_network_policy
            ).model_copy(update={
                'api_version': 'v1beta', 'base_url': 'https://generativelanguage.googleapis.com/',
            })
            # This application uses the Developer API; SDK environment defaults
            # must not select Vertex/Enterprise mode or redirect this API key.
            client = genai.Client(vertexai=False, api_key=api_key, http_options=options)
        return client


def close_client():
    global client
    with _client_lock:
        if client is not None:
            try:
                client.close()
            finally:
                client = None



def _log_embedding_failure(error):
    log_provider_failure(error, operation='embedding', client=client,
                         model='gemini-embedding-001')


def create_embedding(
    text: str,
    task_type: str = "RETRIEVAL_DOCUMENT",
) -> list[float]:
    def operation():
        try:
            return get_client().models.embed_content(
                model=EMBEDDING_MODEL,
                contents=text,
                config={
                    "task_type": task_type,
                    "output_dimensionality": EMBEDDING_DIMENSIONS,
                },
            )
        except Exception as error:
            _log_embedding_failure(error)
            raise

    with phase("embedding"):
        response = paid_call("embedding", operation)

    return response.embeddings[0].values


if __name__ == "__main__":
    chunks = chunk_portfolio_by_section()

    first_chunk = chunks[0]

    embedding = create_embedding(first_chunk)

    print("TEXT:")
    print(first_chunk)

    print("\nEMBEDDING PREVIEW:")
    print(embedding[:10])

    print(f"\nEMBEDDING DIMENSIONS: {len(embedding)}")
