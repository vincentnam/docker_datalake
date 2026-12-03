"""Airflow DAG bundle reading the DAG files from Swift (no S3 API needed).

One bundle per Swift project, declared in [dag_processor] dag_bundle_config_list :
    {"name": "shared", "classpath": "swift_dag_bundle.SwiftDagBundle", "kwargs": {}}
    {"name": "mobilite", "classpath": "swift_dag_bundle.SwiftDagBundle", "kwargs": {"project_id": "<id>"},
     "team_name": "mobilite"}
The shared bundle reads the container dags of the Airflow project (AIRFLOW_SWIFT_PROJECT). A team
bundle has the name of its team (airflow_local_settings.dag_policy reads it from the path) and reads
the container dags of the project of the team, opened to the service account by a Swift ACL.
"""

import hashlib
import os
from pathlib import Path

import requests
import structlog

from airflow.dag_processing.bundles.base import BaseDagBundle

from datalake_swift import (
    LOGS_PREFIX,
    REQUEST_TIMEOUT,
    ensure_container,
    get_swift_session,
    list_objects,
    object_url,
)

log = structlog.get_logger(__name__)


def _md5(local_file):
    return hashlib.md5(local_file.read_bytes()).hexdigest()


def _download(token, url, local_file):
    """Download one object next to its final place, then move it : the DAG processor never reads half a file."""
    local_file.parent.mkdir(parents=True, exist_ok=True)
    temporary_file = local_file.with_name(local_file.name + ".part")
    with requests.get(url, headers={"X-Auth-Token": token}, stream=True, timeout=REQUEST_TIMEOUT) as response:
        response.raise_for_status()
        with open(temporary_file, "wb") as output:
            for chunk in response.iter_content(chunk_size=65536):
                output.write(chunk)
    os.replace(temporary_file, local_file)


class SwiftDagBundle(BaseDagBundle):
    """Local copy of the Swift DAG container, logs/ left out.

    Swift keeps no history of the files : the bundle has no versions, a DAG run
    always uses the files present when its task starts.
    """

    supports_versioning = False

    def __init__(self, *, project_id: str | None = None, **kwargs) -> None:
        super().__init__(**kwargs)
        self.project_id = project_id

    @property
    def path(self) -> Path:
        return self.base_dir / "dags"

    def get_current_version(self) -> None:
        return None

    def initialize(self) -> None:
        with self.lock():
            self.path.mkdir(parents=True, exist_ok=True)
            token, container_url = get_swift_session(self.project_id)
            # The service account can only create the container of its own project : the container
            # of a team is created with its ACL by the Keystone bootstrap
            if not self.project_id:
                ensure_container(token, container_url)
            self.refresh()
        super().initialize()

    def refresh(self) -> None:
        if self.version:
            raise ValueError("SwiftDagBundle has no versions")

        with self.lock():
            token, container_url = get_swift_session(self.project_id)
            local_root = self.path.resolve()
            swift_files = set()

            for swift_object in list_objects(token, container_url):
                name = swift_object["name"]
                if name.startswith(LOGS_PREFIX) or name.endswith("/"):
                    continue
                local_file = (local_root / name).resolve()
                if not local_file.is_relative_to(local_root):
                    log.warning("Object name goes out of the bundle folder, skipped", name=name)
                    continue
                swift_files.add(local_file)
                if local_file.is_file() and _md5(local_file) == swift_object.get("hash"):
                    continue
                _download(token, object_url(container_url, name), local_file)

            # This folder is only a copy of Swift : a DAG removed from Swift is removed here too
            for local_file in local_root.rglob("*"):
                if local_file.is_file() and "__pycache__" not in local_file.parts and local_file not in swift_files:
                    local_file.unlink()
