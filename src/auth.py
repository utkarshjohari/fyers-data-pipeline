from urllib.parse import urlparse, parse_qs
from fyers_apiv3 import fyersModel
import config

def main():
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

    parsed = urlparse(redirected)
    auth_code = parse_qs(parsed.query).get("auth_code", [None])[0]
    if not auth_code:
        raise ValueError("Could not find 'auth_code' in the pasted URL.")

    session.set_token(auth_code)
    response = session.generate_token()
    if "access_token" not in response:
        raise RuntimeError(f"Token generation failed: {response}")

    print("\nAccess Token generated! Paste this into FYERS_ACCESS_TOKEN in your .env:\n")
    print(response["access_token"])

if __name__ == "__main__":
    main()
