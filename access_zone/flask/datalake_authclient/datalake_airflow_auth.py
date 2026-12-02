"""Connecteur d'authentification entre Flask et Airflow.

Deux chemins, qui renvoient tous les deux l'identité et les groupes du user :
- login local : POST /auth/airflow/local (compte Keystone local, groupes lus
  dans Keystone) ;
- SSO : le callback SSO (datalake_sso.py) donne au navigateur un ticket à usage
  unique avec les groupes Keycloak du user, l'auth manager d'Airflow l'échange
  sur POST /auth/airflow/ticket.
"""

import json
import os
import secrets
import sqlite3
import time

import requests
from flask import Blueprint, current_app, jsonify, request

from . import AuthenticationBackendError, AuthenticationRejected, get_auth
from .datalake_jupyter_auth import JupyterTicketStore


airflow_auth_blueprint = Blueprint("airflow_auth", __name__)


class AirflowTicketStore(JupyterTicketStore):
    """Tickets SSO à usage unique d'Airflow.

    Même principe que les tickets de JupyterHub (valeur opaque, durée courte,
    une seule validation, seul le hash est stocké), avec en plus les groupes du
    user : ses équipes Airflow. Table à part, le parcours JupyterHub ne change
    pas.
    """

    def _connect(self):
        connection = sqlite3.connect(self.database_path, timeout=5)
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS airflow_sso_tickets (
                digest TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                username TEXT NOT NULL,
                groups_json TEXT NOT NULL,
                expires_at INTEGER NOT NULL
            )
            """
        )
        return connection

    def issue(self, user_id, username, groups):
        ticket = secrets.token_urlsafe(32)
        current_timestamp = int(time.time())

        with self._connect() as connection:
            connection.execute(
                "DELETE FROM airflow_sso_tickets WHERE expires_at < ?",
                (current_timestamp,),
            )
            connection.execute(
                """
                INSERT INTO airflow_sso_tickets
                    (digest, user_id, username, groups_json, expires_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    self._hash_ticket(ticket),
                    user_id,
                    username,
                    json.dumps(groups),
                    current_timestamp + self.validity_seconds,
                ),
            )

        return ticket

    def redeem(self, ticket):
        """Consomme le ticket dans une transaction pour empêcher le rejeu."""
        current_timestamp = int(time.time())
        ticket_hash = self._hash_ticket(ticket)
        connection = self._connect()

        try:
            connection.execute("BEGIN IMMEDIATE")
            ticket_record = connection.execute(
                """
                SELECT user_id, username, groups_json, expires_at
                FROM airflow_sso_tickets
                WHERE digest = ?
                """,
                (ticket_hash,),
            ).fetchone()
            connection.execute(
                """
                DELETE FROM airflow_sso_tickets
                WHERE digest = ? OR expires_at < ?
                """,
                (ticket_hash, current_timestamp),
            )
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

        if ticket_record is None or ticket_record[3] < current_timestamp:
            return None

        return {
            "id": ticket_record[0],
            "username": ticket_record[1],
            "source": "keystone_sso",
            "groups": json.loads(ticket_record[2]),
        }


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


@airflow_auth_blueprint.route("/auth/airflow/ticket", methods=["POST"])
def airflow_ticket_login():
    """Échange un ticket SSO contre l'identité et les groupes attendus par Airflow."""
    request_payload = request.get_json(silent=True) or {}
    ticket = request_payload.get("ticket")

    if not isinstance(ticket, str) or not ticket or len(ticket) > 512:
        return jsonify({"error": "Invalid or expired ticket"}), 401

    # Le ticket est consommé ici, il ne peut pas être rejoué ensuite.
    try:
        authenticated_user = AirflowTicketStore().redeem(ticket)
    except Exception as exception:
        current_app.logger.exception(
            "Could not redeem an Airflow SSO ticket: %s",
            type(exception).__name__,
        )
        return jsonify({"error": "Authentication service unavailable"}), 503

    if authenticated_user is None:
        return jsonify({"error": "Invalid or expired ticket"}), 401

    return jsonify({
        "authenticated": True,
        "user": authenticated_user,
    }), 200
