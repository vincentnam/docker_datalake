"""Airflow auth manager of the datalake : login through the Flask API, teams = shared groups.

Multi-team needs an auth manager that knows the teams (is_authorized_team, _get_teams) :
the FAB one does not. This one keeps the role model of the Simple auth manager of
Airflow (VIEWER < USER < OP < ADMIN, user + role + teams in the JWT) and replaces its
user store : Flask checks the user and returns their groups.

    [core] auth_manager = datalake_auth_manager.DatalakeAuthManager

Two ways to log in, both answered by Flask with the identity and the groups of the user :
- local Keystone account : the login form posts username and password to Flask ;
- SSO (Keycloak, when the federation is on) : the login page shows one button per identity
  provider of Flask ; after the Keycloak login, Flask gives the browser a one-time ticket
  (in the URL fragment of /sso) that this auth manager exchanges with Flask. The groups are
  then the Keycloak groups of the user.

- AIRFLOW_ADMIN (local Keystone account only) : ADMIN, every team.
- member of at least one group SHARED_GROUP_PREFIX* that is a team of this Airflow : OP,
  teams = these groups.
- anyone else : refused.
The teams are written in the JWT : a group change applies at the next login.
"""

import html
import logging
import os
from urllib.parse import parse_qs, urlencode, urlsplit

import requests
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool

from airflow.api_fastapi.app import AUTH_MANAGER_FASTAPI_APP_PREFIX, get_cookie_path
from airflow.api_fastapi.auth.managers.base_auth_manager import COOKIE_NAME_JWT_TOKEN, BaseAuthManager
from airflow.api_fastapi.auth.managers.simple.simple_auth_manager import SimpleAuthManager
from airflow.api_fastapi.auth.managers.simple.user import SimpleAuthManagerUser
from airflow.api_fastapi.core_api.security import is_safe_url
from airflow.configuration import conf
from airflow.models.team import Team

log = logging.getLogger(__name__)

REQUEST_TIMEOUT = 10

STYLE = """<style>
  body { font-family: sans-serif; background: #f4f5f7; display: flex; justify-content: center; padding: 10vh 16px; margin: 0; }
  form { background: #fff; padding: 32px; border-radius: 8px; width: 100%; max-width: 320px; box-shadow: 0 1px 4px rgba(0,0,0,.15); }
  h1 { font-size: 1.3em; margin: 0 0 20px; }
  label { display: block; margin-top: 12px; font-size: .9em; }
  input { width: 100%; box-sizing: border-box; padding: 8px; margin-top: 4px; }
  button { margin-top: 20px; width: 100%; padding: 10px; cursor: pointer; }
  p.error { color: #b00020; font-size: .9em; }
  p.or { text-align: center; color: #666; font-size: .9em; margin: 16px 0 0; }
  a.sso { display: block; text-align: center; margin-top: 12px; padding: 10px; border: 1px solid #888; border-radius: 4px; color: inherit; text-decoration: none; }
</style>"""

PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Airflow login</title>
{style}
</head>
<body>
{body}
</body>
</html>
"""

LOGIN_FORM = """<form method="post" action="{action}">
  <h1>Airflow</h1>
  {error}
  <label>Username <input name="username" autocomplete="username" required autofocus></label>
  <label>Password <input name="password" type="password" autocomplete="current-password" required></label>
  <button type="submit">Log in</button>
  {sso}
</form>"""

# Receives the SSO ticket of Flask in the URL fragment (never sent to a server nor written in the
# access logs, like the login page of JupyterHub) and posts it to /sso, query string (next) kept.
SSO_FORM = """<form id="sso" method="post">
  <h1>Airflow</h1>
  <p id="message">Logging in...</p>
  <input type="hidden" name="flask_ticket" id="ticket">
  <a id="back" href="login" hidden>Back to the login page</a>
</form>
<script>
  const fragment = new URLSearchParams(window.location.hash.slice(1));
  window.history.replaceState(null, "", window.location.pathname + window.location.search);
  const ticket = fragment.get("flask_ticket");
  if (ticket) {
    document.getElementById("ticket").value = ticket;
    document.getElementById("sso").submit();
  } else {
    const message = document.getElementById("message");
    message.className = "error";
    message.textContent = fragment.get("sso_error") || "SSO login failed.";
    document.getElementById("back").hidden = false;
  }
</script>"""


def _flask_url():
    return os.environ.get("DATALAKE_FLASK_URL", "http://flask-app:5000").rstrip("/")


def _page(body):
    return PAGE.format(style=STYLE, body=body)


def _login_page(next_url=None, error="", sso=""):
    # Explicit action : this page is also shown by /sso after a refused ticket
    action = "login" + (f"?{urlencode({'next': next_url})}" if next_url else "")
    message = f'<p class="error">{html.escape(error)}</p>' if error else ""
    return _page(LOGIN_FORM.format(action=html.escape(action), error=message, sso=sso))


def _airflow_path(next_url):
    """next_url as a path under the base path of Airflow : the only SSO return accepted by Flask."""
    base_path = urlsplit(conf.get("api", "base_url", fallback="/")).path.rstrip("/") + "/"
    parts = urlsplit(next_url or "")
    path = parts.path + (f"?{parts.query}" if parts.query else "")
    return path if path.startswith(base_path) else base_path


def _sso_buttons(next_url):
    """SSO buttons of the login page : one per identity provider offered by Flask, none without federation."""
    try:
        response = requests.get(f"{_flask_url()}/auth/config", timeout=REQUEST_TIMEOUT)
        response.raise_for_status()
        sso_configuration = response.json()
    except (requests.RequestException, ValueError) as exception:
        log.warning("Could not read the SSO configuration of Flask: %s", type(exception).__name__)
        return ""
    if not sso_configuration.get("sso_enabled"):
        return ""

    # login_url is a public path of Flask (/api/auth/login?idp=...), followed by the browser
    query = urlencode({"client": "airflow", "next": _airflow_path(next_url)})
    buttons = []
    for identity_provider in sso_configuration.get("idps", []):
        login_url = identity_provider.get("login_url")
        if not login_url:
            continue
        label = identity_provider.get("description") or identity_provider.get("id") or "SSO"
        buttons.append(
            f'<a class="sso" href="{html.escape(login_url + "&" + query)}">Log in with {html.escape(label)}</a>'
        )
    if not buttons:
        return ""
    return '<p class="or">or</p>\n  ' + "\n  ".join(buttons)


def _ask_flask(route, body):
    """POST to the Flask API : its JSON answer, None when Flask refuses or cannot be reached."""
    try:
        response = requests.post(f"{_flask_url()}{route}", json=body, timeout=REQUEST_TIMEOUT)
    except requests.RequestException as exception:
        log.error("Flask authentication service unavailable: %s", type(exception).__name__)
        return None
    if response.status_code != 200:
        log.warning("Flask refused %s: HTTP %s", route, response.status_code)
        return None
    try:
        return response.json()
    except ValueError:
        log.error("Flask returned an invalid authentication response")
        return None


def _user_from_flask(payload):
    """Build the Airflow user from the identity and the groups returned by Flask."""
    if payload is None:
        return None
    try:
        authenticated_username = payload["user"]["username"]
        groups = payload["user"].get("groups") or []
        source = payload["user"].get("source", "")
    except (KeyError, TypeError, AttributeError):
        log.error("Flask returned an invalid authentication response")
        return None
    if not payload.get("authenticated") or not authenticated_username:
        return None

    # Teams = the shared groups of the user that are teams of this Airflow (a new group becomes a team at the next -r)
    prefix = os.environ.get("SHARED_GROUP_PREFIX", "airflow-")
    existing_teams = Team.get_all_team_names()
    teams = sorted(
        group for group in groups if isinstance(group, str) and group.startswith(prefix) and group in existing_teams
    )
    # Admin = the local Keystone account AIRFLOW_ADMIN only : a federated user with the same name is not admin
    if source == "keystone_local" and authenticated_username == os.environ.get("AIRFLOW_ADMIN", ""):
        role = "ADMIN"
    elif teams:
        role = "OP"
    else:
        log.warning("%s is in no team of Airflow (groups %s*), access refused", authenticated_username, prefix)
        return None
    return SimpleAuthManagerUser(username=authenticated_username, role=role, teams=teams)


def _authenticate(username, password):
    """Local Keystone account : Flask checks the password and returns the Keystone groups."""
    if not username or not password:
        return None
    return _user_from_flask(_ask_flask("/auth/airflow/local", {"username": username, "password": password}))


def _redeem_ticket(ticket):
    """SSO : Flask consumes the one-time ticket and returns the identity and the Keycloak groups."""
    if not ticket or len(ticket) > 512:
        return None
    return _user_from_flask(_ask_flask("/auth/airflow/ticket", {"ticket": ticket}))


class DatalakeAuthManager(SimpleAuthManager):
    """Simple auth manager without its user file : the users come from Flask."""

    def init(self) -> None:
        # Only the checks of the base class : the Simple auth manager would create its password file here
        BaseAuthManager.init(self)

    def get_url_login(self, **kwargs) -> str:
        login_url = AUTH_MANAGER_FASTAPI_APP_PREFIX + "/login"
        next_url = kwargs.get("next_url")
        if next_url:
            return f"{login_url}?{urlencode({'next': next_url})}"
        return login_url

    def _get_teams(self) -> set[str]:
        # The teams are the shared groups of Keystone. The deployment declares one bundle per group
        # and creates the teams in the database from it (airflow teams sync) : both lists are the same.
        return Team.get_all_team_names()

    # Global connections, variables and pools (no team) serve the shared DAGs :
    # a team can read them, only the admin changes them.
    def is_authorized_connection(self, *, method, user, details=None) -> bool:
        if method != "GET" and not (details and details.team_name) and not self._is_admin(user):
            return False
        return super().is_authorized_connection(method=method, user=user, details=details)

    def is_authorized_variable(self, *, method, user, details=None) -> bool:
        if method != "GET" and not (details and details.team_name) and not self._is_admin(user):
            return False
        return super().is_authorized_variable(method=method, user=user, details=details)

    def is_authorized_pool(self, *, method, user, details=None) -> bool:
        if method != "GET" and not (details and details.team_name) and not self._is_admin(user):
            return False
        return super().is_authorized_pool(method=method, user=user, details=details)

    def get_fastapi_app(self) -> FastAPI | None:
        app = FastAPI(
            title="Datalake auth manager",
            description="Login of Airflow, the users are checked by the Flask API of the datalake.",
        )

        def logged_in(request, user, next_url):
            # Same cookie as the Simple auth manager : the Airflow UI reads the JWT from it
            fallback_url = conf.get("api", "base_url", fallback="/")
            redirect_url = next_url if next_url and is_safe_url(next_url, request=request) else fallback_url
            response = RedirectResponse(url=redirect_url, status_code=303)
            secure = request.base_url.scheme == "https" or bool(conf.get("api", "ssl_cert", fallback=""))
            response.set_cookie(
                COOKIE_NAME_JWT_TOKEN,
                self.generate_jwt(user),
                path=get_cookie_path(),
                secure=secure,
                httponly=True,
                samesite="lax",
            )
            return response

        @app.get("/login", response_class=HTMLResponse, include_in_schema=False)
        def login_form(request: Request):
            next_url = request.query_params.get("next")
            return HTMLResponse(_login_page(next_url, sso=_sso_buttons(next_url)))

        @app.post("/login", include_in_schema=False)
        async def login(request: Request):
            form = parse_qs((await request.body()).decode())
            username = (form.get("username") or [""])[0].strip()
            password = (form.get("password") or [""])[0]
            next_url = request.query_params.get("next")
            user = await run_in_threadpool(_authenticate, username, password)
            if user is None:
                sso = await run_in_threadpool(_sso_buttons, next_url)
                error = "Wrong username or password, or no team in Airflow."
                return HTMLResponse(_login_page(next_url, error=error, sso=sso), status_code=401)
            return logged_in(request, user, next_url)

        @app.get("/sso", response_class=HTMLResponse, include_in_schema=False)
        def sso_form():
            return HTMLResponse(_page(SSO_FORM))

        @app.post("/sso", include_in_schema=False)
        async def sso(request: Request):
            form = parse_qs((await request.body()).decode())
            ticket = (form.get("flask_ticket") or [""])[0]
            next_url = request.query_params.get("next")
            user = await run_in_threadpool(_redeem_ticket, ticket)
            if user is None:
                sso_buttons = await run_in_threadpool(_sso_buttons, next_url)
                error = "SSO login refused : expired ticket, or no team in Airflow."
                return HTMLResponse(_login_page(next_url, error=error, sso=sso_buttons), status_code=401)
            return logged_in(request, user, next_url)

        @app.post("/token", include_in_schema=False)
        async def token(request: Request):
            """JWT for the REST API : POST {"username": ..., "password": ...} (local Keystone account)."""
            try:
                body = await request.json()
                username = str(body.get("username", "")).strip()
                password = str(body.get("password", ""))
            except (ValueError, AttributeError):
                return JSONResponse({"detail": "JSON body with username and password expected"}, status_code=400)
            user = await run_in_threadpool(_authenticate, username, password)
            if user is None:
                return JSONResponse({"detail": "Invalid credentials"}, status_code=401)
            return JSONResponse({"access_token": self.generate_jwt(user)}, status_code=201)

        return app
