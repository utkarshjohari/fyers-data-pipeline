from urllib.parse import urlsplit, parse_qs
from fyers_apiv3 import fyersModel
import config


def endpoint(url):
    if not url.scheme or not url.hostname or url.username is not None:
        raise ValueError
    return url.scheme, url.hostname, url.port, url.path


def main():
    for key in ("CLIENT_ID", "SECRET_KEY", "REDIRECT_URI"):
        value = getattr(config, key, None)
        if not isinstance(value, str) or not value.strip():
            raise SystemExit(f"Missing FYERS_{key}")


    session = fyersModel.SessionModel(
        client_id=config.CLIENT_ID,
        secret_key=config.SECRET_KEY,
        redirect_uri=config.REDIRECT_URI,
        response_type="code",
        grant_type="authorization_code",
    )
    auth_url = session.generate_authcode()
    print("\n1. Open this URL in your browser and log in:\n")
    print(auth_url)
    print("\n2. After login, copy the FULL redirected URL from your browser address bar.")
    redirected = input("\nPaste redirected URL here: ").strip()

    try:
        parsed = urlsplit(redirected)
        if endpoint(parsed) != endpoint(urlsplit(config.REDIRECT_URI)):
            raise SystemExit("Redirect does not match FYERS_REDIRECT_URI.")
    except ValueError:
        raise SystemExit("Invalid redirect URL.") from None

    codes = parse_qs(parsed.query, keep_blank_values=True).get("auth_code", [])
    if len(codes) != 1 or not codes[0].strip():
        raise SystemExit("Expected exactly one non-empty auth_code.")

    try:
        session.set_token(codes[0])
        response = session.generate_token()
    except Exception:
        raise SystemExit("Token exchange failed.") from None

    token = response.get("access_token") if isinstance(response, dict) else None
    if not isinstance(token, str) or not token.strip():
        raise SystemExit("Token exchange failed. No access token returned.")

    print("Do not share or screenshot the token.")
    print("Paste this into FYERS_ACCESS_TOKEN in your .env:")
    print(token)


if __name__ == "__main__":
    main()
