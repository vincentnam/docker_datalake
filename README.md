# docker_datalake

A self-hosted data lake built on OpenStack components, automatically deployable with Docker Compose or Kubernetes (k3s).

## Architecture

| Zone             | Services                                                                                                                                  | Role                                                               |
|------------------|-------------------------------------------------------------------------------------------------------------------------------------------|--------------------------------------------------------------------|
| Raw data zone    | Included: OpenStack Swift (proxy + storage nodes)                                                                                         | Store raw data, unmodified, at the lowest possible cost            |
| Access zone      | Included: Flask REST API (API gateway), React web GUI (user-friendly interface), OpenStack Horizon (admin dashboard)                      | Give access to the data lake services                              |
| Process zone     | Included: JupyterHub. Planned: Airflow (orchestration), Apache Spark and Spark Streaming (data streams)                                   | "Brain" of the lake: orchestration, data exploration, stream processing |
| Consumption zone | Planned: Kubernetes / Docker (not managed)                                                                                                | Deploy services that consume the data                              |
| Security zone    | Included: OpenStack Keystone + MariaDB (local IdP, mandatory for Swift), Keycloak (default external IdP), nginx reverse proxy (single entry point) | Manage authentication and access                                   |
| Govern zone      | Planned: MongoDB (metadata management)                                                                                                    | Data lifecycle management                                          |
| Other            | Memcached (data lake caching system)                                                                                                      |                                                                    |

## Requirements

### Docker Compose platform

- Linux host
- Docker, with the Compose v2 plugin ('docker compose')
- 'sudo' (not tested with the root account)
- GNU 'getopt'

### Kubernetes platform (k3s)

- Linux host, k3s node (the images are built and imported into k3s locally)
- Docker and 'sudo'
- 'kubectl' (comes with k3s)
- 'envsubst' (package 'gettext-base')
- GNU 'getopt' and 'git'
- 'xfsprogs' for XFS disks, or 'e2fsprogs' for ext4 disks
- systemd as PID 1
- 'curl' (k3s install)

### WSL (test and development only)

- Turn on systemd in '/etc/wsl.conf', then restart WSL from Windows with 'wsl --shutdown':

  ```ini
  [boot]
  systemd=true
  ```

- If you have a 'D:' drive (mounted at '/mnt/d'), see [Troubleshooting](#kubernetes-local-static-provisioner-stuck-in-createcontainererror).

## How does this repo work?

Each service has its own folder, grouped by zone. For example, OpenStack Swift lives in 'rawdata_zone/openstackSwift/'. Every service runs in containers, deployed with Docker Compose or Kubernetes. All settings (passwords, replicas, storage size, ports, etc.) come from a single file, 'conf.env'.

'start.sh' runs both platforms:

- **Build ('-b')** turns 'conf.env' into the configuration files of each service and builds the images.
- **Run ('-r')** starts the services.

### Docker Compose

1. 'create_conf.sh' writes each service's configuration files into its folder.
2. 'create_docker.sh' generates 'docker-compose_datalake.yml' from that configuration.
3. 'start.sh' builds the Keystone and JupyterHub images and initializes Swift.
4. With '-r', 'docker compose up' starts every service. Test mode ('-t') adds a Caddy reverse proxy. (Planned to be removed)

### Kubernetes (k3s)

Kubernetes manifests live in 'kubernetes/', with the same zone layout as the Docker Compose files.

'start.sh' is the single entry point: build, deployment, update and maintenance.

1. With '-b', 'disk_creation.sh' creates the local disks (XFS by default, see 'DISK_FS') of Swift, MariaDB and Keycloak and exposes them to the cluster as PersistentVolumes.
2. With '-b', 'start.sh' builds the Swift, Keystone, Flask and web GUI images and imports them into k3s.
3. With '-b', each service's 'create_conf.sh' generates its configuration (ConfigMaps and Secrets) from 'conf.env', and 'create_rings.sh' builds the Swift rings.
4. With '-r', 'start.sh' fills the variables of the manifests (image tag, replicas, storage size, configuration checksum) with 'envsubst' and applies them with 'kubectl apply'. Only the services whose configuration changed are restarted.


## Configuration

All settings live in 'conf.env', at the repository root. The Example column gives the full line to write in the file.

Change every 'ChangeMe' value and every password before deploying, and never commit a 'conf.env' with real secrets.

### OpenStack Keystone build (LOCI)

| Variable | Description | Example |
|---|---|---|
| 'OPENSTACK_RELEASE_VAR' | OpenStack release used to build Keystone and Horizon: the branch name of their repositories (see [releases.openstack.org](https://releases.openstack.org/)). | OPENSTACK_RELEASE_VAR="stable/2026.1" |
| 'BASE_DISTRO_VAR' | Base OS image of the Keystone build. | BASE_DISTRO_VAR="ubuntu:noble" |
| 'BASE_TAG_VAR' | Tag of the built Keystone image. Free to change. | BASE_TAG_VAR="ubuntu_noble" |
| 'OS_USERNAME' | Username of the Keystone admin account, used for bootstrap and admin operations. | OS_USERNAME="admin" |
| 'OS_PASSWORD' | Password of the Keystone admin account. Required, 12 characters or more. | OS_PASSWORD="ChangeMe_admin_password" |
| 'SWIFT_PASSWORD' | Password of the 'swift' service account in Keystone. Required, 12 characters or more. | SWIFT_PASSWORD="ChangeMe_swift_password" |

### Keystone database (MariaDB)

| Variable | Description | Example |
|---|---|---|
| 'MYSQL_ROOT_PASSWORD' | MariaDB root password. Used only inside the container, when the database is provisioned. | MYSQL_ROOT_PASSWORD="ChangeMe_root_password" |
| 'MYSQL_DATABASE' | Name of the Keystone database. | MYSQL_DATABASE="keystone" |
| 'MYSQL_USER' | MariaDB user owned by Keystone. | MYSQL_USER="keystone" |
| 'MYSQL_PASSWORD' | Password of 'MYSQL_USER'. | MYSQL_PASSWORD="ChangeMe_keystone_db" |

### OpenStack Swift

| Variable | Description | Example |
|---|---|---|
| 'NB_MANAGEMENT_NODE' | Number of management nodes. One management node runs one proxy server. | NB_MANAGEMENT_NODE=1 |
| 'NB_STORAGE_NODE' | Number of storage nodes. One storage node runs one object, one container and one account server. It also sets the number of replicas in the rings. | NB_STORAGE_NODE=3 |
| 'NODE_STORAGE_SIZE' | Disk size of each storage node. Total space = 'NODE_STORAGE_SIZE' × 'NB_STORAGE_NODE'. On Kubernetes the value goes to 'fallocate': 10G = 10 GiB, 10GB = 10^9 bytes. | NODE_STORAGE_SIZE="10GB" |
| 'SWIFT_HASH_PREFIX' | Random secret used by Swift to place objects. **Never change it once the cluster holds data**, or the objects become unreachable. Generate it with 'openssl rand -hex 10'. | SWIFT_HASH_PREFIX="3f9a1c0b7e2d4a6f8c51" |
| 'SWIFT_HASH_SUFFIX' | Same as 'SWIFT_HASH_PREFIX'. | SWIFT_HASH_SUFFIX="a47e02d9c6b13f8e5d70" |
| 'SWIFT_PART_POWER' | Ring partition power (2^n partitions). Set when the ring is created. | SWIFT_PART_POWER=10 |
| 'SWIFT_MIN_PART_HOURS' | Minimum number of hours before a partition can move again after a rebalance. | SWIFT_MIN_PART_HOURS=1 |

### Keycloak / Keystone federation (OIDC)

| Variable | Description                                                                                                                                                                                                                  | Example |
|---|------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|---|
| 'FEDERATION_ENABLED' | OIDC federation between Keystone and Keycloak: true or false (password login only). Any value other than true means false. | FEDERATION_ENABLED="true" |
| 'DEPLOY_KEYCLOAK' | true: deploy the bundled Keycloak. false: use an external Keycloak, set in 'KEYCLOAK_URL'. Any value other than true means false. | DEPLOY_KEYCLOAK="true" |
| 'KEYCLOAK_URL' | Internal Keycloak URL, for server-to-server calls. No trailing slash, no '/realms' suffix. | KEYCLOAK_URL="http://keycloak:8080" |
| 'KEYCLOAK_PUBLIC_URL' | Public Keycloak URL, used for the SSO login redirect. Same as 'KEYCLOAK_URL' for an external Keycloak. | KEYCLOAK_PUBLIC_URL="http://localhost:8088" |
| 'KEYCLOAK_REALM' | Keycloak realm that holds the data lake users.                                                                                                                                                                               | KEYCLOAK_REALM="datalake" |
| 'KEYCLOAK_CLIENT_ID' | OIDC client declared in Keycloak for Keystone and Flask.                                                                                                                                                                     | KEYCLOAK_CLIENT_ID="keystone" |
| 'KEYCLOAK_CLIENT_SECRET' | Secret of that OIDC client.                                                                                                                                                                                                  | KEYCLOAK_CLIENT_SECRET="ChangeMe_client_secret" |
| 'KEYCLOAK_ISSUER' | Optional token issuer. Leave it empty to use '\${KEYCLOAK_PUBLIC_URL}/realms/\${KEYCLOAK_REALM}'. Only needed for an old Keycloak serving '/auth/realms/<realm>'. | KEYCLOAK_ISSUER="" |
| 'KEYCLOAK_ADMIN' | Admin username of the bundled Keycloak. Ignored when DEPLOY_KEYCLOAK="false".                                                                                                                                                | KEYCLOAK_ADMIN="admin" |
| 'KEYCLOAK_ADMIN_PASSWORD' | Admin password of the bundled Keycloak.                                                                                                                                                                                      | KEYCLOAK_ADMIN_PASSWORD="ChangeMe_keycloak_admin" |
| 'KEYCLOAK_HOST_PORT' | Host port of the bundled Keycloak, for browser and admin console access.                                                                                                                                                     | KEYCLOAK_HOST_PORT="8088" |
| 'OIDC_CRYPTO_PASSPHRASE' | Passphrase used by Apache 'mod_auth_openidc' to encrypt session cookies. Generate it with 'openssl rand -base64 32'. | OIDC_CRYPTO_PASSPHRASE="ChangeMe_long_random_oidc_passphrase" |
| 'KEYCLOAK_IDP_ID' | ID of the identity provider registered in Keystone.                                                                                                                                                                          | KEYCLOAK_IDP_ID="keycloak" |
| 'KEYCLOAK_PROTOCOL_ID' | Keystone federation protocol ID. Only mapped works for OIDC. | KEYCLOAK_PROTOCOL_ID="mapped" |
| 'KEYSTONE_PUBLIC_URL' | Public Keystone URL, used to build the OIDC redirect URI. No '/v3' suffix. | KEYSTONE_PUBLIC_URL="http://localhost:5000" |
| 'FEDERATED_DOMAIN' | Keystone domain for federated users and their projects, separate from 'Default'. On a running deployment, delete the identity provider before changing it. | FEDERATED_DOMAIN="keycloak" |
| 'FEDERATED_ROLE' | Role each federated user gets on their own project.                                                                                                                                                                          | FEDERATED_ROLE="bucket_owner" |
| 'FEDERATED_GROUP' | Keycloak group that gives access to the data lake. A user removed from it is refused at the next login, and their data is kept. | FEDERATED_GROUP="datalake_users" |
| 'FEDERATED_PROJECT' | Keystone project used by the federation mapping.                                                                                                                                                                             | FEDERATED_PROJECT="federated" |
| 'KEYCLOAK_SAMPLE_USER' | Sample user created in the bundled realm, for development.                                                                                                                                                                   | KEYCLOAK_SAMPLE_USER="datalake-user" |
| 'KEYCLOAK_SAMPLE_PASSWORD' | Password of the sample user.                                                                                                                                                                                                 | KEYCLOAK_SAMPLE_PASSWORD="ChangeMe_datalake_user" |

Environments: an environment is a Keystone project and a Keystone group of the same name (domain 'Default'), the group having the 'member' role on the project. Its project is tagged with its services: 'rawdata' (the environment exists, Swift storage), 'airflow' (team of the shared Airflow), 'apps' (web applications). With the bundled Keycloak, give roles of the client 'KEYCLOAK_CLIENT_ID' ('rawdata', 'airflow', 'apps') to a Keycloak group: the Keystone bootstrap creates the environment and adds the tags at each run, and federated users join the group at each login. Otherwise (Keystone only, remote Keycloak), create it by hand. Step by step: [Create an environment](#create-an-environment).

### Flask API

| Variable | Description | Example |
|---|---|---|
| 'KEYSTONE_URL' | Internal Keystone endpoint used by Flask, with the '/v3' suffix. | KEYSTONE_URL="http://keystone:5000/v3" |
| 'WEB_GUI_URL' | Public web GUI URL. Flask redirects the user there after an SSO login. | WEB_GUI_URL="http://localhost:7000" |
| 'FLASK_SECRET' | Key Flask uses to sign session cookies. Generate it with 'openssl rand -base64 32'. | FLASK_SECRET="ChangeMe_flask_session_secret" |
| 'IDP_READER_USER' | Read-only Keystone account used by Flask to list the identity providers (SSO buttons on the login page). | IDP_READER_USER="idp-reader" |
| 'IDP_READER_PASSWORD' | Password of 'IDP_READER_USER'. | IDP_READER_PASSWORD="ChangeMe_idp_reader" |

### Web GUI

| Variable | Description | Example |
|---|---|---|
| 'REACT_APP_FLASK_APP_URL' | Public Flask API URL, built into the React bundle. | REACT_APP_FLASK_APP_URL="http://localhost:7000/api" |
| 'REACT_APP_JUPYTERHUB_URL' | Public JupyterHub URL. | REACT_APP_JUPYTERHUB_URL="http://localhost:7000/hub" |
| 'REACT_APP_JUPYTERHUB_TOKEN' | JupyterHub API token used by the web GUI. | REACT_APP_JUPYTERHUB_TOKEN="ChangeMe_jupyterhub_token" |

### JupyterHub

| Variable | Description | Example |
|---|---|---|
| 'JUPYTERHUB_VERSION' | JupyterHub version used to build the hub image. | JUPYTERHUB_VERSION="5.3.0" |
| 'JUPYTERHUB_ADMIN' | Username with JupyterHub admin rights. | JUPYTERHUB_ADMIN="admin" |
| 'JUPYTERHUB_FLASK_URL' | Internal Flask URL used by the JupyterHub authenticator. | JUPYTERHUB_FLASK_URL="http://flask-app:5000" |
| 'JUPYTERHUB_PUBLIC_LOGIN_URL' | Public JupyterHub login URL. Flask redirects there after an SSO login. | JUPYTERHUB_PUBLIC_LOGIN_URL="http://localhost:7000/hub/hub/login" |
| 'DOCKER_NOTEBOOK_IMAGE' | Image JupyterHub starts for each user's notebook server. | DOCKER_NOTEBOOK_IMAGE="cors_base-notebook:latest" |

### Airflow (Kubernetes platform only)

One shared Airflow with teams (multi-team). A team is an environment tagged 'airflow' (see Environments in [Keycloak / Keystone federation (OIDC)](#keycloak--keystone-federation-oidc)). Its DAGs go in the 'dags' container of the project of the environment, and their ids start with '<team>__'. The shared DAGs go in the 'dags' container of 'AIRFLOW_SWIFT_PROJECT', and their ids have no '__'. Task logs go to 'dags/logs/' of the same container. The Airflow service account ('AIRFLOW_SWIFT_USER') has no role on the project of a team: the Keystone bootstrap opens only its 'dags' container to it (Swift ACL), so its password, readable by the code of every team, never opens the data of an environment. Teams are no security boundary: the code of a team can still read the DAGs, logs, connections and variables of the other teams (Airflow trusts the DAG authors). Users log in with their local Keystone account, or by SSO when the federation is on (button on the Airflow login page). Flask checks the user and returns their groups : the teams of a user are their groups that are teams (Keycloak groups for SSO, read in the ID token : the "groups" mapper of the Keycloak client must add them to the ID token). Only the local account 'AIRFLOW_ADMIN' is admin.

| Variable | Description | Example |
|---|---|---|
| 'AIRFLOW_ADMIN' | Local Keystone account with Airflow admin rights, created by the Keystone bootstrap with no Keystone role. | AIRFLOW_ADMIN="airflow-admin" |
| 'AIRFLOW_ADMIN_PASSWORD' | Password of 'AIRFLOW_ADMIN'. | AIRFLOW_ADMIN_PASSWORD="ChangeMe_airflow_admin" |
| 'AIRFLOW_SWIFT_USER' | Keystone service account of Airflow. It reads the DAGs and writes the task logs, with the member role on 'AIRFLOW_SWIFT_PROJECT' only; the 'dags' container of each team is opened to it by a Swift ACL. | AIRFLOW_SWIFT_USER="airflow" |
| 'AIRFLOW_SWIFT_PASSWORD' | Password of 'AIRFLOW_SWIFT_USER'. | AIRFLOW_SWIFT_PASSWORD="ChangeMe_airflow_swift" |
| 'AIRFLOW_SWIFT_PROJECT' | Keystone project of the shared DAGs. Give the member role on it to the users who write shared DAGs. | AIRFLOW_SWIFT_PROJECT="airflow" |
| 'AIRFLOW_POSTGRES_PASSWORD' | Password of the PostgreSQL database of Airflow. It goes in a URL: no '@', ':', '/', '?' or '#'. | AIRFLOW_POSTGRES_PASSWORD="ChangeMe_airflow_postgres" |
| 'AIRFLOW_CHART_VERSION' | Version of the official Apache Airflow chart. | AIRFLOW_CHART_VERSION="1.22.0" |
| 'AIRFLOW_VERSION' | Airflow version (image tag). 3.4 or later for multi-team. | AIRFLOW_VERSION="3.4.0" |
| 'AIRFLOW_POSTGRES_VERSION' | Version of the dedicated PostgreSQL image. | AIRFLOW_POSTGRES_VERSION="17" |
| 'AIRFLOW_POSTGRES_STORAGE_SIZE' | Size of the local disk of this PostgreSQL, in 'fallocate' syntax. | AIRFLOW_POSTGRES_STORAGE_SIZE="5GB" |

### Web applications (Kubernetes platform only)

The users deploy their own containers (Streamlit, Dash, Shiny, databases...) from the web GUI ('Applications' page), in the environments that have the service apps: Keystone project tagged 'rawdata' and 'apps' (see the environments in [Keycloak / Keystone federation](#keycloak--keystone-federation-oidc)). Every role of the project but reader can deploy, start and stop the apps. An app is removed only by its creator or an admin of the project ('bucket_owner', 'bucket_admin', 'admin'), after typing its name: route, container, Service and Secret of its variables go. Its volume is kept, unless the box is ticked: an app created again with the same name finds its data. A removed volume leaves its files on the disk of the machine ('apps-volumes' is in 'Retain') until an admin removes them.

Each environment gets its own namespace, 'datalake-apps-<project id>', created by Flask with the first app of the environment: Pod Security restricted, quota, default resources and network rules, written again at each new app (a change of 'conf.env' applies at the next app of each environment). An app is a name, a public image, a port, and optionally a volume and environment variables:
- public app: served at the root of its own domain, '<app>.<environment>.<KUBE_APPS_DOMAIN>', on the scheme and port of the web GUI (Ingress read by Traefik). It never shares the origin (token, session) of the web GUI. Its full address is in 'DATALAKE_APP_URL'.
- internal app (database...): no public address. The apps of the same environment reach it at '<app>:<port>', the notebooks and Airflow tasks of the environment at '<app>.datalake-apps-<project id>.svc.cluster.local:<port>' (shown on the page, line 'Notebooks / Airflow').
- volume: a folder of the container kept across restarts (StorageClass 'apps-volumes', folder on the disk of the machine, kept when the volume is removed by hand). An app with a volume is updated by stopping the old pod first, never two pods on the same data.
- variables: written in a Secret of the app, never shown again. The presets of the page (PostgreSQL, MariaDB, MongoDB) fill them with random passwords.

What the image must do:
- run without root: the app runs with UID 1000 (Pod Security restricted)
- listen on the given port, 1024 or more (also in 'DATALAKE_APP_PORT'). Streamlit example:

```bash
streamlit run app.py --server.port "$DATALAKE_APP_PORT"
```

Out of their environment, the apps can only reach the public internet: no Swift, no Keystone, no other service of the cluster, no private network, nor the addresses of 'APPS_EGRESS_EXCEPT'. There is no login in front of a public app yet: anyone who reaches the data lake can open it.

Into an environment, besides its own apps and Traefik, only come the pods that carry the label 'env.datalake/<environment>':
- notebooks: JupyterHub keeps the groups of the user given by Flask at each login (Keycloak groups with SSO, Keystone groups with a local account) and puts one label per group on the notebook server. Only the members of the group of the environment get in, like the Airflow teams: a role given directly on the project (without the group) does not open the apps. The label is set when the server starts: after joining an environment, log in to JupyterHub again and restart the server ('File > Hub Control Panel > Stop My Server', then 'Start My Server').
- Airflow: the task pods of the DAGs of the team of the environment ('<team>__<name>', KubernetesExecutor). The pods launched by a task itself (KubernetesPodOperator) do not get in.
- only the hub and the Airflow scheduler may set these labels, checked by the API server (admission policy 'environment-labels'): a notebook or a task cannot give itself the label of another environment.

The network rules of an environment are written again at each new app: an environment created before this access gets it at its next app.

Flask writes these objects with its ServiceAccount 'flask-app': rights in 'kubernetes/process_zone/apps/rbac/', bounded by the ValidatingAdmissionPolicy of 'kubernetes/process_zone/apps/admission/' (only its own namespaces, only hosts under 'KUBE_APPS_DOMAIN', only ClusterIP Services).

'KUBE_APPS_DOMAIN' must never be the domain of the web GUI or a parent of it. In production, use a registrable domain of its own (e.g. 'datalake-apps.org', not 'apps.datalake.org': apps under the domain of the data lake could set cookies for it) with a wildcard DNS record '*.<KUBE_APPS_DOMAIN>' to the machine. For tests, 'apps.localhost' needs no DNS: the browsers send every '*.localhost' to the machine itself.

| Variable | Description | Example |
|---|---|---|
| 'KUBE_APPS_DOMAIN' | Domain of the public apps: '<app>.<environment>.<KUBE_APPS_DOMAIN>'. | KUBE_APPS_DOMAIN="apps.localhost" |
| 'APPS_QUOTA_CPU' | Total CPU of the running apps of one environment (sum of their limits). | APPS_QUOTA_CPU="4" |
| 'APPS_QUOTA_MEMORY' | Total memory of the running apps of one environment (sum of their limits). | APPS_QUOTA_MEMORY="8Gi" |
| 'APPS_QUOTA_PODS' | Maximum number of running apps of one environment. | APPS_QUOTA_PODS="10" |
| 'APPS_QUOTA_STORAGE' | Total size of the volumes of one environment (local-path does not enforce the size of a volume, only this total of the sizes asked for). | APPS_QUOTA_STORAGE="20Gi" |
| 'APPS_QUOTA_VOLUMES' | Maximum number of volumes of one environment. | APPS_QUOTA_VOLUMES="5" |
| 'APPS_CPU_REQUEST' | CPU reserved on the node for each app. | APPS_CPU_REQUEST="50m" |
| 'APPS_CPU_LIMIT' | Maximum CPU of each app. | APPS_CPU_LIMIT="500m" |
| 'APPS_MEMORY_REQUEST' | Memory reserved on the node for each app. | APPS_MEMORY_REQUEST="128Mi" |
| 'APPS_MEMORY_LIMIT' | Maximum memory of each app. | APPS_MEMORY_LIMIT="2Gi" |
| 'APPS_EGRESS_EXCEPT' | Addresses the apps never reach, on top of the private ranges: the public IP of the machine for instance. CIDR list separated by commas, empty = none. | APPS_EGRESS_EXCEPT="203.0.113.10/32" |

### Kubernetes platform only

**'k3s.yaml'** is the cluster's kubeconfig, at the repository root. If k3s runs on the same server, copy '/etc/rancher/k3s/k3s.yaml'. Otherwise, fill in 'k3s.yaml.example'. 'start.sh' sets 'KUBECONFIG' to this file for every script it runs.

The scripts of 'kubernetes/' are run from the repository root, like 'start.sh'. To run one by hand, set the kubeconfig first:

```bash
export KUBECONFIG="$PWD/k3s.yaml"
./kubernetes/kubernetes_config/disk_creation.sh --info
```

**'kubernetes/kubernetes_config/disks.env'** sets up the local disks of the Swift storage nodes. Copy it from 'disks.env.example'. The '--name' and '--size' options of 'disk_creation.sh' override 'DISK_NAME' and 'DISK_SIZE'.

| Variable | Description | Example |
|---|---|---|
| 'STORAGE_CLASS' | StorageClass whose discovery directory receives the disk (see 'local_static_provisioner.yml'). | STORAGE_CLASS="swift-disks" |
| 'DISK_NAME' | Default disk name. | DISK_NAME="d1" |
| 'DISK_SIZE' | Default disk size, in 'fallocate' syntax: '10G' = 10 GiB, '10GB' = 10^9 bytes. | DISK_SIZE="10G" |
| 'DISK_FS' | Filesystem of the Swift disks: xfs (recommended by Swift) or ext4. | DISK_FS="xfs" |
| 'IMG_DIR' | Folder of the disk image files. Must be on a local ext4 or XFS filesystem, outside 'DISKS_ROOT', not on a Windows drive ('/mnt/c', ...). | IMG_DIR="/var/lib/local-disks" |
| 'DISKS_ROOT' | Discovery root of the local static provisioner. Disks are mounted in 'DISKS_ROOT/STORAGE_CLASS/' (mount points only, no space used). 'local_static_provisioner.yml' is rendered with it by 'disk_creation.sh -a'. | DISKS_ROOT="/mnt/disks" |
| 'DISK_OWNER' | 'uid:gid' that owns the disk root. Empty means root. | DISK_OWNER="" |

## Usage

```bash
./start.sh --platform <docker-compose|kubernetes> [OPTIONS]
```

| Option | Action |
|---|---|
| '-b', '--build' | Build steps: configuration, initialization, images |
| '-r', '--run' | Start the data lake services |
| '-t', '--test' | Test mode: adds a Caddy reverse proxy |
| '-c', '--clean' | Remove stopped containers and orphans |
| '--clean-hard' | Full reset: deletes volumes, configuration and data |
| '--force-restart' | Restart every service, even unchanged ones. Kubernetes: 'kubectl rollout restart' of every Deployment and StatefulSet of the 'datalake' and 'datalake-jupyter' namespaces (the notebooks already started by the users keep running). Docker Compose: 'docker compose restart' of the 'datalake' and 'debug' profiles |
| '-h', '--help' | Show help |

'--platform' is mandatory. Examples:

```bash
./start.sh --platform docker-compose -brt   # build + run + test mode (recommended for development)
./start.sh --platform kubernetes -br        # build + run on k3s
```

### Create an environment

An environment is shared by a group of users: Swift storage ('rawdata'), team of the shared Airflow ('airflow'), web applications ('apps'). Airflow and the apps run on the Kubernetes platform only. The personal project of a user (created at their first SSO login, named after them) is not an environment: storage only.

Name: 3 to 50 lowercase letters, digits and single '-', without 'name' inside, not 'shared'. Avoid the name of a user: the project selector would show their personal project and the environment under the same name. Example below: 'mobilite'.

**1. Declare the environment and its members**

With the bundled Keycloak (DEPLOY_KEYCLOAK="true"), in the admin console ('KEYCLOAK_PUBLIC_URL/admin', realm 'KEYCLOAK_REALM'):
1. 'Groups' > 'Create group': 'mobilite'.
2. Group 'mobilite' > 'Role mapping' > 'Assign role' > filter by clients: roles 'rawdata' (needed), 'airflow' and 'apps' (as needed) of the client 'KEYCLOAK_CLIENT_ID'.
3. 'Users' > the user > 'Groups' > 'Join group': 'mobilite'. The user stays in 'FEDERATED_GROUP' (access to the data lake).

With a remote Keycloak or Keystone only, create the Keystone side by hand (on Kubernetes, run each 'openstack ...' command with './kubernetes/tools/openstack.sh ...', see [Keystone admin commands](#keystone-admin-commands-kubernetes)):

```bash
openstack project create --domain Default --tag rawdata mobilite
openstack group create --domain Default mobilite
openstack role add --group mobilite --group-domain Default --project mobilite --project-domain Default member
openstack project set --domain Default --tag airflow --tag apps mobilite
```

Then the members:
- remote Keycloak: its admin puts the users in a group named exactly 'mobilite', sent in the 'groups' claim ('Group Membership' mapper, 'Full group path' off), on top of 'FEDERATED_GROUP';
- Keystone only (local accounts): 'openstack group add user --group-domain Default --user-domain Default mobilite alice'.

**2. Apply**

```bash
./start.sh --platform kubernetes -r
```

The Keystone bootstrap (Job 'keystone-bootstrap'):
- bundled Keycloak: creates the project and the group from the Keycloak group, and adds the tags of its roles;
- adds the environment to the federation mapping: SSO users of the Keycloak group join the Keystone group at login;
- 'airflow': creates the 'dags' container of the project and opens it to the Airflow service account (Swift ACL).

Then '-r' gives Airflow one DAG bundle per team. k3s upgrades the Airflow chart in the background (Job 'helm-install-airflow' in 'kube-system'), which creates the new team in the Airflow database: a few minutes.

Check:

```bash
kubectl -n datalake logs job/keystone-bootstrap | grep -E "Environment|WARNING|AIRFLOW_TEAMS"
```

Expected: 'Creating environment: mobilite (...)' at the first run, 'Environment: mobilite (...)' after, and 'Airflow teams : mobilite:<project id>' printed by 'start.sh'. A name already used by a Keystone project or group that is not an environment is refused (WARNING); to make it one, 'openstack project set --domain Default --tag rawdata mobilite'.

**3. Use it**

- The members log out and log in again (SSO: the groups are read at login), then choose 'mobilite' in the project selector of the web GUI.
- Storage: the containers of the project 'mobilite', shared by the members (role 'member').
- Airflow ('/airflow/', SSO button or local account): the DAGs of the team go in the 'dags' container of the project 'mobilite', and their ids start with 'mobilite__' (e.g. 'mobilite__daily_load'); other ids are refused. A user in no team cannot log in.
- Apps: 'Applications' page of the web GUI, see [Web applications](#web-applications-kubernetes-platform-only).

**Change an environment**

- Add a service: add the role to the Keycloak group (bundled Keycloak) or 'openstack project set --domain Default --tag apps mobilite', then '-r'.
- Remove a service: the bootstrap never removes anything, removing the Keycloak role is not enough. 'openstack project unset --domain Default --tag airflow mobilite', then '-r'. The 'dags' container and its data are kept.
- Remove a member: take them out of the group. An SSO user loses the environment at their next login.
- Admin of the environment (project administration panel of the web GUI): role 'bucket_owner' given directly to the user, by the global admin. An SSO user must have logged in once (their Keystone user is created at the first login): './kubernetes/tools/openstack.sh role add --user datalake-user --user-domain keycloak --project mobilite --project-domain Default bucket_owner'.

## Kubernetes deployment

Install k3s and the Headlamp admin GUI:

```bash
./kubernetes/runK3S.sh install
./kubernetes/runK3S.sh gui
```

Headlamp is served by Traefik on the same port as the datalake, under an admin-only path: http://<machine IP>:<KUBE_PUBLIC_PORT>/admin-headlamp-nouser/ (port 80 until 'start.sh' applies 'traefik_config.yml'). 'gui' prints the login token (cluster-admin, valid 1 h) and also forwards Headlamp to http://localhost:8080/admin-headlamp-nouser/ for when the machine port cannot be reached.

Then run 'start.sh' with '--platform kubernetes' (see [How does this repo work?](#how-does-this-repo-work)).

Migration status: Swift, memcached, the access zone, MariaDB and Keystone are migrated. Keycloak, Horizon and JupyterHub are still to be migrated.

WSL is for testing only, not for production.

### Access the services (Traefik)

Traefik, the Ingress controller bundled with k3s, is the only entry point of the cluster. It listens on 'KUBE_PUBLIC_PORT' (7000, like the docker-compose nginx) and sends every request to the 'nginx-proxy' Service (except '/admin-headlamp-nouser/', Headlamp), which routes by path ('/' to the web GUI, '/api/' to Flask, '/hub/' to JupyterHub, '/airflow/' to Airflow). The public web applications of the users have their own hosts, '<app>.<environment>.<KUBE_APPS_DOMAIN>': Traefik sends them straight to the Service of the app (Ingress created by Flask, chosen before the catch-all rule of 'ingress_datalake.yml').

JupyterHub is installed with the official Zero to JupyterHub chart, by k3s itself ('HelmChart' object generated by 'kubernetes/process_zone/jupyter/create_conf.sh', no helm tool needed), in the 'datalake-jupyter' namespace. It uses the Flask authenticator and login templates of 'process_zone/jupyter/'. Chart version, notebook image and sizes are set in the 'KUBERNETES CONF' section of 'conf.env'. Open http://localhost:7000/hub/. The other services ('nginx-proxy' included) are only reachable inside the cluster.

| File | Role |
|---|---|
| 'kubernetes/kubernetes_config/traefik_config.yml' | Port opened by Traefik on the machine ('KUBE_PUBLIC_PORT') |
| 'kubernetes/access_zone/ingress/ingress_datalake.yml' | Routing rule: every request to 'nginx-proxy' |

On the k3s machine, open http://localhost:7000 or http://<machine IP>:7000.

When the browser cannot reach the machine port directly (k3s on WSL: the port is opened on the WSL IP, not on Windows 'localhost'; or a VPN that blocks local network traffic), forward the Traefik port. From the repository root:

```bash
export KUBECONFIG="$PWD/k3s.yaml"
kubectl -n kube-system port-forward svc/traefik 7000:7000
```

Keep the command running, then open http://localhost:7000 in the browser. It stops when the terminal is closed or the Traefik pod restarts: run it again.

With the bundled Keycloak ('DEPLOY_KEYCLOAK="true"'), the browser must also reach Keycloak at 'KEYCLOAK_PUBLIC_URL' (SSO login page, admin console). Forward 'KEYCLOAK_HOST_PORT' the same way, in a second terminal:

```bash
kubectl -n datalake port-forward svc/keycloak-public 8088:8088
```

Keycloak is not behind Traefik yet: it still has its own port ('KEYCLOAK_HOST_PORT').

### Keystone admin commands (Kubernetes)

'kubernetes/tools/openstack.sh' runs the openstack client with the admin account of Keystone, in a temporary pod of the 'datalake' namespace: image of the Job 'keystone-bootstrap' (same client as the deployed data lake), variables 'OS_*' of 'keystone-env'. No password to type, 'conf.env' is not read: only 'k3s.yaml' is needed. The pod is removed when the script ends (Ctrl-C included), and stops by itself after 2 hours anyway. From the repository root:

```bash
./kubernetes/tools/openstack.sh project list        # one command
./kubernetes/tools/openstack.sh                     # interactive shell of the client: one pod for several commands, 'exit' to quit
```

The '-b' of 'start.sh' makes it executable; before that, 'bash ./kubernetes/tools/openstack.sh ...'. Each run starts a pod (a few seconds): for several commands, use the interactive shell, where the commands are typed without 'openstack' ('role add ...'). Every 'openstack ...' command of this README runs the same way: './kubernetes/tools/openstack.sh <command>'.

**Roles of a project**

| Role | Swift (containers of the project) | Web GUI / Keystone | Web applications | Given by |
|---|---|---|---|---|
| 'reader' | read only | nothing | sees them, cannot deploy | the global admin, 'bucket_owner' or 'bucket_admin' |
| 'member' | read and write | nothing | deploys, starts, stops, removes its own | the environment (Keycloak group), the global admin, 'bucket_owner' or 'bucket_admin' |
| 'bucket_admin' | read and write | administration panel: members of the project, roles 'reader', 'member', 'bucket_admin' | deploys, starts, stops, removes any | the global admin or 'bucket_owner' |
| 'bucket_owner' | read and write | same panel ('bucket_owner' and 'admin' can never be given from it) | deploys, starts, stops, removes any | the global admin only; every SSO user has it on their personal project |
| 'admin' | every project (Swift reseller admin) | GLOBAL admin of Keystone: every project, user and role, whatever the project it is given on | deploys, starts, stops, removes any | the global admin only. Never to an SSO user. |

Airflow does not use these roles: a user is in the team of an environment through its group (see [Create an environment](#create-an-environment)), and only the local account 'AIRFLOW_ADMIN' is admin. A new role is in the token of the user at their next login, or at their next project change in the web GUI.

**Users and projects**

The SSO users are in the domain 'FEDERATED_DOMAIN' ('keycloak'), created at their first login: before that, no role can be given to them. The local accounts are in 'Default'. The environments are in 'Default', the personal project of an SSO user is in 'keycloak' and has their name.

```bash
./kubernetes/tools/openstack.sh user list --domain keycloak                              # SSO users
./kubernetes/tools/openstack.sh user list --domain Default                               # local accounts
./kubernetes/tools/openstack.sh project list --domain Default --tags rawdata             # environments
./kubernetes/tools/openstack.sh project show --domain Default mobilite                   # tags (services) of an environment
./kubernetes/tools/openstack.sh role assignment list --names --user datalake-user --user-domain keycloak        # roles of a user
./kubernetes/tools/openstack.sh role assignment list --names --project mobilite --project-domain Default       # members of a project
```

These lists only show the roles stored in Keystone: the role 'member' of an SSO user on an environment comes from their Keycloak group at each login, it is not listed. The members of a project show its group as one line ('Group' column), not each local account of the group ('./kubernetes/tools/openstack.sh user list --group mobilite' lists them).

**Give, change, remove a role**

The same command for every role, with the domain of the user ('keycloak' for SSO, 'Default' for local) and of the project:

```bash
# admin of the environment mobilite (administration panel of the web GUI)
./kubernetes/tools/openstack.sh role add --user datalake-user --user-domain keycloak --project mobilite --project-domain Default bucket_owner

# delegated admin, or read only, on an environment
./kubernetes/tools/openstack.sh role add --user alice --user-domain keycloak --project mobilite --project-domain Default bucket_admin
./kubernetes/tools/openstack.sh role add --user bob --user-domain keycloak --project mobilite --project-domain Default reader

# writer of the shared DAGs of Airflow (project AIRFLOW_SWIFT_PROJECT)
./kubernetes/tools/openstack.sh role add --user alice --user-domain keycloak --project airflow --project-domain Default member

# remove a role
./kubernetes/tools/openstack.sh role remove --user alice --user-domain keycloak --project mobilite --project-domain Default bucket_admin
```

There is no change command: give the new role, then remove the old one (the user never loses access in between).

Members of an environment:
- SSO users: through the Keycloak group of the environment, not by a role (see [Create an environment](#create-an-environment)). A 'member' given directly also works, but is not removed when the user leaves the group.
- local accounts: through the Keystone group of the environment.

```bash
./kubernetes/tools/openstack.sh group add user --group-domain Default --user-domain Default mobilite alice
./kubernetes/tools/openstack.sh group remove user --group-domain Default --user-domain Default mobilite alice
```

Global admin, only for a local account (a token with 'admin' on any project is admin of the whole Keystone):

```bash
./kubernetes/tools/openstack.sh role add --user alice --user-domain Default --project admin --project-domain Default admin
```

### Change a value of conf.env (Kubernetes)

Run '-br' again. '-r' only restarts the services whose generated configuration changed: each pod carries a checksum of its configuration (annotation 'checksum/config'), and Kubernetes replaces the pods when it changes. Services call each other by Service name ('keystone:5000', 'swift-proxy:8080', 'mariadb:3306', 'keycloak:8080'), so a restarted pod is found again without any change. From another namespace (JupyterHub in 'datalake-jupyter'), the full name is used: 'flask-app.datalake.svc.cluster.local:5000', and the Swift endpoints of the Keystone catalog are 'http://swift-proxy.datalake.svc.cluster.local:8080/...' so that the notebooks can use them too.

Use '--force-restart' when an image was rebuilt with the same tag ('swift-base', 'keystone', 'mariadb', or the Flask and web GUI images without a new git commit): the configuration did not change, so '-r' restarts nothing.

```bash
./start.sh --platform kubernetes --force-restart
```

Some values are only read when a service is initialized, the first time. Changing them in 'conf.env' is not enough:

| Value | Why | What to do |
|---|---|---|
| 'MYSQL_*' | MariaDB creates root, the database and its user on an empty disk only. A new 'MYSQL_PASSWORD' goes to 'keystone.conf' but not to the database ("Access denied"). | Change it in MariaDB too ('ALTER USER'), then '-br'. |
| 'KEYCLOAK_ADMIN_PASSWORD' | Keycloak creates its admin at the first start only. | Change it in the Keycloak admin console. |
| Keycloak realm ('KEYCLOAK_CLIENT_SECRET', 'KEYCLOAK_SAMPLE_*', 'WEB_GUI_URL' in the redirect URIs) | The realm is imported only when it does not exist, to keep the users. | Change the client in the Keycloak admin console. A wrong client secret breaks the SSO login. |
| 'REACT_APP_*' | Built into the web GUI image. | '-b', then '--force-restart' if the git commit did not change. |
| 'SWIFT_HASH_PREFIX', 'SWIFT_HASH_SUFFIX' | Part of the path of every stored object. | Never change them once Swift holds data. |

'OS_PASSWORD' and the Swift endpoints of the Keystone catalog are applied again at every deployment.

## Troubleshooting

### Docker Compose: Swift storage raises "no space left"

The storage setup only uses '/dev/loop0'. If that loop device is already in use, release it:

```bash
sudo losetup -d /dev/loop0
```

### Kubernetes: local static provisioner stuck in 'CreateContainerError'

If the 'local-static-provisioner' pod stays in 'CreateContainerError' with a message such as:

```
path "/mnt/disks" is mounted on "/mnt/d" but it is not a shared or slave mount
```

'/mnt/d' (the Windows 'D:' drive on WSL) is a prefix of '/mnt/disks', and containerd takes it as the parent mount of '/mnt/disks'. Make '/mnt/disks' its own shared mount, then recreate the pod:

```bash
sudo mount --rbind /mnt/disks /mnt/disks
sudo mount --make-rshared /mnt/disks
kubectl -n kube-system delete pod -l app.kubernetes.io/name=local-static-provisioner
```

To run again after each reboot.

## Testing

OpenStack CLI environment:

```bash
export OS_USERNAME=admin
export OS_PASSWORD=<admin password from conf.env>
export OS_PROJECT_NAME=admin
export OS_USER_DOMAIN_NAME=Default
export OS_PROJECT_DOMAIN_NAME=Default
export OS_AUTH_URL=http://localhost:5000/v3
export OS_IDENTITY_API_VERSION=3
export OS_IMAGE_API_VERSION=2
```

Flask API (Docker Compose), with a Keystone token or with credentials:

```bash
export OS_TOKEN=$(openstack token issue -f value -c id)
curl -H "Authorization: Bearer $OS_TOKEN" http://localhost:3001/buckets
curl -H "X-Username: $OS_USERNAME" -H "X-Password: $OS_PASSWORD" \
     -H "Content-Type: application/json" http://localhost:3001/buckets
```

## Roadmap

- [ ] Distributed architecture
  - [ ] Swift multi-node
  - [ ] Scripts management
- [ ] Kubernetes migration (in progress)
- [ ] Test scripts
- [ ] Keystone bootstrap: create an endpoint for each management node
- [ ] Test bucket listing with a token provided in the request
- [ ] Docker Compose: use the loop device actually created instead of always '/dev/loop0'
- [ ] JupyterHub: replace SQLite with a client-server database (MariaDB)
  - [ ] Reuse Keystone's MariaDB
  - [ ] High-availability MariaDB
  - [ ] Multi-server deployment

### Security

- [ ] Docker Compose: Swift containers run in privileged mode, give them an explicit list of capabilities instead (already done in the Kubernetes manifests).

### Deferred: centralize Keystone token management in Flask

The web GUI stores the Keystone token in 'localStorage' and local credentials in 'sessionStorage'. Moving token management to Flask would allow opening Keystone to external identity providers without exposing tokens in the browser. Not a priority for now.

Target: Flask manages authentication and sessions for every client.

- Keystone tokens are stored in Valkey, the browser only gets an 'HttpOnly' session cookie.
- Local login and federated SSO share the same server-side session.
- Keystone tokens and passwords are removed from browser storage and from API responses.
- Every API request authenticates through the Flask session.
- Logout revokes the Keystone token and deletes the session.
- JupyterHub authenticates through short-lived tickets issued by Flask.

## License

This project is licensed under the GNU Affero General Public License v3.0. See [LICENSE](LICENSE).

Copyright (C) 2020-2026 Vincent-Nam DANG
Copyright (C) 2021-2026 docker_datalake contributors

The software license does not apply to data, notebooks, business scripts, queries, models, results, configurations, or other independent content merely because they are used by, provided to, or created with the project. These items remain subject to the rights and licenses chosen by their respective owners.

Third-party components used or executed by the project, particularly in the form of separate containers, remain governed by their respective licenses.
