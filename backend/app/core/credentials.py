import logging
import os

import keyring

SERVICE_NAME = os.environ.get("RAG_KEYRING_SERVICE_NAME", "local-rag")
logger = logging.getLogger(__name__)


def save_secret(reference: str, secret: str) -> None:
    keyring.set_password(SERVICE_NAME, reference, secret)


def read_secret(reference: str | None) -> str:
    if not reference:
        return ""
    return keyring.get_password(SERVICE_NAME, reference) or ""


def delete_secret(reference: str | None) -> None:
    if not reference:
        return
    try:
        keyring.delete_password(SERVICE_NAME, reference)
    except keyring.errors.PasswordDeleteError:
        logger.info("Credential reference was already absent", extra={"reference": reference})
