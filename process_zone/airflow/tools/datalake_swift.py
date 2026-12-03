"""Swift access of the Airflow tools, through the Flask API of the datalake.

Airflow never calls Keystone itself : Flask authenticates the Airflow service
account (like any user) and returns a token scoped on the Airflow project, with
the Swift URL of this project. The service account has the member role on the
Airflow project only. In the project of a team (environment with the service
airflow) it only reaches the container dags, opened to it by a Swift ACL (Keystone
bootstrap) : the URL of this container is built from the project id of the team.

    <AIRFLOW_SWIFT_PROJECT>/dags/   shared DAGs (no team)
    <team>/dags/                    DAGs of the team (project of the environment <team>)
    .../dags/logs/                  task logs of these DAGs, written by Airflow
"""

import os
from urllib.parse import quote

import requests

from airflow.configuration import conf

REQUEST_TIMEOUT = 30
LOGS_PREFIX = "logs/"


def get_swift_session(project_id=None):
    """Return a token of the Airflow service account and the URL of a DAG container.

    project_id : project of a team (its container dags, reached through the ACL), None for the shared DAGs.
    """
    flask_url = os.environ.get("DATALAKE_FLASK_URL", "http://flask-app:5000")
    response = requests.get(
        f"{flask_url.rstrip('/')}/",
        headers={
            "X-Username": os.environ["AIRFLOW_SWIFT_USER"],
            "X-Password": os.environ["AIRFLOW_SWIFT_PASSWORD"],
            "Project": os.environ.get("AIRFLOW_SWIFT_PROJECT", "airflow"),
        },
        timeout=REQUEST_TIMEOUT,
    )
    response.raise_for_status()
    payload = response.json()
    token = payload.get("access_token")
    storage_url = payload.get("preauthurl")
    if not token or not storage_url:
        raise RuntimeError("Flask returned no Swift token or URL for the Airflow service account")

    if project_id:
        # Same Swift endpoint, account of the team project : .../v1/AUTH_<airflow project> -> .../v1/AUTH_<team project>
        storage_url = storage_url.rstrip("/").rsplit("/AUTH_", 1)[0] + f"/AUTH_{project_id}"

    container = os.environ.get("AIRFLOW_SWIFT_CONTAINER", "dags")
    return token, f"{storage_url.rstrip('/')}/{quote(container)}"


def team_projects():
    """Teams of this Airflow and the project id of each, read from the DAG bundles of the configuration."""
    bundles = conf.getjson("dag_processor", "dag_bundle_config_list", fallback=[]) or []
    return {
        bundle["team_name"]: (bundle.get("kwargs") or {}).get("project_id")
        for bundle in bundles
        if isinstance(bundle, dict) and bundle.get("team_name")
    }


def project_of_dag(dag_id):
    """Project id holding the files of a DAG : the project of its team, None for a shared DAG.

    The DAG ids of a team start with "<team>__", the shared DAG ids have no "__" (airflow_local_settings.dag_policy).
    """
    if dag_id and "__" in dag_id:
        return team_projects().get(dag_id.split("__", 1)[0])
    return None


def object_url(container_url, name):
    return f"{container_url}/{quote(name)}"


def ensure_container(token, container_url):
    """Create the container if it is missing (a PUT on an existing container changes nothing)."""
    response = requests.put(
        container_url,
        headers={"X-Auth-Token": token},
        timeout=REQUEST_TIMEOUT,
    )
    response.raise_for_status()


def list_objects(token, container_url):
    """Return every object of the container (name, hash, bytes...), page by page."""
    objects = []
    marker = ""
    while True:
        response = requests.get(
            container_url,
            headers={"X-Auth-Token": token},
            params={"format": "json", "marker": marker},
            timeout=REQUEST_TIMEOUT,
        )
        response.raise_for_status()
        # Swift answers 204 without body when there is nothing left to list
        page = response.json() if response.status_code == 200 else []
        if not page:
            return objects
        objects.extend(page)
        marker = page[-1]["name"]
