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
# Shared groups : Keycloak groups "<prefix><name>" copied into Keystone (group + project)
: "${SHARED_GROUP_PREFIX:=airflow-}"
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
    #    the groups named SHARED_GROUP_PREFIX* become the Keystone groups of the
    #    same name in Default, so the user gets the roles of these groups (shared
    #    projects). Recomputed at each login, a Keystone group that does not exist
    #    is ignored. The prefix filter keeps a Keycloak group from taking the roles
    #    of another Keystone group of Default. Names containing "name" are left
    #    out : Keystone would read them as a JSON group and refuse the login.
    #    Several groups arrive as "a;b" (OIDCClaimDelimiter ";" in init-keystone.sh).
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
        "whitelist": [ "^${SHARED_GROUP_PREFIX}(?!.*name)" ],
        "regex": true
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

    # Shared groups : every Keycloak group named SHARED_GROUP_PREFIX* gets a Keystone
    # project and a Keystone group of the same name in Default (local and federated
    # users can be mixed), the group having WRITER_ROLE on the project. The mapping
    # above puts the federated users in these groups at each login ; local users are
    # added by hand (openstack group add user). Read with the admin account of the
    # bundled Keycloak : with a remote Keycloak, create them by hand. Nothing is ever
    # removed : a group deleted in Keycloak keeps its Keystone group, project and data.
    DEPLOY_KEYCLOAK_LC=$(printf '%s' "$DEPLOY_KEYCLOAK" | tr '[:upper:]' '[:lower:]')
    if [ "$DEPLOY_KEYCLOAK_LC" = "true" ]; then
        echo
        echo "Syncing the Keycloak groups '${SHARED_GROUP_PREFIX}*' to Keystone"
        SHARED_GROUPS_FILE="$(mktemp)"
        if KEYCLOAK_ADMIN_PASSWORD="$KEYCLOAK_ADMIN_PASSWORD" python3 - "$KEYCLOAK_URL" "$KEYCLOAK_REALM" "$KEYCLOAK_ADMIN" "$SHARED_GROUP_PREFIX" > "$SHARED_GROUPS_FILE" <<'PY'
import json, os, re, sys, time, urllib.error, urllib.parse, urllib.request
keycloak_url, realm, admin, prefix = sys.argv[1:5]
keycloak_url = keycloak_url.rstrip("/")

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

# Top-level groups of the realm, 100 per page. A name is kept if it is also a valid
# Airflow team name (3-50 lowercase letters, digits, "-", "_", no "__") and has no
# "name" inside (refused by the Keystone mapping, see above).
valid_name = re.compile(r"^[a-z0-9_-]{3,50}$")
first = 0
while True:
    query = urllib.parse.urlencode({"first": first, "max": 100, "briefRepresentation": "true"})
    request = urllib.request.Request(
        "%s/admin/realms/%s/groups?%s" % (keycloak_url, realm, query),
        headers={"Authorization": "Bearer " + token})
    with urllib.request.urlopen(request, timeout=10) as response:
        page = json.load(response)
    for group in page:
        name = group["name"]
        if not name.startswith(prefix):
            continue
        if valid_name.match(name) and "__" not in name and "name" not in name:
            print(name)
        else:
            sys.stderr.write("Skipped Keycloak group '%s' : invalid name\n" % name)
    if len(page) < 100:
        break
    first += 100
PY
        then
            for group_name in $(cat "$SHARED_GROUPS_FILE"); do
                if ! openstack project show --domain Default "$group_name" >/dev/null 2>&1; then
                    echo "Creating shared project: $group_name"
                    openstack project create --domain Default --description "Shared project of the group $group_name" "$group_name" >/dev/null
                fi
                if ! openstack group show --domain Default "$group_name" >/dev/null 2>&1; then
                    echo "Creating group: $group_name"
                    openstack group create --domain Default --description "Synced from the Keycloak group $group_name" "$group_name" >/dev/null
                fi
                openstack role add --group "$group_name" --group-domain Default --project "$group_name" --project-domain Default "$WRITER_ROLE" || true
            done
        else
            echo "WARNING: Keycloak groups not read, shared groups not synced (run the bootstrap again)." >&2
        fi
        rm -f "$SHARED_GROUPS_FILE"
    else
        echo "Remote Keycloak : create the Keystone groups and projects '${SHARED_GROUP_PREFIX}*' by hand."
    fi

    echo
    echo "Federation summary:"
    openstack identity provider show "$KEYCLOAK_IDP_ID"
    openstack federation protocol list --identity-provider "$KEYCLOAK_IDP_ID"
fi

# ---------------------------------------------------------------------------
# Airflow (shared, multi-team) : admin account and service account.
# The teams are the shared groups SHARED_GROUP_PREFIX* of Default (synced from
# Keycloak above, or created by hand) that have a project of the same name. The
# service account gets WRITER_ROLE on the Airflow project (shared DAGs) and on
# every team project (DAGs and logs of the team). The line AIRFLOW_TEAMS=... of
# this log is read by the -r of start.sh to declare one DAG bundle per team.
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

AIRFLOW_TEAMS=""
for group_name in $(openstack group list --domain Default -f value -c Name | grep "^$SHARED_GROUP_PREFIX" || true); do
    # Valid Airflow team name (3-50 lowercase letters, digits, "-", "_", no "__"), no "name" inside (see the mapping)
    if ! printf '%s' "$group_name" | grep -Eq '^[a-z0-9_-]{3,50}$' || printf '%s' "$group_name" | grep -q -e '__' -e 'name'; then
        echo "WARNING: group '$group_name' is not an Airflow team : invalid name" >&2
        continue
    fi
    if ! openstack project show --domain Default "$group_name" >/dev/null 2>&1; then
        echo "WARNING: group '$group_name' is not an Airflow team : no project of the same name" >&2
        continue
    fi
    openstack role add --project "$group_name" --project-domain Default --user "$AIRFLOW_SWIFT_USER" --user-domain Default "$WRITER_ROLE" || true
    AIRFLOW_TEAMS="$AIRFLOW_TEAMS $group_name"
done
echo "AIRFLOW_TEAMS=$AIRFLOW_TEAMS"

echo "Bootstrap complete."
