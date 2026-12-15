import getpass
import re
import urllib.parse
import webbrowser
from pathlib import Path

# Public Client ID of the Yandex Books (Bookmate) mobile/web client
CLIENT_ID = "23cabbbdc6cd418abb4b39c32c41195d"
AUTH_URL = (
    "https://oauth.yandex.ru/authorize?"
    f"response_type=token&client_id={CLIENT_ID}"
)


def extract_token(raw_input: str) -> str:
    raw_input = raw_input.strip()
    if not raw_input:
        raise ValueError("Enter the redirect URL or access token.")

    match = re.search(r"(?:access_token=)([^&\s]+)", raw_input)
    if match:
        token = urllib.parse.unquote(match.group(1))
        if len(token) <= 20:
            raise ValueError("The OAuth token is too short.")
        return token

    if (
        raw_input.startswith("y0_")
        and len(raw_input) > 20
        and not any(char.isspace() for char in raw_input)
    ):
        return raw_input

    raise ValueError("Could not recognize an OAuth token.")


def fetch_token_interactive() -> str:
    print("1. Open the link in a browser and sign in to Yandex:")
    print(f"\n   {AUTH_URL}\n")
    try:
        webbrowser.open(AUTH_URL)
    except (webbrowser.Error, OSError):
        pass

    print(
        "2. After the redirect, copy the address from the browser address bar "
        "(or paste the token starting with y0_)."
    )
    raw_input = getpass.getpass("Paste the URL or token here: ").strip()
    return extract_token(raw_input)


def save_token_to_env(token: str, env_path: Path = Path(".env")) -> None:
    lines = []
    updated = False

    if env_path.exists():
        for line in env_path.read_text(encoding="utf-8").splitlines():
            if line.startswith("YABOOK_AUTH_TOKEN="):
                lines.append(f"YABOOK_AUTH_TOKEN={token}")
                updated = True
            else:
                lines.append(line)

    if not updated:
        lines.append(f"YABOOK_AUTH_TOKEN={token}")

    env_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    env_path.chmod(0o600)
    print(f"Token saved to {env_path.resolve()}")
