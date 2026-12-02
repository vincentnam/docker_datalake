"""Cluster policies of the shared Airflow (module name fixed by Airflow, read from its config folder).

Multi-team asks for DAG ids unique across all the teams, and the task logs are put in
the project of the team found in the DAG id (datalake_swift.project_of_dag) :
- a DAG of a team bundle (bundle name = team name) has an id starting with "<team>__" ;
- a DAG of another bundle (shared DAGs) cannot start with the team prefix.
A DAG that breaks the rule is not loaded, the error shows in the import errors of the UI.
"""

import os
from pathlib import Path

from airflow.dag_processing.bundles.base import get_bundle_storage_root_path
from airflow.exceptions import AirflowClusterPolicyViolation


def dag_policy(dag):
    prefix = os.environ.get("SHARED_GROUP_PREFIX", "airflow-")
    try:
        # Swift bundles live in <bundle storage>/<bundle name>/dags/...
        bundle_name = Path(dag.fileloc).resolve().relative_to(get_bundle_storage_root_path().resolve()).parts[0]
    except (TypeError, ValueError, IndexError):
        bundle_name = None

    if bundle_name and bundle_name.startswith(prefix):
        if not dag.dag_id.startswith(bundle_name + "__"):
            raise AirflowClusterPolicyViolation(
                f"DAG '{dag.dag_id}': the DAG ids of the team {bundle_name} must start with '{bundle_name}__'"
            )
    elif dag.dag_id.startswith(prefix):
        raise AirflowClusterPolicyViolation(
            f"DAG '{dag.dag_id}': ids starting with '{prefix}' are kept for the DAGs of the teams"
        )
