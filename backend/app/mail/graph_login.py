"""Sign in to Microsoft Graph once with a device code. The token cache is written to
GRAPH_TOKEN_CACHE_PATH (default .secrets/, which is git-ignored) and refreshes itself.

    python -m app.mail.graph_login
"""

from app.config import get_settings
from app.mail.graph import GraphAuth


def main() -> None:
    s = get_settings()
    who = GraphAuth(s.graph_client_id, s.graph_authority, s.graph_token_cache_path)
    print(f"Signed in as {who.login_with_device_code()}")
    print(f"Token cache saved to {s.graph_token_cache_path} (keep it out of git).")


if __name__ == "__main__":
    main()
