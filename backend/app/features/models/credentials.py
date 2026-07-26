from ...core.credentials import delete_secret, read_secret, save_secret


def save_api_key(reference: str, api_key: str) -> None:
    save_secret(reference, api_key)


def read_api_key(reference: str | None) -> str:
    if not reference:
        return "ollama"
    return read_secret(reference)


def delete_api_key(reference: str | None) -> None:
    delete_secret(reference)
