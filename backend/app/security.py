import logging

import keyring


SERVICE_NAME = "local-rag"
logger = logging.getLogger(__name__)


def save_api_key(reference: str, api_key: str) -> None:
    keyring.set_password(SERVICE_NAME, reference, api_key)


def read_api_key(reference: str | None) -> str:
    if not reference:
        return "ollama"
    return keyring.get_password(SERVICE_NAME, reference) or ""


def delete_api_key(reference: str | None) -> None:
    if not reference:
        return
    try:
        keyring.delete_password(SERVICE_NAME, reference)
    except keyring.errors.PasswordDeleteError:
        logger.info("API key reference was already absent", extra={"reference": reference})
