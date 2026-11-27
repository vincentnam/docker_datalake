"""Connecteur d'authentification entre Flask et Airflow."""

import os

import requests
from flask import Blueprint, current_app, jsonify, request

from . import AuthenticationBackendError, AuthenticationRejected, get_auth


airflow_auth_blueprint = Blueprint("airflow_auth", __name__)


def _list_user_groups(user_id, keystone_token):
    """Liste les groupes Keystone du user avec son propre token."""
    # Un user a toujours le droit de lister ses propres groupes : pas besoin
    # de compte de service.
    keystone_url = os.getenv("KEYSTONE_URL", "http://keystone:5000/v3")
    response = requests.get(
        f"{keystone_url.rstrip('/')}/users/{user_id}/groups",
        headers={"X-Auth-Token": keystone_token},
        timeout=10,
    )
    response.raise_for_status()
    return [group["name"] for group in response.json().get("groups", [])]


@airflow_auth_blueprint.route("/auth/airflow/local", methods=["POST"])
def airflow_local_login():
    """Authentifie un compte Keystone local et retourne ses groupes à Airflow."""
    request_payload = request.get_json(silent=True) or {}
    username = request_payload.get("username")
    password = request_payload.get("password")

    if not isinstance(username, str) or not username.strip():
        return jsonify({"error": "Invalid credentials"}), 401
    if not isinstance(password, str) or not password:
        return jsonify({"error": "Invalid credentials"}), 401
    if len(username) > 255 or len(password) > 4096:
        return jsonify({"error": "Invalid credentials"}), 401

    username = username.strip()

    # Airflow ne connaît ni Keystone ni ses groupes : Flask vérifie le mot de
    # passe et donne les groupes, Airflow décide ensuite de l'accès.
    try:
        authentication_backend = os.getenv(
            "AUTHENTICATION_BACKEND",
            "openstack",
        )
        authenticated_user = get_auth(
            authentication_backend
        ).authenticate_credentials(username, password)
        groups = _list_user_groups(
            authenticated_user["id"],
            authenticated_user["access_token"],
        )
    except AuthenticationRejected:
        return jsonify({"error": "Invalid credentials"}), 401
    except (AuthenticationBackendError, requests.RequestException) as exception:
        current_app.logger.warning(
            "Airflow local authentication failed for user %s: %s",
            username,
            type(exception).__name__,
        )
        return jsonify({"error": "Authentication service unavailable"}), 503
    except Exception as exception:
        current_app.logger.exception(
            "Unexpected Airflow authentication error for user %s: %s",
            username,
            type(exception).__name__,
        )
        return jsonify({"error": "Authentication service unavailable"}), 503

    # On retourne uniquement l'identité et les groupes, jamais le token
    # Keystone ni le mot de passe.
    return jsonify({
        "authenticated": True,
        "user": {
            "id": authenticated_user["id"],
            "username": authenticated_user["username"],
            "source": "keystone_local",
            "groups": groups,
        },
    }), 200
