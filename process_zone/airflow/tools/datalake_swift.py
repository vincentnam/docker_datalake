"""Swift access of the Airflow tools, through the Flask API of the datalake.

Airflow never calls Keystone itself : Flask authenticates the Airflow service
account (like any user) and returns a token scoped on the asked project, with
the Swift URL of this project. The service account has the member role on the
Airflow project and on every shared project (synced groups).

    <AIRFLOW_SWIFT_PROJECT>/dags/   shared DAGs (no team)
    airflow-<x>/dags/                DAGs of the team airflow-<x>
    .../dags/logs/                  task logs of these DAGs, written by Airflow
"""

import os
from urllib.parse import quote

import requests

REQUEST_TIMEOUT = 30
LOGS_PREFIX = "logs/"


def get_swift_session(project=None):
    """Return a token of the Airflow service account and the URL of the DAG container of a project."""
    flask_url = os.environ.get("DATALAKE_FLASK_URL", "http://flask-app:5000")
    response = requests.get(
        f"{flask_url.rstrip('/')}/",
        headers={
            "X-Username": os.environ["AIRFLOW_SWIFT_USER"],
            "X-Password": os.environ["AIRFLOW_SWIFT_PASSWORD"],
            "Project": project or os.environ.get("AIRFLOW_SWIFT_PROJECT", "airflow"),
        },
        timeout=REQUEST_TIMEOUT,
    )
    response.raise_for_status()
    payload = response.json()
    token = payload.get("access_token")
    storage_url = payload.get("preauthurl")
    if not token or not storage_url:
        raise RuntimeError(f"Flask returned no Swift token or URL for the project {project}")

    container = os.environ.get("AIRFLOW_SWIFT_CONTAINER", "dags")
    return token, f"{storage_url.rstrip('/')}/{quote(container)}"


def project_of_dag(dag_id):
    """Project holding the files of a DAG : the team prefix of its id, else the Airflow project.

    The DAG ids of a team start with "<team>__" (airflow_local_settings.dag_policy).
    """
    prefix = os.environ.get("SHARED_GROUP_PREFIX", "airflow-")
    if dag_id and dag_id.startswith(prefix) and "__" in dag_id:
        return dag_id.split("__", 1)[0]
    return os.environ.get("AIRFLOW_SWIFT_PROJECT", "airflow")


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
