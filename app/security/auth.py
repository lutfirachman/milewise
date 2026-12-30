"""Google OAuth 2.0 / OIDC auth, HMAC cookies, allowlist, and Origin CSRF guards."""

from __future__ import annotations

import secrets
from typing import Literal
from urllib.parse import urlparse

import httpx
from fastapi import HTTPException, Request, Response, status
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from pydantic import BaseModel

from app.config import Settings

SESSION_COOKIE_NAME = "milewise_session"
OAUTH_STATE_COOKIE_NAME = "milewise_oauth_state"
SESSION_MAX_AGE_SECONDS = 86_400
OAUTH_STATE_MAX_AGE_SECONDS = 600

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"

_EPHEMERAL_DEV_SECRET = secrets.token_urlsafe(32)


class AuthenticatedUser(BaseModel):
  """Authenticated session identity scoped cleanly across storage and ADK."""

  user_id: str
  email: str
  name: str
  auth_mode: Literal["google_oauth", "dev_local"]


def _signing_secret(settings: Settings) -> str:
  """Return session HMAC signing key (fail-closed in production)."""
  secret = settings.milewise_session_secret.strip()
  if len(secret) >= 16:
    return secret
  if settings.app_env == "production":
    raise ValueError("MILEWISE_SESSION_SECRET must be set (>=16 chars) in production.")
  return _EPHEMERAL_DEV_SECRET


def _serializer(settings: Settings, *, salt: str) -> URLSafeTimedSerializer:
  """Create typed URLSafeTimedSerializer for cookies."""
  return URLSafeTimedSerializer(_signing_secret(settings), salt=salt)


def is_email_authorized(email: str, settings: Settings) -> bool:
  """Check optional email and domain allowlists against normalized user email."""
  normalized = email.strip().lower()
  if "@" not in normalized:
    return False
  allowed_emails = settings.allowed_email_set
  allowed_domains = settings.allowed_domain_set
  if not allowed_emails and not allowed_domains:
    return True
  domain = normalized.rsplit("@", 1)[1]
  return normalized in allowed_emails or domain in allowed_domains


def sign_session_cookie(user: AuthenticatedUser, settings: Settings) -> str:
  """Serialize and HMAC-sign an AuthenticatedUser payload."""
  return _serializer(settings, salt="milewise-session-v1").dumps(user.model_dump(mode="json"))


def verify_session_cookie(token: str, settings: Settings) -> AuthenticatedUser | None:
  """Verify and deserialize session cookie; return None when invalid or expired."""
  if not token:
    return None
  try:
    raw = _serializer(settings, salt="milewise-session-v1").loads(
        token, max_age=SESSION_MAX_AGE_SECONDS
    )
    user = AuthenticatedUser.model_validate(raw)
  except (BadSignature, SignatureExpired, ValueError):
    return None
  if settings.app_env == "production" and user.auth_mode != "google_oauth":
    return None
  if not is_email_authorized(user.email, settings):
    return None
  return user


def set_session_cookie(
    response: Response,
    user: AuthenticatedUser,
    settings: Settings,
) -> None:
  """Attach signed HttpOnly SameSite=Lax session cookie to response."""
  response.set_cookie(
      key=SESSION_COOKIE_NAME,
      value=sign_session_cookie(user, settings),
      max_age=SESSION_MAX_AGE_SECONDS,
      httponly=True,
      samesite="lax",
      secure=settings.public_base_url.startswith("https://"),
      path="/",
  )


def clear_session_cookie(response: Response, settings: Settings) -> None:
  """Expire session cookie on logout."""
  response.delete_cookie(
      key=SESSION_COOKIE_NAME,
      path="/",
      httponly=True,
      samesite="lax",
      secure=settings.public_base_url.startswith("https://"),
  )


def sign_oauth_state(state: str, nonce: str, settings: Settings) -> str:
  """HMAC-sign short-lived OAuth CSRF state and nonce."""
  return _serializer(settings, salt="milewise-oauth-state-v1").dumps(
      {"state": state, "nonce": nonce}
  )


def verify_oauth_state(token: str, returned_state: str, settings: Settings) -> bool:
  """Verify signed OAuth state cookie matches query parameter state."""
  if not token or not returned_state:
    return False
  try:
    data = _serializer(settings, salt="milewise-oauth-state-v1").loads(
        token, max_age=OAUTH_STATE_MAX_AGE_SECONDS
    )
  except (BadSignature, SignatureExpired):
    return False
  expected_state = str(data.get("state", ""))
  return bool(expected_state) and secrets.compare_digest(expected_state, returned_state)


def build_google_authorize_url(settings: Settings) -> tuple[str, str, str]:
  """Build Google OAuth 2.0 Authorization URL alongside random state and nonce."""
  if not settings.google_oauth_client_id:
    raise HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="Google OAuth client ID is not configured.",
    )
  state = secrets.token_urlsafe(24)
  nonce = secrets.token_urlsafe(24)
  redirect_uri = f"{settings.public_base_url.rstrip('/')}/auth/callback"
  query = httpx.QueryParams(
      {
          "client_id": settings.google_oauth_client_id,
          "redirect_uri": redirect_uri,
          "response_type": "code",
          "scope": "openid email profile",
          "state": state,
          "nonce": nonce,
          "prompt": "select_account",
      }
  )
  return f"{GOOGLE_AUTH_URL}?{query}", state, nonce


async def exchange_google_code(
    *,
    code: str,
    settings: Settings,
    http_client: httpx.AsyncClient | None = None,
) -> AuthenticatedUser:
  """Exchange Google OAuth authorization code for verified user identity."""
  if not settings.google_oauth_client_id or not settings.google_oauth_secret:
    raise HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="Google OAuth credentials are not configured.",
    )
  redirect_uri = f"{settings.public_base_url.rstrip('/')}/auth/callback"

  async def _run(client: httpx.AsyncClient) -> dict[str, object]:
    token_resp = await client.post(
        GOOGLE_TOKEN_URL,
        data={
            "code": code,
            "client_id": settings.google_oauth_client_id,
            "client_secret": settings.google_oauth_secret,
            "redirect_uri": redirect_uri,
            "grant_type": "authorization_code",
        },
        timeout=10.0,
    )
    if token_resp.status_code != 200:
      raise HTTPException(
          status_code=status.HTTP_401_UNAUTHORIZED,
          detail="Google OAuth token exchange failed.",
      )
    token_data = token_resp.json()
    access_token = str(token_data.get("access_token", ""))
    if not access_token:
      raise HTTPException(
          status_code=status.HTTP_401_UNAUTHORIZED,
          detail="OAuth provider response missing access_token.",
      )
    info_resp = await client.get(
        GOOGLE_USERINFO_URL,
        headers={"Authorization": f"Bearer {access_token}"},
        timeout=10.0,
    )
    if info_resp.status_code != 200:
      raise HTTPException(
          status_code=status.HTTP_401_UNAUTHORIZED,
          detail="Failed to fetch verified user profile from OAuth provider.",
      )
    return dict(info_resp.json())

  if http_client is not None:
    profile = await _run(http_client)
  else:
    async with httpx.AsyncClient() as owned_client:
      profile = await _run(owned_client)

  email = str(profile.get("email", "")).strip().lower()
  sub = str(profile.get("sub", "")).strip()
  name = str(profile.get("name") or email or "MileWise User").strip()
  email_verified = bool(profile.get("email_verified", False))
  if not email or not sub or not email_verified:
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="Verified Google email and subject are required.",
    )
  if not is_email_authorized(email, settings):
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="Email address or domain is not authorized for this MileWise deployment.",
    )
  return AuthenticatedUser(
      user_id=f"google_{sub}",
      email=email,
      name=name,
      auth_mode="google_oauth",
  )


def require_authenticated_user(request: Request, settings: Settings) -> AuthenticatedUser:
  """Require valid signed session cookie; never silently fall back to anonymous."""
  token = request.cookies.get(SESSION_COOKIE_NAME, "")
  user = verify_session_cookie(token, settings)
  if user is None:
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Authentication required.",
    )
  return user


def _origin_pair(raw_url: str) -> tuple[str, str]:
  """Extract normalized (scheme, netloc) pair from an Origin or URL."""
  parsed = urlparse(raw_url.strip())
  return parsed.scheme.lower(), parsed.netloc.lower()


def verify_origin_or_referer(request: Request, settings: Settings) -> None:
  """Block cross-origin CSRF POST/PUT/PATCH/DELETE requests against public_base_url."""
  if request.method in {"GET", "HEAD", "OPTIONS"}:
    return

  expected = _origin_pair(settings.public_base_url)
  req_host = (request.headers.get("host") or "").lower()
  req_scheme = request.url.scheme.lower()
  allowed_pairs = {expected}
  # Allow ephemeral localhost test server ports in non-production runs.
  if settings.app_env != "production" and req_host.startswith(("127.0.0.1", "localhost")):
    allowed_pairs.add((req_scheme, req_host))

  origin = request.headers.get("origin")
  if origin:
    if _origin_pair(origin) not in allowed_pairs:
      raise HTTPException(
          status_code=status.HTTP_403_FORBIDDEN,
          detail="Origin header rejected by CSRF policy.",
      )
    return

  referer = request.headers.get("referer")
  if referer:
    if _origin_pair(referer) not in allowed_pairs:
      raise HTTPException(
          status_code=status.HTTP_403_FORBIDDEN,
          detail="Referer header rejected by CSRF policy.",
      )
    return

  if settings.app_env == "production":
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="Origin or Referer header required for state-changing requests.",
    )
