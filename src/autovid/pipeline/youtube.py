"""YouTube Data API v3: OAuth connect (per project) + resumable upload."""
from __future__ import annotations

import json
import os
import random
import time
from pathlib import Path

from google.auth.exceptions import RefreshError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import Flow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload

from ..config import OAUTH_REDIRECT_URI

os.environ.setdefault("OAUTHLIB_RELAX_TOKEN_SCOPE", "1")
os.environ.setdefault("OAUTHLIB_INSECURE_TRANSPORT", "1")  # redirect is http://localhost

SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.readonly",
]


class YouTubeAuthError(RuntimeError):
    pass


def _flow(client_config: dict, state: str | None = None) -> Flow:
    # PKCE off: the redirect lands in a fresh Streamlit session, so a verifier
    # generated before the redirect would be lost.
    return Flow.from_client_config(client_config, scopes=SCOPES, redirect_uri=OAUTH_REDIRECT_URI,
                                   state=state, autogenerate_code_verifier=False)


def authorization_url(client_config: dict, state: str) -> str:
    url, _ = _flow(client_config, state).authorization_url(
        access_type="offline", prompt="consent", include_granted_scopes="true", state=state)
    return url


def exchange_code(client_config: dict, code: str) -> tuple[str, str]:
    """Returns (credentials_json, channel_title)."""
    flow = _flow(client_config)
    flow.fetch_token(code=code)
    creds = flow.credentials
    if not creds.refresh_token:
        raise YouTubeAuthError("Google returned no refresh token. Remove the app at "
                               "myaccount.google.com/permissions and connect again.")
    return creds.to_json(), channel_title(creds)


FRIENDLY_ERRORS = {
    "authenticatedUserAccountSuspended": "This YouTube channel is suspended by YouTube. Pick a different channel.",
    "authenticatedUserAccountClosed": "This YouTube channel was closed. Pick a different channel.",
    "youtubeSignupRequired": "This Google account has no YouTube channel yet. Create one on youtube.com first.",
}


def channel_title(creds: Credentials) -> str:
    yt = build("youtube", "v3", credentials=creds, cache_discovery=False)
    try:
        items = yt.channels().list(part="snippet", mine=True).execute().get("items", [])
    except HttpError as exc:
        try:
            reason = json.loads(exc.content)["error"]["errors"][0]["reason"]
        except Exception:
            reason = ""
        if reason in FRIENDLY_ERRORS:
            raise YouTubeAuthError(FRIENDLY_ERRORS[reason]) from exc
        raise
    return items[0]["snippet"]["title"] if items else "(no channel on this Google account)"


def load_credentials(token_json: str) -> tuple[Credentials, str | None]:
    """Returns credentials and, if they were refreshed, the new JSON to persist."""
    if not token_json:
        raise YouTubeAuthError("YouTube is not connected for this project.")
    creds = Credentials.from_authorized_user_info(json.loads(token_json), SCOPES)
    if creds.valid:
        return creds, None
    try:
        creds.refresh(Request())
    except RefreshError as exc:
        raise YouTubeAuthError(
            "YouTube authorization expired or was revoked — reconnect the channel in the dashboard. "
            "(If this happens every 7 days, publish your OAuth app to 'In production'; see README.)"
        ) from exc
    return creds, creds.to_json()


def upload_video(
    creds: Credentials, file: Path, title: str, description: str, tags: list[str],
    category_id: str = "24", privacy: str = "private", log=print,
    publish_at: str | None = None, notify_subscribers: bool = True,
) -> str:
    """publish_at: RFC 3339 UTC time. YouTube keeps the video private and publishes it then."""
    yt = build("youtube", "v3", credentials=creds, cache_discovery=False)
    body = {
        "snippet": {"title": title, "description": description, "tags": tags, "categoryId": category_id},
        "status": {
            "privacyStatus": privacy,
            "selfDeclaredMadeForKids": False,
            # Disclose AI-generated realistic media, as YouTube policy requires.
            "containsSyntheticMedia": True,
        },
    }
    if publish_at:
        body["status"]["privacyStatus"] = "private"  # required by YouTube for scheduled release
        body["status"]["publishAt"] = publish_at
    media = MediaFileUpload(str(file), mimetype="video/mp4", chunksize=8 * 1024 * 1024, resumable=True)
    request = yt.videos().insert(part="snippet,status", body=body, media_body=media,
                                 notifySubscribers=notify_subscribers)

    response, retries = None, 0
    while response is None:
        try:
            status, response = request.next_chunk()
            if status:
                log(f"Upload {int(status.progress() * 100)}%")
        except HttpError as exc:
            if exc.resp.status in (500, 502, 503, 504) and retries < 8:
                retries += 1
                time.sleep(min(2 ** retries, 64) + random.random())
                continue
            reason = ""
            try:
                reason = json.loads(exc.content)["error"]["errors"][0]["reason"]
            except Exception:
                pass
            if reason in ("quotaExceeded", "uploadLimitExceeded"):
                raise RuntimeError(f"YouTube {reason}: daily limit reached, will retry later") from exc
            raise
    return response["id"]
