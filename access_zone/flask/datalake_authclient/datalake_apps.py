"""Applications of the users : one Deployment + one Service per app in the namespace datalake-apps.

Kubernetes platform only : Flask talks to the Kubernetes API with the account of its pod (ServiceAccount
flask-app, rights only in datalake-apps). nginx-proxy sends /apps/<app>/ to the Service <app>, port 8080.
On the docker-compose platform the routes answer 503.
"""

import json
import re

from flask import Blueprint, g, jsonify, request
from kubernetes import client as kubernetes_client
from kubernetes import config as kubernetes_config
from kubernetes.client.rest import ApiException


APPS_NAMESPACE = "datalake-apps"
APPS_SERVICE_PORT = 8080
APPS_PUBLIC_PATH = "/apps"
# Same roles as the project administration panel of the web GUI
APPS_MANAGER_ROLES = {"admin", "bucket_owner", "bucket_admin"}
# UID of every app : Pod Security "restricted" refuses root, whatever the USER of the image
APPS_RUN_AS_USER = 1000

APP_LABEL = "app.kubernetes.io/name"
PART_OF_LABEL = "app.kubernetes.io/part-of"
# Keystone project ids are 32 hex characters : fits in a label (63 max), used to list the apps of a project
PROJECT_LABEL = "datalake/project-id"
# Ids of federated users are 64 characters : annotations, not labels
OWNER_ID_ANNOTATION = "datalake/owner-id"
OWNER_NAME_ANNOTATION = "datalake/owner-name"

# Name given by the user, then full name <project>-<name> : DNS label (RFC 1035), 63 characters max
NAME_PATTERN = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?$")
APP_NAME_PATTERN = re.compile(r"^[a-z]([a-z0-9-]{0,61}[a-z0-9])?$")
IMAGE_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/:@-]{0,254}$")

# Waiting reasons of a container that only mean "not ready yet"
STARTING_REASONS = {"ContainerCreating", "PodInitializing"}


def _get_kubernetes_apis():
    """APIs of the cluster with the account of the Flask pod, None outside Kubernetes."""
    try:
        kubernetes_config.load_incluster_config()
    except kubernetes_config.ConfigException:
        return None
    return kubernetes_client.AppsV1Api(), kubernetes_client.CoreV1Api()


def _kubernetes_error(api_exception):
    """Message of the Kubernetes API (quota exceeded, invalid object...), else its HTTP reason."""
    try:
        return json.loads(api_exception.body).get("message") or api_exception.reason
    except (TypeError, ValueError, AttributeError):
        return api_exception.reason


def _platform_error():
    return jsonify({"error": "Applications are only available on the Kubernetes platform"}), 503


def _can_manage_applications():
    return bool(APPS_MANAGER_ROLES.intersection(g.user.get("roles") or []))


def _build_application_name(project_name, name):
    project_part = re.sub(r"[^a-z0-9-]+", "-", (project_name or "").lower()).strip("-")
    return f"{project_part}-{name}"


def _get_pod_problem(pod):
    """Why the pod of an app is not running (image not found, image running as root, crash...), else None."""
    for container_status in pod.status.container_statuses or []:
        waiting = container_status.state.waiting if container_status.state else None
        if waiting and waiting.reason and waiting.reason not in STARTING_REASONS:
            return f"{waiting.reason} : {waiting.message or ''}".rstrip(" :")
    for condition in pod.status.conditions or []:
        if condition.type == "PodScheduled" and condition.status == "False":
            return f"{condition.reason} : {condition.message or ''}".rstrip(" :")
    return None


def _get_deployment_problem(deployment):
    """Pod refused by the cluster (quota exceeded, Pod Security...), else None."""
    for condition in deployment.status.conditions or []:
        if condition.type == "ReplicaFailure" and condition.status == "True":
            return condition.message
        if condition.type == "Progressing" and condition.status == "False":
            return condition.message
    return None


def _describe_application(deployment, pods):
    name = deployment.metadata.name
    container = deployment.spec.template.spec.containers[0]
    annotations = deployment.metadata.annotations or {}
    replicas = deployment.spec.replicas or 0
    ready_replicas = deployment.status.ready_replicas or 0

    message = None
    if replicas == 0:
        status = "stopped"
    elif ready_replicas > 0:
        status = "running"
    else:
        status = "starting"
        app_pods = [pod for pod in pods if (pod.metadata.labels or {}).get(APP_LABEL) == name]
        for pod in app_pods:
            message = _get_pod_problem(pod)
            if message:
                break
        if not message:
            message = _get_deployment_problem(deployment)
        if message:
            status = "error"

    return {
        "name": name,
        "image": container.image,
        "port": container.ports[0].container_port if container.ports else None,
        "owner": annotations.get(OWNER_NAME_ANNOTATION),
        "created_at": deployment.metadata.creation_timestamp.isoformat()
        if deployment.metadata.creation_timestamp else None,
        "replicas": replicas,
        "ready_replicas": ready_replicas,
        "status": status,
        "message": message,
        "url": f"{APPS_PUBLIC_PATH}/{name}/",
    }


def _build_deployment(app_name, image, port, labels):
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {
            "name": app_name,
            "namespace": APPS_NAMESPACE,
            "labels": labels,
            "annotations": {
                OWNER_ID_ANNOTATION: g.user.get("id") or "",
                OWNER_NAME_ANNOTATION: g.user.get("username") or "",
            },
        },
        "spec": {
            "replicas": 1,
            "selector": {"matchLabels": {APP_LABEL: app_name}},
            "template": {
                "metadata": {"labels": labels},
                "spec": {
                    # The app never talks to the Kubernetes API, and does not see the other Services in its env
                    "automountServiceAccountToken": False,
                    "enableServiceLinks": False,
                    "securityContext": {
                        "runAsNonRoot": True,
                        "runAsUser": APPS_RUN_AS_USER,
                        "seccompProfile": {"type": "RuntimeDefault"},
                    },
                    # No resources here : the LimitRange of the namespace gives them
                    "containers": [
                        {
                            "name": "app",
                            "image": image,
                            "ports": [{"name": "http", "containerPort": port}],
                            "env": [
                                # URL prefix of the app (Streamlit --server.baseUrlPath, Dash url_base_pathname...)
                                {"name": "DATALAKE_APP_PATH", "value": f"{APPS_PUBLIC_PATH}/{app_name}/"},
                                {"name": "DATALAKE_APP_PORT", "value": str(port)},
                            ],
                            "securityContext": {
                                "allowPrivilegeEscalation": False,
                                "capabilities": {"drop": ["ALL"]},
                            },
                        }
                    ],
                },
            },
        },
    }


def _build_service(app_name, port, labels):
    return {
        "apiVersion": "v1",
        "kind": "Service",
        "metadata": {"name": app_name, "namespace": APPS_NAMESPACE, "labels": labels},
        "spec": {
            "selector": {APP_LABEL: app_name},
            # Same port for every app : nginx-proxy never needs the port of the container
            "ports": [{"name": "http", "port": APPS_SERVICE_PORT, "targetPort": port}],
        },
    }


def create_apps_blueprint(login_required):
    """Routes /apps, protected by the login_required of the authentication client of app.py."""
    apps_blueprint = Blueprint("datalake_apps", __name__)

    @apps_blueprint.route("/apps", methods=["GET"])
    @login_required
    def list_applications():
        kubernetes_apis = _get_kubernetes_apis()
        if kubernetes_apis is None:
            return _platform_error()
        apps_api, core_api = kubernetes_apis

        project_id = g.user.get("project_id")
        if not project_id:
            return jsonify({"error": "No project selected"}), 400

        label_selector = f"{PROJECT_LABEL}={project_id}"
        try:
            deployments = apps_api.list_namespaced_deployment(APPS_NAMESPACE, label_selector=label_selector)
            pods = core_api.list_namespaced_pod(APPS_NAMESPACE, label_selector=label_selector)
        except ApiException as api_exception:
            return jsonify({"error": _kubernetes_error(api_exception)}), 502

        applications = [_describe_application(deployment, pods.items) for deployment in deployments.items]
        applications.sort(key=lambda application: application["name"])
        return jsonify({
            "applications": applications,
            "can_manage": _can_manage_applications(),
        }), 200

    @apps_blueprint.route("/apps", methods=["POST"])
    @login_required
    def create_application():
        kubernetes_apis = _get_kubernetes_apis()
        if kubernetes_apis is None:
            return _platform_error()
        apps_api, core_api = kubernetes_apis

        if not _can_manage_applications():
            return jsonify({"error": "Role admin, bucket_owner or bucket_admin needed in this project"}), 403
        project_id = g.user.get("project_id")
        if not project_id:
            return jsonify({"error": "No project selected"}), 400

        request_payload = request.get_json(silent=True) or {}
        name = str(request_payload.get("name") or "").strip()
        image = str(request_payload.get("image") or "").strip()
        try:
            port = int(request_payload.get("port"))
        except (TypeError, ValueError):
            return jsonify({"error": "Port must be a number"}), 400

        if not NAME_PATTERN.match(name):
            return jsonify({"error": "Name : lowercase letters, digits and -"}), 400
        app_name = _build_application_name(g.user.get("project_name"), name)
        if not APP_NAME_PATTERN.match(app_name):
            return jsonify({"error": f"Full name '{app_name}' : 63 characters max, starting with a letter"}), 400
        if not IMAGE_PATTERN.match(image):
            return jsonify({"error": "Invalid image (e.g. docker.io/user/image:tag)"}), 400
        if not 1 <= port <= 65535:
            return jsonify({"error": "Port must be between 1 and 65535"}), 400

        labels = {
            APP_LABEL: app_name,
            PART_OF_LABEL: "datalake-apps",
            PROJECT_LABEL: project_id,
        }

        try:
            apps_api.create_namespaced_deployment(APPS_NAMESPACE, _build_deployment(app_name, image, port, labels))
        except ApiException as api_exception:
            if api_exception.status == 409:
                return jsonify({"error": f"Application '{app_name}' already exists"}), 409
            return jsonify({"error": _kubernetes_error(api_exception)}), 502

        # Service already there (app created before, then removed by hand) : kept as is
        try:
            core_api.create_namespaced_service(APPS_NAMESPACE, _build_service(app_name, port, labels))
        except ApiException as api_exception:
            if api_exception.status != 409:
                return jsonify({"error": _kubernetes_error(api_exception)}), 502

        return jsonify({"name": app_name, "url": f"{APPS_PUBLIC_PATH}/{app_name}/"}), 201

    @apps_blueprint.route("/apps/<app_name>/scale", methods=["POST"])
    @login_required
    def scale_application(app_name):
        kubernetes_apis = _get_kubernetes_apis()
        if kubernetes_apis is None:
            return _platform_error()
        apps_api, _ = kubernetes_apis

        if not _can_manage_applications():
            return jsonify({"error": "Role admin, bucket_owner or bucket_admin needed in this project"}), 403

        request_payload = request.get_json(silent=True) or {}
        replicas = request_payload.get("replicas")
        if replicas not in (0, 1):
            return jsonify({"error": "replicas must be 0 (stop) or 1 (start)"}), 400

        # An app of another project is answered as missing
        try:
            deployment = apps_api.read_namespaced_deployment(app_name, APPS_NAMESPACE)
        except ApiException as api_exception:
            if api_exception.status == 404:
                return jsonify({"error": "Application not found"}), 404
            return jsonify({"error": _kubernetes_error(api_exception)}), 502
        if (deployment.metadata.labels or {}).get(PROJECT_LABEL) != g.user.get("project_id"):
            return jsonify({"error": "Application not found"}), 404

        try:
            apps_api.patch_namespaced_deployment_scale(app_name, APPS_NAMESPACE, {"spec": {"replicas": replicas}})
        except ApiException as api_exception:
            return jsonify({"error": _kubernetes_error(api_exception)}), 502

        return jsonify({"name": app_name, "replicas": replicas}), 200

    return apps_blueprint
