#!/bin/bash
set -euo pipefail

# Keystone admin credentials
: "${OS_AUTH_URL:=http://keystone:5000/v3}"
: "${OS_USERNAME:=admin}"
: "${OS_PASSWORD:=admin}" # change in production
: "${OS_PROJECT_NAME:=admin}"
: "${OS_USER_DOMAIN_NAME:=Default}"
: "${OS_PROJECT_DOMAIN_NAME:=Default}"

# Swift service account
: "${SWIFT_USER:=swift}"
: "${SWIFT_PASSWORD:=testing}"
: "${SWIFT_PROJECT:=service}"
: "${SWIFT_ROLE:=admin}"
: "${REGION:=RegionOne}"

# JupyterHub admin account (admin rights in JupyterHub only, no Keystone role)
: "${JUPYTERHUB_ADMIN:=jupyterhub-admin}"
: "${JUPYTERHUB_ADMIN_PASSWORD:=ChangeMe_jupyterhub_admin}"

# Airflow : admin account (admin rights in Airflow only, no Keystone role) and service
# account (DAG files and task logs in Swift)
: "${AIRFLOW_ADMIN:=airflow-admin}"
: "${AIRFLOW_ADMIN_PASSWORD:=ChangeMe_airflow_admin}"
: "${AIRFLOW_SWIFT_USER:=airflow}"
: "${AIRFLOW_SWIFT_PASSWORD:=ChangeMe_airflow_swift}"
: "${AIRFLOW_SWIFT_PROJECT:=airflow}"
echo "SWIFT_PASSWORD : $SWIFT_PASSWORD"
echo "OS_PASSWORD : $OS_PASSWORD"
# RBAC model (default roles reused as much as possible)
: "${GLOBAL_ADMIN_ROLE:=admin}"   # Global admin
: "${WRITER_ROLE:=member}"        # Writer
: "${READER_ROLE:=reader}"        # Reader
: "${BUCKET_ADMIN_ROLE:=bucket_admin}"
: "${BUCKET_OWNER_ROLE:=bucket_owner}"

# OIDC federation with Keycloak (identity provider / mapping / protocol)
: "${FEDERATION_ENABLED:=false}"
: "${KEYCLOAK_IDP_ID:=keycloak}"
# Read-only service account used by the Flask API to list the identity
# providers (dynamic login buttons in the web GUI).
: "${IDP_READER_USER:=idp-reader}"
: "${IDP_READER_PASSWORD:=ChangeMe_idp_reader}"
: "${KEYCLOAK_PROTOCOL_ID:=openid}"
: "${KEYCLOAK_ISSUER:=}"
: "${FEDERATED_DOMAIN:=Default}"
: "${FEDERATED_GROUP:=datalake_users}"
: "${FEDERATED_PROJECT:=federated}"
: "${FEDERATED_ROLE:=member}"
# Environments : a Keystone project + a Keystone group of the same name (Default), the project
# tagged with the services of the environment (rawdata, airflow, apps). Synced from the roles
# of the Keystone client given to the Keycloak groups (bundled Keycloak), else created by hand.
: "${KEYCLOAK_CLIENT_ID:=keystone}"
: "${DEPLOY_KEYCLOAK:=true}"
: "${KEYCLOAK_URL:=http://keycloak:8080}"
: "${KEYCLOAK_REALM:=datalake}"
: "${KEYCLOAK_ADMIN:=admin}"
: "${KEYCLOAK_ADMIN_PASSWORD:=}"

# Swift endpoints
SWIFT_PUBLIC="http://management-1:8080/v1/AUTH_\$(tenant_id)s"
SWIFT_INTERNAL="http://management-1:8080/v1/AUTH_\$(tenant_id)s"
SWIFT_ADMIN="http://management-1:8080"

ensure_role() {
    role_name="$1"
    if ! openstack role show "$role_name" >/dev/null 2>&1; then
        echo "Creating role: $role_name"
        openstack role create "$role_name" >/dev/null
    fi
}

ensure_domain() {
    domain_name="$1"
    if ! openstack domain show "$domain_name" >/dev/null 2>&1; then
        echo "Creating domain: $domain_name"
        openstack domain create --description "Federated (Keycloak) users and their auto-provisioned projects" "$domain_name" >/dev/null
    fi
}

ensure_project() {
    project_name="$1"
    if ! openstack project show "$project_name" >/dev/null 2>&1; then
        echo "Creating project: $project_name"
        openstack project create --domain Default --description "Service Project" "$project_name" >/dev/null
    fi
}

ensure_user() {
    user_name="$1"
    user_password="$2"
    if ! openstack user show "$user_name" >/dev/null 2>&1; then
        echo "Creating user: $user_name"
        openstack user create --domain Default --password "$user_password" "$user_name" >/dev/null
    fi
}

ensure_endpoint() {
    endpoint_interface="$1"
    endpoint_url="$2"
    existing_url=""

    existing_url="$(openstack endpoint list --service "$SWIFT_SERVICE_ID" --interface "$endpoint_interface" -f value -c URL | head -n 1 || true)"
    if [ -z "$existing_url" ]; then
        echo "Creating $endpoint_interface endpoint: $endpoint_url"
        openstack endpoint create --region "$REGION" "$SWIFT_SERVICE_ID" "$endpoint_interface" "$endpoint_url" >/dev/null
    elif [ "$existing_url" != "$endpoint_url" ]; then
        # The URL changed (new host, Kubernetes Service...) : the catalog follows the deployment
        echo "Updating $endpoint_interface endpoint: $existing_url -> $endpoint_url"
        endpoint_id="$(openstack endpoint list --service "$SWIFT_SERVICE_ID" --interface "$endpoint_interface" -f value -c ID | head -n 1)"
        openstack endpoint set --url "$endpoint_url" "$endpoint_id"
    fi
}

echo "Waiting for Keystone..."
until openstack token issue >/dev/null 2>&1; do
    echo "Keystone unavailable, retrying in 5s..."
    sleep 5
done
echo "Keystone ready."

# Default Keystone roles + minimal custom roles for bucket governance.
ensure_role "$GLOBAL_ADMIN_ROLE"
ensure_role "$WRITER_ROLE"
ensure_role "$READER_ROLE"
ensure_role "$BUCKET_ADMIN_ROLE"
ensure_role "$BUCKET_OWNER_ROLE"
ensure_role "user" # useful for Horizon UX

# Service project and user
ensure_project "$SWIFT_PROJECT"
ensure_user "$SWIFT_USER" "$SWIFT_PASSWORD"

echo "Ensuring role '$SWIFT_ROLE' on project '$SWIFT_PROJECT' for user '$SWIFT_USER'"
openstack role add --project "$SWIFT_PROJECT" --user "$SWIFT_USER" "$SWIFT_ROLE" || true

# JupyterHub admin : no role, Flask only checks its password (unscoped token) for the hub login.
# ensure_user never changes the password of an existing user : set again so conf.env stays the reference.
echo "Ensuring JupyterHub admin user '$JUPYTERHUB_ADMIN'"
ensure_user "$JUPYTERHUB_ADMIN" "$JUPYTERHUB_ADMIN_PASSWORD"
openstack user set --password "$JUPYTERHUB_ADMIN_PASSWORD" "$JUPYTERHUB_ADMIN"

echo "Ensuring object-store service exists"
# Created only if missing, never deleted : "service create" never fails on a duplicate, so an
# older bootstrap could leave several object-store services. The endpoints below use the ID of
# one of them ("--service object-store" is ambiguous with several) : the one that already has
# endpoints, else the first one found.
SWIFT_SERVICE_ID=""
for service_id in $(openstack service list -f value -c ID -c Type | awk '$2 == "object-store" {print $1}'); do
    if [ -z "$SWIFT_SERVICE_ID" ]; then
        SWIFT_SERVICE_ID="$service_id"
    fi
    if [ -n "$(openstack endpoint list --service "$service_id" -f value -c ID)" ]; then
        SWIFT_SERVICE_ID="$service_id"
        break
    fi
done

if [ -z "$SWIFT_SERVICE_ID" ]; then
    echo "Creating service: swift (object-store)"
    SWIFT_SERVICE_ID="$(openstack service create \
        --name swift \
        --description "Swift Object Storage" \
        -f value -c id \
        object-store)"
fi
echo "object-store service used: $SWIFT_SERVICE_ID"

echo "Ensuring Swift endpoints exist"
ensure_endpoint public "$SWIFT_PUBLIC"
ensure_endpoint internal "$SWIFT_INTERNAL"
ensure_endpoint admin "$SWIFT_ADMIN"

echo
echo "Final checks:"
openstack endpoint list --service "$SWIFT_SERVICE_ID"
openstack user show "$SWIFT_USER"

echo
echo "Proxy [filter:authtoken] values:"
cat <<EOF
username             = $SWIFT_USER
password             = $SWIFT_PASSWORD
project_name         = $SWIFT_PROJECT
user_domain_name     = Default
project_domain_name  = Default
auth_url             = $OS_AUTH_URL
www_authenticate_uri = $OS_AUTH_URL
auth_type            = password
EOF

# ---------------------------------------------------------------------------
# OIDC federation with Keycloak : identity provider + mapping + protocol.
# Idempotent ; gated by FEDERATION_ENABLED so a pure-password deployment is
# unaffected. (POSIX sh : this script is run with busybox ash, no bash-isms.)
# ---------------------------------------------------------------------------
FEDERATION_ENABLED_LC=$(printf '%s' "$FEDERATION_ENABLED" | tr '[:upper:]' '[:lower:]')
if [ "$FEDERATION_ENABLED_LC" = "true" ]; then
    echo
    echo "Configuring OIDC federation (IdP=$KEYCLOAK_IDP_ID, issuer=$KEYCLOAK_ISSUER)"

    if [ -z "$KEYCLOAK_ISSUER" ]; then
        echo "ERROR: FEDERATION_ENABLED=true but KEYCLOAK_ISSUER is empty." >&2
        exit 1
    fi

    # Per-user model : the mapping below auto-provisions a dedicated project per
    # federated user and grants them FEDERATED_ROLE on it. Just make sure every
    # role referenced by the datalake exists (idempotent).
    ensure_role "$FEDERATED_ROLE"
    ensure_role "$READER_ROLE"
    ensure_role "$WRITER_ROLE"
    ensure_role "$BUCKET_ADMIN_ROLE"
    ensure_role "$BUCKET_OWNER_ROLE"

    # Dedicated domain for the federated users : Keystone attaches the shadow
    # users AND the auto-provisioned projects to the domain of the identity
    # provider, so this is what really isolates them from the local accounts.
    ensure_domain "$FEDERATED_DOMAIN"

    # Read-only service account for the Flask API : lists the registered IdPs
    # (policy.yaml grants identity:list_identity_providers to idp_reader) so
    # the web GUI can build one login button per identity provider.
    # ensure_user never updates the password of an existing user, so re-apply
    # it explicitly : the Flask .env and Keystone must stay in sync even when
    # IDP_READER_PASSWORD changed between two runs.
    ensure_role "idp_reader"
    ensure_user "$IDP_READER_USER" "$IDP_READER_PASSWORD"
    openstack user set --password "$IDP_READER_PASSWORD" "$IDP_READER_USER"
    openstack role add --project "$SWIFT_PROJECT" --user "$IDP_READER_USER" idp_reader || true

    # Identity provider (remote-id MUST equal the Keycloak issuer).
    # NOTE : the domain of an existing IdP is immutable — only remote-id can be
    # updated in place. Changing FEDERATED_DOMAIN requires deleting the IdP
    # first so it gets recreated here in the new domain.
    if ! openstack identity provider show "$KEYCLOAK_IDP_ID" >/dev/null 2>&1; then
        echo "Creating identity provider: $KEYCLOAK_IDP_ID (domain: $FEDERATED_DOMAIN)"
        openstack identity provider create --domain "$FEDERATED_DOMAIN" \
            --remote-id "$KEYCLOAK_ISSUER" \
            --description "Keycloak ($KEYCLOAK_IDP_ID)" \
            "$KEYCLOAK_IDP_ID" >/dev/null
    else
        openstack identity provider set --remote-id "$KEYCLOAK_ISSUER" "$KEYCLOAK_IDP_ID" >/dev/null
    fi

    # Environments : every Keycloak group holding roles of the Keystone client
    # (KEYCLOAK_CLIENT_ID) is an environment. Role rawdata = the environment exists
    # (Keystone project + Keystone group of the same name in Default, the group
    # having WRITER_ROLE on the project = Swift storage of the environment). Roles
    # airflow and apps = services of the environment. Each role becomes a tag of
    # the project, the reference in every mode (Keystone only and remote Keycloak :
    # tags set by hand, openstack project set --tag <service> <environment>).
    # Read with the admin account of the bundled Keycloak, which also creates the
    # missing client roles. Nothing is ever removed : a role taken away in Keycloak
    # keeps its tag (openstack project unset --tag <service> <environment>), a group
    # deleted in Keycloak keeps its Keystone group, project and data.
    # A name already used in Keystone by a project or a group that is not an
    # environment (no tag rawdata) is refused : a Keycloak group would otherwise
    # give its members the roles of this Keystone group (the mapping below).
    DEPLOY_KEYCLOAK_LC=$(printf '%s' "$DEPLOY_KEYCLOAK" | tr '[:upper:]' '[:lower:]')
    if [ "$DEPLOY_KEYCLOAK_LC" = "true" ]; then
        echo
        echo "Syncing the environments of Keycloak (roles of the client '$KEYCLOAK_CLIENT_ID') to Keystone"
        ENVIRONMENTS="$(openstack project list --domain Default --tags rawdata -f value -c Name)"
        KEYCLOAK_ENVIRONMENTS_FILE="$(mktemp)"
        if KEYCLOAK_ADMIN_PASSWORD="$KEYCLOAK_ADMIN_PASSWORD" python3 - "$KEYCLOAK_URL" "$KEYCLOAK_REALM" "$KEYCLOAK_ADMIN" "$KEYCLOAK_CLIENT_ID" > "$KEYCLOAK_ENVIRONMENTS_FILE" <<'PY'
import json, os, re, sys, time, urllib.error, urllib.parse, urllib.request
keycloak_url, realm, admin, client_id = sys.argv[1:5]
keycloak_url = keycloak_url.rstrip("/")
# Services of an environment = roles of the Keystone client. rawdata first : it creates the environment.
SERVICES = ["rawdata", "airflow", "apps"]

# Admin token of the master realm (admin-cli). Keycloak may still be starting : retry 2.5 min.
token_request = urllib.request.Request(
    "%s/realms/master/protocol/openid-connect/token" % keycloak_url,
    data=urllib.parse.urlencode({
        "grant_type": "password",
        "client_id": "admin-cli",
        "username": admin,
        "password": os.environ["KEYCLOAK_ADMIN_PASSWORD"],
    }).encode())
token = None
for attempt in range(30):
    try:
        with urllib.request.urlopen(token_request, timeout=10) as response:
            token = json.load(response)["access_token"]
        break
    except urllib.error.HTTPError as e:
        sys.stderr.write("Keycloak refused the admin login: HTTP %s\n" % e.code)
        sys.exit(1)
    except (urllib.error.URLError, OSError) as e:
        sys.stderr.write("Keycloak unavailable (%s), retrying in 5s...\n" % e)
        time.sleep(5)
if token is None:
    sys.exit(1)

def call(method, path, body=None):
    request = urllib.request.Request(
        "%s/admin/realms/%s%s" % (keycloak_url, realm, path),
        data=json.dumps(body).encode() if body is not None else None,
        method=method,
        headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=10) as response:
        content = response.read()
    return json.loads(content) if content else None

# Client of Keystone : its missing roles are created (realm imported before the environments)
clients = call("GET", "/clients?" + urllib.parse.urlencode({"clientId": client_id}))
if not clients:
    sys.stderr.write("Keycloak client '%s' not found in the realm '%s'\n" % (client_id, realm))
    sys.exit(1)
client_uuid = clients[0]["id"]
client_roles = [role["name"] for role in call("GET", "/clients/%s/roles" % client_uuid)]
for service in SERVICES:
    if service not in client_roles:
        sys.stderr.write("Creating the role '%s' of the Keycloak client '%s'\n" % (service, client_id))
        call("POST", "/clients/%s/roles" % client_uuid, {
            "name": service,
            "description": "Service %s of the data lake, given to a group (environment)" % service,
        })

# Top-level groups of the realm, 100 per page. An environment name is a DNS label (host of the apps
# <app>.<environment>.<domain>) and an Airflow team name : 3-50 lowercase letters, digits and single
# "-", no "name" inside (Keystone reads it as a JSON group in the mapping and refuses the login).
valid_name = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
first = 0
while True:
    page = call("GET", "/groups?" + urllib.parse.urlencode({"first": first, "max": 100, "briefRepresentation": "true"}))
    for group in page:
        group_roles = [role["name"] for role in call("GET", "/groups/%s/role-mappings/clients/%s" % (group["id"], client_uuid)) or []]
        services = [service for service in SERVICES if service in group_roles]
        if not services:
            continue
        name = group["name"]
        if not valid_name.match(name) or not 3 <= len(name) <= 50 or "name" in name:
            sys.stderr.write("Skipped Keycloak group '%s' : invalid environment name\n" % name)
            continue
        print(name, ",".join(services))
    if len(page) < 100:
        break
    first += 100
PY
        then
            while read -r environment_name environment_services; do
                case ",$environment_services," in
                    *,rawdata,*) ;;
                    *)
                        echo "WARNING: Keycloak group '$environment_name' has '$environment_services' without 'rawdata' : not an environment" >&2
                        continue
                        ;;
                esac
                if printf '%s\n' "$ENVIRONMENTS" | grep -qx "$environment_name"; then
                    echo "Environment: $environment_name ($environment_services)"
                elif openstack project show --domain Default "$environment_name" >/dev/null 2>&1 || openstack group show --domain Default "$environment_name" >/dev/null 2>&1; then
                    echo "WARNING: '$environment_name' is already a Keystone project or group but not an environment (no tag rawdata) : not synced." >&2
                    echo "         To make it an environment : openstack project set --domain Default --tag rawdata $environment_name" >&2
                    continue
                else
                    echo "Creating environment: $environment_name ($environment_services)"
                    openstack project create --domain Default --tag rawdata --description "Environment $environment_name (synced from Keycloak)" "$environment_name" >/dev/null
                fi
                if ! openstack group show --domain Default "$environment_name" >/dev/null 2>&1; then
                    openstack group create --domain Default --description "Members of the environment $environment_name (synced from Keycloak)" "$environment_name" >/dev/null
                fi
                openstack role add --group "$environment_name" --group-domain Default --project "$environment_name" --project-domain Default "$WRITER_ROLE" || true
                # Tags only added : a service is turned off by hand (openstack project unset --tag)
                for environment_service in $(printf '%s' "$environment_services" | tr ',' ' '); do
                    openstack project set --domain Default --tag "$environment_service" "$environment_name"
                done
            done < "$KEYCLOAK_ENVIRONMENTS_FILE"
        else
            echo "WARNING: Keycloak groups not read, environments not synced (run the bootstrap again)." >&2
        fi
        rm -f "$KEYCLOAK_ENVIRONMENTS_FILE"
    else
        echo "Remote Keycloak : create the environments by hand (project + group of the same name, tags rawdata, airflow, apps)."
    fi

    # Whitelist of the mapping : the exact names of the environments (projects tagged rawdata)
    ENVIRONMENTS_JSON=""
    for environment_name in $(openstack project list --domain Default --tags rawdata -f value -c Name); do
        if ! printf '%s' "$environment_name" | grep -Eq '^[a-z0-9]+(-[a-z0-9]+)*$' || [ ${#environment_name} -lt 3 ] || [ ${#environment_name} -gt 50 ]; then
            echo "WARNING: environment '$environment_name' left out of the mapping : invalid name" >&2
            continue
        fi
        case "$environment_name" in
            *name*)
                echo "WARNING: environment '$environment_name' left out of the mapping : 'name' inside" >&2
                continue
                ;;
        esac
        ENVIRONMENTS_JSON="$ENVIRONMENTS_JSON${ENVIRONMENTS_JSON:+, }\"$environment_name\""
    done
    echo "Environments of the mapping: [ $ENVIRONMENTS_JSON ]"

    # Mapping : Keycloak identity -> ephemeral Keystone user, with a dedicated
    # auto-provisioned project named after the username ({0}) on which the user
    # gets FEDERATED_ROLE (bucket_owner). Keystone creates the project on first
    # login (federation auto-provisioning).
    #
    # Every entry listed in "remote" is a *requirement* :
    #  - preferred_username ({0}) : always present, names the user + project.
    #    (email is deliberately NOT required : a hand-created Keycloak account
    #    often has none, and requiring it would silently break provisioning.)
    #  - HTTP_OIDC_groups must contain FEDERATED_GROUP : the Keycloak group is
    #    the datalake ACCESS GATE. Not in the group = authenticated by Keycloak
    #    but refused by Keystone (no token). Removing a user from the group
    #    blocks the NEXT login ; the shadow user / project / data stay intact
    #    and are recovered if the user is added back.
    #    Requires the "groups" protocol mapper on the Keycloak client (present
    #    in the bundled realm ; to create manually on an external Keycloak).
    #    NOTE the claim key case : mod_auth_openidc exposes claims KEEPING their
    #    original (lowercase) name, so it is HTTP_OIDC_groups, NOT _GROUPS, the
    #    same way remote_id_attribute uses HTTP_OIDC_iss (lowercase).
    #  - HTTP_OIDC_groups again ({1}, entries with any_one_of are not counted) :
    #    the groups that are environments become the Keystone groups of the same
    #    name in Default, so the user gets the roles of these groups (projects of
    #    the environments). Recomputed at each login. The whitelist (exact names of
    #    the environments, rewritten at each bootstrap) keeps a Keycloak group from
    #    taking the roles of another Keystone group of Default. Names containing
    #    "name" are left out : Keystone would read them as a JSON group and refuse
    #    the login. Several groups arrive as "a;b" (OIDCClaimDelimiter ";" in
    #    init-keystone.sh).
    MAPPING_ID="${KEYCLOAK_IDP_ID}_mapping"
    MAPPING_FILE="$(mktemp)"
    cat > "$MAPPING_FILE" <<MAP
[
  {
    "local": [
      {
        "user": {
          "name": "{0}",
          "domain": { "name": "$FEDERATED_DOMAIN" }
        },
        "projects": [
          {
            "name": "{0}",
            "roles": [
              { "name": "$FEDERATED_ROLE" }
            ]
          }
        ]
      },
      {
        "groups": "{1}",
        "domain": { "name": "Default" }
      }
    ],
    "remote": [
      { "type": "HTTP_OIDC_preferred_username" },
      {
        "type": "HTTP_OIDC_groups",
        "any_one_of": [ "$FEDERATED_GROUP" ]
      },
      {
        "type": "HTTP_OIDC_groups",
        "whitelist": [ $ENVIRONMENTS_JSON ]
      }
    ]
  }
]
MAP
    if ! openstack mapping show "$MAPPING_ID" >/dev/null 2>&1; then
        echo "Creating mapping: $MAPPING_ID"
        openstack mapping create --rules "$MAPPING_FILE" "$MAPPING_ID" >/dev/null
    else
        openstack mapping set --rules "$MAPPING_FILE" "$MAPPING_ID" >/dev/null
    fi
    rm -f "$MAPPING_FILE"

    # Federation protocol linking IdP + mapping.
    # NOTE: `openstack federation protocol create` is unreliable on this client
    # version ("Request requires an ID but none was found"), so we PUT it through
    # the Keystone REST API directly (idempotent: 409 means already present).
    if ! openstack federation protocol show --identity-provider "$KEYCLOAK_IDP_ID" "$KEYCLOAK_PROTOCOL_ID" >/dev/null 2>&1; then
        echo "Creating federation protocol: $KEYCLOAK_PROTOCOL_ID"
        PROTO_TOKEN="$(openstack token issue -f value -c id)"
        python3 - "$PROTO_TOKEN" "$OS_AUTH_URL" "$KEYCLOAK_IDP_ID" "$KEYCLOAK_PROTOCOL_ID" "$MAPPING_ID" <<'PY'
import sys, json, urllib.request, urllib.error
tok, auth_url, idp, proto, mapping = sys.argv[1:6]
url = "%s/OS-FEDERATION/identity_providers/%s/protocols/%s" % (auth_url.rstrip("/"), idp, proto)
body = json.dumps({"protocol": {"mapping_id": mapping}}).encode()
req = urllib.request.Request(url, data=body, method="PUT",
    headers={"X-Auth-Token": tok, "Content-Type": "application/json"})
try:
    resp = urllib.request.urlopen(req)
    print("Protocol '%s' created (HTTP %s)" % (proto, resp.status))
except urllib.error.HTTPError as e:
    if e.code == 409:
        print("Protocol '%s' already exists" % proto)
    else:
        sys.stderr.write("Failed to create protocol: HTTP %s %s\n" % (e.code, e.read().decode()))
        sys.exit(1)
PY
    fi

    echo
    echo "Federation summary:"
    openstack identity provider show "$KEYCLOAK_IDP_ID"
    openstack federation protocol list --identity-provider "$KEYCLOAK_IDP_ID"
fi

# ---------------------------------------------------------------------------
# Airflow (shared, multi-team) : admin account and service account.
# The teams are the environments with the service airflow (projects of Default
# tagged rawdata and airflow, synced from Keycloak above or tagged by hand). The
# service account gets WRITER_ROLE on the Airflow project only (shared DAGs).
# On a team project it gets no role : the container "dags" of the team (DAGs,
# and task logs in dags/logs/) is opened to it by a Swift ACL, so its password
# (seen by the code of every team) never opens the data of an environment.
# The admin token sets the ACL : role admin = reseller admin of Swift
# (reseller_admin_role), it reaches every Swift account. The line
# AIRFLOW_TEAMS=<team>:<project id> ... of this log is read by the -r of
# start.sh to declare one DAG bundle per team.
# Teams of the former prefix model (airflow-*) : the service account keeps its
# member role there (never removed by this script) ; to remove it by hand :
# openstack role remove --project <project> --user <AIRFLOW_SWIFT_USER> member
# ---------------------------------------------------------------------------
echo
echo "Ensuring Airflow admin user '$AIRFLOW_ADMIN'"
ensure_user "$AIRFLOW_ADMIN" "$AIRFLOW_ADMIN_PASSWORD"
openstack user set --password "$AIRFLOW_ADMIN_PASSWORD" "$AIRFLOW_ADMIN"

echo "Ensuring Airflow service user '$AIRFLOW_SWIFT_USER' on project '$AIRFLOW_SWIFT_PROJECT'"
if ! openstack project show --domain Default "$AIRFLOW_SWIFT_PROJECT" >/dev/null 2>&1; then
    echo "Creating project: $AIRFLOW_SWIFT_PROJECT"
    openstack project create --domain Default --description "Shared DAGs of Airflow" "$AIRFLOW_SWIFT_PROJECT" >/dev/null
fi
ensure_user "$AIRFLOW_SWIFT_USER" "$AIRFLOW_SWIFT_PASSWORD"
openstack user set --password "$AIRFLOW_SWIFT_PASSWORD" "$AIRFLOW_SWIFT_USER"
openstack role add --project "$AIRFLOW_SWIFT_PROJECT" --project-domain Default --user "$AIRFLOW_SWIFT_USER" --user-domain Default "$WRITER_ROLE" || true

AIRFLOW_SWIFT_PROJECT_ID="$(openstack project show --domain Default -f value -c id "$AIRFLOW_SWIFT_PROJECT")"
AIRFLOW_SWIFT_USER_ID="$(openstack user show --domain Default -f value -c id "$AIRFLOW_SWIFT_USER")"
# Template of the internal Swift endpoint (.../v1/AUTH_$(tenant_id)s) and admin token, for the ACLs
SWIFT_INTERNAL_TEMPLATE="$(openstack endpoint list --service "$SWIFT_SERVICE_ID" --interface internal -f value -c URL | head -n 1)"
ADMIN_TOKEN="$(openstack token issue -f value -c id)"

AIRFLOW_TEAMS=""
for team_line in $(openstack project list --domain Default --tags rawdata,airflow -f value -c ID -c Name | awk '{print $2 ":" $1}'); do
    team_name="${team_line%%:*}"
    team_project_id="${team_line#*:}"
    # Same rule as the environments (Airflow team name, DNS label, no "name")
    if ! printf '%s' "$team_name" | grep -Eq '^[a-z0-9]+(-[a-z0-9]+)*$' || [ ${#team_name} -lt 3 ] || [ ${#team_name} -gt 50 ]; then
        echo "WARNING: environment '$team_name' is not an Airflow team : invalid name" >&2
        continue
    fi
    case "$team_name" in
        *name*|shared)
            echo "WARNING: environment '$team_name' is not an Airflow team : 'name' inside, or 'shared' (bundle of the shared DAGs)" >&2
            continue
            ;;
    esac

    # Container dags of the team : created if missing, the service account added to its ACLs
    # (read : DAGs, write : task logs). The other entries of the ACLs are kept.
    if python3 - "$ADMIN_TOKEN" "$SWIFT_INTERNAL_TEMPLATE" "$team_project_id" "$AIRFLOW_SWIFT_PROJECT_ID:$AIRFLOW_SWIFT_USER_ID" <<'PY'
import sys, urllib.error, urllib.request
token, url_template, project_id, grantee = sys.argv[1:5]
container_url = url_template.replace("$(tenant_id)s", project_id).replace("$(project_id)s", project_id).rstrip("/") + "/dags"

def call(method, headers):
    request = urllib.request.Request(container_url, method=method, headers=dict(headers, **{"X-Auth-Token": token}))
    with urllib.request.urlopen(request, timeout=10) as response:
        return response.headers

try:
    current = call("HEAD", {})
    container_exists = True
except urllib.error.HTTPError as e:
    if e.code != 404:
        sys.stderr.write("Container %s : HTTP %s\n" % (container_url, e.code))
        sys.exit(1)
    current = {}
    container_exists = False

new_acls = {}
for acl in ("X-Container-Read", "X-Container-Write"):
    entries = [entry.strip() for entry in (current.get(acl) or "").split(",") if entry.strip()]
    if grantee not in entries:
        new_acls[acl] = ",".join(entries + [grantee])

try:
    if not container_exists:
        call("PUT", new_acls)
        print("Container dags created, opened to the Airflow service account")
    elif new_acls:
        call("POST", new_acls)
        print("Container dags opened to the Airflow service account")
except urllib.error.HTTPError as e:
    sys.stderr.write("Container %s : HTTP %s\n" % (container_url, e.code))
    sys.exit(1)
PY
    then
        AIRFLOW_TEAMS="$AIRFLOW_TEAMS $team_name:$team_project_id"
    else
        echo "WARNING: environment '$team_name' is not an Airflow team : ACL of its container dags not set" >&2
    fi
done
echo "AIRFLOW_TEAMS=$AIRFLOW_TEAMS"

echo "Bootstrap complete."
