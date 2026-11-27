"""Airflow auth manager of the datalake : login through the Flask API, teams = shared groups.

Multi-team needs an auth manager that knows the teams (is_authorized_team, _get_teams) :
the FAB one does not. This one keeps the role model of the Simple auth manager of
Airflow (VIEWER < USER < OP < ADMIN, user + role + teams in the JWT) and replaces its
user store : Flask checks the password and returns the Keystone groups of the user.

    [core] auth_manager = datalake_auth_manager.DatalakeAuthManager

- AIRFLOW_ADMIN : ADMIN, every team.
- member of at least one group SHARED_GROUP_PREFIX* : OP, teams = these groups.
- anyone else : refused.
The teams are written in the JWT : a group change applies at the next login.
"""

import logging
import os
from urllib.parse import parse_qs, urlencode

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

LOGIN_PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Airflow login</title>
<style>
  body {{ font-family: sans-serif; background: #f4f5f7; display: flex; justify-content: center; padding: 10vh 16px; margin: 0; }}
  form {{ background: #fff; padding: 32px; border-radius: 8px; width: 100%; max-width: 320px; box-shadow: 0 1px 4px rgba(0,0,0,.15); }}
  h1 {{ font-size: 1.3em; margin: 0 0 20px; }}
  label {{ display: block; margin-top: 12px; font-size: .9em; }}
  input {{ width: 100%; box-sizing: border-box; padding: 8px; margin-top: 4px; }}
  button {{ margin-top: 20px; width: 100%; padding: 10px; cursor: pointer; }}
  p {{ color: #b00020; font-size: .9em; }}
</style>
</head>
<body>
<form method="post">
  <h1>Airflow</h1>
  {error}
  <label>Username <input name="username" autocomplete="username" required autofocus></label>
  <label>Password <input name="password" type="password" autocomplete="current-password" required></label>
  <button type="submit">Log in</button>
</form>
</body>
</html>
"""


def _login_page(error=False):
    message = "<p>Wrong username or password, or no team in Airflow.</p>" if error else ""
    return LOGIN_PAGE.format(error=message)


def _authenticate(username, password):
    """Ask Flask to check the password, then build the Airflow user from the groups."""
    if not username or not password:
        return None

    flask_url = os.environ.get("DATALAKE_FLASK_URL", "http://flask-app:5000")
    try:
        response = requests.post(
            f"{flask_url.rstrip('/')}/auth/airflow/local",
            json={"username": username, "password": password},
            timeout=REQUEST_TIMEOUT,
        )
    except requests.RequestException as exception:
        log.error("Flask authentication service unavailable: %s", type(exception).__name__)
        return None
    if response.status_code != 200:
        log.warning("Flask refused the login of %s: HTTP %s", username, response.status_code)
        return None

    try:
        payload = response.json()
        authenticated_username = payload["user"]["username"]
        groups = payload["user"].get("groups", [])
    except (KeyError, TypeError, ValueError):
        log.error("Flask returned an invalid authentication response")
        return None
    if not payload.get("authenticated") or not authenticated_username:
        return None

    prefix = os.environ.get("SHARED_GROUP_PREFIX", "projet-")
    teams = sorted(group for group in groups if group.startswith(prefix))
    if authenticated_username == os.environ.get("AIRFLOW_ADMIN", ""):
        role = "ADMIN"
    elif teams:
        role = "OP"
    else:
        log.warning("%s is in no group %s*, Airflow access refused", authenticated_username, prefix)
        return None
    return SimpleAuthManagerUser(username=authenticated_username, role=role, teams=teams)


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
            description="Login of Airflow, the password is checked by the Flask API of the datalake.",
        )

        @app.get("/login", response_class=HTMLResponse, include_in_schema=False)
        def login_form():
            return HTMLResponse(_login_page())

        @app.post("/login", include_in_schema=False)
        async def login(request: Request):
            form = parse_qs((await request.body()).decode())
            username = (form.get("username") or [""])[0].strip()
            password = (form.get("password") or [""])[0]
            user = await run_in_threadpool(_authenticate, username, password)
            if user is None:
                return HTMLResponse(_login_page(error=True), status_code=401)

            # Same cookie as the Simple auth manager : the Airflow UI reads the JWT from it
            next_url = request.query_params.get("next")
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

        @app.post("/token", include_in_schema=False)
        async def token(request: Request):
            """JWT for the REST API : POST {"username": ..., "password": ...}."""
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
