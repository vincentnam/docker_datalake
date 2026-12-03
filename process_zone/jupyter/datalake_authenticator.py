"""JupyterHub authenticator delegating local login to Flask."""

import json
import re

from jupyterhub.auth import Authenticator
from tornado.httpclient import AsyncHTTPClient, HTTPClientError, HTTPRequest
from traitlets import Float, Unicode


# Groups that can be environments (names of the Keystone projects of the environments), 63 max : name of a label
ENVIRONMENT_NAME = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
ENVIRONMENT_LABEL_PREFIX = "env.datalake/"


def environment_labels_hook(spawner, pod):
    """KubeSpawner.modify_pod_hook (Kubernetes only) : label env.datalake/<environment> = member on the notebook pod,
    one per group of the user (groups of their last login, c.Authenticator.manage_groups).

    The NetworkPolicy of an environment (namespace of its apps, written by Flask) lets in the notebooks with its label.
    The label is fixed when the server starts : a new group applies at the next login and server start.
    Only the hub may set these labels (admission policy environment-labels).
    """
    labels = {
        key: value
        for key, value in (pod.metadata.labels or {}).items()
        if not key.startswith(ENVIRONMENT_LABEL_PREFIX)
    }
    for group in spawner.user.groups:
        if ENVIRONMENT_NAME.match(group.name) and len(group.name) <= 63:
            labels[ENVIRONMENT_LABEL_PREFIX + group.name] = "member"
    pod.metadata.labels = labels
    return pod


class FlaskLocalAuthenticator(Authenticator):
    """Authenticate local or federated Keystone identities through Flask."""

    flask_base_url = Unicode(
        "http://flask-app:5000",
        config=True,
        help="Internal URL of the Flask API.",
    )
    request_timeout = Float(
        10.0,
        config=True,
        help="Timeout, in seconds, for the Flask authentication request.",
    )

    async def authenticate(self, handler, data):
        ticket = data.get("flask_ticket") or ""
        if ticket:
            endpoint = "/auth/jupyter/ticket"
            request_body = {"ticket": ticket}
            login_label = "federated SSO ticket"
            username = None
        else:
            username = (data.get("username") or "").strip()
            password = data.get("password") or ""
            if not username or not password:
                return None
            endpoint = "/auth/jupyter/local"
            request_body = {"username": username, "password": password}
            login_label = f"local Keystone login for user {username}"

        request = HTTPRequest(
            url=f"{self.flask_base_url.rstrip('/')}{endpoint}",
            method="POST",
            headers={
                "Accept": "application/json",
                "Content-Type": "application/json",
            },
            body=json.dumps(request_body),
            connect_timeout=self.request_timeout,
            request_timeout=self.request_timeout,
        )

        try:
            response = await AsyncHTTPClient().fetch(request)
        except HTTPClientError as exc:
            if exc.code == 401:
                self.log.warning("Flask rejected %s", login_label)
            else:
                self.log.error(
                    "Flask authentication request failed for %s: HTTP %s",
                    login_label,
                    exc.code,
                )
            return None
        except Exception as exc:
            self.log.error(
                "Flask authentication service unavailable for %s: %s",
                login_label,
                type(exc).__name__,
            )
            return None

        try:
            payload = json.loads(response.body.decode("utf-8"))
            user = payload["user"]
            authenticated_username = user["username"]
            user_id = user["id"]
            groups = user.get("groups") or []
        except (KeyError, TypeError, ValueError, UnicodeDecodeError, AttributeError):
            self.log.error("Flask returned an invalid authentication response")
            return None

        if not payload.get("authenticated") or not authenticated_username or not user_id:
            return None

        # Groups kept by JupyterHub only with c.Authenticator.manage_groups = True (Kubernetes) : only the names that can
        # be environments, read by environment_labels_hook
        groups = [
            group for group in groups
            if isinstance(group, str) and ENVIRONMENT_NAME.match(group) and len(group) <= 63
        ] if isinstance(groups, list) else []
        return {"name": authenticated_username, "groups": groups}
