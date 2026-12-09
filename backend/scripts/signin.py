"""Sign the API scripts in: every data call acts as a user, inside that user's workspace.

E2E_EMAIL + E2E_PASSWORD   use that account, created on first use (e.g. so ui_check.py sees what
                           e2e_check.py uploaded, or for EVAL_RESCORE, which re-scores the
                           documents an earlier evaluation run left in its workspace)
otherwise                  sign up a throwaway account (script-<random>@example.test), so each
                           run starts in its own empty workspace, whatever else the database holds
"""
import os
import secrets

import httpx


def sign_in(c: httpx.Client, api: str, key: dict) -> dict:
    """Headers (API key + session) for the account; prints which account is used."""
    email, password = os.environ.get("E2E_EMAIL"), os.environ.get("E2E_PASSWORD")
    if email and password:
        r = c.post(f"{api}/auth/login", headers=key, json={"email": email, "password": password})
        if r.status_code == 401:  # no such account yet (a wrong password gets 409 below)
            r = c.post(f"{api}/auth/signup", headers=key, json={"email": email, "password": password})
    else:
        email = f"script-{secrets.token_hex(5)}@example.test"
        r = c.post(f"{api}/auth/signup", headers=key, json={"email": email, "password": secrets.token_urlsafe(18)})
    if r.status_code not in (200, 201):
        raise SystemExit(f"Could not sign in as {email}: {r.status_code} {r.text[:200]}")
    print(f"Signed in as {email}, workspace {r.json()['workspace']['name']!r}", flush=True)
    return {**key, "Authorization": f"Bearer {r.json()['token']}"}
